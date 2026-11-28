"""路由基座与鉴权链（Kiwi 2643）：路由登记挂载、分页排序游标绑定、登录态装配、服务身份依赖、依赖出口。

为什么这层要测：`require_auth` 是全部受保护端点的唯一入口，它把「谁在访问、属于哪个租户、会话是否还有效」
三件事一次装配完。这三点错任何一处，后果分别是：拿别人的身份（网关身份与令牌身份混用）、
跨租户读写（租户接线不做冲突判定）、以及登出后仍能访问（会话标记漏校验）。
另外 `require_auth_or_service` 是「前端与服务共用」的入站面，纯服务身份**不能**误判成登录态，
否则东西向调用会被要求用户会话；而网关代发的服务票据**不能**当服务身份，否则等于对经网关的调用放行。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import APIRouter
from starlette.requests import Request

from bms_core.api import base as base_module
from bms_core.api import deps as deps_module
from bms_core.api.base import (
    API_PREFIX,
    DEFAULT_GATEWAY_SERVICE_IDENTITY,
    DEFAULT_RESPONSES,
    AuthContext,
    BaseRouter,
    RouterRegistry,
    build_api_router,
    cursor_query,
    mount_service_routers,
    page_query,
    register_router,
    require_auth,
    require_auth_or_service,
    require_service,
    router_registry,
    sort_query,
)
from bms_core.core import context as context_module
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import AuthError, ConflictError, ParamError, SessionAuthError
from bms_core.db.tenant import TenantContext
from bms_core.edge.base import EdgeIdentity
from bms_core.oauth.verify import VerifiedToken
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2643)


class _Verifier:
    """令牌校验器替身。"""

    def __init__(self, token: VerifiedToken | None = None, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            token: 返回的声明。
            error: 抛出的异常。
        """
        self.token = token
        self.error = error
        self.audiences = ConcurrentStableList[str]()

    async def verify(self, raw: str, *, audience: str) -> VerifiedToken:
        """记录受众并返回声明。

        Args:
            raw: 令牌。
            audience: 受众。

        Raises:
            Exception: 置位异常时。

        Returns:
            VerifiedToken: 声明。
        """
        del raw
        self.audiences.add(audience)
        if self.error is not None:
            raise self.error
        return self.token if self.token is not None else VerifiedToken(subject="1", service="demo")


class _SessionStore:
    """会话标记存储替身。"""

    def __init__(self, payload: ConcurrentStableDict[str, object] | None = None) -> None:
        """初始化。

        Args:
            payload: `load` 返回值（None 表示会话不存在）。
        """
        self.payload = payload
        self.loads = ConcurrentStableList[tuple[str, str | None]]()

    async def load(self, session_id: str, *, tenant: str | None = None) -> ConcurrentStableDict[str, object] | None:
        """记录并返回载荷。

        Args:
            session_id: 会话 id。
            tenant: 租户编码。

        Returns:
            ConcurrentStableDict[str, object] | None: 载荷。
        """
        self.loads.add((session_id, tenant))
        return self.payload


class _Lookup:
    """租户源替身（按主键取租户）。"""

    def __init__(self, tenant: TenantContext | None = None) -> None:
        """初始化。

        Args:
            tenant: `by_id` 返回值。
        """
        self.tenant = tenant
        self.asked = ConcurrentStableList[str]()

    async def by_id(self, tenant_id: str) -> TenantContext | None:
        """记录并按主键取租户。

        Args:
            tenant_id: 租户主键。

        Returns:
            TenantContext | None: 租户。
        """
        self.asked.add(tenant_id)
        return self.tenant


