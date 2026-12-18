# pyright: reportPrivateUsage=false
# 理由：用例直接验证作业模块参数取数装配助手 `_config_source` 的分支行为。
"""租户清理作业（Kiwi 3384）：两个 handler 的声明与执行语义。

扫描作业只「回填 + 提交」，删库在独立作业里做——这样单租户失败的重试粒度是一个租户而不是整轮扫描；
作业记录落**平台链**（`tenant_id=None`），否则删完租户库会把作业记录一起删掉（失败重试与留痕同时丢）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.db.session import DbSession
from bms_core.jobs.base import JobContext
from bms_core.servicecall.null import NullServiceClient
from bms_tenant.domains.tenant.jobs import (
    DOMAIN_KEY,
    SERVICE_KEY,
    TENANT_PURGE_JOB_TYPE,
    TENANT_PURGE_SCAN_JOB_TYPE,
    TenantPurgeJob,
    TenantPurgeScanJob,
    _config_source,
    job_handlers,
    job_specs,
)
from bms_tenant.domains.tenant.services.platform_config import PlatformTenantConfigSource
from bms_tenant.domains.tenant.services.tenant_purge import (
    DEFAULT_PURGE_BATCH_SIZE,
    PurgeOutcome,
    PurgeScanOutcome,
    PurgeTarget,
    TenantPurgeService,
)
from tests_support.service_cases import ServiceUnitCase, TenantDbCase

pytestmark = pytest.mark.kiwi_id(3384)


class _SessionScope:
    """作业会话上下文：原样让出用例会话（不另起事务、不关闭会话）。"""

    def __init__(self, session: DbSession) -> None:
        """初始化。

        Args:
            session: 用例会话。
        """
        self._session = session

    async def __aenter__(self) -> Any:
        """进入上下文。

        Returns:
            Any: 用例会话。
        """
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        """退出上下文（保持会话可用）。

        Args:
            exc_type: 异常类型。
            exc: 异常实例。
            tb: 栈回溯。
        """
        del exc_type, exc, tb


class _StubPurge:
    """清理服务桩：按预设返回单租户结果与扫描结果。"""

    def __init__(
        self,
        *,
        outcome: PurgeOutcome | None = None,
        scan: PurgeScanOutcome | None = None,
    ) -> None:
        """初始化。

        Args:
            outcome: 单租户清理结果。
            scan: 扫描结果。
        """
        self._outcome = outcome if outcome is not None else PurgeOutcome(status="purged")
        self._scan = scan if scan is not None else PurgeScanOutcome()
        self.purged: ConcurrentStableList[int] = ConcurrentStableList()
        self.batch_sizes: ConcurrentStableList[int] = ConcurrentStableList()

    async def purge(self, tenant_id: int) -> PurgeOutcome:
        """记录并返回预设结果。

        Args:
            tenant_id: 租户主键。

        Returns:
            PurgeOutcome: 预设结果。
        """
        self.purged.add(tenant_id)
        return self._outcome

    async def scan(
        self, *, batch_size: int = DEFAULT_PURGE_BATCH_SIZE, only_codes: ConcurrentStableList[str] | None = None
    ) -> PurgeScanOutcome:
        """记录批大小并返回预设扫描结果。

        Args:
            batch_size: 批大小。
            only_codes: 编码收敛（未使用）。

        Returns:
            PurgeScanOutcome: 预设结果。
        """
        del only_codes
        self.batch_sizes.add(batch_size)
        return self._scan


class _Runner:
    """作业提交器桩：记录每次提交（不落 `sys_job`）。"""

    def __init__(self) -> None:
        """初始化（提交清单为空）。"""
        self.submissions: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object], str]] = (
            ConcurrentStableList()
        )
        self.tenant_ids: ConcurrentStableList[int | None] = ConcurrentStableList()

    async def submit(self, session: DbSession, submission: Any, *, tenant_id: int | None = None) -> object:
        """记录一次提交。

        Args:
            session: 会话（未使用）。
            submission: 提交规格。
            tenant_id: 租户主键（平台链为 None）。

        Returns:
            object: 空记录占位。
        """
        del session
        self.submissions.add((submission.job_type, submission.payload, submission.idempotency_key or ""))
        self.tenant_ids.add(tenant_id)
        return object()


class TestDeclarations(ServiceUnitCase):
    """作业类型声明（与 `platform.toml` 的 `[[jobs]]` 对齐）。"""

    def test_handlers_registered(self) -> None:
        """两个 handler 按类型登记，类型名稳定。"""
        handlers = job_handlers()

        assert list(handlers) == [TENANT_PURGE_SCAN_JOB_TYPE, TENANT_PURGE_JOB_TYPE]
        assert isinstance(handlers[TENANT_PURGE_JOB_TYPE], TenantPurgeJob)
        assert isinstance(handlers[TENANT_PURGE_SCAN_JOB_TYPE], TenantPurgeScanJob)

    def test_specs_declare_service_domain_and_limits(self) -> None:
        """声明带服务 / 域 / handler 路径与单租户串行并发（删库不适合并发）。"""
        specs = job_specs()

        scan = specs[TENANT_PURGE_SCAN_JOB_TYPE]
        purge = specs[TENANT_PURGE_JOB_TYPE]
        assert (scan.service_key, scan.domain_key) == (SERVICE_KEY, DOMAIN_KEY)
        assert scan.handler == "bms_tenant.domains.tenant.jobs:TenantPurgeScanJob"
        assert purge.handler == "bms_tenant.domains.tenant.jobs:TenantPurgeJob"
        assert purge.concurrency == 1
        assert purge.timeout_seconds == 1800


class TestJobConfigSource(TenantDbCase):
    """作业参数取数装配：服务间客户端可用则包装为平台租户上下文，否则回落空占位。"""

    @staticmethod
    def settings(*, platform_code: str | None = "platform") -> Settings:
        """构造最小配置桩（只读平台租户编码）。"""
        if platform_code is None:
            return cast("Settings", SimpleNamespace())
        return cast("Settings", SimpleNamespace(platform_tenant=SimpleNamespace(code=platform_code)))

    def test_unavailable_client_returns_null_source(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """服务间调用未启用（provider 空）时回落空占位，保留期走代码缺省。"""

        def _raise() -> Any:
            raise ServiceUnavailableError("disabled")

        monkeypatch.setattr("bms_tenant.domains.tenant.jobs.build_service_client", _raise)

        assert isinstance(_config_source(self.session, self.settings()), NullConfigSource)

    def test_null_client_returns_null_source(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """构建结果为空实现时同样回落空占位。"""
        monkeypatch.setattr("bms_tenant.domains.tenant.jobs.build_service_client", lambda: NullServiceClient())

        assert isinstance(_config_source(self.session, self.settings()), NullConfigSource)

    def test_wraps_http_source_with_platform_context(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """服务间客户端可用时返回绑定平台租户上下文的配置源。"""
        monkeypatch.setattr("bms_tenant.domains.tenant.jobs.build_service_client", lambda: cast("Any", object()))

        wrapped = _config_source(self.session, self.settings())
        fallback_code = _config_source(self.session, self.settings(platform_code=None))

        assert isinstance(wrapped, PlatformTenantConfigSource)
        assert isinstance(fallback_code, PlatformTenantConfigSource)


class TestPurgeJob(TenantDbCase):
    """单租户清理作业：负载校验与三态结果。"""

    def context(self, payload: ConcurrentStableDict[str, object]) -> JobContext:
        """构造作业上下文（会话复用用例会话，不另起事务）。

        Args:
            payload: 作业负载。

        Returns:
            JobContext: 作业上下文。
        """
        return JobContext(
            job_id=1,
            job_type=TENANT_PURGE_JOB_TYPE,
            service_key=SERVICE_KEY,
            db_key="platform",
            payload=payload,
            open_session=lambda: _SessionScope(self.session),
        )

    def handler(self, stub: _StubPurge) -> TenantPurgeJob:
        """构造注入了清理服务桩的 handler。

        Args:
            stub: 清理服务桩。

        Returns:
            TenantPurgeJob: handler。
        """
        return TenantPurgeJob(service_factory=lambda session: cast("TenantPurgeService", stub))

    async def test_rejects_missing_tenant_id(self) -> None:
        """负载缺 `tenant_id` 即不可重试失败（重试也不会变好）。"""
        result = await self.handler(_StubPurge()).run(self.context(ConcurrentStableDict()))

        assert result.status == "failed"
        assert result.retryable is False

    async def test_rejects_non_numeric_tenant_id(self) -> None:
        """`tenant_id` 非数字同样不可重试失败。"""
        result = await self.handler(_StubPurge()).run(self.context(ConcurrentStableDict({"tenant_id": "abc"})))

        assert result.retryable is False

    async def test_purged_returns_success_output(self) -> None:
        """清理成功：结果摘要带状态与删库数量。"""
        stub = _StubPurge(
            outcome=PurgeOutcome(
                status="purged", db_basis="acme", dropped_services=ConcurrentStableList(["platform", "file"])
            )
        )

        result = await self.handler(stub).run(self.context(ConcurrentStableDict({"tenant_id": "42"})))

        assert result.status == "succeeded"
        assert list(stub.purged) == [42]
        assert result.output is not None
        assert result.output.get("dropped_services") == 2
        assert result.output.get("db_key") == "acme"
        assert "已清理" in result.message

    async def test_skipped_returns_success_with_reason(self) -> None:
        """跳过（无需清理）算成功，消息带原因（便于运维核对）。"""
        stub = _StubPurge(outcome=PurgeOutcome(status="skipped", reason="not_due"))

        result = await self.handler(stub).run(self.context(ConcurrentStableDict({"tenant_id": "7"})))

        assert result.status == "succeeded"
        assert "not_due" in result.message

    async def test_without_factory_builds_real_service(self) -> None:
        """未注入工厂时按应用配置装配真实清理服务（缺省装配路径）。"""
        result = await TenantPurgeJob().run(self.context(ConcurrentStableDict({"tenant_id": "1"})))

        assert result.status == "succeeded"
        assert "missing" in result.message

    async def test_failed_is_retryable(self) -> None:
        """部分库删失败转失败且可重试（保留注册行，重跑幂等）。"""
        stub = _StubPurge(
            outcome=PurgeOutcome(
                status="failed",
                reason="库删除失败：file",
                failed_services=ConcurrentStableList(["file"]),
            )
        )

        result = await self.handler(stub).run(self.context(ConcurrentStableDict({"tenant_id": "9"})))

        assert result.status == "failed"
        assert result.retryable is True
        assert result.output is not None
        assert result.output.get("failed_service_keys") == "file"


class TestScanJob(TenantDbCase):
    """扫描作业：批大小解析、逐租户提交与幂等键。"""

    reported: ConcurrentStableList[tuple[int, int | None]]

    async def setup_layer(self) -> None:
        """准备进度记录（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.reported = ConcurrentStableList()

    def context(self, payload: ConcurrentStableDict[str, object] | None = None) -> JobContext:
        """构造作业上下文（带进度上报回调）。

        Args:
            payload: 作业负载（None 为空负载）。

        Returns:
            JobContext: 作业上下文。
        """

        async def _report(done: int, total: int | None = None) -> None:
            self.reported.add((done, total))

        return JobContext(
            job_id=2,
            job_type=TENANT_PURGE_SCAN_JOB_TYPE,
            service_key=SERVICE_KEY,
            db_key="platform",
            payload=payload if payload is not None else ConcurrentStableDict(),
            open_session=lambda: _SessionScope(self.session),
            progress_reporter=_report,
        )

    def handler(self, stub: _StubPurge) -> TenantPurgeScanJob:
        """构造注入了清理服务桩的 handler。

        Args:
            stub: 清理服务桩。

        Returns:
            TenantPurgeScanJob: handler。
        """
        return TenantPurgeScanJob(service_factory=lambda session: cast("TenantPurgeService", stub))

    async def test_default_batch_size(self) -> None:
        """未给批大小时取缺省值。"""
        stub = _StubPurge()

        await self.handler(stub).run(self.context())

        assert list(stub.batch_sizes) == [DEFAULT_PURGE_BATCH_SIZE]

    async def test_invalid_batch_size_falls_back(self) -> None:
        """非法批大小（非数字 / 非正数）回落缺省。"""
        for raw in ("abc", "0", "-5"):
            stub = _StubPurge()
            await self.handler(stub).run(self.context(ConcurrentStableDict({"batch_size": raw})))

            assert list(stub.batch_sizes) == [DEFAULT_PURGE_BATCH_SIZE]

    async def test_without_factory_builds_real_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未注入工厂时装配真实清理服务，扫描结果为空即无提交（缺省装配路径）。"""

        async def _empty_scan(
            _self: object,
            *,
            batch_size: int = DEFAULT_PURGE_BATCH_SIZE,
            only_codes: ConcurrentStableList[str] | None = None,
        ) -> PurgeScanOutcome:
            del _self, batch_size, only_codes
            return PurgeScanOutcome()

        monkeypatch.setattr(TenantPurgeService, "scan", _empty_scan)

        result = await TenantPurgeScanJob().run(self.context())

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output.get("submitted") == 0

    async def test_submits_one_purge_job_per_target(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """每个到期租户提交一条 `tenant.purge`（平台链），幂等键带主键 / 版本 / 日期。"""
        runner = _Runner()
        monkeypatch.setattr("bms_tenant.domains.tenant.jobs._runner", lambda: runner)
        stub = _StubPurge(
            scan=PurgeScanOutcome(
                backfilled=1,
                targets=ConcurrentStableList(
                    [
                        PurgeTarget(tenant_id=11, code="a", version=3),
                        PurgeTarget(tenant_id=12, code="b", version=4),
                    ]
                ),
            )
        )

        result = await self.handler(stub).run(self.context(ConcurrentStableDict({"batch_size": "9"})))

        assert result.status == "succeeded"
        assert [item[0] for item in runner.submissions] == [TENANT_PURGE_JOB_TYPE, TENANT_PURGE_JOB_TYPE]
        assert [item[1].get("tenant_id") for item in runner.submissions] == ["11", "12"]
        assert runner.submissions[0][2].startswith(f"{TENANT_PURGE_JOB_TYPE}:11:3:")
        assert list(runner.tenant_ids) == [None, None]
        assert result.output is not None
        assert result.output.get("submitted") == 2
