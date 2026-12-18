"""局部组件测试应用壳与共享装卸助手（基类继承统一入口，用例按需调用）。

系统档用例访问全局宿主真实 HTTP；需要在进程内直调端点或 monkeypatch 模块内桥接的白盒 /
局部组件用例，经 `LocalComponentAppMixin` 继承获得统一的最小局部应用壳，不各自拼装配逻辑。
"""

from __future__ import annotations

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false
from typing import Any, cast

__all__ = (
    "LocalComponentAppMixin",
    "build_local_component_app",
    "ensure_local_component_plugins",
    "openapi_paths_of",
    "read_captcha_code",
)

_plugin_owner: Any = None
"""直调服务用例专用插件注册表归属占位应用（进程级；不承载请求）。"""

_plugin_resources: Any = None
"""占位归属应用随附的资源登记表（`register_platform_plugins` 契约入参）。"""


def ensure_local_component_plugins() -> None:
    """为直调服务 / 作业用例登记生产同款插件集合（worker 进程无应用装配时兜底）。

    使用进程级占位应用绑定插件工厂，不构造请求应用壳；真实局部组件应用后续调用
    `register_platform_plugins` 时会按归属检查重置并重新绑定到当前应用，互不串用。
    """
    global _plugin_owner, _plugin_resources
    from types import SimpleNamespace

    from bms_core.core.assembly import register_platform_plugins
    from bms_core.core.config import get_settings
    from bms_core.core.resources import ResourceManager

    if _plugin_owner is None:
        _plugin_owner = SimpleNamespace(state=SimpleNamespace(resources=ResourceManager()))
        _plugin_resources = _plugin_owner.state.resources
    register_platform_plugins(get_settings(), _plugin_owner, _plugin_resources)


def read_captcha_code(captcha_id: str) -> str:
    """读取共享真实 Redis 中验证码挑战的校验码（系统档 HTTP 测试读回真实出题记录）。

    Args:
        captcha_id: 挑战编号（`/captcha/challenges` 响应返回值）。

    Returns:
        str: 挑战校验码。

    Raises:
        RuntimeError: 记录不存在或格式非法。
    """
    import json

    import redis

    from bms_core.captcha.base import build_captcha_key
    from bms_core.core.keyspace import key_prefix_scope
    from tests_support import test_system_host as host
    from tests_support.system_manifest import read_manifest

    manifest = read_manifest()
    redis_url, db, prefix = host._redis_settings(manifest.run_id)
    with key_prefix_scope(prefix):
        captcha_key = build_captcha_key(captcha_id)
    client = redis.Redis.from_url(
        redis_url, db=db, decode_responses=True, socket_timeout=3.0, socket_connect_timeout=3.0
    )
    try:
        raw = client.get(captcha_key)
    finally:
        client.close()
    if not raw:
        raise RuntimeError(f"验证码挑战不存在：{captcha_id}")
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"验证码挑战记录非法：{captcha_id}") from exc
    code = record.get("code") if isinstance(record, dict) else None
    if not isinstance(code, str) or not code:
        raise RuntimeError(f"验证码挑战缺少校验码：{captcha_id}")
    return code


def _install_local_database_env(monkeypatch: Any, service_key: str) -> None:
    """把局部组件用例的库连接串对齐生产同构测试库拓扑（单一平台库 / 每租户库 / 归档库）。

    Args:
        monkeypatch: pytest `monkeypatch` 夹具（环境变量随用例结束还原）。
        service_key: 当前用例的服务标识（写入 `[app].service`）。
    """
    from sqlalchemy.engine import make_url

    from ops.test_db import SYSTEM_DB_PREFIX, SYSTEM_PLATFORM_DATABASE
    from tests_support.system_init import database_url

    platform_url = database_url("platform")
    base_url = make_url(platform_url)
    monkeypatch.setenv("BMS_DATABASE__PLATFORM__URL", platform_url)
    monkeypatch.setenv("BMS_DATABASE__TENANTS__URL", database_url("tenant", "demo"))
    monkeypatch.setenv(
        "BMS_DATABASE__PLATFORM__URL_TEMPLATE",
        base_url.set(database=SYSTEM_PLATFORM_DATABASE).render_as_string(hide_password=False),
    )
    monkeypatch.setenv(
        "BMS_DATABASE__TENANTS__URL_TEMPLATE",
        base_url.set(database=f"{SYSTEM_DB_PREFIX}_tenant_{{tenant}}").render_as_string(hide_password=False),
    )
    monkeypatch.setenv("BMS_DATABASE__ARCHIVE__URL", database_url("archive"))
    monkeypatch.setenv("BMS_APP__SERVICE", service_key)
    from bms_core.core.config import get_settings

    get_settings.cache_clear()


