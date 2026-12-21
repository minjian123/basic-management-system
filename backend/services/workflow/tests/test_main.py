"""工作流服务应用工厂与装配探针（Kiwi 3560）：服务声明、聚合路由、探针、鉴权与引擎默认切换。"""

from __future__ import annotations

import pytest

from bms_core.collaboration.bootstrap import bootstrap_remote_capability_grants
from bms_core.core.config import Settings
from bms_core.workflow.base import BaseWorkflowEngine
from bms_core.workflow.null import NullWorkflowEngine
from bms_workflow import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_workflow.api.router import api_router
from bms_workflow.main import ApplicationFactory
from tests_support.service_cases import ServiceUnitCase, WorkflowCase

pytestmark = pytest.mark.kiwi_id(3560)

_READY_RETRIES = 5
"""就绪探针轮询次数（探针按周期抓取，单次瞬时未就绪不算失败）。"""


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "workflow"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由（探针由基座挂载，不在此重复登记）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]
        assert list(ApplicationFactory().startup_hooks()) == [bootstrap_remote_capability_grants]

    def test_prepare_settings_defaults_provider_to_spiff_and_keeps_null(self) -> None:
        """缺省 provider 置 spiff（真实实现），显式 null 保留占位实现配置。"""
        factory = ApplicationFactory()
        default_settings = Settings.model_validate({})
        explicit_null = Settings.model_validate({"workflow_engine": {"provider": "null"}})

        factory.prepare_settings(default_settings)
        factory.prepare_settings(explicit_null)

        assert default_settings.workflow_engine.provider == "spiff"
        assert explicit_null.workflow_engine.provider == "null"


class TestAssembledApp(WorkflowCase):
    """装配态 HTTP 应用：根路由、探针、鉴权与局部组件壳回退解析。"""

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

    async def test_local_component_shell_uses_null_fallback(self) -> None:
        """局部组件壳不执行服务工厂 prepare_settings：空 provider 仍按契约回落占位实现。"""
        settings = self.app.state.settings
        engine = self.app.state.workflow_engine

        assert settings.workflow_engine.provider == ""
        assert isinstance(engine, NullWorkflowEngine)
        assert isinstance(engine, BaseWorkflowEngine)
