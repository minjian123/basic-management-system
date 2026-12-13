"""导入端点（Kiwi 3275）：四端点、鉴权与落存储分支。

端点分两路验：真 HTTP 只覆盖「鉴权 / 模板下载 / 非 xlsx 拒绝」——这三条不写对象存储；
执行 / 状态 / 错误明细用直调端点（显式传依赖），把源文件与产物根换成用例临时目录，
避免装配态 `var/storage` 产生仓内残留。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# 理由：端点接收的依赖是轻量壳（`SimpleNamespace`），且 openpyxl 无类型存根。

import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_context
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.jobs.base import JobResult
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission
from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_QUEUED, SysJob, SysJobError
from bms_core.outbox.store import SqlOutboxStore
from bms_core.password.default import DefaultPasswordPolicy
from bms_core.permission.null import NullPermissionChecker
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.security.pbkdf2 import Pbkdf2PasswordHasher
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.definition import ImportDefinitionRegistry
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_platform.domains.import_export.api.imports import build_import_router
from bms_platform.domains.import_export.services.imports import JOB_TYPE
from bms_platform.domains.import_export.services.report import report_key, token_payload
from tests_support.cases import PlatformTenantSessionCase
from tests_support.import_export import RecordingImportDefinition, build_import_file, seed_job, seed_job_error
from tests_support.recycle import utc_now

pytestmark = pytest.mark.kiwi_id(3275)

_API = "/api/v1/imports"

_DEFINITION = RecordingImportDefinition()


class _InlineRunner:
    """作业提交器替身：同步内联真落 `sys_job` 并写错误明细（异步提交只落排队记录）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, *, status: str = "succeeded", output: ConcurrentStableDict[str, object] | None = None) -> None:
        """初始化。

        Args:
            status: 内联结果状态。
            output: 结果摘要。
        """
        self._status = status
        self._output = output

    async def _create(self, session: DbSession, submission: JobSubmission, tenant_id: int | None) -> SysJob:
        """落一条作业记录（失败时补一条错误明细）。"""
        row = SysJob(
            job_type=submission.job_type,
            service_key="platform",
            domain_key="import_export",
            tenant_id=tenant_id,
            status=JOB_STATUS_QUEUED,
            payload=json.dumps(dict(submission.payload), ensure_ascii=False),
            max_attempts=submission.max_attempts or 1,
            idempotency_key=submission.idempotency_key,
        )
        session.add(row)
        await session.flush()
        if self._status == JOB_STATUS_FAILED:
            session.add(SysJobError(job_id=int(row.id), row_no=2, column_key="account", message="账号已被占用"))
            await session.flush()
        return row

    async def submit(self, session: DbSession, submission: JobSubmission, *, tenant_id: int | None = None) -> SysJob:
        """异步提交。"""
        return await self._create(session, submission, tenant_id)

    async def run_inline(
        self, session: DbSession, submission: JobSubmission, *, db_key: str, tenant_id: int | None = None
    ) -> tuple[SysJob, JobResult]:
        """同步内联（记录终态与结果）。"""
        del db_key
        row = await self._create(session, submission, tenant_id)
        row.status = self._status
        row.finished_at = utc_now()
        result = (
            JobResult.success(self._output, message="导入完成")
            if self._status == "succeeded"
            else JobResult.failed("存在非法行，整批未导入", retryable=False, output=self._output)
        )
        return row, result


def _definitions_factory(*args: object, **kwargs: object) -> ImportDefinitionRegistry:
    """返回只登记记录型定义的注册表（忽略装配参数）。"""
    del args, kwargs
    registry = ImportDefinitionRegistry()
    registry.register(_DEFINITION)
    return registry


def _runner_factory(runner: _InlineRunner) -> Callable[[], JobRunner]:
    """构造返回替身的提交器工厂。"""

    def _build() -> JobRunner:
        return runner  # type: ignore[return-value]

    return _build


