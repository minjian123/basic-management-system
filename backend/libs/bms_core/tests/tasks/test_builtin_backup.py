# pyright: reportUnknownMemberType=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""每日全量备份内置任务（05_03）：派发到期备份任务并提交过期清理作业。

覆盖口径：
- 成功路径：先调内部派发端点，再提交 `platform.backup.cleanup`（负载空、租户空、UTC 日全局幂等键）；
- 派发失败：HTTP 非 2xx / 业务码非 0 / 非 JSON 对象 / 服务不可用均返回 `failed` 且不提交清理作业；
- 清理提交失败：服务不可用 / 业务错误码 / 缺 `job_id` 返回 `failed` 并保留派发计数；
- 派发部分失败（`failed > 0`）：清理作业照常提交，任务返回 `failed` 摘要；
- 种子目录：`daily_full_backup` 条目名称 / cron / handler / 归口 / 摘要。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tasks import builtin as builtin_module
from bms_core.tasks.builtin import (
    BACKUP_CLEANUP_JOB_TYPE,
    BACKUP_DISPATCH_PATH,
    builtin_spec_of,
    run_daily_full_backup,
)
from bms_core.tasks.spec import TaskContext, TaskRunSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3651)

_JOBS_INTERNAL_PATH = "/api/v1/jobs/internal"


def _response(payload: object, *, status_code: int = 200) -> ServiceResponse:
    """构造统一 JSON 响应。

    Args:
        payload: 响应体对象。
        status_code: HTTP 状态码。

    Returns:
        ServiceResponse: 响应实例。
    """
    return ServiceResponse(status_code=status_code, content=json.dumps(payload).encode("utf-8"))


def _context(tenant_id: int | None = None) -> TaskContext:
    """构造任务执行上下文。

    Args:
        tenant_id: 租户主键（平台级为空）。

    Returns:
        TaskContext: 执行上下文。
    """
    return TaskContext(
        run=TaskRunSpec(
            db_key="tenant:t59",
            task_id=11,
            log_id=22,
            run_id="run-1",
            code="daily_full_backup",
            handler="bms_core.tasks.builtin:run_daily_full_backup",
            tenant_id=tenant_id,
        )
    )


def _body(request: ServiceRequest) -> ConcurrentStableDict[str, object]:
    """取请求 JSON 体副本（便于断言）。

    Args:
        request: 服务调用请求。

    Returns:
        ConcurrentStableDict[str, object]: 请求体副本。
    """
    return ConcurrentStableDict(dict(request.json_body or {}))


def _today() -> str:
    """当前 UTC 日期（幂等键日期位）。

    Returns:
        str: `YYYY-MM-DD`。
    """
    return datetime.now(UTC).date().isoformat()


