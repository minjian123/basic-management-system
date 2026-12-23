"""开放接口调用接入与安全防线 HTTP 网关测试（阶段十 03_01；Kiwi 3622）。

覆盖：
- `OpenEndpointRegistry` / `OPEN_ENDPOINT_SPECS`：空生产登记表、读 / 写方法与 scope 映射校验、
  PATCH 属写方法、重复 / 非法方法 / 非法路径 / 未登记 scope / 写读 scope 误用 / 非可调用处理器拒绝（40001/500）；
- 本地 ASGI 应用挂测试端点（`build_open_gateway_router` + `register_exception_handlers`）：
  成功响应 `ApiResponse` 结构且处理器可取 `OpenCallContext`；路径审计不含查询串；写方法成功；
  防线拒绝（`BizError`）不进处理器且统一错误体 / 审计状态；业务 `BizError` 透传并审计错误码；
  参数校验错误 10001 审计；未知异常 500 审计固定 `error_msg` 且响应不泄内部细节；
  记录器抛异常不影响响应；未匹配路由 404 不产审计；内部 `/api/v1` 不借 `/api/open/v1` 暴露。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from bms_core.api.errors import register_exception_handlers
from bms_core.audit.open_call import OpenCallAuditRecord, OpenCallAuditRecorder
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import (
    ConfigError,
    NotFoundError,
    OpenRateLimitedError,
    OpenScopeNotGrantedError,
)
from bms_open.domains.open.api.open_gateway import build_open_gateway_router, open_api_router
from bms_open.domains.open.services.open_access import OpenCallContext, get_open_call_context
from bms_open.domains.open.services.open_registry import (
    OPEN_ENDPOINT_SPECS,
    WRITE_METHODS,
    OpenEndpointRegistry,
    OpenEndpointSpec,
    build_open_registry,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3622)


def _handler() -> Any:
    """返回一个最小异步处理器（仅用于登记校验）。"""

    async def _endpoint() -> Any:
        return {"code": 0, "message": "ok", "data": {}}

    return _endpoint


def _as_handler(value: object) -> Any:
    """把非法处理器值按 Any 传入（覆盖可调用校验分支）。"""
    return value


class _StubGuard:
    """脚本化防线替身：记录命中端点 / 回填 trace / 返回上下文或抛错。"""

    def __init__(
        self,
        *,
        context: OpenCallContext | None = None,
        error: Exception | None = None,
        set_trace: bool = True,
    ) -> None:
        self._context = context or OpenCallContext(
            client_id="client-x",
            tenant_id="1001",
            ip="127.0.0.1",
            method="GET",
            path="/api/open/v1/demo",
        )
        self._error = error
        self._set_trace = set_trace
        self.specs: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    async def authenticate(self, request: Request, spec: OpenEndpointSpec, trace: Any) -> OpenCallContext:
        """记录触发的端点登记项并返回上下文 / 抛错。"""
        del request
        self.specs.add((spec.method, spec.path))
        if self._set_trace:
            trace.set("tenant_id", "1001")
            trace.set("client_id", "client-x")
        if self._error is not None:
            raise self._error
        return self._context


class _RecordingAuditor(OpenCallAuditRecorder):
    """记录型调用审计记录器替身（可配置抛错）。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.records: ConcurrentStableList[OpenCallAuditRecord] = ConcurrentStableList()
        self._fail = fail

    async def record(self, record: OpenCallAuditRecord) -> None:
        """记录审计条目；fail=True 时抛错。"""
        if self._fail:
            raise RuntimeError("auditor down")
        self.records.add(record)


