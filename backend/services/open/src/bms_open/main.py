"""开放接口服务入口：应用工厂 `ApplicationFactory`（共享基座 + 服务身份 / 路由）。"""

from fastapi import APIRouter, FastAPI

from bms_core.application import BaseServiceApplicationFactory
from bms_core.audit.open_call import build_event_open_call_audit_recorder
from bms_core.audit.tables import register_audited_tables
from bms_core.collaboration.usage import CapabilityUsage
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.events.consumer_records import EventConsumerRecord
from bms_open import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_open.api.router import api_router
from bms_open.capabilities import OPEN_CAPABILITY_USAGES
from bms_open.domains.open.api.open_gateway import open_api_router
from bms_open.domains.open.services.webhook_consumer import event_consumer_records as webhook_push_consumer_records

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
            settings: 应用配置（保持既有能力 provider 选择原值）。
        """
        _ = settings
        register_audited_tables(AUDITED_TABLES_OPEN)

    def capability_usages(self) -> ConcurrentStableList[CapabilityUsage]:
        """跨产品能力使用声明：身份服务客户端凭证校验与配置读取（fail-closed，不降级）。

        Returns:
            ConcurrentStableList[CapabilityUsage]: 能力使用声明（插入序）。
        """
        return ConcurrentStableList(OPEN_CAPABILITY_USAGES)

    def configure_service(self, app: FastAPI, settings: Settings) -> None:
        """注入开放调用事件审计记录器（开放网关与令牌端点统一经 `open.call.logged` 落库）。

        Args:
            app: 应用实例。
            settings: 应用配置（保持既有 provider 选择原值）。
        """
        _ = settings
        app.state.open_call_audit_recorder = build_event_open_call_audit_recorder(app)

    def service_routers(self) -> ConcurrentStableList[APIRouter]:
        """业务路由（探针路由由基座统一挂载）。

        Returns:
            ConcurrentStableList[APIRouter]: 业务聚合路由（内部 `/api/v1`）+ 开放网关路由（`/api/open/v1`）。
        """
        return ConcurrentStableList([api_router, open_api_router])

    def event_consumer_records(self) -> ConcurrentStableList[EventConsumerRecord]:
        """本服务自持的事件消费组声明（网络回调推送组 `webhook-push`，04_01）。

        Returns:
            ConcurrentStableList[EventConsumerRecord]: 消费组声明（按可订阅事件清单动态派生）。
        """
        return webhook_push_consumer_records()