def _scope(
    *,
    app: object | None = None,
    headers: ConcurrentStableDict[str, str] | None = None,
    state: ConcurrentStableDict[str, object] | None = None,
    method: str = "GET",
    path: str = "/api/v1/demo",
) -> Any:
    """构造请求作用域。

    Args:
        app: `scope["app"]`。
        headers: 请求头映射。
        state: 请求态。
        method: 方法。
        path: 路径。

    Returns:
        Any: 作用域。
    """
    raw: ConcurrentStableList[tuple[bytes, bytes]] = ConcurrentStableList()
    for key, value in (headers if headers is not None else ConcurrentStableDict()).items():
        raw.add((key.lower().encode("latin-1"), str(value).encode("latin-1")))
    return ConcurrentStableDict(
        {
            "type": "http",
            "http_version": "1.1",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("9.9.9.9", 50000),
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "method": method,
            "headers": raw,
            "state": state if state is not None else ConcurrentStableDict(),
            "app": app if app is not None else SimpleNamespace(state=SimpleNamespace()),
        }
    )


def _request(
    *,
    app: object | None = None,
    headers: ConcurrentStableDict[str, str] | None = None,
    state: ConcurrentStableDict[str, object] | None = None,
) -> Request:
    """构造请求对象。

    Args:
        app: 应用替身。
        headers: 请求头。
        state: 请求态。

    Returns:
        Request: 请求。
    """
    return Request(_scope(app=app, headers=headers, state=state))


def _token(**kwargs: Any) -> VerifiedToken:
    """构造令牌声明。

    Args:
        **kwargs: 字段覆盖。

    Returns:
        VerifiedToken: 声明。
    """
    return VerifiedToken(**kwargs)


class TestRouterBase(UnitCase):
    """路由基座：默认错误响应合并、覆盖与描述。"""

    async def test_merges_default_responses(self) -> None:
        """默认合并统一错误响应文档（401 / 403 / 404 / 429 / 500）。"""
        router = BaseRouter(key="demo")
        assert set(router.responses or {}) >= set(DEFAULT_RESPONSES)
        assert router.describe() == "demo（0 条路由）"

    async def test_probe_router_skips_defaults(self) -> None:
        """探针类路由豁免统一响应（置 `default_responses=False` 即不合并）。"""
        router = BaseRouter(key="probe", default_responses=False)
        assert not router.responses

    async def test_custom_responses_override_defaults(self) -> None:
        """自定义响应覆盖同名状态码，其余默认保留。"""
        router = BaseRouter(key="demo", responses={401: {"description": "自定义"}})
        assert cast("Any", router.responses)[401]["description"] == "自定义"
        assert 500 in cast("Any", router.responses)

    async def test_describe_counts_routes(self) -> None:
        """描述带路由条数。"""
        router = BaseRouter(key="demo")

        @router.get("/ping")
        def _ping() -> Any:
            """最小端点。

            Returns:
                Any: 固定载荷。
            """
            return {"ok": True}

        assert router.describe() == "demo（1 条路由）"


class _MountRecorder:
    """父路由替身：只记录 `include_router` 调用（FastAPI 新版对 include 做了惰性包装）。"""

    def __init__(self) -> None:
        """初始化记录表。"""
        self.calls = ConcurrentStableList[tuple[Any, str]]()

    def include_router(self, router: Any, *, prefix: str = "") -> None:
        """记录挂载调用。

        Args:
            router: 被挂载的路由。
            prefix: 挂载前缀。
        """
        self.calls.add((router, prefix))


