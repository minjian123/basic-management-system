"""开放接口服务应用工厂与装配探针（Kiwi 3612）：服务声明、聚合路由、探针、鉴权与插件 provider 配置。"""

from __future__ import annotations

import pytest

from bms_core.audit.tables import is_audited_table, reset_audited_tables
from bms_core.core.config import get_settings
from bms_open import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_open.api.router import api_router
from bms_open.domains.open.api.open_gateway import open_api_router
from bms_open.main import AUDITED_TABLES_OPEN, ApplicationFactory
from tests_support.service_cases import OpenCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3612)

_READY_RETRIES = 5
"""就绪探针轮询次数（探针按周期抓取，单次瞬时未就绪不算失败）。"""


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "open"
        assert factory.service_title == SERVICE_TITLE == "BMS 开放接口服务"
        assert factory.version == __version__ == "0.1.0"
        assert factory.contract_version == CONTRACT_VERSION == "0.1.0"

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单：内部聚合路由 + 开放网关路由（探针由基座挂载，不在此重复登记）。"""
        factory = ApplicationFactory()

        assert list(factory.service_routers()) == [api_router, open_api_router]
        assert not list(factory.startup_hooks())

    def test_prepare_settings_registers_sys_webhook_audit(self) -> None:
        """装载期把 `sys_webhook` 纳入字段级审计；`sys_webhook_log` 不纳入。"""
        factory = ApplicationFactory()
        probe = get_settings().model_copy(deep=True)
        try:
            factory.prepare_settings(probe)
            assert list(AUDITED_TABLES_OPEN) == ["sys_webhook"]
            assert is_audited_table("sys_webhook") is True
            assert is_audited_table("sys_webhook_log") is False
        finally:
            reset_audited_tables()


class TestAssembledApp(OpenCase):
    """装配态 HTTP 应用：根路由、探针、鉴权与空 provider 占位解析。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本（装配自同一份包声明）。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["code"] == 0
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """`/healthz` 与 `/readyz` 均由基座挂载且返回成功。"""
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")
        for _attempt in range(_READY_RETRIES):
            if ready.status_code == 200:
                break
            ready = await self.http.get("/readyz")

        assert alive.status_code == 200
        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME
        assert ready.status_code == 200, ready.json()

    async def test_branch_route_requires_auth(self) -> None:
        """分支路由占位只认服务身份令牌：未带令牌 401。"""
        response = await self.http.post("/api/v1/txn/branches", json={}, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_plugin_providers_match_config(self) -> None:
        """插件 provider 跟随配置：令牌 / scope / 真实出站已切真实实现，回放守卫仍空串占位。"""
        settings = self.app.state.settings

        assert settings.oauth_server.provider == "jwt"
        assert settings.scope_checker.provider == "scope"
        assert settings.http_client.provider == "httpx"
        assert settings.webhook_sender.provider == "httpx"
        assert settings.replay_guard.provider == ""