def _router():
    """构造导入路由。"""
    return build_import_router(definitions_factory=_definitions_factory, runner_factory=_build_runner)


def _build_runner() -> JobRunner:
    """缺省提交器（只在未显式传替身的路径用到）。"""
    return _runner_factory(_InlineRunner())()


def _endpoint(path: str, method: str = "GET") -> Callable[..., Awaitable[Any]]:
    """按完整路径取端点函数。"""
    for route in _router().routes:
        if isinstance(route, APIRoute) and route.path == path and method in (route.methods or set()):
            return cast("Callable[..., Awaitable[Any]]", route.endpoint)
    raise AssertionError(f"未找到端点：{method} {path}")


class TestImportRouterShape(PlatformTenantSessionCase):
    """路由表。"""

    async def test_four_endpoints(self) -> None:
        """五条端点：模板 / 预检 / 执行 / 状态 / 错误明细。"""
        router = _router()
        paths = {
            (method, route.path)
            for route in router.routes
            if isinstance(route, APIRoute)
            for method in route.methods or ()
        }

        assert router.prefix == "/imports"
        assert paths == {
            ("GET", "/imports/{biz}/template"),
            ("POST", "/imports/{biz}/precheck"),
            ("POST", "/imports/{biz}/execute"),
            ("GET", "/imports/{biz}/jobs/{job_id}"),
            ("GET", "/imports/{biz}/error-report/{token}"),
        }