class TestRouterRegistry(UnitCase):
    """登记表：唯一性、取值、保序、统一挂载。"""

    async def test_register_and_read_back(self) -> None:
        """登记后可按键取值，键与实例均按登记序返回。"""
        registry = RouterRegistry()
        first = BaseRouter(key="a")
        second = BaseRouter(key="b")
        registry.register(first)
        registry.register(second)
        assert registry.get("a") is first
        assert registry.get("missing") is None
        assert registry.keys() == ConcurrentStableList(["a", "b"])
        assert registry.routers() == ConcurrentStableList([first, second])

    async def test_duplicate_key_is_rejected(self) -> None:
        """重复键拒重（不静默覆盖）。"""
        registry = RouterRegistry()
        registry.register(BaseRouter(key="a"))
        with pytest.raises(ConflictError, match="路由重复登记"):
            registry.register(BaseRouter(key="a"))

    async def test_mount_attaches_to_parent(self) -> None:
        """挂载把路由汇入父路由并加统一前缀。"""
        registry = RouterRegistry()
        child = BaseRouter(key="demo")

        @child.get("/ping")
        def _ping() -> Any:
            """最小端点。

            Returns:
                Any: 固定载荷。
            """
            return {"ok": True}

        registry.register(child)
        parent = _MountRecorder()
        registry.mount(cast("Any", parent), prefix=API_PREFIX)
        assert parent.calls == ConcurrentStableList([(child, API_PREFIX)])

    async def test_default_registry_and_build(self) -> None:
        """默认登记表登记后可由聚合路由挂载（同一实例）。"""
        assert router_registry() is router_registry()
        router = BaseRouter(key="zz_default_probe")

        @router.get("/ping")
        def _ping() -> Any:
            """最小端点。

            Returns:
                Any: 固定载荷。
            """
            return {"ok": True}

        register_router(router)
        try:
            parent = build_api_router()
            assert isinstance(parent, APIRouter)
            assert router_registry().get(router.key) is router
        finally:
            cast("Any", router_registry())._routers.delete(router.key)

    async def test_service_routers_are_isolated(self) -> None:
        """服务级挂载用独立登记表：同名键不跨服务冲突。"""
        first = BaseRouter(key="same")
        second = BaseRouter(key="same")
        mount_service_routers(ConcurrentStableList([first]))
        mount_service_routers(ConcurrentStableList([second]))

        duplicated = ConcurrentStableList([BaseRouter(key="x"), BaseRouter(key="x")])
        with pytest.raises(ConflictError):
            mount_service_routers(duplicated)


class TestQueryBuilders(UnitCase):
    """查询契约绑定：正常取值、上限拒绝归一为参数错误、排序转换。"""

    async def test_page_query(self) -> None:
        """页码分页取参数，排序方向转集合类。"""
        query = page_query(page=2, size=50, order_by="status,created_at", order=["asc", "desc"])
        assert (query.page, query.size) == (2, 50)
        assert list(cast("Any", query.order)) == ["asc", "desc"]

        plain = page_query()
        assert (plain.page, plain.size) == (1, 20)

    async def test_page_depth_is_rejected_as_param_error(self) -> None:
        """页码超限深：契约校验失败统一转参数错误（不漏成 500）。"""
        with pytest.raises(ParamError):
            page_query(page=100000, size=200)

    async def test_sort_query(self) -> None:
        """排序契约不校验字段（由下层白名单处理），方向可缺省。"""
        query = sort_query(order_by="created_at")
        assert cast("Any", query.order_by) == "created_at"
        assert query.order is None

    async def test_cursor_query(self) -> None:
        """游标分页取游标与上限；超上限转参数错误。"""
        query = cursor_query(cursor="abc", limit=10)
        assert (cast("Any", query.cursor), query.limit) == ("abc", 10)
        with pytest.raises(ParamError):
            cursor_query(limit=1000)


