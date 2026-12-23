"""认证与身份服务路由聚合：模块路由经服务级登记表统一挂到 `/api/v1`。

探针路由（`/healthz` `/readyz`）由共享应用基座统一挂载，不在此处登记。
服务级登记表（`mount_service_routers`）避免多服务同进程登记串扰。
"""

from bms_core.api.base import mount_service_routers
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.api import build_branch_router
from bms_identity.domains.auth.api import (
    auth,
    captcha,
    internal_sessions,
    password_reset,
    session,
)
from bms_identity.domains.identity_federation.api import (
    clients,
    identity_providers,
    internal_clients,
    oidc,
    sso,
    users,
)

api_router = mount_service_routers(
    ConcurrentStableList(
        [
            auth.router,
            password_reset.router,
            session.router,
            internal_sessions.router,
            captcha.router,
            sso.router,
            identity_providers.router,
            users.router,
            oidc.router,
            clients.router,
            internal_clients.router,
            internal_clients.config_router,
            build_branch_router(),
        ]
    )
)