def build_local_component_app(*, service_key: str = "platform") -> Any:
    """构造白盒组件用例的局部请求应用壳（不启动服务宿主 / 不装配整套系统）。

    供直调端点函数且需要 `request.app.state.settings / engine_registry / session_factory /
    tenant_source` 的局部组件用例使用：配置取当前进程默认 Settings，数据库经测试库唯一入口
    路由到共享测试 PostgreSQL（单一平台库 / 按租户库），租户源用既有 FakeTenantSource 替身。
    生命周期调用方经返回对象的 `aclose()` 释放本地引擎。

    Returns:
        Any: 最小局部应用对象（`state` 属性 + 异步 `aclose`）。
    """
    import json
    from types import SimpleNamespace

    from bms_core.audit.classes import merge_audit_classes
    from bms_core.cache.base import CacheRegion
    from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
    from bms_core.core.config import get_settings
    from bms_core.core.plugin import resolve_plugin
    from bms_core.core.serialization import normalize_collections
    from bms_core.db.engine import EngineFactory
    from bms_core.db.health import PrimaryHealth
    from bms_core.db.session import SessionFactory
    from bms_core.lock.null import NullDistributedLock
    from bms_core.oauth.keys import TokenKey
    from bms_core.oauth.oidc_jwt import JwtOidcProvider
    from bms_core.oauth.user_jwt import JwtUserTokenIssuer
    from bms_core.ratelimit.null import NullRateLimiter
    from bms_core.registry.forms import FormRegistry, merge_form_records
    from bms_core.security.pbkdf2 import PBKDF2_ITERATIONS, Pbkdf2PasswordHasher
    from bms_core.security.session import DefaultSessionSecurity
    from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
    from bms_core.services.table_registry import TableOwnershipRegistry, table_ownership_view
    from bms_core.session.memory import MemorySessionStore
    from bms_core.ws.null import NullRealtimePublisher
    from tests_support import auth as test_auth
    from tests_support.identity import MemoryIdpStateStore
    from tests_support.shared_access import (
        shared_archive_url,
        shared_engine,
        shared_platform_url,
        shared_session,
        shared_tenant_url,
    )
    from tests_support.tenant_source import FakeTenantSource

    class _LocalEngineRegistry:
        """局部请求用最小引擎路由（只实现 session_scope 需要的异步主库入口）。"""

        def __init__(self) -> None:
            self._engines: ConcurrentStableDict[str, Any] = ConcurrentStableDict()

        def is_sync_only(self, db_key: str) -> bool:
            """局部组件只接测试 PostgreSQL 异步驱动。"""
            del db_key
            return False

        async def release(self, db_key: str) -> None:
            """释放指定数据源引擎（局部壳按连接串缓存，无对应键时直接忽略）。"""
            del db_key

        async def get(self, db_key: str, *, read_only: bool = False) -> Any:
            """按库键返回共享测试库引擎（按连接串复用）。"""
            del read_only
            if db_key == "platform" or db_key.startswith("platform_"):
                url = shared_platform_url()
            elif db_key == "archive":
                url = shared_archive_url()
            elif db_key.startswith("tenant_"):
                tenant = db_key[len("tenant_") :]
                # 全限定键 tenant_{service}_{tenant} 仅取尾部租户编码（生产一租户一库，服务共用）
                if "_" in tenant:
                    tenant = tenant.rsplit("_", 1)[-1]
                url = shared_tenant_url(tenant)
            else:
                raise RuntimeError(f"局部组件应用不支持的数据源键：{db_key}")
            engine = self._engines.get(url)
            if engine is None:
                engine = shared_engine(url)
                self._engines.set(url, engine)
            return engine

        async def aclose(self) -> None:
            """释放局部路由缓存的引擎。"""
            for url in list(self._engines):
                engine = self._engines.get_and_remove(url)
                if engine is not None:
                    await engine.dispose()

    class _LocalServiceClient(BaseServiceClient):
        """局部组件出站客户端：平台内部用户概要 / 登录态直查共享测试库。"""

        auto_register = False
        plugin_name = "local-component"

        async def call(self, request: ServiceRequest) -> ServiceResponse:
            """按路径应答局部组件端点的平台内部调用。"""
            body = request.json_body or {}
            if request.path.endswith("/users/profile"):
                from bms_core.models.platform.user import SysUser

                user_id = int(str(body.get("user_id") or 0))
                async with shared_session(shared_tenant_url(), read_only=True) as session:
                    row = await session.get(SysUser, user_id)
                if row is None:
                    data: object = {"found": False, "user": None}
                else:
                    data = {
                        "found": True,
                        "user": {
                            "id": str(row.id),
                            "username": row.username,
                            "name": row.name or row.username,
                            "status": row.status,
                            "locale": row.locale,
                            "timezone": row.timezone,
                            "pwd_reset_required": False,
                        },
                    }
            elif request.path.endswith("/credentials/login-state"):
                data = {"failed_count": 0, "locked_until": None, "last_login_at": None}
            elif request.path.endswith("/credentials/verify"):
                data = {"found": False, "valid": False, "status": "disabled"}
            elif request.path.endswith("/credentials/update-password"):
                data = {"updated": False, "reason": "not_found"}
            elif request.path.endswith("/users/reset-target"):
                data = {"found": False, "channel": "", "target": "", "masked": ""}
            elif request.path.endswith("/users/create"):
                data = {"created": False, "reason": "username_conflict"}
            elif request.path.endswith("/modules/snapshot"):
                # 局部组件壳无平台进程：目录快照返回空清单（建租户时可选模块校验走空集）。
                data = []
            else:
                data = {}
            payload = {"code": 0, "data": data}
            content = json.dumps(normalize_collections(payload), ensure_ascii=False).encode("utf-8")
            return ServiceResponse(status_code=200, content=content)

    class _LocalApp:
        """最小局部应用壳。"""

        def __init__(self) -> None:
            registry = _LocalEngineRegistry()
            settings = get_settings()
            host = test_auth._host_secret("user")  # pyright: ignore[reportPrivateUsage]
            if host and host.get("kid") and host.get("private_key"):
                kid = host["kid"]
                algorithm = host.get("algorithm", "RS256")
                public_key = host.get("public_key", "")
                private_key = host["private_key"]
            else:
                public_key, private_key = test_auth._key_pems()  # pyright: ignore[reportPrivateUsage]
                kid = test_auth.TEST_KID
                algorithm = "RS256"
            key = TokenKey(
                kid=kid,
                algorithm=algorithm,
                public_key=public_key,
                private_key=private_key,
            )
            user_security = settings.security
            user_token = JwtUserTokenIssuer(
                issuer=settings.user_token.issuer or "bms",
                keys=[key],
                active_kid=kid,
                access_ttl=user_security.access_token_expire_minutes * 60,
                refresh_ttl=user_security.refresh_token_expire_days * 86400,
                session_refresh_ttl=user_security.session_refresh_expire_hours * 3600,
            )
            oidc_provider = JwtOidcProvider(
                keys=[key],
                active_kid=kid,
                id_token_ttl=settings.oidc_provider.id_token_ttl_seconds,
                access_ttl=settings.oidc_provider.access_token_ttl_seconds,
            )
            instances = ConcurrentStableDict[str, object](
                {
                    "oidc_provider": oidc_provider,
                    "service_client": _LocalServiceClient(),
                    "password_hasher": Pbkdf2PasswordHasher(iterations=PBKDF2_ITERATIONS),
                    "user_token": user_token,
                    "session_security": DefaultSessionSecurity(secret_key=user_security.secret_key),
                    "session_store": MemorySessionStore(),
                    "realtime_publisher": NullRealtimePublisher(),
                    "rate_limiter": NullRateLimiter(),
                    "distributed_lock": NullDistributedLock(),
                    "idp_state_store": MemoryIdpStateStore(),
                    "tenant_source": FakeTenantSource(),
                }
            )
            from bms_core.core.assembly import PLUGIN_WIRINGS, register_platform_plugins
            from bms_core.core.resources import ResourceManager

            providers = ConcurrentStableDict[str, str](
                {
                    "oidc_provider": settings.oidc_provider.provider or "null",
                    "service_client": settings.service_client.provider or "null",
                    "password_hasher": settings.password_hasher.provider or "null",
                    "user_token": settings.user_token.provider or "null",
                    "session_security": settings.session_security.provider or "null",
                    "session_store": settings.session_store.provider or "null",
                    "realtime_publisher": settings.realtime_publisher.provider or "null",
                    "rate_limiter": settings.rate_limiter.provider or "null",
                    "distributed_lock": settings.distributed_lock.provider or "null",
                    "outbox_store": settings.outbox_store.provider or "null",
                    "idp_state_store": settings.idp_state_store.provider or "null",
                    "tenant_source": "fake",
                }
            )
            for wiring in PLUGIN_WIRINGS:
                if wiring.plugin_key in providers:
                    continue
                selection = getattr(settings, wiring.settings_section, None)
                provider = getattr(selection, wiring.provider_field, "") if selection is not None else ""
                providers.set(wiring.plugin_key, str(provider or "null"))
            from bms_core.core.service import ServiceIdentity
            from bms_core.registry.forms import FormRecord
            from bms_core.services.module_registry import ModuleRegistry

            resources = ResourceManager()
            # 局部组件壳按生产装配同款装载本仓清单（协作能力 / 域 / 选项集 / 产品声明）与消费方使用声明
            # （`mdm.mdm.user-roles` 等降级声明依赖此视图，否则主体链解析直接报「能力未声明」）。
            from bms_core.collaboration.usage import register_capability_usages
            from bms_core.optionset.manifest import ManifestOptionSet
            from bms_core.registry.products import load_product_manifests

            loads = load_product_manifests(ConcurrentStableList())
            for manifest in loads:
                if manifest.usages:
                    register_capability_usages(manifest.product_key, manifest.usages)
            platform_option_sets = ConcurrentStableList(
                ManifestOptionSet(record)
                for manifest in loads
                if manifest.product_key == "platform"
                for record in manifest.option_sets
            )
            product_option_sets = ConcurrentStableList(
                ManifestOptionSet(record)
                for manifest in loads
                if manifest.product_key != "platform"
                for record in manifest.option_sets
            )
            engine_factory = EngineFactory(settings)
            empty_injected_forms: ConcurrentStableList[FormRecord] = ConcurrentStableList()
            self.state = SimpleNamespace(
                settings=settings,
                engine_factory=engine_factory,
                engine_registry=registry,
                session_factory=SessionFactory(),
                primary_health=PrimaryHealth(engine_factory),
                tenant_source=FakeTenantSource(),
                module_registry=ModuleRegistry(),
                service_identity=ServiceIdentity(name=service_key, version="0.1.0"),
                service_client=instances.get("service_client"),
                platform_option_sets=platform_option_sets,
                product_option_sets=product_option_sets,
                option_sets=ConcurrentStableList((*platform_option_sets, *product_option_sets)),
                capability_usages=ConcurrentStableList(),
                service_product_key="",
                service_injected_records=ConcurrentStableList(),
                table_ownership=TableOwnershipRegistry(table_ownership_view()),
                table_injected_records=ConcurrentStableList(),
                form_registry=FormRegistry(merge_form_records(injected=empty_injected_forms)),
                form_injected_records=empty_injected_forms,
                event_consumer_records=ConcurrentStableList(),
                startup_complete=True,
                draining=False,
                extension_requirements=ConcurrentStableList(),
                audit_classes=merge_audit_classes(),
                startup_hooks=ConcurrentStableList(),
                pre_validation_hooks=ConcurrentStableList(),
                plugin_instances=instances,
                plugin_providers=providers,
                resources=resources,
            )
            self._registry = registry
            # 局部组件壳按生产装配同款登记插件工厂 / 事件契约 / 数据库侧真实源（模块级懒解析依赖）。
            register_platform_plugins(settings, cast("Any", self), resources)
            from bms_core.db.tenant_remote import register_remote_tenant_source
            from bms_core.tenant.membership_remote import register_remote_tenant_membership_store

            register_remote_tenant_source()
            register_remote_tenant_membership_store()
            self.state.cache = resolve_plugin(
                "cache",
                settings.cache.provider,
                expected_version=CacheRegion.contract_version,
            )
            # 补齐生产 `app.state` 的能力属性槽位（端点直调按 `request.app.state.<能力>` 取实例）；
            # 已按局部组件口径预置的槽位（服务客户端 / 租户源 / 缓存）保持不改写。
            for wiring in PLUGIN_WIRINGS:
                attr = wiring.state_attr
                if not attr or hasattr(self.state, attr):
                    continue
                if wiring.plugin_key in instances:
                    setattr(self.state, attr, instances.get(wiring.plugin_key))
                    continue
                selection = getattr(settings, wiring.settings_section, None)
                provider = getattr(selection, wiring.provider_field, "") if selection is not None else ""
                setattr(
                    self.state,
                    attr,
                    resolve_plugin(
                        wiring.plugin_key,
                        provider,
                        expected_version=wiring.port.contract_version,
                    ),
                )

        async def aclose(self) -> None:
            """释放局部组件应用持有的引擎。"""
            await self._registry.aclose()

    return _LocalApp()


