"""开放接口服务调用审计事件记录器装配与网关联动测试（阶段十 03_02；Kiwi 3625）。

覆盖：
- `bms_open.main.ApplicationFactory.configure_service` 注入 `app.state.open_call_audit_recorder`
  为 `EventOpenCallAuditRecorder`（内部为平台库 `AuditEventEmitter`），依赖注入提供者取到该实例；
- `EventOpenCallAuditRecorder` 挂在开放网关：成功与防线拒绝路径各经发件箱产出一条
  `open.call.logged` 事件（`required=False`），并保留 `open_call_audit` 结构化日志。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from bms_core.api.errors import register_exception_handlers
from bms_core.audit import open_call as open_call_module
from bms_core.audit.open_call import EventOpenCallAuditRecorder, get_open_call_audit_recorder
from bms_core.core.config import get_settings
from bms_core.core.exceptions import OpenScopeNotGrantedError
from bms_open.capabilities import CAPABILITY_PLATFORM_LOG_OPEN_QUERY
from bms_open.domains.open.api.open_gateway import build_open_gateway_router
from bms_open.domains.open.services.open_access import OpenCallContext
from bms_open.domains.open.services.open_registry import OpenEndpointSpec, build_open_registry
from bms_open.main import ApplicationFactory
from tests_support.metrics import RecordingMetrics
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3625)


class _RecordingLogger:
    """记录型日志门面替身。"""

    def __init__(self) -> None:
        self.events: Any = []

    def info(self, event: str, **fields: object) -> None:
        """记录 info。"""
        self.events.append(("info", event, fields))

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning。"""
        self.events.append(("warning", event, fields))

    def names(self) -> Any:
        """返回事件名清单。"""
        return [entry[1] for entry in self.events]


class _StubEmitter:
    """记录型事件发射器替身。"""

    def __init__(self) -> None:
        self.calls: Any = []

    async def emit(self, event: Any, *, required: bool = False) -> bool:
        """记录发射事件。"""
        self.calls.append((event, required))
        return True


class _StubGuard:
    """脚本化防线替身：回填上下文或抛拒绝异常。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error

    async def authenticate(self, request: Any, spec: Any, trace: Any) -> OpenCallContext:
        """回填审计追踪字段并返回上下文 / 抛错。"""
        del spec
        trace.set("tenant_id", "1001")
        trace.set("client_id", "client-x")
        trace.set("ip", "10.0.0.1")
        if self._error is not None:
            raise self._error
        return OpenCallContext(
            client_id="client-x",
            tenant_id="1001",
            ip="10.0.0.1",
            method=request.method,
            path=request.url.path,
        )


async def _demo() -> Any:
    """测试用开放业务处理器。"""
    return {"code": 0, "message": "ok", "data": {"ok": True}}


@asynccontextmanager
async def _gateway_client(
    *,
    guard: _StubGuard,
    recorder: EventOpenCallAuditRecorder,
) -> AsyncGenerator[httpx.AsyncClient]:
    """构建挂载开放网关的局部应用与客户端。"""
    specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_demo)]
    router = build_open_gateway_router(
        registry=build_open_registry(specs),
        guard_factory=lambda request: guard,  # type: ignore[arg-type,return-value]  # pyright: ignore[reportArgumentType,reportReturnType]
        auditor_provider=lambda request: recorder,
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        yield client


class TestRecorderWiring(ServiceUnitCase):
    """服务装配与能力声明。"""

    def test_configure_service_sets_event_recorder(self) -> None:
        """`configure_service` 把事件记录器写入 `app.state.open_call_audit_recorder`。"""
        app = self.app
        ApplicationFactory().configure_service(app, get_settings())

        recorder = app.state.open_call_audit_recorder
        assert isinstance(recorder, EventOpenCallAuditRecorder)
        provided = get_open_call_audit_recorder(cast("Any", SimpleNamespace(app=app)))
        assert provided is recorder
        usages = ApplicationFactory().capability_usages()
        assert CAPABILITY_PLATFORM_LOG_OPEN_QUERY in [usage.name for usage in usages]


class TestGatewayAuditEndToEnd(ServiceUnitCase):
    """开放网关 → 事件记录器 → 发件箱事件（成功与拒绝各一条）。"""

    async def test_success_and_rejected_emit_one_event_each(self) -> None:
        """成功请求与防线拒绝各产出一条 `open.call.logged` 事件并写结构化日志。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        emitter = _StubEmitter()
        metrics = RecordingMetrics()
        recorder = EventOpenCallAuditRecorder(emitter=emitter, metrics=metrics)

        async with _gateway_client(guard=_StubGuard(), recorder=recorder) as client:
            ok = await client.get("/api/open/v1/demo?x=1")
        assert ok.status_code == 200
        events = emitter.calls
        assert len(events) == 1
        event, required = events[0]
        assert required is False
        assert event.event_type == "open.call.logged"
        assert event.payload.get("path") == "/api/open/v1/demo"
        assert event.payload.get("method") == "GET"
        assert event.payload.get("status") == 200
        assert event.payload.get("tenant_id") == "1001"
        assert event.payload.get("client_id") == "client-x"
        assert event.event_id == logger.events[0][2]["event_id"]
        assert "open_call_audit" in logger.names()

        async with _gateway_client(
            guard=_StubGuard(error=OpenScopeNotGrantedError("未授予所需授权范围")),
            recorder=recorder,
        ) as client:
            denied = await client.get("/api/open/v1/demo")
        assert denied.status_code == 403
        assert len(emitter.calls) == 2
        rejected_event, _ = emitter.calls[1]
        assert rejected_event.payload.get("status") == 403
        assert rejected_event.payload.get("error_code") == "81106"
        assert str(rejected_event.payload.get("error_msg") or "") != ""
        assert next(entry[0] for entry in metrics.counters) == "bms_open_call_total"