def _build_app(
    *,
    specs: Any,
    guard: _StubGuard | None = None,
    auditor: OpenCallAuditRecorder | None = None,
    extra_internal: bool = False,
) -> FastAPI:
    """构建挂载开放网关路由的本地应用（测试专用构建入口）。"""
    resolver = build_open_registry(specs)
    active_guard = guard or _StubGuard()
    active_auditor = auditor or _RecordingAuditor()
    router = build_open_gateway_router(
        registry=resolver,
        guard_factory=lambda request: active_guard,  # type: ignore[return-value]  # pyright: ignore[reportReturnType]
        auditor_provider=lambda request: active_auditor,
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)
    if extra_internal:

        @app.get("/api/v1/secret")
        async def _secret() -> Any:
            return {"ok": True}

    return app


@asynccontextmanager
async def _client_of(
    *,
    specs: Any,
    guard: _StubGuard | None = None,
    auditor: _RecordingAuditor | None = None,
    extra_internal: bool = False,
) -> AsyncGenerator[tuple[httpx.AsyncClient, _StubGuard, _RecordingAuditor]]:
    """构建本地应用与异步 HTTP 客户端（保留守卫 / 记录器引用）。"""
    active_guard = guard or _StubGuard()
    recorder = auditor or _RecordingAuditor()
    app = _build_app(specs=specs, guard=active_guard, auditor=recorder, extra_internal=extra_internal)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        yield client, active_guard, recorder


class TestOpenEndpointRegistry(ServiceUnitCase):
    """登记表与 scope 映射校验。"""

    async def test_production_registry_demo_endpoints_and_router_prefix(self) -> None:
        """生产登记表含两个示范端点；网关路由前缀 `/api/open/v1` 且挂载两条路由。"""
        assert [(spec.method, spec.path, spec.required_scope) for spec in OPEN_ENDPOINT_SPECS] == [
            ("GET", "/demo/profile", "open:read"),
            ("POST", "/demo/echo", "open:write"),
        ]
        routes: Any = list(open_api_router.routes)
        assert len(routes) == 2
        assert open_api_router.key == "open_gateway"
        assert open_api_router.prefix == "/api/open/v1"

    async def test_build_registry_defaults_empty(self) -> None:
        """`build_open_registry()` 不传登记项时构造空表。"""
        registry = build_open_registry()

        assert list(registry.specs()) == []

    async def test_register_valid_read_and_write_methods(self) -> None:
        """读方法登记读 scope、写方法（含 PATCH）登记写 scope 均通过，is_write 正确。"""
        specs = [
            OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="POST", path="/demo", required_scope="open:write", handler=_handler()),
            OpenEndpointSpec(method="PUT", path="/demo", required_scope="open:write", handler=_handler()),
            OpenEndpointSpec(method="DELETE", path="/demo", required_scope="open:write", handler=_handler()),
            OpenEndpointSpec(method="PATCH", path="/demo", required_scope="open:write", handler=_handler()),
        ]
        registry = build_open_registry(specs)
        registered = registry.specs()

        assert [spec.method for spec in registered] == ["GET", "POST", "PUT", "DELETE", "PATCH"]
        assert [spec.is_write for spec in registered] == [False, True, True, True, True]
        assert list(WRITE_METHODS) == ["POST", "PUT", "DELETE", "PATCH"]

    async def test_register_rejects_invalid_specs(self) -> None:
        """重复 / 非大写或非法方法 / 非法路径 / 未登记 scope / 读写 scope 误用 / 非可调用处理器 → 40001。"""
        invalid_specs = (
            OpenEndpointSpec(method="get", path="/demo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="HEAD", path="/demo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="demo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/demo?x=1", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/de mo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/demo#frag", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/demo", required_scope="unknown:read", handler=_handler()),
            OpenEndpointSpec(method="POST", path="/demo", required_scope="open:read", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/demo", required_scope="open:write", handler=_handler()),
            OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_as_handler(123)),
        )
        for spec in invalid_specs:
            with pytest.raises(ConfigError) as exc:
                build_open_registry([spec])
            self.assert_error(exc.value, code=40001)
            assert exc.value.http_status == 500

        registry = OpenEndpointRegistry()
        spec = OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler())
        registry.register(spec)
        with pytest.raises(ConfigError) as duplicate:
            registry.register(spec)
        self.assert_error(duplicate.value, code=40001)
        assert duplicate.value.http_status == 500

    async def test_specs_returns_copy(self) -> None:
        """`specs()` 每次返回独立清单副本。"""
        spec = OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler())
        registry = build_open_registry([spec])

        assert registry.specs() is not registry.specs()
        assert len(registry.specs()) == 1


