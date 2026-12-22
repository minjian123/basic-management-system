"""开放接口服务路由聚合：模块路由经服务级登记表统一挂到 `/api/v1`。

探针路由（`/healthz` `/readyz`）由共享应用基座统一挂载，不在此处登记。
服务级登记表（`mount_service_routers`）避免多服务同进程登记串扰。
01_01 仅挂分支路由占位；开放接口管理与调用 / 网络回调路由随后续任务补。
"""

from bms_core.api.base import mount_service_routers
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.api import build_branch_router

api_router = mount_service_routers(ConcurrentStableList([build_branch_router()]))
