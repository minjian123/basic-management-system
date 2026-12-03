"""AI 服务应用工厂（Kiwi 3362）：服务声明、业务路由挂载与装配态探针。"""

from __future__ import annotations

import pytest

from bms_ai import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_ai.api.router import api_router
from bms_ai.main import ApplicationFactory
from tests_support.service_cases import AiCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3362)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "ai"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由；本服务无启动钩子。"""
        factory = ApplicationFactory()

        assert list(factory.service_routers()) == [api_router]
        assert not list(factory.startup_hooks())
        assert not list(factory.pre_validation_hooks())


class TestAssembledApp(AiCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """存活探针回 `status=ok` 与服务标识；就绪探针以 200 表达就绪。"""
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.json() == {"status": "ok", "service": SERVICE_NAME, "version": __version__}
        assert ready.status_code == 200

    async def test_chat_requires_login(self) -> None:
        """未带令牌一律 401（对话端点只要求登录态）。"""
        response = await self.http.get("/api/v1/chat/sessions", headers={"Authorization": ""})

        assert response.status_code == 401
