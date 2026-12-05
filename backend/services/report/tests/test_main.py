"""报表打印服务应用工厂（Kiwi 3365）：服务声明、业务路由挂载与装配态探针。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_report import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_report.api.router import api_router
from bms_report.domains.report.api.print import router as print_router
from bms_report.main import ApplicationFactory
from tests_support.service_cases import ReportCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3365)

_READY_RETRIES = 5
"""就绪探针轮询次数（探针按周期抓取，单次瞬时未就绪不算失败）。"""


def _registered_paths() -> ConcurrentStableList[str]:
    """聚合路由下已登记的业务路径（挂载时统一加 `/api/v1` 前缀）。

    Returns:
        ConcurrentStableList[str]: 完整路径清单。
    """
    paths: ConcurrentStableList[str] = ConcurrentStableList()
    for included in api_router.routes:
        prefix = getattr(getattr(included, "include_context", None), "prefix", "")
        router = getattr(included, "original_router", included)
        for route in getattr(router, "routes", ()):
            path = getattr(route, "path", "")
            if isinstance(path, str) and path:
                paths.add(f"{prefix}{path}")
    return paths


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "report"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_include_print_routes(self) -> None:
        """业务路由清单只含聚合路由；聚合里挂了打印四端点（作业入口只走 worker，不暴露内部路由）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]
        paths = _registered_paths()
        assert "/api/v1/prints/exports" in paths
        assert "/api/v1/prints/batch" in paths
        assert "/api/v1/prints/templates" in paths
        assert "/api/v1/prints/templates/{template_key}" in paths
        assert print_router.prefix == "/prints"

    def test_no_startup_hooks(self) -> None:
        """本服务无启动钩子与校验前钩子（打印链路无自举数据）。"""
        factory = ApplicationFactory()

        assert not list(factory.startup_hooks())
        assert not list(factory.pre_validation_hooks())


class TestAssembledApp(ReportCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本。"""
        response = await self.http.get("/")

        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """存活探针回 `status=ok` 与服务标识；就绪探针以 200 表达就绪。

        就绪探针本就是**轮询**语义（探针按周期抓取）：共享库满负荷（并行档 -n 6 同库）时，
        单次 `SELECT 1` 依赖探测可能瞬时失败返 503（2026-12-05 CI 实测）。故按「短时间内
        轮询到就绪」收敛，并在最终失败时把 `checks` 明细带进断言消息，便于直接定位是哪个依赖。
        """
        alive = await self.http.get("/healthz")

        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME

        ready = await self.http.get("/readyz")
        for _attempt in range(_READY_RETRIES):
            if ready.status_code == 200:
                break
            # 每次重试都是一次真实请求（依赖探测各跑一遍），不插固定等待：
            # 探针本就是轮询语义，瞬时未就绪下一次请求自会复测。
            ready = await self.http.get("/readyz")
        assert ready.status_code == 200, ready.json()

    async def test_prints_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get("/api/v1/prints/templates", headers={"Authorization": ""})

        assert response.status_code == 401
