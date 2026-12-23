"""开放接口服务入口：应用工厂 `ApplicationFactory`（共享基座 + 服务身份 / 路由）。"""

from fastapi import APIRouter

from bms_core.application import BaseServiceApplicationFactory
from bms_core.audit.tables import register_audited_tables
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_open import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_open.api.router import api_router

AUDITED_TABLES_OPEN: ConcurrentStableList[str] = ConcurrentStableList(("sys_webhook",))
"""本服务纳入字段级审计的关键表（订阅配置；`sys_webhook_log` 高频流水不纳入，`sys_open_log` 硬排除）。"""


class ApplicationFactory(BaseServiceApplicationFactory):
    """应用工厂：开放接口服务（通用装配由共享基座承载）。"""

    key: str = "application_factory"
    service_name: str = SERVICE_NAME
    service_title: str = SERVICE_TITLE
    version: str = __version__
    contract_version: str = CONTRACT_VERSION

    def prepare_settings(self, settings: Settings) -> None:
        """登记本服务库的字段级审计表（01_04）：`sys_webhook` 订阅配置变更自动留痕。

        Args:
            settings: 应用配置（保持四个能力 provider 选择原值）。
        """
        _ = settings
        register_audited_tables(AUDITED_TABLES_OPEN)

    def service_routers(self) -> ConcurrentStableList[APIRouter]:
        """业务路由（探针路由由基座统一挂载）。

        Returns:
            ConcurrentStableList[APIRouter]: 业务聚合路由。
        """
        return ConcurrentStableList([api_router])