class TestAuthHelpers(UnitCase):
    """身份组装助手：主体解析、显式租户判定、两条来源组装。"""

    async def test_user_id_parsing(self) -> None:
        """主体解析为内部数字标识：非数字 / 空返回 None，负数与空白可解析。"""
        assert base_module._as_user_id(None) is None
        assert base_module._as_user_id("") is None
        assert base_module._as_user_id("abc") is None
        assert base_module._as_user_id(" 42 ") == 42
        assert base_module._as_user_id("-7") == -7

    async def test_explicit_tenant_detection(self) -> None:
        """显式租户来源：租户头或子域名主机（IP 字面量不算）。"""
        assert base_module._explicit_tenant(_request(headers=ConcurrentStableDict({"X-Tenant-ID": "demo"}))) is True
        assert base_module._explicit_tenant(_request(headers=ConcurrentStableDict({"host": "127.0.0.1"}))) is False
        assert base_module._explicit_tenant(_request()) is False

    async def test_context_from_identity(self) -> None:
        """网关身份组装：无主体即拒、只有用户 id 时补主体、齐全时逐字段落。"""
        with pytest.raises(AuthError, match="缺少可信用户身份"):
            base_module._context_from_identity(EdgeIdentity())

        only_id = base_module._context_from_identity(EdgeIdentity(user_id=7))
        assert (only_id.subject, only_id.user_id, only_id.source) == ("7", 7, "gateway")

        full = base_module._context_from_identity(
            EdgeIdentity(
                subject="sub-1",
                tenant_id="11",
                tenant_code="demo",
                session_id="sess",
                scopes=cast("Any", ConcurrentStableFrozenList(["read"])),
                service_identity="gateway",
            )
        )
        assert (full.subject, full.tenant_id, full.tenant_code, full.session_id) == ("sub-1", "11", "demo", "sess")
        assert full.service_identity == "gateway"

    async def test_context_from_token(self) -> None:
        """本地令牌组装：缺凭证即拒，正常时取主体 / 租户 / 会话 / scope。"""
        verifier = _Verifier(_token(subject="42", tenant_id="11", token_id="jti-1"))
        context = await base_module._context_from_token(
            _request(headers=ConcurrentStableDict({"authorization": "Bearer tok"})), cast("Any", verifier)
        )
        assert (context.subject, context.user_id, context.tenant_id, context.session_id) == ("42", 42, "11", "jti-1")
        assert context.source == "token"

        with pytest.raises(AuthError, match="缺少登录凭证"):
            await base_module._context_from_token(_request(), cast("Any", verifier))
        with pytest.raises(AuthError, match="缺少登录凭证"):
            await base_module._context_from_token(
                _request(headers=ConcurrentStableDict({"authorization": "Basic x"})), cast("Any", verifier)
            )

    async def test_bearer_token_parsing(self) -> None:
        """Bearer 解析大小写不敏感，空白与非 Bearer 返回 None。"""
        assert base_module._bearer_token("Bearer abc") == "abc"
        assert base_module._bearer_token("bearer  abc ") == "abc"
        assert base_module._bearer_token("Bearer   ") is None
        assert base_module._bearer_token("Basic abc") is None
        assert base_module._bearer_token(None) is None

    async def test_gateway_identity_defaults(self) -> None:
        """网关身份标识：配置缺失回落缺省值，配置有值即用。"""
        assert base_module._gateway_service_identity(_request()) == DEFAULT_GATEWAY_SERVICE_IDENTITY
        app = SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(gateway=SimpleNamespace(service_identity="edge")))
        )
        assert base_module._gateway_service_identity(_request(app=app)) == "edge"
        blank = SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(gateway=SimpleNamespace(service_identity="")))
        )
        assert base_module._gateway_service_identity(_request(app=blank)) == DEFAULT_GATEWAY_SERVICE_IDENTITY


