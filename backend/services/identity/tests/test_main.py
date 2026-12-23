"""认证与身份服务入口：应用工厂声明、权限接入与装配态探针。

`prepare_settings` 是本服务唯一改变配置的地方（权限校验从占位切到真实 RBAC、通知发送切到真实
HTTP 出口），且**必须**显式配置优先——用例逐项断言两态，避免「联调期回退占位」被静默改回。
"""

from __future__ import annotations

import pytest

from bms_core.audit.tables import is_audited_table, reset_audited_tables
from bms_core.core.config import get_settings
from bms_identity import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_identity.api.router import api_router
from bms_identity.domains.auth.api.wellknown import router as wellknown_router
from bms_identity.domains.identity_federation.api.open_token import router as open_token_router
from bms_identity.main import AUDITED_TABLES_IDENTITY, ApplicationFactory
from tests_support.service_cases import IdentityCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3442)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    async def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.key == "application_factory"
        assert factory.service_name == SERVICE_NAME == "identity"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    async def test_service_routers_include_wellknown(self) -> None:
        """业务路由 = 聚合路由 + JWKS 公开端点 + 开放接入令牌端点（探针由基座统一挂载）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router, wellknown_router, open_token_router]

    async def test_startup_hooks_include_capability_grants_bootstrap(self) -> None:
        """启动钩子登记远端能力授权视图来源（入站能力分配判定前置）。"""
        from bms_core.collaboration.bootstrap import bootstrap_remote_capability_grants

        assert list(ApplicationFactory().startup_hooks()) == [bootstrap_remote_capability_grants]

    async def test_prepare_settings_enables_rbac_permission(self) -> None:
        """权限 provider 为空时置 `rbac`（identity 接入真实校验的唯一入口）。"""
        probe = get_settings().model_copy(deep=True)
        probe.permission.provider = ""

        ApplicationFactory().prepare_settings(probe)

        assert probe.permission.provider == "rbac"

    async def test_prepare_settings_respects_explicit_permission(self) -> None:
        """显式配置（含 `null`）一律尊重，便于联调期回退占位实现。"""
        probe = get_settings().model_copy(deep=True)
        probe.permission.provider = "null"

        ApplicationFactory().prepare_settings(probe)

        assert probe.permission.provider == "null"

    async def test_prepare_settings_fills_notifier_provider(self) -> None:
        """通知发送 provider 为空时置 `http`，显式配置保持原值。"""
        empty = get_settings().model_copy(deep=True)
        empty.notifier.provider = ""
        explicit = get_settings().model_copy(deep=True)
        explicit.notifier.provider = "null"

        ApplicationFactory().prepare_settings(empty)
        ApplicationFactory().prepare_settings(explicit)

        assert empty.notifier.provider == "http"
        assert explicit.notifier.provider == "null"

    async def test_prepare_settings_registers_data_source_idempotently(self) -> None:
        """数据来源工厂按标识登记且重复调用不报错（插件注册按注册表实例幂等）。"""
        from bms_core.permission.sources import current_permission_data_source_factory

        probe = get_settings().model_copy(deep=True)
        factory = ApplicationFactory()

        factory.prepare_settings(probe)
        first = current_permission_data_source_factory()
        factory.prepare_settings(probe)

        assert first is not None
        assert current_permission_data_source_factory() is first

    async def test_prepare_settings_registers_sys_client_audit(self) -> None:
        """装载期把 `sys_client` 纳入字段级审计（客户端管理写操作自动留痕）。"""
        probe = get_settings().model_copy(deep=True)
        try:
            ApplicationFactory().prepare_settings(probe)
            assert list(AUDITED_TABLES_IDENTITY) == ["sys_client"]
            assert is_audited_table("sys_client") is True
        finally:
            reset_audited_tables()


class TestAssembledApp(IdentityCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本（装配自同一份包声明）。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """`/healthz` 与 `/readyz` 由基座挂载（探针豁免统一响应包裹）。

        就绪判据不能写死 200：`redis` 是**外部可选依赖**（CI 的 backend-test 不带 Redis 实例，
        实测 `RedisUnavailableError` 让聚合判 down）。故断言「本服务自有依赖（库 / 服务目录）就绪」
        与「状态码与自报检查一致」，外部依赖按实际可达情况如实反映。
        """
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.status_code == 200
        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME

        body = ready.json()
        checks = body["checks"]
        assert checks["database"]["ok"] is True
        assert checks["catalog"]["ok"] is True
        assert ready.status_code == (200 if all(item["ok"] for item in checks.values()) else 503)

    async def test_sessions_require_login(self) -> None:
        """未带令牌访问受保护业务面一律 401（模块级 `require_auth`）。"""
        response = await self.http.get("/api/v1/sessions", headers={"Authorization": ""})

        assert response.status_code == 401
