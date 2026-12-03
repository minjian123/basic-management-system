"""租户服务入口（Kiwi 3382）：应用工厂声明、装配态探针与鉴权。

路由聚合走服务级登记表（`mount_service_routers`），探针（`/healthz` `/readyz`）由共享应用基座
统一挂载——本文件只断言「本服务自己那段」，聚合是否漏挂由各端点用例兜底。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import get_settings
from bms_tenant import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_tenant.api.router import api_router
from bms_tenant.main import AUDITED_TABLES_TENANT, ApplicationFactory
from tests_support.service_cases import ServiceUnitCase, TenantCase

pytestmark = pytest.mark.kiwi_id(3382)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "tenant"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由（探针由基座挂载，不在此重复登记）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]

    def test_startup_hooks_bootstrap_platform_tenant(self) -> None:
        """启动钩子只有平台租户引导一个（幂等；引导失败不阻断启动）。"""
        hooks = ApplicationFactory().startup_hooks()

        assert len(hooks) == 1
        assert getattr(hooks[0], "__name__", "") == "_ensure_platform"

    def test_prepare_settings_skips_provider_for_other_service(self) -> None:
        """工厂服务名不是本服务时不覆盖自助 provider（同一基座承载多服务时的守卫）。"""
        settings = get_settings()
        factory = ApplicationFactory()
        before = settings.tenant_self_service.provider
        original = factory.service_name
        factory.service_name = "other"
        try:
            factory.prepare_settings(settings)
        finally:
            factory.service_name = original

        assert settings.tenant_self_service.provider == before

    def test_audited_tables_declare_quota_table(self) -> None:
        """字段级审计表只登记本服务库的配额表（跨服务库表名不得写进基座常量）。"""
        assert list(AUDITED_TABLES_TENANT) == ["sys_tenant_quota"]


class TestAssembledApp(TenantCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本（装配自同一份包声明）。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["code"] == 0
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """`/healthz` 与 `/readyz` 均由基座挂载且返回成功。

        两探针豁免统一响应包裹（《API接口规范》「探针豁免」）：`/healthz` 返回裸结构，
        `/readyz` 以 HTTP 状态码表达就绪（200 就绪 / 503 未就绪），因此不断言 `code` 字段。
        """
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.status_code == 200
        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME
        assert ready.status_code == 200

    async def test_admin_requires_login(self) -> None:
        """未带令牌访问管理面一律 401（模块级 `require_auth`）。"""
        response = await self.http.get("/api/v1/tenants", headers={"Authorization": ""})

        assert response.status_code == 401
