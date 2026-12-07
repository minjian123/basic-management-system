"""api 中间件（Kiwi 2642）：链路 id、只读标记、租户解析、请求日志、边缘净化、操作审计。

为什么这层要测：六个中间件都是**纯 ASGI** 且按次序串在请求链上，任一处的分支错位都会变成
「上下文丢失」这类难查故障——链路 id 没传到接口内、只读标记反了导致写请求走从库、
租户上下文没设导致全表扫、边缘净化漏剥伪造头导致越权、审计把明文口令写进发件箱。
这些分支不在业务路径上，只能在这里造。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.datastructures import Headers

from bms_core.api import audit_middleware as audit_module
from bms_core.api import middleware as mw_module
from bms_core.api.audit_middleware import ADD_VERB, OperationAuditMiddleware
from bms_core.api.middleware import (
    AppContextMiddleware,
    EdgeGuardMiddleware,
    ReadOnlyMiddleware,
    RequestLoggingMiddleware,
    TenantMiddleware,
    TraceIdMiddleware,
)
from bms_core.core import context as context_module
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import AuditLogSettings
from bms_core.core.exceptions import ParamError
from bms_core.db.tenant import TenantContext
from bms_core.edge.base import EdgeIdentity, EdgeTrustDecision
from bms_core.metrics.base import BaseMetrics
from bms_core.testing.case import UnitCase
from bms_core.tracing.base import TRACE_ID_HEADER

pytestmark = pytest.mark.kiwi_id(2642)


class _Metrics(BaseMetrics):
    """指标器替身：记录打点，可按需失败。"""

    def __init__(self) -> None:
        """初始化计数。"""
        self.counters = ConcurrentStableList[tuple[str, Any]]()
        self.histograms = ConcurrentStableList[tuple[str, float, Any]]()
        self.fail = False

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        """记录计数器。

        Args:
            name: 指标名。
            value: 增量（未使用）。
            labels: 标签。

        Raises:
            RuntimeError: 置位失败开关时。
        """
        del value
        if self.fail:
            raise RuntimeError("metrics down")
        self.counters.add((name, labels))

    async def gauge(self, name: str, *, value: float, labels: Any = None) -> None:
        """记录仪表值（本层不用）。

        Args:
            name: 指标名。
            value: 值。
            labels: 标签。
        """
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: Any = None) -> None:
        """记录直方图。

        Args:
            name: 指标名。
            value: 值。
            labels: 标签。

        Raises:
            RuntimeError: 置位失败开关时。
        """
        if self.fail:
            raise RuntimeError("metrics down")
        self.histograms.add((name, value, labels))


class _Logger:
    """日志替身：记录事件名与参数。"""

    def __init__(self) -> None:
        """初始化记录表。"""
        self.events = ConcurrentStableList[tuple[str, str, Any]]()

    def info(self, event: str, **fields: object) -> None:
        """记录信息事件。

        Args:
            event: 事件名。
            **fields: 字段。
        """
        self.events.add(("info", event, ConcurrentStableDict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        """记录告警事件。

        Args:
            event: 事件名。
            **fields: 字段。
        """
        self.events.add(("warning", event, ConcurrentStableDict(fields)))

    def debug(self, event: str, **fields: object) -> None:
        """记录调试事件。

        Args:
            event: 事件名。
            **fields: 字段。
        """
        self.events.add(("debug", event, ConcurrentStableDict(fields)))

    def names(self) -> ConcurrentStableList[str]:
        """取事件名序列。

        Returns:
            ConcurrentStableList[str]: 事件名。
        """
        return ConcurrentStableList(item[1] for item in self.events)


class _Downstream:
    """下游应用替身：记录调用、可发响应、可抛异常。"""

    def __init__(self, *, status: int = 200, error: Exception | None = None, consume_body: bool = False) -> None:
        """初始化。

        Args:
            status: 响应状态码。
            error: 抛出的异常。
            consume_body: 是否先把请求体读完（审计中间件靠包装 receive 采集分片）。
        """
        self.status = status
        self.error = error
        self.consume_body = consume_body
        self.bodies = ConcurrentStableList[bytes]()
        self.scopes = ConcurrentStableList[Any]()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """处理请求。

        Args:
            scope: 作用域。
            receive: 接收通道。
            send: 发送通道。

        Raises:
            Exception: 置位异常时。
        """
        self.scopes.add(scope)
        if self.consume_body:
            while True:
                message = await receive()
                self.bodies.add(cast("bytes", message.get("body", b"")))
                if not message.get("more_body"):
                    break
        if self.error is not None:
            raise self.error
        await send({"type": "http.response.start", "status": self.status, "headers": ConcurrentStableList()})
        await send({"type": "http.response.body", "body": b"", "more_body": False})


def _scope(
    *,
    app: object | None = None,
    headers: ConcurrentStableList[tuple[bytes, bytes]] | None = None,
    path: str = "/api/v1/demo/orders",
    method: str = "GET",
    query: bytes = b"",
    scope_type: str = "http",
    state: ConcurrentStableDict[str, object] | None = None,
    route_path: str | None = None,
) -> Any:
    """构造 ASGI 作用域。

    Args:
        app: `scope["app"]`。
        headers: 原始头。
        path: 路径。
        method: 方法。
        query: 查询串。
        scope_type: 连接类型。
        state: 请求态。
        route_path: 匹配路由模板路径。

    Returns:
        Any: 作用域。
    """
    scope = ConcurrentStableDict(
        {
            "type": scope_type,
            "http_version": "1.1",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("9.9.9.9", 50000),
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query,
            "method": method,
            "headers": headers if headers is not None else ConcurrentStableList(),
            "state": state if state is not None else ConcurrentStableDict(),
            "app": app if app is not None else SimpleNamespace(state=SimpleNamespace()),
        }
    )
    if route_path is not None:
        scope["route"] = SimpleNamespace(path=route_path)
    return scope


def _sender(sink: ConcurrentStableList[Any]) -> Any:
    """构造发送通道替身。

    Args:
        sink: 消息收集表。

    Returns:
        Any: 发送函数。
    """

    async def _send(message: Any) -> None:
        """收集消息。

        Args:
            message: ASGI 消息。
        """
        sink.add(message)

    return _send


def _receiver(*chunks: bytes) -> Any:
    """构造接收通道替身（按序返回请求体分片）。

    Args:
        *chunks: 请求体分片。

    Returns:
        Any: 接收函数。
    """
    pending: ConcurrentStableList[Any] = ConcurrentStableList(
        [
            {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
            for index, chunk in enumerate(chunks)
        ]
    )
    cursor = ConcurrentStableList([0])

    async def _receive() -> Any:
        """按序返回下一条消息。

        Returns:
            Any: ASGI 消息。
        """
        index = cursor[0]
        cursor[0] = index + 1
        return pending[index]

    return _receive


def _headers(*pairs: tuple[str, str]) -> ConcurrentStableList[tuple[bytes, bytes]]:
    """构造原始头列表。

    Args:
        *pairs: 头键值对。

    Returns:
        ConcurrentStableList[tuple[bytes, bytes]]: 原始头。
    """
    return ConcurrentStableList((key.lower().encode("latin-1"), value.encode("latin-1")) for key, value in pairs)


def _header_map(scope: Any) -> ConcurrentStableDict[str, str]:
    """把小写头列表还原成映射（便于断言）。

    Args:
        scope: 作用域。

    Returns:
        ConcurrentStableDict[str, str]: 头映射。
    """
    table: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in scope["headers"]:
        table.set(key.decode("latin-1"), value.decode("latin-1"))
    return table


class _Trust:
    """边缘信任替身。"""

    def __init__(self, decision: EdgeTrustDecision) -> None:
        """初始化。

        Args:
            decision: 预置判定。
        """
        self.decision = decision
        self.seen = ConcurrentStableList[Any]()

    def evaluate(self, headers: ConcurrentStableDict[str, str]) -> EdgeTrustDecision:
        """记录入参并返回预置判定。

        Args:
            headers: 请求头映射。

        Returns:
            EdgeTrustDecision: 预置判定。
        """
        self.seen.add(headers)
        return self.decision


class _Emitter:
    """审计发射器替身。"""

    def __init__(self) -> None:
        """初始化事件表。"""
        self.events = ConcurrentStableList[Any]()

    async def emit(self, event: Any) -> None:
        """记录事件。

        Args:
            event: 审计事件。
        """
        self.events.add(event)


class TestAppContextMiddleware(UnitCase):
    """当前应用绑定：请求期写入上下文、收尾复位。"""

    async def test_binds_and_resets(self) -> None:
        """下游能看到本应用实例，结束后上下文清空。"""
        bound = object()
        seen = ConcurrentStableList[Any]()
        downstream = _Downstream()

        async def _probe(scope: Any, receive: Any, send: Any) -> None:
            """读取当前应用后转交下游。

            Args:
                scope: 作用域。
                receive: 接收通道。
                send: 发送通道。
            """
            seen.add(context_module.current_app.get())
            await downstream(scope, receive, send)

        middleware = AppContextMiddleware(cast("Any", _probe), bound_app=bound)
        await middleware(_scope(), _receiver(), _sender(ConcurrentStableList()))
        assert seen == ConcurrentStableList([bound])
        assert context_module.current_app.get() is None

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通，不写上下文。"""
        downstream = _Downstream()
        middleware = AppContextMiddleware(cast("Any", downstream), bound_app=object())
        await middleware(_scope(scope_type="lifespan"), _receiver(), _sender(ConcurrentStableList()))
        assert len(downstream.scopes) == 1
        assert context_module.current_app.get() is None


