"""开放接口服务路由聚合：模块路由经服务级登记表统一挂到 `/api/v1`。

探针路由（`/healthz` `/readyz`）由共享应用基座统一挂载，不在此处登记。
服务级登记表（`mount_service_routers`）避免多服务同进程登记串扰。
01_01 仅挂分支路由占位；03_02 增开放调用日志查询（`/open/logs`）；04_01 增网络回调管理（`/webhooks`）。
"""

from bms_core.api.base import mount_service_routers
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.jobs.api import build_job_internal_router
from bms_core.transaction.api import build_branch_router
from bms_open.domains.open.api.logs import router as open_logs_router
from bms_open.domains.open.api.webhooks import router as webhooks_router
from bms_open.jobs import build_runner

api_router = mount_service_routers(
    ConcurrentStableList(
        [
            build_branch_router(),
            open_logs_router,
            webhooks_router,
            build_job_internal_router(runner_factory=build_runner),
        ]
    )
)