class LocalComponentAppMixin:
    """局部组件应用壳混入（服务中间层基类继承，用例按需经 `self.app` 调用）。

    系统档 HTTP / 纯库用例不访问 `self.app` 时不会安装假 Redis、不会覆写本进程库环境；
    仅真正走局部组件壳时才惰性进入局部替身作用域（组件用例边界，不得冒充系统档）。
    """

    _local_component_app: Any = None
    _local_component_env_ready: bool = False

    def _ensure_local_component_env(self) -> None:
        """惰性装入局部组件用例的进程内假共享 Redis 与测试库连接串（单用例作用域）。"""
        if self._local_component_env_ready:
            return
        from tests_support.redis import install_fake_redis_client

        self._stack.enter_context(install_fake_redis_client())
        service_key = str(getattr(self, "service_key", None) or "platform")
        _install_local_database_env(cast("Any", self.monkeypatch), service_key)
        self._local_component_env_ready = True

    @property
    def app(self) -> Any:
        """按需构造局部组件应用（真实 HTTP 用例不访问时不创建、不安装替身）。"""
        if self._local_component_app is None:
            service_key = str(getattr(self, "service_key", None) or "platform")
            self._ensure_local_component_env()
            self._local_component_app = build_local_component_app(service_key=service_key)
        return self._local_component_app

    async def cleanup_layer(self) -> None:
        """先释放局部组件应用引擎（若创建过），再交给上一层清理。"""
        app = self._local_component_app
        if app is not None:
            self._local_component_app = None
            await app.aclose()
        self._local_component_env_ready = False
        await super().cleanup_layer()
        from bms_core.core.config import get_settings

        get_settings.cache_clear()

    def new_http(
        self,
        *,
        headers: Any = None,
        service_key: str | None = None,
        timeout: float = 30.0,
    ) -> Any:
        """建真实 HTTP 客户端：未显式覆盖时统一带租户头（生产同款租户解析边界）。"""
        from bms_core.core.concurrent import ConcurrentStableDict
        from tests_support.auth import TEST_TENANT_ID

        merged: ConcurrentStableDict[str, str] = ConcurrentStableDict({"X-Tenant-ID": TEST_TENANT_ID})
        if headers is not None:
            for key, value in dict(headers).items():
                merged.set(str(key), str(value))
        return super().new_http(headers=merged, service_key=service_key, timeout=timeout)

    def openapi_paths(self, *routers: Any) -> Any:
        """把给定路由挂到局部 FastAPI 壳取 OpenAPI 路径表（继承后按需调用）。"""
        return openapi_paths_of(*routers)

    async def captcha_credential(self, scene: str = "login", kind: str = "image") -> Any:
        """经真实 HTTP 出题并从共享 Redis 读回校验码（继承后按需调用，供验证码前提用例）。"""
        http = getattr(self, "http", None)
        if http is None:
            raise RuntimeError("当前用例基类未提供 HTTP 客户端，无法出题")
        issued = await http.post("/api/v1/captcha/challenges", json={"scene": scene, "kind": kind})
        self.assert_no_error(issued)
        captcha_id = issued.json()["data"]["captcha_id"]
        code = read_captcha_code(captcha_id)
        return {"captcha_id": captcha_id, "kind": kind, "code": code, "trace": []}


def openapi_paths_of(*routers: Any) -> Any:
    """把给定路由挂到局部 FastAPI 壳取 OpenAPI 路径表（路由聚合结构断言用）。"""
    from fastapi import FastAPI

    local = FastAPI()
    for router in routers:
        local.include_router(router)
    return local.openapi()["paths"]
