"""检索服务应用工厂（Kiwi 3359）：服务声明、业务路由挂载与装配态探针。

路由聚合走服务级登记表（`mount_service_routers`），探针（`/healthz` `/readyz`）由共享应用基座
统一挂载——本文件只断言「本服务自己那段」，聚合是否漏挂由 `domains/search/api/test_search.py` 的
端点用例兜底。
"""

from __future__ import annotations

import pytest

from bms_search import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_search.api.router import api_router
from bms_search.main import ApplicationFactory
from tests_support.service_cases import SearchCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3359)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "search"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由（探针由基座挂载，不在此重复登记）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]
        assert not list(ApplicationFactory().startup_hooks())


class TestAssembledApp(SearchCase):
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

    async def test_search_requires_login(self) -> None:
        """未带令牌一律 401（检索端点只要求登录态）。"""
        response = await self.http.get("/api/v1/search/global", params={"q": "x"}, headers={"Authorization": ""})

        assert response.status_code == 401
