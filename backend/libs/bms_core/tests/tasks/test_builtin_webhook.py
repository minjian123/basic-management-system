"""网络回调重试内置任务提交测试（阶段十 04_02，共享 Kiwi 用例 3635）。

覆盖 `run_scan_webhook_retries`：向 open 服务提交 `open.webhook.retry` 作业（路径 / 幂等键带租户位与
分钟窗口 / 成功回带作业标识）、下游不可用时返回失败（不报成功）。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tasks import builtin as builtin_module
from bms_core.tasks.builtin import OPEN_WEBHOOK_RETRY_JOB_TYPE, run_scan_webhook_retries
from bms_core.tasks.spec import TaskContext, TaskRunSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3635)

type _Handler = Callable[[ServiceRequest], Awaitable[ServiceResponse]]


class _RecordingServiceClient(BaseServiceClient):
    """服务间调用替身：记录请求并回调脚本。"""

    auto_register = False

    def __init__(self, handler: _Handler) -> None:
        self._handler = handler
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录并执行脚本。"""
        self.calls.add(request)
        return await self._handler(request)


def _response(payload: ConcurrentStableDict[str, object]) -> ServiceResponse:
    """构造 200 JSON 响应。"""
    return ServiceResponse(
        status_code=200,
        headers=ConcurrentStableFrozenDict({"content-type": "application/json"}),
        content=json.dumps(dict(payload), ensure_ascii=False, default=str).encode("utf-8"),
    )


def _context(*, tenant_id: int | None = 9) -> TaskContext:
    """构造任务执行上下文。"""
    return TaskContext(
        run=TaskRunSpec(
            db_key="tenant:t59",
            task_id=11,
            log_id=22,
            run_id="run-1",
            code="scan_webhook_retries",
            handler="bms_core.tasks.builtin:run_scan_webhook_retries",
            tenant_id=tenant_id,
        )
    )


def _body(request: ServiceRequest) -> ConcurrentStableDict[str, object]:
    """取请求 JSON 体副本。"""
    return ConcurrentStableDict(dict(request.json_body or ConcurrentStableDict[str, object]()))


class TestWebhookRetryTask(UnitCase):
    """网络回调重试扫描任务提交口径。"""

    def _install(self, handler: _Handler) -> _RecordingServiceClient:
        client = _RecordingServiceClient(handler)
        self.monkeypatch.setattr(builtin_module, "build_service_client", lambda: client)
        return client

    async def test_submits_job_with_tenant_and_minute_window(self) -> None:
        """向 open 服务提交 `open.webhook.retry` 作业并按分钟窗口幂等。"""

        async def _ok(_request: ServiceRequest) -> ServiceResponse:
            return _response(ConcurrentStableDict({"code": 0, "data": {"job_id": "88"}}))

        client = self._install(_ok)

        result = await run_scan_webhook_retries(_context(tenant_id=9))

        assert result.status == "success"
        assert "88" in (result.output or "")
        request = client.calls[0]
        assert request.service == "open"
        assert request.path == "/api/v1/jobs/internal"
        assert request.tenant_id == "9"
        body = _body(request)
        assert body.get("job_type") == OPEN_WEBHOOK_RETRY_JOB_TYPE
        key = str(body.get("idempotency_key", ""))
        assert key.startswith("open.webhook.retry:9:")
        assert len(key.rsplit(":", 1)[-1]) == 12

    async def test_platform_scope_and_downstream_failure(self) -> None:
        """无租户时幂等键带 platform；下游不可用返回失败。"""

        async def _ok(_request: ServiceRequest) -> ServiceResponse:
            return _response(ConcurrentStableDict({"code": 0, "data": {"job_id": "89"}}))

        client = self._install(_ok)
        ok = await run_scan_webhook_retries(_context(tenant_id=None))
        assert ok.status == "success"
        assert str(_body(client.calls[0]).get("idempotency_key", "")).startswith("open.webhook.retry:platform:")

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self._install(_fail)
        failed = await run_scan_webhook_retries(_context())
        assert failed.status == "failed"
        assert "网络回调重试扫描作业提交失败" in failed.message