class TestGatewayHttp(ServiceUnitCase):
    """HTTP 路由统一包装、上下文注入与调用审计。"""

    async def test_success_response_and_audit_fields(self) -> None:
        """成功请求返回 ApiResponse，处理器可取上下文；审计字段齐全且路径不含查询串。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _demo(request: Request) -> Any:
            context = get_open_call_context(request)
            calls.add(context.client_id)
            return {
                "code": 0,
                "message": "ok",
                "data": {"client_id": context.client_id, "tenant_id": context.tenant_id, "path": request.url.path},
            }

        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_demo)]
        guard = _StubGuard(
            context=OpenCallContext(
                client_id="client-x",
                tenant_id="1001",
                ip="127.0.0.1",
                token_id="jti",
                token_version=1,
                method="GET",
                path="/api/open/v1/demo",
            )
        )
        async with _client_of(specs=specs, guard=guard) as (client, active_guard, auditor):
            response = await client.get("/api/open/v1/demo?x=1")

        assert response.status_code == 200
        assert response.json() == {
            "code": 0,
            "message": "ok",
            "data": {"client_id": "client-x", "tenant_id": "1001", "path": "/api/open/v1/demo"},
        }
        assert list(calls) == ["client-x"]
        assert list(active_guard.specs) == [("GET", "/demo")]
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert record.event_id
        assert (record.method, record.path) == ("GET", "/api/open/v1/demo")
        assert (record.tenant_id, record.client_id, record.ip) == ("1001", "client-x", "127.0.0.1")
        assert (record.status, record.error_code, record.error_msg) == (200, "", "")
        assert record.cost_time >= 0
        assert record.occurred_at.tzinfo is None

    async def test_write_endpoint_success(self) -> None:
        """写方法（POST）经登记表接入正常（写 scope 强制由 OpenAccessGuard 覆盖）。"""
        specs = [
            OpenEndpointSpec(
                method="POST",
                path="/demo",
                required_scope="open:write",
                handler=_echo_json,
            )
        ]
        async with _client_of(specs=specs) as (client, guard, auditor):
            response = await client.post("/api/open/v1/demo", json={"x": 1})

        assert response.status_code == 200
        assert response.json()["code"] == 0
        assert list(guard.specs) == [("POST", "/demo")]
        assert auditor.records[0].status == 200
        assert auditor.records[0].method == "POST"

    @pytest.mark.parametrize(
        ("error", "status", "code"),
        (
            (OpenScopeNotGrantedError("未授予所需授权范围"), 403, "81106"),
            (OpenRateLimitedError("开放接口调用过于频繁"), 429, "81109"),
        ),
    )
    async def test_guard_biz_error_rejected_before_handler(self, error: Exception, status: int, code: str) -> None:
        """防线 BizError 不进处理器；统一错误体 HTTP 状态 / 业务码 / 审计一致。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _handler_unused() -> Any:
            calls.add("called")
            return {"code": 0, "message": "ok", "data": {}}

        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler_unused)]
        async with _client_of(specs=specs, guard=_StubGuard(error=error)) as (client, _guard, auditor):
            response = await client.get("/api/open/v1/demo")

        assert response.status_code == status
        assert response.json()["code"] == int(code)
        assert not calls
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert (record.status, record.error_code) == (status, code)
        assert record.error_msg

    async def test_guard_error_before_trace_keeps_empty_client(self) -> None:
        """防线在解析客户端前拒绝：审计仍产出，client_id 为空串。"""
        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler())]
        guard = _StubGuard(error=OpenScopeNotGrantedError("x"), set_trace=False)
        async with _client_of(specs=specs, guard=guard) as (client, _guard, auditor):
            response = await client.get("/api/open/v1/demo")

        assert response.status_code == 403
        assert auditor.records[0].client_id == ""
        assert auditor.records[0].error_code == "81106"

    async def test_handler_biz_error_passes_through_and_audited(self) -> None:
        """业务处理器抛 BizError：统一错误体透传其状态 / 业务码，审计记录错误摘要。"""

        async def _failing() -> Any:
            raise NotFoundError("missing resource")

        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_failing)]
        async with _client_of(specs=specs) as (client, _guard, auditor):
            response = await client.get("/api/open/v1/demo")

        assert response.status_code == 404
        assert response.json()["code"] == 10002
        record = auditor.records[0]
        assert (record.status, record.error_code, record.error_msg) == (404, "10002", "missing resource")

    async def test_request_validation_error_audited_as_10001(self) -> None:
        """端点参数校验失败：统一错误体 10001，审计 error_code=10001、状态取错误码视图。"""

        async def _validated(q: int) -> Any:
            return {"code": 0, "message": "ok", "data": {"q": q}}

        specs = [OpenEndpointSpec(method="GET", path="/validate", required_scope="open:read", handler=_validated)]
        async with _client_of(specs=specs) as (client, _guard, auditor):
            response = await client.get("/api/open/v1/validate")

        assert response.json()["code"] == 10001
        record = auditor.records[0]
        assert record.error_code == "10001"
        assert record.status == 200

    async def test_unknown_exception_returns_500_without_leak_and_audited(self) -> None:
        """未知异常：响应 500 不泄内部细节；审计 status=500、error_code 空、error_msg=服务异常。"""

        async def _boom() -> Any:
            raise RuntimeError("internal detail password=secret-value")

        specs = [OpenEndpointSpec(method="GET", path="/boom", required_scope="open:read", handler=_boom)]
        async with _client_of(specs=specs) as (client, _guard, auditor):
            response = await client.get("/api/open/v1/boom")

        assert response.status_code == 500
        assert "secret-value" not in response.text
        record = auditor.records[0]
        assert (record.status, record.error_code, record.error_msg) == (500, "", "服务异常")

    async def test_auditor_failure_does_not_change_response(self) -> None:
        """记录器抛异常只吞掉告警，不影响成功响应。"""

        async def _ok() -> Any:
            return {"code": 0, "message": "ok", "data": {"ok": True}}

        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_ok)]
        failing = _RecordingAuditor(fail=True)
        async with _client_of(specs=specs, auditor=failing) as (client, _guard, _auditor):
            response = await client.get("/api/open/v1/demo")

        assert response.status_code == 200
        assert response.json()["data"] == {"ok": True}
        assert list(failing.records) == []
        logs = str(getattr(self.capsys.readouterr(), "out", ""))
        assert "open_call_audit_failed" in logs

    async def test_unknown_path_404_not_audited_and_internal_isolated(self) -> None:
        """未匹配路由 404 不落调用审计；内部 `/api/v1` 路径不可经 `/api/open/v1` 访问。"""
        specs = [OpenEndpointSpec(method="GET", path="/demo", required_scope="open:read", handler=_handler())]
        async with _client_of(specs=specs, extra_internal=True) as (client, _guard, auditor):
            missing = await client.get("/api/open/v1/not-registered")
            leaked = await client.get("/api/open/v1/secret")
            internal = await client.get("/api/v1/secret")

        assert missing.status_code == 404
        assert leaked.status_code == 404
        assert internal.status_code == 200
        assert list(auditor.records) == []


async def _echo_json(request: Request) -> Any:
    """回显 JSON 请求体的测试端点（覆盖请求体解析后业务执行）。"""
    payload = await request.json()
    return {"code": 0, "message": "ok", "data": payload}