class TestRequireAuth(UnitCase):
    """登录态依赖：来源二选一、租户接线四分支、会话校验、上下文写入。"""

    def _app(self, *, tenant_source: object | None = None, device_check: bool = False) -> Any:
        """构造应用替身。

        Args:
            tenant_source: 租户源。
            device_check: 是否开启设备一致性校验。

        Returns:
            Any: 应用替身。
        """
        settings = SimpleNamespace(session=SimpleNamespace(device_check=device_check))
        if tenant_source is None:
            return SimpleNamespace(state=SimpleNamespace(settings=settings))
        return SimpleNamespace(state=SimpleNamespace(settings=settings, tenant_source=tenant_source))

    async def test_gateway_identity_path(self) -> None:
        """网关路径：采信已解析租户，写用户与租户上下文。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        identity = EdgeIdentity(subject="sub-1", user_id=7, tenant_id="11", session_id="sess-1")
        store = _SessionStore(ConcurrentStableDict({"ip": "9.9.9.9"}))
        request = _request(
            app=self._app(),
            state=ConcurrentStableDict({"edge_identity": identity, "tenant": tenant}),
        )
        context = await require_auth(request, cast("Any", _Verifier()), cast("Any", store))
        assert (context.source, context.tenant_code, context.tenant_id) == ("gateway", "demo", "11")
        assert context_module.get_current_user_id() == 7
        assert context_module.get_current_tenant() == "demo"
        assert context_module.current_tenant_id.get() == "11"
        assert store.loads == ConcurrentStableList([("sess-1", "11")])

    async def test_gateway_without_resolved_tenant_passes_through(self) -> None:
        """网关路径但中间件未解析租户（豁免路径）：原样返回，不补租户编码。"""
        identity = EdgeIdentity(subject="sub-1", session_id="sess-1")
        request = _request(app=self._app(), state=ConcurrentStableDict({"edge_identity": identity}))
        context = await require_auth(
            request, cast("Any", _Verifier()), cast("Any", _SessionStore(ConcurrentStableDict()))
        )
        assert context.tenant_code is None

    async def test_gateway_cross_tenant_is_rejected(self) -> None:
        """网关路径令牌租户与已解析租户不一致 → 跨租户拒绝。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        identity = EdgeIdentity(subject="sub-1", tenant_id="22", session_id="sess-1")
        request = _request(app=self._app(), state=ConcurrentStableDict({"edge_identity": identity, "tenant": tenant}))
        with pytest.raises(AuthError, match="跨租户"):
            await require_auth(request, cast("Any", _Verifier()), cast("Any", _SessionStore(ConcurrentStableDict())))

    async def test_token_path_adopts_resolved_tenant(self) -> None:
        """令牌路径且已解析租户主键一致：只补租户编码。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        verifier = _Verifier(_token(subject="42", tenant_id="11", token_id="jti-1"))
        request = _request(
            app=self._app(),
            headers=ConcurrentStableDict({"authorization": "Bearer tok"}),
            state=ConcurrentStableDict({"tenant": tenant}),
        )
        context = await require_auth(request, cast("Any", verifier), cast("Any", _SessionStore(ConcurrentStableDict())))
        assert (context.tenant_code, context.tenant_id) == ("demo", "11")

    async def test_token_path_rejects_explicit_cross_tenant(self) -> None:
        """令牌路径存在显式租户来源且主键不一致 → 跨租户拒绝。"""
        tenant = TenantContext(code="other", db_key="tenant_other", name="另一个", tenant_id=22)
        verifier = _Verifier(_token(subject="42", tenant_id="11", token_id="jti-1"))
        request = _request(
            app=self._app(tenant_source=_Lookup()),
            headers=ConcurrentStableDict({"authorization": "Bearer tok", "X-Tenant-ID": "other"}),
            state=ConcurrentStableDict({"tenant": tenant}),
        )
        with pytest.raises(AuthError, match="跨租户"):
            await require_auth(request, cast("Any", verifier), cast("Any", _SessionStore(ConcurrentStableDict())))

    async def test_token_path_requires_tenant_source(self) -> None:
        """令牌路径需要解析租户主键但租户源未装配 → 认证失败（fail-closed）。"""
        verifier = _Verifier(_token(subject="42", tenant_id="11", token_id="jti-1"))
        request = _request(app=self._app(), headers=ConcurrentStableDict({"authorization": "Bearer tok"}))
        with pytest.raises(AuthError, match="租户源未装配"):
            await require_auth(request, cast("Any", verifier), cast("Any", _SessionStore(ConcurrentStableDict())))

    async def test_token_path_resolves_tenant_by_id(self) -> None:
        """令牌路径无已解析租户：经租户源按主键取回并写请求态与上下文。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        lookup = _Lookup(tenant)
        verifier = _Verifier(_token(subject="42", tenant_id="11", token_id="jti-1"))
        state: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        request = _request(
            app=self._app(tenant_source=lookup),
            headers=ConcurrentStableDict({"authorization": "Bearer tok"}),
            state=state,
        )
        context = await require_auth(request, cast("Any", verifier), cast("Any", _SessionStore(ConcurrentStableDict())))
        assert (context.tenant_code, context.tenant_id) == ("demo", "11")
        assert state["tenant"] is tenant
        assert state["tenant_id"] == "11"
        assert lookup.asked == ConcurrentStableList(["11"])

    async def test_token_without_tenant_id_passes_through(self) -> None:
        """令牌无租户位（全局端点）：不接线，原样返回。"""
        verifier = _Verifier(_token(subject="42", token_id="jti-1"))
        request = _request(app=self._app(), headers=ConcurrentStableDict({"authorization": "Bearer tok"}))
        context = await require_auth(request, cast("Any", verifier), cast("Any", _SessionStore(ConcurrentStableDict())))
        assert context.tenant_id is None