class TestTraceIdMiddleware(UnitCase):
    """链路 id：入站头 > 请求 id > 新生成；回写响应头并复位上下文。"""

    async def test_prefers_inbound_header(self) -> None:
        """入站 `X-Trace-Id` 直接沿用。"""
        sink = ConcurrentStableList[Any]()
        middleware = TraceIdMiddleware(cast("Any", _Downstream()))
        scope = _scope(headers=_headers((TRACE_ID_HEADER, "trace-in")))
        await middleware(scope, _receiver(), _sender(sink))
        assert scope["state"]["trace_id"] == "trace-in"
        assert Headers(scope=sink[0])[TRACE_ID_HEADER] == "trace-in"
        assert context_module.get_current_trace_id() is None

    async def test_falls_back_to_request_id_then_generates(self) -> None:
        """无入站头时用请求 id，再没有就生成 32 位 hex。"""
        middleware = TraceIdMiddleware(cast("Any", _Downstream()))
        token = context_module.set_current_request_id("req-ctx")
        try:
            scope = _scope()
            await middleware(scope, _receiver(), _sender(ConcurrentStableList()))
            assert scope["state"]["trace_id"] == "req-ctx"
        finally:
            context_module.reset_current_request_id(token)

        scope = _scope()
        await middleware(scope, _receiver(), _sender(ConcurrentStableList()))
        generated = cast("Any", scope["state"]["trace_id"])
        assert isinstance(generated, str) and len(generated) == 32

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通。"""
        downstream = _Downstream()
        middleware = TraceIdMiddleware(cast("Any", downstream))
        await middleware(_scope(scope_type="websocket"), _receiver(), _sender(ConcurrentStableList()))
        assert len(downstream.scopes) == 1


class TestReadOnlyMiddleware(UnitCase):
    """只读标记：按方法置位，收尾复位。"""

    async def test_marks_by_method(self) -> None:
        """GET / HEAD / OPTIONS 只读，写方法非只读，结束后复位。"""
        for method, expected in (("GET", True), ("HEAD", True), ("OPTIONS", True), ("POST", False), ("PATCH", False)):
            seen = ConcurrentStableList[Any]()

            async def _probe(scope: Any, receive: Any, send: Any, *, _seen: Any = seen) -> None:
                """记录当前只读标记。

                Args:
                    scope: 作用域。
                    receive: 接收通道。
                    send: 发送通道。
                    _seen: 记录表（避免闭包捕获循环变量）。
                """
                del scope, receive, send
                _seen.add(context_module.read_only.get())

            middleware = ReadOnlyMiddleware(cast("Any", _probe))
            await middleware(_scope(method=method), _receiver(), _sender(ConcurrentStableList()))
            assert seen == ConcurrentStableList([expected])
            assert context_module.read_only.get() is False

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通。"""
        downstream = _Downstream()
        await ReadOnlyMiddleware(cast("Any", downstream))(
            _scope(scope_type="lifespan"), _receiver(), _sender(ConcurrentStableList())
        )
        assert len(downstream.scopes) == 1


