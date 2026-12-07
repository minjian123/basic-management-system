"""api 层中间件：入站链路 id（`X-Trace-Id`）、边缘请求净化、租户解析与请求日志（访问 / 慢请求 / 探针排除）。

- `TraceIdMiddleware`：纯 ASGI 中间件——读入站 `X-Trace-Id`（缺失回退当前 request_id，再缺失生成 32 位 hex）、
  写入 `core/context.py` 的 `current_trace_id`（日志体系与审计统一取值），并回写响应头；请求结束复位。
- `EdgeGuardMiddleware`：纯 ASGI 中间件——边缘请求净化与信任边界：无条件剥除客户端伪造身份头；
  信任时按契约回写网关验证过的身份、置请求态 `edge_identity` 与 `current_user_id`；
  `[edge].require_gateway_identity` 开且非豁免路径缺失可信身份时就地拒绝（网关旁路，直接 401）；
  装配次序先于租户解析，使信任模式下租户身份只采信网关注入值。见 `bms_core/edge/`。
- `TenantMiddleware`：纯 ASGI 中间件——全局租户解析（子域名 → `X-Tenant-ID`（code / id）→ token 租户位），
  写请求态 `tenant` 与租户上下文变量；豁免路径放行；未知 / 停用租户就地转统一错误响应（不进入下游）。
- `RequestLoggingMiddleware`：纯 ASGI 中间件——每请求生成 `request_id`（uuid4 hex）并解析 `client_ip` 写入上下文；
  请求结束输出单行访问日志（普通 INFO `request`，超 `slow_request_ms` 整行 WARNING `slow_request`）；
  探针（`/healthz`、`/readyz`）与文档路径（`/docs`、`/redoc`、`/openapi.json`）排除，任何级别不记。
  **按业务域标注**（07C `04_03`）：访问日志与请求指标统一注入 `domain_key` / `unit_key`（域段经
  `collaboration/domain_scope.py::domain_of_path` 派生，单元取本实例 `[app].unit`）；归属不明的 API 请求
  记 `domain=unknown` 并单独告警（不丢样本、可按域过滤告警）。

口径：
- **必须为纯 ASGI 中间件**（不经 `BaseHTTPMiddleware`）：后者把下游应用放在独立任务中执行，
  中间件内设置的上下文变量传不到接口内（与 02-3-5「同步生成器依赖经线程池执行导致上下文丢失」同类问题）。
- `client_ip` 取 `X-Forwarded-For` 首值（兼容 nginx 反代）、兜底连接地址；仅日志展示，不作安全判定。
- 未捕获异常由全局异常处理器记 ERROR（含堆栈），本中间件照常记录 `status=500` 访问行。
"""

import time
import uuid
from abc import ABC, abstractmethod
from contextlib import suppress
from contextvars import Token
from typing import cast

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from bms_core.api.base import API_PREFIX
from bms_core.api.errors import build_error_response
from bms_core.collaboration.domain_scope import UNKNOWN_DOMAIN, domain_of_path
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import (
    get_current_request_id,
    reset_current_app,
    reset_current_client_ip,
    reset_current_request_id,
    reset_current_tenant,
    reset_current_tenant_id,
    reset_current_trace_id,
    reset_current_user_id,
    reset_read_only,
    reset_tenant_context,
    set_current_app,
    set_current_client_ip,
    set_current_request_id,
    set_current_tenant,
    set_current_tenant_id,
    set_current_trace_id,
    set_current_user_id,
    set_read_only,
    set_tenant_context,
)
from bms_core.core.exceptions import AuthError, BizError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseFrameworkObject
from bms_core.db.routing import is_read_method
from bms_core.db.tenant import (
    DEFAULT_DEFERRED_PATHS,
    DEFAULT_EXEMPT_PATHS,
    is_exempt_path,
    resolve_request_tenant,
)
from bms_core.edge.base import BaseEdgeTrust, EdgeIdentity
from bms_core.edge.headers import (
    DEFAULT_EDGE_EXEMPT_PATHS,
    GATEWAY_IDENTITY_HEADER,
    SERVICE_IDENTITY_HEADER,
    SESSION_ID_HEADER,
    TENANT_ID_HEADER,
    USER_ID_HEADER,
    USER_SCOPES_HEADER,
    USER_SUBJECT_HEADER,
)
from bms_core.edge.null import NullEdgeTrust
from bms_core.metrics.base import BaseMetrics
from bms_core.tenant.guard import readonly_route_allowed
from bms_core.tracing.base import TRACE_ID_HEADER, new_trace_id, otel_trace_id

