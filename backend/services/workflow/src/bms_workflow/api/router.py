"""工作流服务路由聚合：模块路由经服务级登记表统一挂到 `/api/v1`。

探针路由（`/healthz` `/readyz`）由共享应用基座统一挂载，不在此处登记。
服务级登记表（`mount_service_routers`）避免多服务同进程登记串扰。
02_01 起挂流程定义管理路由（`/api/v1/wf/processes...`）与分支路由占位。
"""

from bms_core.api.base import mount_service_routers
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.api import build_branch_router
from bms_workflow.domains.workflow.api import event, expression, instance, process, query, service_task, task, template

api_router = mount_service_routers(
    ConcurrentStableList(
        [
            process.router,
            expression.router,
            service_task.router,
            template.router,
            template.internal_router,
            query.router,
            instance.router,
            query.business_router,
            query.internal_router,
            instance.internal_router,
            event.internal_router,
            task.router,
            build_branch_router(),
        ]
    )
)