class TestSessionVerification(UnitCase):
    """会话标记：缺失 / 不存在 / 设备不一致三档拒绝与一致放行。"""

    def _context(self, session_id: str | None = "sess-1") -> AuthContext:
        """构造登录态。

        Args:
            session_id: 会话 id。

        Returns:
            AuthContext: 登录态。
        """
        return AuthContext(subject="42", tenant_id="11", session_id=session_id)

    async def test_missing_session_id_is_rejected(self) -> None:
        """凭证无会话标识即拒（会话标记是唯一的登出失效依据）。"""
        with pytest.raises(AuthError, match="缺少会话标识"):
            await base_module._verify_session(_request(), cast("Any", _SessionStore()), self._context(None))

    async def test_missing_session_marker_is_rejected(self) -> None:
        """会话标记不存在（已登出 / 已踢下线）→ 20012。"""
        with pytest.raises(SessionAuthError, match="已失效"):
            await base_module._verify_session(_request(), cast("Any", _SessionStore(None)), self._context())

    async def test_device_check_disabled_by_default(self) -> None:
        """未开启设备校验时不比对 IP / UA。"""
        store = _SessionStore(ConcurrentStableDict({"ip": "1.1.1.1", "ua": "other"}))
        await base_module._verify_session(_request(), cast("Any", store), self._context())

    async def test_device_mismatch_is_rejected(self) -> None:
        """开启设备校验：IP 不一致或 UA 不一致即拒。"""
        app = SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(session=SimpleNamespace(device_check=True)))
        )
        token = context_module.set_current_client_ip("9.9.9.9")
        try:
            with pytest.raises(SessionAuthError, match="设备或地址不一致"):
                await base_module._verify_session(
                    _request(app=app),
                    cast("Any", _SessionStore(ConcurrentStableDict({"ip": "1.1.1.1"}))),
                    self._context(),
                )
            with pytest.raises(SessionAuthError, match="设备或地址不一致"):
                await base_module._verify_session(
                    _request(app=app, headers=ConcurrentStableDict({"user-agent": "curl"})),
                    cast("Any", _SessionStore(ConcurrentStableDict({"ua": "browser"}))),
                    self._context(),
                )
            await base_module._verify_session(
                _request(app=app, headers=ConcurrentStableDict({"user-agent": "curl"})),
                cast("Any", _SessionStore(ConcurrentStableDict({"ip": "9.9.9.9", "ua": "curl"}))),
                self._context(),
            )
        finally:
            context_module.reset_current_client_ip(token)

    async def test_device_matches_skips_absent_sides(self) -> None:
        """任一侧缺失（存储值空 / 当前值空）即不判。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        assert base_module._device_matches(_request(), payload) is True
        payload.set("ip", "")
        payload.set("ua", "")
        assert base_module._device_matches(_request(), payload) is True


class TestRequireService(UnitCase):
    """服务身份依赖：受众、白名单、缺失凭证。"""

    async def test_requires_token(self) -> None:
        """无 Bearer 即拒（不进校验器）。"""
        verifier = _Verifier()
        with pytest.raises(AuthError, match="缺少服务身份凭证"):
            await require_service("platform")(cast("Any", verifier), authorization=None)
        assert not len(verifier.audiences)

    async def test_rejects_service_outside_whitelist(self) -> None:
        """签发方不在允许清单即拒。"""
        verifier = _Verifier(_token(subject="demo", service="demo"))
        with pytest.raises(AuthError, match="不在允许清单"):
            await require_service("platform")(cast("Any", verifier), authorization="Bearer t")

    async def test_allows_listed_service(self) -> None:
        """白名单内放行；空清单不限定。"""
        verifier = _Verifier(_token(subject="platform", service="platform"))
        verified = await require_service("platform")(cast("Any", verifier), authorization="Bearer t")
        assert verified.service == "platform"
        assert await require_service()(cast("Any", verifier), authorization="Bearer t") is not None

    async def test_uses_service_audience(self) -> None:
        """按服务受众校验（不是 API 受众）。"""
        verifier = _Verifier(_token(subject="platform", service="platform"))
        await require_service("platform")(cast("Any", verifier), authorization="Bearer t")
        assert verifier.audiences == ConcurrentStableList(["service"])


class TestServiceContext(UnitCase):
    """东西向服务身份：两条来源与两类排除。"""

    async def test_no_token_returns_none(self) -> None:
        """无 Token 即 None（由调用方回落登录态）。"""
        assert await base_module._context_from_service(_request(), cast("Any", _Verifier())) is None

    async def test_invalid_token_returns_none(self) -> None:
        """校验失败吞并为 None（不把 401 冒泡成服务分支）。"""
        verifier = _Verifier(error=AuthError("bad"))
        assert (
            await base_module._context_from_service(
                _request(headers=ConcurrentStableDict({"authorization": "Bearer t"})), cast("Any", verifier)
            )
            is None
        )

    async def test_gateway_ticket_returns_none(self) -> None:
        """网关代发票据不作为服务身份（否则经网关的调用全部放开）。"""
        verifier = _Verifier(_token(subject="gateway", service="gateway"))
        assert (
            await base_module._context_from_service(
                _request(headers=ConcurrentStableDict({"authorization": "Bearer t"})), cast("Any", verifier)
            )
            is None
        )

    async def test_blank_service_returns_none(self) -> None:
        """令牌无服务标识即 None。"""
        verifier = _Verifier(_token(subject="x", service=""))
        assert (
            await base_module._context_from_service(
                _request(headers=ConcurrentStableDict({"authorization": "Bearer t"})), cast("Any", verifier)
            )
            is None
        )

    async def test_service_context_from_token(self) -> None:
        """纯服务票据组装为服务上下文（不写用户与租户上下文）。"""
        verifier = _Verifier(_token(subject="platform", service="platform", tenant_id="11"))
        context = await base_module._context_from_service(
            _request(headers=ConcurrentStableDict({"authorization": "Bearer t"})), cast("Any", verifier)
        )
        assert context is not None
        assert (context.subject, context.source, context.service_identity) == ("platform", "service", "platform")

    async def test_identity_branches(self) -> None:
        """边缘身份：带用户主体 / 网关身份 / 无服务标识都回落登录态。"""
        assert base_module._context_from_service_identity(EdgeIdentity(subject="u"), "gateway") is None
        assert base_module._context_from_service_identity(EdgeIdentity(user_id=7), "gateway") is None
        assert base_module._context_from_service_identity(EdgeIdentity(service_identity="gateway"), "gateway") is None
        assert base_module._context_from_service_identity(EdgeIdentity(), "gateway") is None
        context = base_module._context_from_service_identity(
            EdgeIdentity(service_identity="platform", tenant_id="11"), "gateway"
        )
        assert context is not None
        assert (context.source, context.service_identity) == ("service", "platform")


class TestRequireAuthOrService(UnitCase):
    """双模鉴权：纯服务身份走服务分支，其余回落登录态。"""

    async def test_service_identity_branch(self) -> None:
        """边缘身份为纯服务身份：直接返回服务上下文，不做会话校验。"""
        identity = EdgeIdentity(service_identity="platform")
        store = _SessionStore(None)
        request = _request(
            app=SimpleNamespace(state=SimpleNamespace()),
            state=ConcurrentStableDict({"edge_identity": identity}),
        )
        context = await require_auth_or_service(request, cast("Any", _Verifier()), cast("Any", store))
        assert (context.source, context.service_identity) == ("service", "platform")
        assert not len(store.loads)

    async def test_service_token_branch_without_identity(self) -> None:
        """无边缘身份时按 Authorization 服务 JWT 验签进入服务分支。"""
        verifier = _Verifier(_token(subject="platform", service="platform"))
        request = _request(
            app=SimpleNamespace(state=SimpleNamespace()),
            headers=ConcurrentStableDict({"authorization": "Bearer t"}),
        )
        context = await require_auth_or_service(request, cast("Any", verifier), cast("Any", _SessionStore(None)))
        assert context.source == "service"

    async def test_user_identity_falls_back_to_login_path(self) -> None:
        """带用户主体（网关已过鉴权）回落登录态：走租户接线与会话校验。"""
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        identity = EdgeIdentity(subject="sub-1", user_id=7, tenant_id="11", session_id="sess-1")
        store = _SessionStore(ConcurrentStableDict())
        request = _request(
            app=SimpleNamespace(state=SimpleNamespace(settings=SimpleNamespace(session=None))),
            state=ConcurrentStableDict({"edge_identity": identity, "tenant": tenant}),
        )
        context = await require_auth_or_service(request, cast("Any", _Verifier()), cast("Any", store))
        assert context.source == "gateway"
        assert store.loads == ConcurrentStableList([("sess-1", "11")])

    async def test_missing_credentials_are_rejected(self) -> None:
        """既无身份也无凭证即拒（不引入免登录面）。"""
        request = _request(app=SimpleNamespace(state=SimpleNamespace()))
        with pytest.raises(AuthError):
            await require_auth_or_service(request, cast("Any", _Verifier()), cast("Any", _SessionStore(None)))


class TestDepsFactories(UnitCase):
    """请求级依赖出口与租户取值助手。"""

    async def test_dict_query_service(self) -> None:
        """字典查询服务按请求组装（数据源经统一出口取得）。"""
        source = object()
        self.monkeypatch.setattr(deps_module, "get_data_source", lambda request: source)
        service = deps_module.get_dict_query_service(_request())
        assert service is not None

    async def test_config_service(self) -> None:
        """系统参数服务取引擎注册表与配置缓存域。"""
        engines = object()
        region = object()
        self.monkeypatch.setattr(deps_module, "get_config_cache_region", lambda request: region)
        app = SimpleNamespace(state=SimpleNamespace(engine_registry=engines))
        service = deps_module.get_config_service(_request(app=app))
        assert service is not None

    async def test_state_passthroughs(self) -> None:
        """四个状态槽位原样透出（装配期写入的实例）。"""
        health = object()
        membership = object()
        source = object()
        app = SimpleNamespace(
            state=SimpleNamespace(primary_health=health, tenant_membership=membership, tenant_source=source)
        )
        request = _request(app=app)
        assert deps_module.get_primary_health(request) is health
        assert deps_module.get_tenant_membership_store(request) is membership
        assert deps_module.get_tenant_source(request) is source

    async def test_tenant_helpers(self) -> None:
        """租户编码 / 主键取值助手：无上下文、无主键都返回 None。"""
        assert deps_module.current_code_of(None) is None
        assert deps_module.current_tenant_id_of(None) is None
        assert deps_module.current_tenant_id_of(TenantContext(code="a", db_key="b", name="c")) is None
        tenant = TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=11)
        assert deps_module.current_code_of(tenant) == "demo"
        assert deps_module.current_tenant_id_of(tenant) == "11"

    async def test_reexports_are_complete(self) -> None:
        """`__all__` 里每个名字都能在模块上取到（重导出不漏）。"""
        missing = ConcurrentStableList(name for name in deps_module.__all__ if not hasattr(deps_module, name))
        assert missing == ConcurrentStableList()
