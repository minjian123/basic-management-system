"""文件服务应用工厂（Kiwi 3372）：服务声明、业务路由挂载与装配态探针。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_file import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_file.api.router import api_router
from bms_file.main import ApplicationFactory
from tests_support.service_cases import FileCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3372)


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

        assert factory.service_name == SERVICE_NAME == "file"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由；本服务无启动钩子。"""
        factory = ApplicationFactory()

        assert list(factory.service_routers()) == [api_router]
        assert not list(factory.startup_hooks())

    def test_file_and_job_routes_mounted(self) -> None:
        """聚合路由既有文件端点，也有内部清理与作业内部端点。"""
        paths = _registered_paths()

        assert "/api/v1/files" in paths
        assert "/api/v1/files/multipart" in paths
        assert any(path.startswith("/api/v1/jobs/internal") for path in paths)


class TestAssembledApp(FileCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本。"""
        response = await self.http.get("/")

        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """存活探针回 `status=ok` 与服务标识；就绪探针以 200 表达就绪。"""
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME
        assert ready.status_code == 200

    async def test_files_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get("/api/v1/files", headers={"Authorization": ""})

        assert response.status_code == 401