__all__ = [
    "BaseMiddleware",
    "EdgeGuardMiddleware",
    "ReadOnlyMiddleware",
    "RequestLoggingMiddleware",
    "TenantMiddleware",
    "TraceIdMiddleware",
]

_EXCLUDED_PATHS = frozenset({"/healthz", "/readyz", "/metrics", "/docs", "/redoc", "/openapi.json"})

_LOGGER = get_logger("bms.tenant_middleware")


class BaseMiddleware(BaseFrameworkObject, ABC):
    """入站链路中间件基类（API 域能力域基类）：纯 ASGI 中间件的公共约定。

    公共段：`async __call__(scope, receive, send)`（ASGI 三参调用约定，5 个入站中间件一致）；
    各中间件自带的 `__init__(app, ...)` 依赖注入参数各异，**不列入**公共段（非 HTTP 作用域一律直通）。
    """

    @abstractmethod
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 连接作用域。
            receive: ASGI 接收通道。
            send: ASGI 发送通道。
        """


class AppContextMiddleware(BaseMiddleware):
    """当前应用绑定中间件（纯 ASGI）：把本应用实例写入请求上下文。

    多服务同进程装配（全系统装配 / 用例自建应用壳）时插件注册表是进程级的，`resolve_plugin`
    会拿到**最后装配**那家应用的工厂与实例（工厂闭包里的 `self._app` 指向别家应用，读
    `engine_registry` / `locale_registry` 等槽位直接 `AttributeError`）。本中间件让请求期解析
    知道「我是哪个应用」，从而优先取本应用已装配实例。
    """

    def __init__(self, app: ASGIApp, bound_app: object) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
            bound_app: 本中间件所属应用实例（请求期写入上下文）。
        """
        self.app = app
        self._bound_app = bound_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        token = set_current_app(self._bound_app)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_app(token)


class TraceIdMiddleware(BaseMiddleware):
    """入站链路 id 中间件（纯 ASGI）：读请求头 → 缺省生成 → 上下文 → 回写响应头。"""

    def __init__(self, app: ASGIApp) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        inbound = Headers(scope=scope).get(TRACE_ID_HEADER)
        trace_id = otel_trace_id() or inbound or get_current_request_id() or new_trace_id()
        scope.setdefault("state", {})["trace_id"] = trace_id
        token = set_current_trace_id(trace_id)

        async def _send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[TRACE_ID_HEADER] = trace_id
            await send(message)

        try:
            await self.app(scope, receive, _send_with_trace_id)
        finally:
            reset_current_trace_id(token)