class TestImportApiHttp(PlatformTenantSessionCase):
    """真 HTTP 分支。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(f"{_API}/users/template", headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_template_download(self) -> None:
        """模板下载回 xlsx 字节与文件名头（不落对象存储）。"""
        response = await self.http.get(f"{_API}/users/template")

        assert response.status_code == 200
        assert response.content[:2] == b"PK"
        assert "attachment" in response.headers["content-disposition"]

    async def test_execute_rejects_non_xlsx(self) -> None:
        """非 xlsx 文件名在落存储之前被拒（`50302`）。"""
        response = await self.http.post(
            f"{_API}/users/execute",
            files={"file": ("a.csv", b"a,b", "text/csv")},
            headers={"Idempotency-Key": self.ns.code("csv")},
        )

        assert response.status_code == 400
        assert response.json()["code"] == 50302


class TestImportApiDirect(PlatformTenantSessionCase):
    """直调端点（显式传依赖，源文件落用例临时目录）。"""

    def deps(self, *, runner: _InlineRunner | None = None, cache: MemoryCacheRegion | None = None) -> SimpleNamespace:
        """构造请求依赖集合。"""
        hasher = Pbkdf2PasswordHasher(iterations=100_000)
        return SimpleNamespace(
            uow=self.uow,
            platform_uow=self.uow,
            importer=OpenpyxlImporter(),
            storage=LocalObjectStorage(root=self.workdir),
            idempotency=NullIdempotencyCompatible(),
            config=NullConfigSource(),
            cache=cache if cache is not None else MemoryCacheRegion(),
            config_cache=MemoryConfigCacheRegion(),
            permission=NullPermissionChecker(),
            audit=NullAuditCapturer(),
            outbox=SqlOutboxStore(),
            hasher=hasher,
            policy=DefaultPasswordPolicy(config=NullConfigSource(), hasher=hasher),
            client=NullServiceClient(),
            limiter=NullRateLimiter(),
            definitions_factory=_definitions_factory,
            runner_factory=_runner_factory(runner if runner is not None else _InlineRunner()),
        )

    async def test_execute_returns_inline_summary(self) -> None:
        """执行端点：同步内联回四计数与作业标识。"""
        user_key = self.ns.code("idem")
        endpoint = _endpoint("/imports/{biz}/execute", "POST")

        response = await endpoint(
            biz="recorded",
            file=UploadedFileStub(build_import_file([(self.ns.code("a1"), "甲")]), filename="import.xlsx"),
            deps=self.deps(runner=_InlineRunner(output=ConcurrentStableDict({"total": 1, "success_count": 1}))),
            idem_key=user_key,
        )
        await self.session.rollback()

        assert response.data is not None
        assert response.data.async_mode is False
        assert response.data.success_count == 1

    async def test_execute_with_errors_issues_token(self) -> None:
        """执行端点：坏行时下发错误明细 token。"""
        endpoint = _endpoint("/imports/{biz}/execute", "POST")
        runner = _InlineRunner(
            status=JOB_STATUS_FAILED,
            output=ConcurrentStableDict({"total": 1, "success_count": 0, "fail_count": 1, "blocked_count": 0}),
        )

        response = await endpoint(
            biz="recorded",
            file=UploadedFileStub(build_import_file([("a1", "甲")]), filename="import.xlsx"),
            deps=self.deps(runner=runner),
            idem_key=self.ns.code("idem-err"),
        )
        await self.session.rollback()

        assert response.data is not None
        assert response.data.fail_count == 1
        assert response.data.report_token is not None

    async def test_status_endpoint(self) -> None:
        """状态端点：回进度、汇总与前 N 条错误。"""
        job = await seed_job(
            self.session,
            idempotency_key=self.ns.code("status"),
            job_type=JOB_TYPE,
            status=JOB_STATUS_FAILED,
            payload=ConcurrentStableDict({"biz": "recorded", "report_token": self.ns.code("tok")}),
            result=json.dumps({"total": 2, "success_count": 1, "fail_count": 1, "blocked_count": 0}),
            finished_at=utc_now(),
        )
        await seed_job_error(self.session, job_id=int(job.id), row_no=3, message="账号已被占用")
        endpoint = _endpoint("/imports/{biz}/jobs/{job_id}")

        response = await endpoint(biz="recorded", job_id=int(job.id), deps=self.deps())
        await self.session.rollback()

        assert response.data is not None
        assert response.data.status == JOB_STATUS_FAILED
        assert response.data.fail_count == 1
        assert [item.row for item in response.data.errors] == [3]

    async def test_error_report_endpoint(self) -> None:
        """错误明细端点：回 xlsx 字节。"""
        cache = MemoryCacheRegion()
        token = self.ns.code("report")
        job = await seed_job(
            self.session,
            idempotency_key=self.ns.code("report-job"),
            job_type=JOB_TYPE,
            status=JOB_STATUS_FAILED,
            payload=ConcurrentStableDict({"biz": "recorded"}),
            finished_at=utc_now(),
        )
        await seed_job_error(self.session, job_id=int(job.id), row_no=2, message="行非法")
        await cache.aset(
            report_key(cache, current_tenant_context().code, token), token_payload(int(job.id), "recorded"), ttl=60
        )
        endpoint = _endpoint("/imports/{biz}/error-report/{token}")

        response = await endpoint(biz="recorded", token=token, deps=self.deps(cache=cache))
        await self.session.rollback()

        assert response.status_code == 200
        assert response.body[:2] == b"PK"


class NullIdempotencyCompatible(IdempotencyStore):
    """幂等存储替身：恒首次占用（装配态同口径，每次执行独立）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.saved = ConcurrentStableDict[str, object]()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """恒首次。"""
        del key, ttl
        return True

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """无首次结果。"""
        del key
        return None

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 0) -> None:
        """记录首次结果。"""
        del ttl
        self.saved.set(key, payload)


class UploadedFileStub:
    """上传文件替身：只实现端点用到的 `read` 与 `filename`。"""

    auto_register = False
    """非业务端口实现（仅用例内注入）。"""

    def __init__(self, content: bytes, *, filename: str) -> None:
        """初始化。

        Args:
            content: 文件字节。
            filename: 原始文件名。
        """
        self.filename = filename
        self._content = content

    async def read(self) -> bytes:
        """返回文件字节。"""
        return self._content