class _RecordingClient(BaseServiceClient):
    """服务间调用替身：按路径分发响应脚本并记录全部调用。"""

    auto_register = False

    def __init__(self, handler: Any) -> None:
        """初始化。

        Args:
            handler: 同步或异步响应脚本 `(request) -> ServiceResponse`。
        """
        self._handler = handler
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录并返回脚本响应。

        Args:
            request: 服务调用请求。

        Returns:
            ServiceResponse: 脚本响应。
        """
        self.calls.add(request)
        result = self._handler(request)
        if isinstance(result, ServiceResponse):
            return result
        return cast("ServiceResponse", await result)


class _ScriptCase(UnitCase):
    """公共前置：替换内置模块的服务间客户端工厂。"""

    def install(self, handler: Any) -> _RecordingClient:
        """安装调用替身。

        Args:
            handler: 响应脚本。

        Returns:
            _RecordingClient: 替身客户端。
        """
        client = _RecordingClient(handler)
        self.monkeypatch.setattr(builtin_module, "build_service_client", lambda: client)
        return client


def _ok_dispatch(
    *,
    scanned: int = 0,
    dispatched: int = 0,
    skipped: int = 0,
    failed: int = 0,
) -> Any:
    """构造成功派发响应体（普通 JSON 形态）。

    Returns:
        dict: JSON 响应体。
    """
    return {
        "code": 0,
        "data": {
            "scanned": scanned,
            "dispatched": dispatched,
            "skipped": skipped,
            "failed": failed,
            "failures": [],
        },
    }


class TestDailyFullBackupSeed(_ScriptCase):
    """种子目录断言。"""

    def test_seed_spec_registered(self) -> None:
        """内置任务目录含 daily_full_backup 标准定义与归口。"""
        spec = builtin_spec_of("daily_full_backup")

        assert spec is not None
        assert spec.name == "每日全量备份"
        assert spec.cron == "* * * * *"
        assert spec.handler == "bms_core.tasks.builtin:run_daily_full_backup"
        assert spec.owner == "13（备份管理；派发到期备份任务并提交清理作业）"
        assert spec.summary == "按 sys_backup_task 到期派发备份作业（无启用任务时兜底每日全量备份）并提交清理作业"


class TestDailyFullBackupHandler(_ScriptCase):
    """执行体分支：成功 / 派发失败 / 清理失败 / 部分失败。"""

    async def test_success_dispatches_and_submits_cleanup(self) -> None:
        """成功：派发请求体为空、租户透传；清理作业按 UTC 日全局幂等键提交。"""
        client = self.install(
            lambda request: _response(
                _ok_dispatch(scanned=3, dispatched=2, skipped=1, failed=0)
                if request.path == BACKUP_DISPATCH_PATH
                else {"code": 0, "data": {"job_id": "7001"}}
            )
        )

        result = await run_daily_full_backup(_context(tenant_id=1001))

        assert result.status == "success"
        assert result.message == "已派发备份任务（派发 2 / 扫描 3）并提交清理作业 7001"
        assert result.output == "scanned=3; dispatched=2; skipped=1; failed=0; cleanup_job_id=7001"
        assert len(client.calls) == 2
        dispatch_call = client.calls[0]
        assert dispatch_call.service == "platform"
        assert dispatch_call.method == "POST"
        assert dispatch_call.path == BACKUP_DISPATCH_PATH
        assert dispatch_call.tenant_id == "1001"
        assert _body(dispatch_call) == {}
        cleanup_call = client.calls[1]
        assert cleanup_call.service == "platform"
        assert cleanup_call.path == _JOBS_INTERNAL_PATH
        assert cleanup_call.tenant_id is None
        body = _body(cleanup_call)
        assert body["job_type"] == BACKUP_CLEANUP_JOB_TYPE
        assert body["idempotency_key"] == f"{BACKUP_CLEANUP_JOB_TYPE}:global:{_today()}"
        assert not body["payload"]

    async def test_success_defaults_missing_counters_to_zero(self) -> None:
        """派发 data 缺计数时按 0 输出摘要。"""
        self.install(
            lambda request: _response(
                {"code": 0, "data": {}}
                if request.path == BACKUP_DISPATCH_PATH
                else {"code": 0, "data": {"job_id": 7002}}
            )
        )

        result = await run_daily_full_backup(_context())

        assert result.status == "success"
        assert result.output == "scanned=0; dispatched=0; skipped=0; failed=0; cleanup_job_id=7002"

    async def test_dispatch_partial_failure_still_submits_cleanup(self) -> None:
        """派发结果 failed>0：仍提交清理作业并返回 failed 摘要。"""
        client = self.install(
            lambda request: _response(
                _ok_dispatch(scanned=2, dispatched=0, skipped=0, failed=2)
                if request.path == BACKUP_DISPATCH_PATH
                else {"code": 0, "data": {"job_id": "7003"}}
            )
        )

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份任务派发部分失败：2 个任务派发失败"
        assert result.output == "scanned=2; dispatched=0; skipped=0; failed=2; cleanup_job_id=7003"
        assert len(client.calls) == 2

    async def test_dispatch_http_error(self) -> None:
        """派发 HTTP ≥ 400：返回 failed，不提交清理作业。"""
        client = self.install(lambda request: _response({"code": 0, "data": {}}, status_code=500))

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份任务派发调用失败：HTTP 500"
        assert result.output == result.message
        assert len(client.calls) == 1

    async def test_dispatch_business_error(self) -> None:
        """派发业务码非 0：返回 failed，不提交清理作业。"""
        client = self.install(lambda request: _response({"code": 10001, "message": "参数非法"}))

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份任务派发失败：参数非法"
        assert len(client.calls) == 1

    async def test_dispatch_invalid_payload(self) -> None:
        """派发响应体非 JSON 对象：返回 failed。"""
        client = self.install(lambda request: _response(["not", "object"]))

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份任务派发响应非法（非 JSON 对象）"
        assert len(client.calls) == 1

    async def test_dispatch_service_unavailable(self) -> None:
        """派发调用抛服务不可用：返回 failed 且不提交清理作业。"""

        async def boom(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("platform 不可达")

        client = self.install(boom)

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份任务派发调用失败：platform 不可达"
        assert len(client.calls) == 1

    async def test_cleanup_submit_service_error(self) -> None:
        """清理作业提交 HTTP 异常：返回 failed 并保留派发计数。"""
        self.install(
            lambda request: (
                _response(_ok_dispatch(scanned=1, dispatched=1, skipped=0, failed=0))
                if request.path == BACKUP_DISPATCH_PATH
                else _response({"code": 0, "data": {}}, status_code=503)
            )
        )

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message.startswith("备份清理作业提交失败：")
        assert result.output == "scanned=1; dispatched=1; skipped=0; failed=0"

    async def test_cleanup_submit_business_error(self) -> None:
        """清理作业业务码非 0（作业类型未注册）：捕获 JobError 返回 failed。"""
        self.install(
            lambda request: (
                _response(_ok_dispatch())
                if request.path == BACKUP_DISPATCH_PATH
                else _response({"code": 71002, "message": "作业类型未注册"})
            )
        )

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message.startswith("备份清理作业提交失败：")
        assert result.output == "scanned=0; dispatched=0; skipped=0; failed=0"

    async def test_cleanup_submit_missing_job_id(self) -> None:
        """清理作业响应缺 job_id：服务不可用转 failed。"""
        self.install(
            lambda request: (
                _response(_ok_dispatch())
                if request.path == BACKUP_DISPATCH_PATH
                else _response({"code": 0, "data": {}})
            )
        )

        result = await run_daily_full_backup(_context())

        assert result.status == "failed"
        assert result.message == "备份清理作业提交失败：作业提交响应缺少 job_id"
        assert result.output == "scanned=0; dispatched=0; skipped=0; failed=0"
