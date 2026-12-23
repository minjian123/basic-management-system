"""认证与身份服务入口：应用工厂 `ApplicationFactory`（共享基座 + 服务身份 / 路由）。

`04_01` 下沉后本服务接入真实权限校验：`prepare_settings` 里置 `[permission].provider = rbac` 并登记
「经 platform 内部只读契约取数」的数据来源——此前 `require_permission` 解析到基座占位实现（恒放行）。
"""

from fastapi import APIRouter, FastAPI

from bms_core.application import BaseServiceApplicationFactory, StartupHook
from bms_core.audit.open_call import build_event_open_call_audit_recorder
from bms_core.audit.tables import register_audited_tables
from bms_core.collaboration.bootstrap import bootstrap_remote_capability_grants
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.permission.rbac import RBAC_PROVIDER_NAME
from bms_identity import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_identity.api.router import api_router
from bms_identity.domains.auth.api.wellknown import router as wellknown_router
from bms_identity.domains.identity_federation.api.open_token import router as open_token_router
from bms_identity.permission import register_identity_permission

AUDITED_TABLES_IDENTITY: ConcurrentStableList[str] = ConcurrentStableList(("sys_client",))
"""本服务纳入字段级审计的关键表（客户端配置；应用创建 / 更新 / 启停 / 重置密钥自动留痕）。"""


class ApplicationFactory(BaseServiceApplicationFactory):
    """应用工厂：认证与身份服务（通用装配由共享基座承载）。"""

    key: str = "application_factory"
    service_name: str = SERVICE_NAME
    service_title: str = SERVICE_TITLE
    version: str = __version__
    contract_version: str = CONTRACT_VERSION

    def prepare_settings(self, settings: Settings) -> None:
        """启用真实权限校验（`04_01`：实现随基座分发，本服务只注入数据来源）。

        `[permission].provider` 未显式配置时置为 `rbac`；显式配置（含 `null`）一律尊重。
        `data_scope` 保持占位：identity 无数据范围消费面（不注入数据范围来源）。

        登记放在本钩子而非 `configure_service`：插件注册表在应用构造中段即构建并冻结，而
        `configure_service` 晚于该时点（会报「运行期只读」）。

        Args:
            settings: 应用配置（可变）。
        """
        if not settings.permission.provider:
            settings.permission.provider = RBAC_PROVIDER_NAME
        if not settings.notifier.provider:
            settings.notifier.provider = "http"
        register_audited_tables(AUDITED_TABLES_IDENTITY)
        register_identity_permission(settings)

    def startup_hooks(self) -> ConcurrentStableList[StartupHook]:
        """启动钩子：登记远端授权视图来源并预热本服务承载域（入站能力分配判定需要）。

        Returns:
            ConcurrentStableList[StartupHook]: 启动钩子清单（执行序）。
        """
        return ConcurrentStableList((bootstrap_remote_capability_grants,))

    def configure_service(self, app: FastAPI, settings: Settings) -> None:
        """注入开放调用事件审计记录器（令牌端点调用审计经 `open.call.logged` 落库）。

        Args:
            app: 应用实例。
            settings: 应用配置（保持既有 provider 选择原值）。
        """
        _ = settings
        app.state.open_call_audit_recorder = build_event_open_call_audit_recorder(app)

    def service_routers(self) -> ConcurrentStableList[APIRouter]:
        """业务路由（探针路由由基座统一挂载）。

        Returns:
            ConcurrentStableList[APIRouter]: 业务聚合路由 + JWKS 公开端点（`/.well-known/jwks.json`）+ 开放接入
            令牌端点（`POST /api/open/token`）。
        """
        return ConcurrentStableList([api_router, wellknown_router, open_token_router])
