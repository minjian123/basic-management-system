"""工作流服务入口：应用工厂 `ApplicationFactory`（共享基座 + 服务身份 / 路由）。"""

from fastapi import APIRouter, FastAPI

from bms_core.application import BaseServiceApplicationFactory, StartupHook
from bms_core.audit.tables import register_audited_tables
from bms_core.collaboration.bootstrap import bootstrap_remote_capability_grants
from bms_core.collaboration.usage import CapabilityUsage
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_workflow import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_workflow.api.router import api_router
from bms_workflow.capabilities import WORKFLOW_CAPABILITY_USAGES
from bms_workflow.domains.workflow.services.definition.validator import DefinitionValidationResource
from bms_workflow.domains.workflow.services.engine.factory import (
    SPIFF_PROVIDER_NAME,
    register_spiff_workflow_engine,
)

AUDITED_TABLES_WORKFLOW: ConcurrentStableList[str] = ConcurrentStableList(
    ("wf_process", "wf_process_template", "wf_instance", "wf_task", "wf_record")
)
"""本服务库纳入字段级审计的关键表（05_02 扩展为五表：定义 / 模板 / 实例 / 待办 / 审批记录）。"""


class ApplicationFactory(BaseServiceApplicationFactory):
    """应用工厂：工作流服务（通用装配由共享基座承载）。"""

    key: str = "application_factory"
    service_name: str = SERVICE_NAME
    service_title: str = SERVICE_TITLE
    version: str = __version__
    contract_version: str = CONTRACT_VERSION

    def prepare_settings(self, settings: Settings) -> None:
        """登记本服务库的字段级审计表（06_02 / 05_02）：核心五表归属本服务。

        基座常量不得引用他人服务库的表名（跨服务库访问门禁），故在本服务装载期经
        `register_audited_tables()` 注册。

        Args:
            settings: 应用配置（可变）。
        """
        register_audited_tables(AUDITED_TABLES_WORKFLOW)
        if not settings.workflow_engine.provider:
            settings.workflow_engine.provider = SPIFF_PROVIDER_NAME

    def configure_plugins(self, app: FastAPI, settings: Settings) -> None:
        """登记真实工作流引擎插件工厂（须在插件注册表构建之前）。

        仅当配置选定 `spiff` 时登记（显式 `null` 回退占位实现不登记）；登记失败使服务拒启。

        Args:
            app: 应用实例（会话开启器与指标读取）。
            settings: 应用配置。
        """
        if settings.workflow_engine.provider == SPIFF_PROVIDER_NAME:
            register_spiff_workflow_engine(settings, app)

    def capability_usages(self) -> ConcurrentStableList[CapabilityUsage]:
        """跨产品能力使用声明：组织审批人解析与平台用户只读查询（均不降级）。

        Returns:
            ConcurrentStableList[CapabilityUsage]: 能力使用声明（插入序）。
        """
        return ConcurrentStableList(WORKFLOW_CAPABILITY_USAGES)

    def configure_service(self, app: FastAPI, settings: Settings) -> None:
        """注入流程定义校验器资源（停机统一回收线程池）。

        Args:
            app: 应用实例。
            settings: 应用配置（复用 `[workflow_engine].options` 超时与线程数）。
        """
        resource = DefinitionValidationResource.from_settings(settings)
        app.state.definition_validator = resource.validator
        app.state.resources.register(resource)

    def startup_hooks(self) -> ConcurrentStableList[StartupHook]:
        """启动钩子：登记远端授权视图来源并预热本服务承载域（入站能力分配判定需要）。

        Returns:
            ConcurrentStableList[StartupHook]: 启动钩子清单（执行序）。
        """
        return ConcurrentStableList((bootstrap_remote_capability_grants,))

    def service_routers(self) -> ConcurrentStableList[APIRouter]:
        """业务路由（探针路由由基座统一挂载）。

        Returns:
            ConcurrentStableList[APIRouter]: 业务聚合路由。
        """
        return ConcurrentStableList([api_router])