class TenantMiddleware(BaseMiddleware):
    """租户解析全局中间件（纯 ASGI）：解析链 → 请求态与租户上下文；未知 / 停用租户就地拒绝。

    - 来源次序（首个命中即止）：子域名（按注册表 `domain` 查）→ `X-Tenant-ID`（字母开头按 `code`、纯数字按 `id` 查）
      → token 租户位（请求态，认证阶段写入）；内部服务调用统一传 id，外部门户 / 网关传 code；
    - 来源形态先于取数（06_04）：IP 字面量（IPv4 / IPv6）与 `localhost` 主机名、形态非法的域名 /
      编码一律视为未命中，不送入租户源（避免脏值派生非法库名或冒泡 5xx）；
    - 豁免路径（`[tenant].exempt_paths`，精确匹配）不解析、不设置上下文；
    - 无来源按 `[tenant].allow_demo_fallback` 回落演示租户（dev/test）或拒绝（prod）；
    - 解析失败（`BizError`）就地返回统一错误响应，不进入下游。
    """

    def __init__(self, app: ASGIApp) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state: dict[str, object] = scope.setdefault("state", {})  # bare-collections:allow（Starlette scope state）
        app = scope.get("app")
        app_state = getattr(app, "state", None)
        settings = getattr(app_state, "settings", None)
        source = getattr(app_state, "tenant_source", None)
        headers = Headers(scope=scope)
        path = str(scope.get("path", ""))
        # 管理面只读放行（任务 04_03 §4.11）：方法 + 白名单前缀 + 服务键三条件，缺一即按原口径拒。
        readonly = readonly_route_allowed(
            service_key=_service_key(app_state),
            method=str(scope.get("method", "")),
            path=path,
            routes=settings.tenant_guard.readonly_routes if settings is not None else ConcurrentStableList(),
        )
        try:
            tenant = await resolve_request_tenant(
                path=path,
                host=headers.get("host"),
                header=headers.get("X-Tenant-ID"),
                token_tenant_id=cast("str | None", state.get("tenant_id")),
                source=source,
                exempt_paths=settings.tenant.exempt_paths if settings is not None else DEFAULT_EXEMPT_PATHS,
                deferred_paths=settings.tenant.deferred_paths if settings is not None else DEFAULT_DEFERRED_PATHS,
                allow_demo_fallback=settings.tenant.allow_demo_fallback if settings is not None else True,
                readonly=readonly,
            )
        except BizError as exc:
            response = await build_error_response(scope, exc)
            await response(scope, receive, send)
            return

        if readonly and tenant is not None and tenant.status != "active":
            # 只读窗口留痕：事后可核对「谁在停用 / 注销窗口里看了什么」（不写操作审计，与普通 GET 同口径）
            _LOGGER.info(
                "tenant_readonly_access",
                tenant=tenant.code,
                status=tenant.status,
                path=path,
                method=str(scope.get("method", "")),
            )
        state["tenant"] = tenant
        tenant_token = set_tenant_context(tenant)
        code_token = set_current_tenant(tenant.code if tenant else None)
        tenant_id_token = set_current_tenant_id(
            str(tenant.tenant_id) if tenant is not None and tenant.tenant_id is not None else None
        )
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_tenant_id(tenant_id_token)
            reset_current_tenant(code_token)
            reset_tenant_context(tenant_token)


def _service_key(app_state: object) -> str | None:
    """取当前服务键（只读白名单按服务归属判定）。

    Args:
        app_state: 应用态（`app.state`）。

    Returns:
        str | None: 服务键；未装配返回 None（此时只认条目里的服务键无法匹配，等于不放行）。
    """
    identity = getattr(app_state, "service_identity", None)
    name = getattr(identity, "name", None)
    return name if isinstance(name, str) else None


class ReadOnlyMiddleware(BaseMiddleware):
    """只读标记中间件（纯 ASGI）：按 HTTP 方法设置 `read_only` 上下文（GET/HEAD/OPTIONS 只读）。

    路由显式覆盖：只读数据集 / 强制从库接口声明 `Depends(get_read_db)`，写 / 事务声明
    `Depends(get_write_db)` 或 `Depends(get_uow)`。
    """

    def __init__(self, app: ASGIApp) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        token = set_read_only(is_read_method(scope.get("method")))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_read_only(token)