class TestTenantMiddleware(UnitCase):
    """租户解析：解析结果落地、豁免放行、失败就地响应、只读窗口留痕。"""

    def _settings(self, *, routes: ConcurrentStableList[str] | None = None) -> Any:
        """构造配置替身。

        Args:
            routes: 只读白名单。

        Returns:
            Any: 配置。
        """
        return SimpleNamespace(
            tenant=SimpleNamespace(
                exempt_paths=ConcurrentStableList(["/healthz"]),
                deferred_paths=ConcurrentStableList(["/assets"]),
                allow_demo_fallback=True,
            ),
            tenant_guard=SimpleNamespace(readonly_routes=routes if routes is not None else ConcurrentStableList()),
        )

    async def test_sets_context_for_resolved_tenant(self) -> None:
        """解析成功即写请求态与三个上下文变量，结束复位。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        captured = ConcurrentStableList[Any]()

        async def _resolve(**kwargs: Any) -> TenantContext:
            """返回预置租户。

            Args:
                **kwargs: 解析入参。

            Returns:
                TenantContext: 预置租户。
            """
            captured.add(kwargs)
            return tenant

        async def _probe(scope: Any, receive: Any, send: Any) -> None:
            """记录上下文后转交下游。

            Args:
                scope: 作用域。
                receive: 接收通道。
                send: 发送通道。
            """
            del scope, receive
            captured.add(
                (
                    context_module.get_current_tenant(),
                    context_module.current_tenant_id.get(),
                    context_module.current_tenant_context_var.get(),
                )
            )
            await send({"type": "http.response.start", "status": 200, "headers": ConcurrentStableList()})

        self.monkeypatch.setattr(mw_module, "resolve_request_tenant", _resolve)
        app = SimpleNamespace(state=SimpleNamespace(settings=self._settings(), tenant_source=object()))
        middleware = TenantMiddleware(cast("Any", _probe))
        scope = _scope(app=app)
        await middleware(scope, _receiver(), _sender(ConcurrentStableList()))
        assert scope["state"]["tenant"] is tenant
        assert captured[1] == ("demo", "11", tenant)
        assert context_module.get_current_tenant() is None
        assert context_module.current_tenant_id.get() is None

    async def test_rejects_unknown_tenant_in_place(self) -> None:
        """解析失败就地返回统一错误响应，不进入下游。"""
        downstream = _Downstream()

        async def _resolve(**kwargs: Any) -> TenantContext:
            """恒抛业务异常。

            Args:
                **kwargs: 解析入参。

            Raises:
                ParamError: 恒抛。
            """
            del kwargs
            raise ParamError("租户不存在")

        self.monkeypatch.setattr(mw_module, "resolve_request_tenant", _resolve)
        app = SimpleNamespace(state=SimpleNamespace(settings=self._settings()))
        sink = ConcurrentStableList[Any]()
        await TenantMiddleware(cast("Any", downstream))(_scope(app=app), _receiver(), _sender(sink))
        assert not len(downstream.scopes)
        assert sink[0]["status"] == ParamError().http_status

    async def test_readonly_window_logs_inactive_tenant(self) -> None:
        """只读窗口访问非启用租户留痕（事后可核对看了什么）。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", status="suspended")
        logger = _Logger()

        async def _resolve(**kwargs: Any) -> TenantContext:
            """返回停用租户。

            Args:
                **kwargs: 解析入参。

            Returns:
                TenantContext: 停用租户。
            """
            del kwargs
            return tenant

        self.monkeypatch.setattr(mw_module, "resolve_request_tenant", _resolve)
        self.monkeypatch.setattr(mw_module, "readonly_route_allowed", lambda **kwargs: True)
        self.monkeypatch.setattr(mw_module, "_LOGGER", logger)
        app = SimpleNamespace(state=SimpleNamespace(settings=self._settings()))
        await TenantMiddleware(cast("Any", _Downstream()))(
            _scope(app=app, method="GET"), _receiver(), _sender(ConcurrentStableList())
        )
        assert "tenant_readonly_access" in logger.names()

    async def test_without_settings_uses_defaults(self) -> None:
        """未装配配置时按缺省豁免路径与演示兜底解析。"""
        seen = ConcurrentStableList[Any]()

        async def _resolve(**kwargs: Any) -> TenantContext | None:
            """记录入参并返回 None（豁免）。

            Args:
                **kwargs: 解析入参。

            Returns:
                TenantContext | None: None。
            """
            seen.add(kwargs)
            return None

        self.monkeypatch.setattr(mw_module, "resolve_request_tenant", _resolve)
        await TenantMiddleware(cast("Any", _Downstream()))(
            _scope(app=SimpleNamespace(state=SimpleNamespace())), _receiver(), _sender(ConcurrentStableList())
        )
        assert seen[0]["allow_demo_fallback"] is True
        assert seen[0]["readonly"] is False

    async def test_service_key_read_from_identity(self) -> None:
        """服务键取自装配的服务身份；缺失即 None（只读白名单随之不放行）。"""
        captured = ConcurrentStableList[Any]()

        def _readonly(**kwargs: Any) -> bool:
            """记录入参并返回 False。

            Args:
                **kwargs: 白名单判定入参。

            Returns:
                bool: 恒 False。
            """
            captured.add(kwargs)
            return False

        self.monkeypatch.setattr(mw_module, "resolve_request_tenant", lambda **kwargs: _tenant_none())
        self.monkeypatch.setattr(mw_module, "readonly_route_allowed", _readonly)
        app = SimpleNamespace(state=SimpleNamespace(service_identity=SimpleNamespace(name="platform")))
        await TenantMiddleware(cast("Any", _Downstream()))(
            _scope(app=app), _receiver(), _sender(ConcurrentStableList())
        )
        assert captured[0]["service_key"] == "platform"

        captured.clear()
        await TenantMiddleware(cast("Any", _Downstream()))(
            _scope(app=SimpleNamespace(state=SimpleNamespace())), _receiver(), _sender(ConcurrentStableList())
        )
        assert captured[0]["service_key"] is None

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通。"""
        downstream = _Downstream()
        await TenantMiddleware(cast("Any", downstream))(
            _scope(scope_type="lifespan"), _receiver(), _sender(ConcurrentStableList())
        )
        assert len(downstream.scopes) == 1


async def _tenant_none() -> None:
    """占位（`lambda` 不能是 async，这里仅用于让替身签名可读）。"""
    return None


class TestRequestLoggingMiddleware(UnitCase):
    """请求日志：request_id / client_ip、排除清单、慢请求升级、未知域告警、指标。"""

    async def test_logs_normal_request(self) -> None:
        """普通请求记 INFO，字段含方法 / 路径 / 状态 / 耗时 / 域 / 单元。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: "messaging")
        app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(app=SimpleNamespace(unit="u1"))))
        await RequestLoggingMiddleware(cast("Any", _Downstream()), slow_request_ms=1000)(
            _scope(app=app), _receiver(), _sender(ConcurrentStableList())
        )
        kind, event, fields = logger.events[0]
        assert (kind, event) == ("info", "request")
        assert (fields["status"], fields["domain_key"], fields["unit_key"]) == (200, "messaging", "u1")

    async def test_log_includes_trace_id_from_state(self) -> None:
        """请求态有链路 id 时写进访问行（中间件已复位上下文，只认请求态）。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: "messaging")
        scope = _scope(state=ConcurrentStableDict({"trace_id": "t-9"}))
        await RequestLoggingMiddleware(cast("Any", _Downstream()))(scope, _receiver(), _sender(ConcurrentStableList()))
        assert logger.events[0][2]["trace_id"] == "t-9"

    async def test_excluded_paths_are_silent(self) -> None:
        """探针与文档路径任何级别都不记，也不打指标。"""
        logger = _Logger()
        metrics = _Metrics()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        app = SimpleNamespace(state=SimpleNamespace(metrics=metrics))
        for path in ("/healthz", "/readyz", "/metrics", "/docs", "/redoc", "/openapi.json"):
            await RequestLoggingMiddleware(cast("Any", _Downstream()))(
                _scope(app=app, path=path), _receiver(), _sender(ConcurrentStableList())
            )
        assert not len(logger.events)
        assert not len(metrics.counters)

    async def test_slow_request_warns(self) -> None:
        """超过阈值升 WARNING（阈值 0 时任何请求都算慢）。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: "messaging")
        await RequestLoggingMiddleware(cast("Any", _Downstream()), slow_request_ms=0)(
            _scope(), _receiver(), _sender(ConcurrentStableList())
        )
        assert logger.events[0][0] == "warning"
        assert logger.events[0][1] == "slow_request"

    async def test_unknown_domain_raises_extra_warning(self) -> None:
        """API 前缀下归属不明的请求额外一条告警（不丢样本，可按域过滤）。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: mw_module.UNKNOWN_DOMAIN)
        await RequestLoggingMiddleware(cast("Any", _Downstream()))(
            _scope(path="/api/v1/demo/orders"), _receiver(), _sender(ConcurrentStableList())
        )
        assert logger.names() == ConcurrentStableList(["request", "request_domain_unknown"])

    async def test_non_api_unknown_domain_is_silent(self) -> None:
        """非 API 前缀的未知域不额外告警（静态资源等噪声不打扰）。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: mw_module.UNKNOWN_DOMAIN)
        await RequestLoggingMiddleware(cast("Any", _Downstream()))(
            _scope(path="/static/app.js"), _receiver(), _sender(ConcurrentStableList())
        )
        assert logger.names() == ConcurrentStableList(["request"])

    async def test_error_records_500_and_reraises(self) -> None:
        """下游异常：按 500 记访问行后原样抛出。"""
        logger = _Logger()
        self.monkeypatch.setattr(mw_module, "get_logger", lambda name: logger)
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: "messaging")
        downstream = _Downstream(error=RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            await RequestLoggingMiddleware(cast("Any", downstream))(
                _scope(), _receiver(), _sender(ConcurrentStableList())
            )
        assert logger.events[0][2]["status"] == 500

    async def test_records_metrics_with_route_template(self) -> None:
        """指标按路由模板路径打点（避免 id 高基数），含状态与域 / 单元标签。"""
        metrics = _Metrics()
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: "messaging")
        app = SimpleNamespace(state=SimpleNamespace(metrics=metrics))
        await RequestLoggingMiddleware(cast("Any", _Downstream()))(
            _scope(app=app, route_path="/api/v1/demo/orders/{id}"), _receiver(), _sender(ConcurrentStableList())
        )
        labels = metrics.counters[0][1]
        assert labels["route"] == "/api/v1/demo/orders/{id}"
        assert labels["status"] == "200"
        assert metrics.histograms[0][0] == "bms_request_duration_seconds"

    async def test_metrics_failure_is_swallowed(self) -> None:
        """指标写入失败不影响请求收尾。"""
        metrics = _Metrics()
        metrics.fail = True
        app = SimpleNamespace(state=SimpleNamespace(metrics=metrics))
        sink = ConcurrentStableList[Any]()
        await RequestLoggingMiddleware(cast("Any", _Downstream()))(_scope(app=app), _receiver(), _sender(sink))
        assert sink[0]["status"] == 200

    async def test_request_id_and_client_ip_context(self) -> None:
        """请求 id 写请求态与上下文；来源 IP 取 XFF 首值。"""
        seen = ConcurrentStableList[Any]()

        async def _probe(scope: Any, receive: Any, send: Any) -> None:
            """记录上下文。

            Args:
                scope: 作用域。
                receive: 接收通道。
                send: 发送通道。
            """
            del receive
            seen.add((context_module.get_current_request_id(), context_module.get_current_client_ip(), scope))
            await send({"type": "http.response.start", "status": 200, "headers": ConcurrentStableList()})

        scope = _scope(headers=_headers(("X-Forwarded-For", "1.2.3.4, 5.6.7.8")))
        await RequestLoggingMiddleware(cast("Any", _probe))(
            _scope_probe_scope(scope), _receiver(), _sender(ConcurrentStableList())
        )
        request_id, client_ip, probed = seen[0]
        assert isinstance(request_id, str) and len(request_id) == 32
        assert probed["state"]["request_id"] == request_id
        assert client_ip == "1.2.3.4"
        assert context_module.get_current_request_id() is None

    async def test_client_ip_falls_back_to_peer(self) -> None:
        """无 XFF 时取连接地址；无连接地址返回 None。"""
        assert mw_module._client_ip(_scope()) == "9.9.9.9"
        bare = _scope()
        bare["client"] = None
        assert mw_module._client_ip(bare) is None

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通。"""
        downstream = _Downstream()
        await RequestLoggingMiddleware(cast("Any", downstream))(
            _scope(scope_type="lifespan"), _receiver(), _sender(ConcurrentStableList())
        )
        assert len(downstream.scopes) == 1


class TestRequestDomainLabel(UnitCase):
    """业务域标签：优先按原始请求路径判域，路由模板只在判不出时兜底。"""

    async def test_prefers_raw_api_path_over_route_template(self) -> None:
        """路由模板相对挂载点（`/msg/consume`）时，仍按原始路径 `/api/v1/msg/...` 判域。"""
        seen = ConcurrentStableList[str]()

        def fake(path: str) -> str:
            seen.add(path)
            return "msg" if path == "/api/v1/msg/consume" else mw_module.UNKNOWN_DOMAIN

        self.monkeypatch.setattr(mw_module, "domain_of_path", fake)
        scope = _scope(path="/api/v1/msg/consume", route_path="/msg/consume")
        assert mw_module._request_domain(scope) == "msg"
        assert seen == ConcurrentStableList(["/api/v1/msg/consume"])

    async def test_falls_back_to_route_template_when_raw_path_unknown(self) -> None:
        """原始路径判不出域时回退路由模板（模板里带域段的场景）。"""

        def fake(path: str) -> str:
            return "msg" if path == "/msg/consume" else mw_module.UNKNOWN_DOMAIN

        self.monkeypatch.setattr(mw_module, "domain_of_path", fake)
        scope = _scope(path="/api/v1/unknown/consume", route_path="/msg/consume")
        assert mw_module._request_domain(scope) == "msg"

    async def test_non_api_path_skips_raw_path(self) -> None:
        """非 `/api/v1` 前缀的原始路径不参与判域，直接用路由模板。"""
        seen = ConcurrentStableList[str]()

        def fake(path: str) -> str:
            seen.add(path)
            return "site" if path == "/site/app" else mw_module.UNKNOWN_DOMAIN

        self.monkeypatch.setattr(mw_module, "domain_of_path", fake)
        scope = _scope(path="/static/app.js", route_path="/site/app")
        assert mw_module._request_domain(scope) == "site"
        assert seen == ConcurrentStableList(["/site/app"])

    async def test_unknown_without_route_template(self) -> None:
        """既非 API 形态也无路由模板时回落 `unknown`。"""
        self.monkeypatch.setattr(mw_module, "domain_of_path", lambda path: mw_module.UNKNOWN_DOMAIN)
        assert mw_module._request_domain(_scope(path="/static/app.js")) == mw_module.UNKNOWN_DOMAIN


def _scope_probe_scope(scope: Any) -> Any:
    """在作用域上补 `app.state`（日志中间件只读它取指标）。

    Args:
        scope: 作用域。

    Returns:
        Any: 同一作用域。
    """
    scope["app"] = SimpleNamespace(state=SimpleNamespace())
    return scope


class TestEdgeGuardMiddleware(UnitCase):
    """边缘净化：剥伪造头、信任回写、旁路 401、租户头采信口径。"""

    async def test_untrusted_strips_forged_identity_headers(self) -> None:
        """未装配信任时仍剥掉客户端伪造的身份头，但不拒绝。"""
        scope = _scope(
            headers=_headers(
                ("X-Gateway-Identity", "forged"),
                ("X-User-Id", "1"),
                ("X-User-Subject", "evil"),
                ("X-Tenant-Id", "t1"),
            )
        )
        await EdgeGuardMiddleware(cast("Any", _Downstream()))(scope, _receiver(), _sender(ConcurrentStableList()))
        headers = _header_map(scope)
        assert "x-gateway-identity" not in headers
        assert "x-user-id" not in headers
        assert "x-user-subject" not in headers
        # 未开启强制身份时不剥客户端租户头（既有行为不回归）
        assert headers["x-tenant-id"] == "t1"
        assert scope["state"]["edge_trusted"] is False

    async def test_enforced_without_identity_returns_401(self) -> None:
        """强制网关身份且非豁免路径缺可信身份 → 就地 401，不进入下游。"""
        downstream = _Downstream()
        settings = SimpleNamespace(edge=SimpleNamespace(require_gateway_identity=True, exempt_paths=None))
        app = SimpleNamespace(state=SimpleNamespace(settings=settings))
        sink = ConcurrentStableList[Any]()
        await EdgeGuardMiddleware(cast("Any", downstream))(_scope(app=app), _receiver(), _sender(sink))
        assert not len(downstream.scopes)
        assert sink[0]["status"] == 401

    async def test_enforced_exempt_path_passes(self) -> None:
        """豁免路径即使强制身份也放行（探针类）。"""
        downstream = _Downstream()
        settings = SimpleNamespace(
            edge=SimpleNamespace(require_gateway_identity=True, exempt_paths=ConcurrentStableList(["/healthz"]))
        )
        app = SimpleNamespace(state=SimpleNamespace(settings=settings))
        sink = ConcurrentStableList[Any]()
        await EdgeGuardMiddleware(cast("Any", downstream))(_scope(app=app, path="/healthz"), _receiver(), _sender(sink))
        assert len(downstream.scopes) == 1
        assert sink[0]["status"] == 200

    async def test_trusted_rewrites_identity_headers(self) -> None:
        """信任模式：按可信身份回写规范头、置请求态与用户上下文，并剥客户端租户头。"""
        identity = EdgeIdentity(
            user_id=7,
            subject="sub-7",
            tenant_code="demo",
            scopes=cast("Any", ConcurrentStableList(["read", "write"])),
            service_identity="platform",
            session_id="sess-1",
        )
        trust = _Trust(EdgeTrustDecision(allowed=True, identity=identity))
        settings = SimpleNamespace(edge=SimpleNamespace(require_gateway_identity=False, exempt_paths=None))
        app = SimpleNamespace(state=SimpleNamespace(settings=settings, edge=trust))
        seen = ConcurrentStableList[Any]()

        async def _probe(scope: Any, receive: Any, send: Any) -> None:
            """记录用户上下文。

            Args:
                scope: 作用域。
                receive: 接收通道。
                send: 发送通道。
            """
            del scope, receive
            seen.add(context_module.get_current_user_id())
            await send({"type": "http.response.start", "status": 200, "headers": ConcurrentStableList()})

        scope = _scope(app=app, headers=_headers(("X-Tenant-Id", "client-chosen")))
        await EdgeGuardMiddleware(cast("Any", _probe))(scope, _receiver(), _sender(ConcurrentStableList()))
        headers = _header_map(scope)
        assert headers["x-user-id"] == "7"
        assert headers["x-user-subject"] == "sub-7"
        assert headers["x-tenant-id"] == "demo"
        assert headers["x-user-scopes"] == "read,write"
        assert headers["x-service-identity"] == "platform"
        assert headers["x-session-id"] == "sess-1"
        assert scope["state"]["edge_trusted"] is True
        assert scope["state"]["tenant_id"] == identity.tenant_id
        assert seen == ConcurrentStableList([7])
        assert context_module.get_current_user_id() is None

    async def test_identity_headers_skip_absent_fields(self) -> None:
        """身份字段缺失即不注入（不写空头）。"""
        identity = EdgeIdentity(user_id=None, subject=None)
        trust = _Trust(EdgeTrustDecision(allowed=True, identity=identity))
        settings = SimpleNamespace(edge=SimpleNamespace(require_gateway_identity=False, exempt_paths=None))
        app = SimpleNamespace(state=SimpleNamespace(settings=settings, edge=trust))
        scope = _scope(app=app)
        await EdgeGuardMiddleware(cast("Any", _Downstream()))(scope, _receiver(), _sender(ConcurrentStableList()))
        headers = _header_map(scope)
        assert "x-user-id" not in headers
        assert "x-user-subject" not in headers
        assert scope["state"]["edge_identity"] is identity

    async def test_untrusted_decision_without_identity(self) -> None:
        """信任判定放行但没有身份：按不可信处理。"""
        trust = _Trust(EdgeTrustDecision(allowed=True, identity=None))
        app = SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(edge=None), edge=trust))
        scope = _scope(app=app)
        await EdgeGuardMiddleware(cast("Any", _Downstream()))(scope, _receiver(), _sender(ConcurrentStableList()))
        assert scope["state"]["edge_trusted"] is False

    async def test_passes_through_non_http(self) -> None:
        """非 HTTP 作用域直通。"""
        downstream = _Downstream()
        await EdgeGuardMiddleware(cast("Any", downstream))(
            _scope(scope_type="lifespan"), _receiver(), _sender(ConcurrentStableList())
        )
        assert len(downstream.scopes) == 1


class TestOperationAuditMiddleware(UnitCase):
    """操作审计：记录范围、动作解析、参数脱敏与超限、失败不阻塞。"""

    def _settings(self, **overrides: Any) -> AuditLogSettings:
        """构造审计配置。

        Args:
            **overrides: 覆盖项。

        Returns:
            AuditLogSettings: 配置。
        """
        base: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {
                "enabled": True,
                "record_methods": ConcurrentStableList(["POST", "PUT", "PATCH", "DELETE"]),
                "exclude_paths": ConcurrentStableList(["/internal"]),
                "max_param_bytes": 64,
            }
        )
        for key, value in overrides.items():
            base.set(key, value)
        return AuditLogSettings(**base)

    def _middleware(
        self, emitter: _Emitter, *, consume_body: bool = True, **overrides: Any
    ) -> OperationAuditMiddleware:
        """构造审计中间件（注入发射器替身）。

        Args:
            emitter: 发射器替身。
            consume_body: 下游是否读请求体（不读的用例传 False，避免空接收通道越界）。
            **overrides: 配置覆盖项。

        Returns:
            OperationAuditMiddleware: 中间件。
        """
        from bms_core.core.config import Settings

        return OperationAuditMiddleware(
            cast("Any", _Downstream(status=201, consume_body=consume_body)),
            settings=self._settings(**overrides),
            app_settings=Settings(),
            emitter=cast("Any", emitter),
        )

    def _capture(self) -> ConcurrentStableList[Any]:
        """替换事件构造器为记录器。

        Returns:
            ConcurrentStableList[Any]: 入参记录表。
        """
        captured = ConcurrentStableList[Any]()

        def _build(**kwargs: Any) -> Any:
            """记录入参并返回最小事件。

            Args:
                **kwargs: 事件字段。

            Returns:
                Any: 事件替身。
            """
            captured.add(kwargs)
            return SimpleNamespace(**kwargs)

        self.monkeypatch.setattr(audit_module, "build_operation_event", _build)
        return captured

    async def test_disabled_passes_through(self) -> None:
        """开关关闭即直通，不构造事件。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter, enabled=False)
        await middleware(_scope(method="POST"), _receiver(b"{}"), _sender(ConcurrentStableList()))
        assert not len(captured)
        assert not len(emitter.events)

    async def test_excluded_paths_are_not_audited(self) -> None:
        """探针 / 文档 / 配置排除路径都不记（含前缀匹配）。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        for path in ("/healthz", "/openapi.json", "/internal/jobs", "/internal/jobs/1"):
            await middleware(_scope(method="POST", path=path), _receiver(b"{}"), _sender(ConcurrentStableList()))
        assert not len(captured)

    async def test_records_json_body_with_masking(self) -> None:
        """写方法记事件：JSON 请求体脱敏后入库，状态与耗时齐备。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        body = json.dumps({"name": "甲", "access_token": "secret-token"}).encode()
        scope = _scope(
            method="POST",
            headers=_headers(("content-type", "application/json")),
            query=b"page=1&access_token=abc",
        )
        await middleware(scope, _receiver(body), _sender(ConcurrentStableList()))
        fields = captured[0]
        assert fields["status"] == 201
        assert "***" in cast("str", fields["params"])
        assert "***" in cast("str", fields["query"])
        assert fields["module"] == "demo"
        assert fields["action"] == "demo:create"

    async def test_read_method_requires_marker(self) -> None:
        """读方法默认不记；端点声明 `audit_read` 后记。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter, consume_body=False)
        await middleware(_scope(method="GET"), _receiver(), _sender(ConcurrentStableList()))
        assert not len(captured)

        scope = _scope(method="GET", state=ConcurrentStableDict({"audit_read": True}))
        await middleware(scope, _receiver(), _sender(ConcurrentStableList()))
        assert captured[0]["action"] == "demo:query"

    async def test_permission_code_wins_over_fallback(self) -> None:
        """请求态有权限码即用之；带冒号原样、不带冒号按方法补动词。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        for code, expected in (("sys:user:create", "sys:user:create"), ("sysuser", "sysuser:create")):
            scope = _scope(method="POST", state=ConcurrentStableDict({"audit_action": code}))
            await middleware(scope, _receiver(b"{}"), _sender(ConcurrentStableList()))
            assert captured[-1]["action"] == expected
        assert captured[-1]["module"] == "sysuser"

    async def test_oversized_body_is_dropped(self) -> None:
        """声明长度超限即不缓冲请求体（只记路径与查询串）。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        body = b"x" * 200
        scope = _scope(
            method="POST",
            headers=_headers(("content-type", "application/json"), ("content-length", "200")),
        )
        await middleware(scope, _receiver(body), _sender(ConcurrentStableList()))
        assert captured[0]["params"] is None

    async def test_actual_overflow_discards_chunks(self) -> None:
        """未声明长度但实际累计超限：丢弃已缓冲分片（防大包撑内存）。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        scope = _scope(method="POST", headers=_headers(("content-type", "application/json")))
        await middleware(scope, _receiver(b"a" * 40, b"b" * 40), _sender(ConcurrentStableList()))
        assert captured[0]["params"] is None

    async def test_empty_chunk_and_non_request_message(self) -> None:
        """空分片不累加；非 `http.request` 消息不采集（原样透传给下游）。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        scope = _scope(method="POST", headers=_headers(("content-type", "application/json")))
        await middleware(scope, _receiver(b"", b'{"a":1}'), _sender(ConcurrentStableList()))
        assert captured[0]["params"] is not None

        messages: ConcurrentStableList[Any] = ConcurrentStableList(
            [{"type": "http.request", "body": b"{}", "more_body": True}, {"type": "http.disconnect"}]
        )
        cursor = ConcurrentStableList([0])

        async def _receive() -> Any:
            """按序返回消息（含非请求类消息）。

            Returns:
                Any: ASGI 消息。
            """
            index = cursor[0]
            cursor[0] = index + 1
            return messages[index]

        await middleware(scope, _receive, _sender(ConcurrentStableList()))
        assert captured[-1]["params"] is not None

    async def test_unsupported_content_type_has_no_params(self) -> None:
        """multipart 等非支持类型不缓冲请求体。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        scope = _scope(method="POST", headers=_headers(("content-type", "multipart/form-data; boundary=x")))
        await middleware(scope, _receiver(b"--x--"), _sender(ConcurrentStableList()))
        assert captured[0]["params"] is None

    async def test_form_body_is_parsed(self) -> None:
        """表单请求体按映射脱敏。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        scope = _scope(method="POST", headers=_headers(("content-type", "application/x-www-form-urlencoded")))
        await middleware(scope, _receiver(b"user=admin&access_token=abc"), _sender(ConcurrentStableList()))
        text = cast("str", captured[0]["params"])
        assert "admin" in text and "***" in text

    async def test_error_is_recorded_and_reraised(self) -> None:
        """未捕获异常：记 error_msg 后原样抛出（状态按 500 记）。"""
        emitter = _Emitter()
        captured = self._capture()

        from bms_core.core.config import Settings

        middleware = OperationAuditMiddleware(
            cast("Any", _Downstream(error=RuntimeError("boom"), consume_body=True)),
            settings=self._settings(),
            app_settings=Settings(),
            emitter=cast("Any", emitter),
        )
        with pytest.raises(RuntimeError, match="boom"):
            await middleware(_scope(method="POST"), _receiver(b"{}"), _sender(ConcurrentStableList()))
        assert captured[0]["status"] == 500
        assert captured[0]["error_msg"] is not None

    async def test_error_status_produces_message(self) -> None:
        """业务失败（>=400）且无异常时记 `HTTP {status}`。"""
        emitter = _Emitter()
        captured = self._capture()

        from bms_core.core.config import Settings

        middleware = OperationAuditMiddleware(
            cast("Any", _Downstream(status=404, consume_body=True)),
            settings=self._settings(),
            app_settings=Settings(),
            emitter=cast("Any", emitter),
        )
        await middleware(_scope(method="POST"), _receiver(b"{}"), _sender(ConcurrentStableList()))
        assert captured[0]["error_msg"] == "HTTP 404"

    async def test_tenant_and_user_resolution(self) -> None:
        """租户取上下文对象优先、其次请求态；用户取边缘身份优先、其次用户上下文。"""
        emitter = _Emitter()
        captured = self._capture()
        middleware = self._middleware(emitter)
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        scope = _scope(
            method="POST",
            state=ConcurrentStableDict(
                {
                    "tenant": tenant,
                    "edge_identity": SimpleNamespace(user_id=7),
                    "trace_id": "t-1",
                    "module_key": "orders",
                }
            ),
        )
        await middleware(scope, _receiver(b"{}"), _sender(ConcurrentStableList()))
        assert (captured[0]["tenant_id"], captured[0]["user_id"]) == ("11", 7)
        assert captured[0]["trace_id"] == "t-1"

        scope = _scope(method="POST", state=ConcurrentStableDict({"tenant_id": 22}))
        token = context_module.set_current_user_id(9)
        try:
            await middleware(scope, _receiver(b"{}"), _sender(ConcurrentStableList()))
        finally:
            context_module.reset_current_user_id(token)
        assert (captured[-1]["tenant_id"], captured[-1]["user_id"]) == ("22", 9)

    async def test_emitter_is_lazily_built_from_app_state(self) -> None:
        """未注入发射器时按应用态的引擎注册表与会话工厂懒建，并缓存复用。"""
        captured = self._capture()
        built = ConcurrentStableList[Any]()
        drained = ConcurrentStableList[Any]()

        class _Built:
            """发射器替身（记录事件）。"""

            def __init__(self, **kwargs: Any) -> None:
                """记录构造入参。

                Args:
                    **kwargs: 构造参数。
                """
                built.add(kwargs)
                self.events = ConcurrentStableList[Any]()

            async def emit(self, event: Any) -> None:
                """记录事件。

                Args:
                    event: 审计事件。
                """
                self.events.add(event)

        async def _drain(target: Any) -> None:
            """记录排空调用。

            Args:
                target: 发射器。
            """
            drained.add(target)

        self.monkeypatch.setattr(audit_module, "AuditEventEmitter", _Built)
        self.monkeypatch.setattr(audit_module, "drain_staged", _drain)

        from bms_core.core.config import Settings

        middleware = OperationAuditMiddleware(
            cast("Any", _Downstream(status=201, consume_body=True)),
            settings=self._settings(),
            app_settings=Settings(),
        )
        app = SimpleNamespace(state=SimpleNamespace(engine_registry=object(), session_factory=object()))
        scope = _scope(app=app, method="POST", headers=_headers(("content-type", "application/json")))
        await middleware(scope, _receiver(b"{}"), _sender(ConcurrentStableList()))
        await middleware(scope, _receiver(b"{}"), _sender(ConcurrentStableList()))
        # 只构造一次，事件都写进同一个发射器
        assert len(built) == 1
        assert len(cast("Any", middleware._emitter).events) == 2
        assert len(drained) == 2
        assert len(captured) == 2

    async def test_drain_runs_even_when_untracked(self) -> None:
        """不跟踪的请求也要排空显式留痕事件（否则暂存事件丢失）。"""
        emitter = _Emitter()
        drained = ConcurrentStableList[Any]()

        async def _drain(target: Any) -> None:
            """记录排空调用。

            Args:
                target: 发射器。
            """
            drained.add(target)

        self.monkeypatch.setattr(audit_module, "drain_staged", _drain)
        middleware = self._middleware(emitter, consume_body=False, enabled=False)
        await middleware(_scope(method="GET"), _receiver(), _sender(ConcurrentStableList()))
        assert drained == ConcurrentStableList([emitter])

    async def test_action_fallback_from_method_and_path(self) -> None:
        """无权限码时按方法动词与路径首段回落动作。"""
        for method, verb in ADD_VERB.items():
            module, action = audit_module._module_of(_scope(method=method, path="/api/v1/sys/users/7"), None)
            assert (module, action) == ("sys", f"sys:{verb}")

    async def test_action_fallback_for_empty_business(self) -> None:
        """权限码业务段为空（`:create`）时按路径回落，不产生空模块。"""
        module, action = audit_module._module_of(_scope(method="POST", path="/api/v1/sys/users"), ":create")
        assert (module, action) == ("sys", "sys:create")

    async def test_action_fallback_for_bare_path(self) -> None:
        """路径取不到业务段时模块回落 `unknown`。"""
        assert audit_module._module_of(_scope(path="/"), None) == ("unknown", "unknown:query")

    async def test_summary_and_client_ip_helpers(self) -> None:
        """路由模板优先、无匹配回落原始路径；来源 IP 取 XFF 首值。"""
        assert audit_module._summary_path(_scope(path="/api/v1/raw", route_path="/api/v1/demo/{id}")) == (
            "/api/v1/demo/{id}"
        )
        assert audit_module._summary_path(_scope(path="/api/v1/raw")) == "/api/v1/raw"
        assert audit_module._client_ip(_scope(headers=_headers(("X-Forwarded-For", "1.1.1.1, 2.2.2.2")))) == "1.1.1.1"
        assert audit_module._client_ip(_scope()) == "9.9.9.9"
        bare = _scope()
        bare["client"] = None
        assert audit_module._client_ip(bare) is None

    async def test_content_length_parsing(self) -> None:
        """Content-Length 缺失 / 非数字按 0 处理。"""
        assert OperationAuditMiddleware._content_length(Headers(headers={"content-length": "12"})) == 12
        assert OperationAuditMiddleware._content_length(Headers(headers={"content-length": "abc"})) == 0
        assert OperationAuditMiddleware._content_length(Headers(headers={})) == 0

    async def test_mask_helpers_return_none_for_empty(self) -> None:
        """空查询串 / 空请求体 / 非法 JSON 都不产生参数串。"""
        assert audit_module._mask_query("") is None
        assert audit_module._mask_query("&&&") is None
        assert audit_module._mask_body("application/json", b"") is None
        assert audit_module._mask_body("application/json", b"{not-json") is None
        assert audit_module._mask_body("text/plain", b"hello") is None