class RequestLoggingMiddleware(BaseMiddleware):
    """请求日志中间件（纯 ASGI）：request_id / client_ip 上下文 + 单行访问日志（慢请求升 WARNING）。"""

    def __init__(self, app: ASGIApp, slow_request_ms: int = 1000) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
            slow_request_ms: 慢请求阈值（毫秒，取自 `[log].slow_request_ms`）。
        """
        self.app = app
        self.slow_request_ms = slow_request_ms

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        request_token: Token[str | None] = set_current_request_id(request_id)
        client_token: Token[str | None] = set_current_client_ip(_client_ip(scope))
        scope.setdefault("state", {})["request_id"] = request_id
        start = time.perf_counter()
        status_code = 0

        async def _send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, _send_with_status)
        except Exception:
            status_code = 500
            raise
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            self._log_request(scope, status_code, duration_ms)
            with suppress(Exception):  # 指标写入绝不干扰请求收尾
                await self._record_metrics(scope, status_code, duration_ms / 1000)
            reset_current_client_ip(client_token)
            reset_current_request_id(request_token)

    async def _record_metrics(self, scope: Scope, status_code: int, duration_s: float) -> None:
        """记录请求指标：`bms_request_total`（counter）+ `bms_request_duration_seconds`（histogram）。

        `route` 取匹配路由的模板路径（避免 id 类高基数），未匹配回退原始 path；排除清单内不记。
        """
        metrics = getattr(getattr(scope.get("app"), "state", None), "metrics", None)
        if not isinstance(metrics, BaseMetrics):
            return
        route = scope.get("route")
        path = str(getattr(route, "path", "") or scope.get("path", ""))
        if path in _EXCLUDED_PATHS:
            return
        method = str(scope.get("method", ""))
        base = {"method": method, "route": path, "domain": _request_domain(scope), "unit": _request_unit(scope)}
        await metrics.counter("bms_request_total", labels={**base, "status": str(status_code)})
        await metrics.histogram("bms_request_duration_seconds", value=duration_s, labels=base)

    def _log_request(self, scope: Scope, status_code: int, duration_ms: float) -> None:
        """输出单行访问日志（排除清单内不记；超阈值升 WARNING）。

        链路 id 从请求态读取（`TraceIdMiddleware` 已复位上下文，请求态不受复位影响）。
        """
        path = str(scope.get("path", ""))
        if path in _EXCLUDED_PATHS:
            return
        logger = get_logger("app.request")
        domain_key = _request_domain(scope)
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "method": scope.get("method", ""),
                "path": path,
                "status": status_code,
                "duration_ms": duration_ms,
                "domain_key": domain_key,
                "unit_key": _request_unit(scope),
            }
        )
        state = ConcurrentStableDict(scope.get("state", {}))
        if trace_id := state.get("trace_id"):
            fields.set("trace_id", trace_id)
        if duration_ms >= self.slow_request_ms:
            logger.warning("slow_request", **fields)
        else:
            logger.info("request", **fields)
        if domain_key == UNKNOWN_DOMAIN and path.startswith(f"{API_PREFIX}/"):
            # 归属不明的 API 请求：不丢样本，单独一条告警（指标侧按 domain=unknown 过滤告警）
            logger.warning("request_domain_unknown", **fields)


class EdgeGuardMiddleware(BaseMiddleware):
    """边缘请求净化与信任边界中间件（纯 ASGI，先于租户解析）。

    - **无条件剥除**客户端伪造身份头（`STRIPPED_HEADERS`：用户 / 租户 / scope / 服务身份 / 网关标记）；
    - **信任**（`app.state.edge` 判定通过）时按 `EdgeIdentity` 回写规范身份头（含租户头），
      置请求态 `edge_identity` / `edge_trusted` 与 `current_user_id` 上下文；
    - **旁路防护**：`[edge].require_gateway_identity` 开且非豁免路径缺失可信身份 → 就地 401（不进入下游）；
    - **租户身份**：信任模式（旁路开关开）下剥离客户端 `X-Tenant-ID`，只采信网关注入的租户头；
      未开启时保持既有「客户端自选租户」行为不回归；
    - 未装配（`settings` / 信任插件缺失）按「未启用 + 不信任」处理：仍剥伪造头、不拒绝。
    """

    def __init__(self, app: ASGIApp) -> None:
        """初始化中间件。

        Args:
            app: 下游 ASGI 应用。
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """处理请求（非 HTTP 作用域直通）。

        Args:
            scope: ASGI 作用域。
            receive: 接收通道。
            send: 发送通道。
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state: dict[str, object] = scope.setdefault("state", {})  # bare-collections:allow（Starlette scope state）
        app_state = getattr(scope.get("app"), "state", None)
        settings = getattr(app_state, "settings", None)
        edge_settings = getattr(settings, "edge", None)
        trust: BaseEdgeTrust = getattr(app_state, "edge", None) or NullEdgeTrust()
        enforced = bool(getattr(edge_settings, "require_gateway_identity", False))
        exempt_paths = (
            edge_settings.exempt_paths
            if edge_settings is not None and getattr(edge_settings, "exempt_paths", None)
            else DEFAULT_EDGE_EXEMPT_PATHS
        )
        exempt = is_exempt_path(str(scope.get("path", "")), exempt_paths)

        decision = trust.evaluate(_raw_headers(scope))
        trusted = decision.allowed and decision.identity is not None
        if enforced and not exempt and not trusted:
            response = await build_error_response(scope, AuthError("未携带网关可信身份（网关旁路或未认证）"))
            await response(scope, receive, send)
            return

        identity = decision.identity if trusted else None
        drops = ConcurrentStableSet(
            {
                GATEWAY_IDENTITY_HEADER.lower(),
                USER_ID_HEADER.lower(),
                USER_SUBJECT_HEADER.lower(),
                USER_SCOPES_HEADER.lower(),
                SERVICE_IDENTITY_HEADER.lower(),
                SESSION_ID_HEADER.lower(),
            }
        )
        if enforced or trusted:
            drops.add(TENANT_ID_HEADER.lower())
        _rewrite_headers(scope, drops=drops, sets=_identity_headers(identity))

        state["edge_identity"] = identity
        state["edge_trusted"] = trusted
        state["tenant_id"] = identity.tenant_id if identity is not None else None
        user_token = set_current_user_id(identity.user_id if identity is not None else None)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_user_id(user_token)


def _raw_headers(scope: Scope) -> ConcurrentStableDict[str, str]:
    """把 ASGI 原始头转为映射（值按 latin-1 解码，HTTP 头为 ascii 兼容）。"""
    return ConcurrentStableDict(
        {key.decode("latin-1"): value.decode("latin-1") for key, value in scope.get("headers", [])}
    )


def _identity_headers(identity: EdgeIdentity | None) -> ConcurrentStableDict[str, str]:
    """按可信身份生成规范身份头（缺失项不注入）。"""
    if identity is None:
        return ConcurrentStableDict()
    headers: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    if identity.user_id is not None:
        headers.set(USER_ID_HEADER, str(identity.user_id))
    if identity.subject:
        headers.set(USER_SUBJECT_HEADER, identity.subject)
    if identity.tenant_code:
        headers.set(TENANT_ID_HEADER, identity.tenant_code)
    if identity.scopes:
        headers.set(USER_SCOPES_HEADER, ",".join(identity.scopes))
    if identity.service_identity:
        headers.set(SERVICE_IDENTITY_HEADER, identity.service_identity)
    if identity.session_id:
        headers.set(SESSION_ID_HEADER, identity.session_id)
    return headers


def _rewrite_headers(scope: Scope, *, drops: ConcurrentStableSet[str], sets: ConcurrentStableDict[str, str]) -> None:
    """重建请求头：按小写名剥除 `drops`，再追加 `sets`（规范身份头）。"""
    kept = [(key, value) for key, value in scope.get("headers", []) if key.decode("latin-1").lower() not in drops]
    kept.extend((name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in sets.items())
    scope["headers"] = kept


def _request_domain(scope: Scope) -> str:
    """请求的业务域标签（内部接口路径的域段，判不出时回退路由模板；归属不明回落 `unknown`）。

    **优先取原始请求路径**：路由模板相对挂载点（如 msg 的 `/msg/consume`），不含
    `/api/v1` 前缀，直接拿模板判域会把整类产品的请求全打成 `unknown`；原始路径是内部
    接口形态的唯一稳定来源。非 API 形态的路径（静态资源等）交给模板兜底。

    Args:
        scope: ASGI 作用域。

    Returns:
        str: 业务域标识或 `unknown`。
    """
    path = str(scope.get("path", ""))
    domain = domain_of_path(path) if path.startswith(f"{API_PREFIX}/") else UNKNOWN_DOMAIN
    if domain != UNKNOWN_DOMAIN:
        return domain
    route = scope.get("route")
    return domain_of_path(str(getattr(route, "path", "") or path))


def _request_unit(scope: Scope) -> str:
    """请求的部署单元标签（本实例 `[app].unit`，缺省回落服务标识）。

    Args:
        scope: ASGI 作用域。

    Returns:
        str: 部署单元标识；配置不可读时回落 `unknown`。
    """
    settings = getattr(getattr(scope.get("app"), "state", None), "settings", None)
    app_settings = getattr(settings, "app", None)
    unit = str(getattr(app_settings, "unit", "") or getattr(app_settings, "service", "") or "")
    return unit or UNKNOWN_DOMAIN


def _client_ip(scope: Scope) -> str | None:
    """解析来源 IP（`X-Forwarded-For` 首值 → 连接地址）。"""
    forwarded = Headers(scope=scope).get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    client = scope.get("client")
    return str(client[0]) if client else None
