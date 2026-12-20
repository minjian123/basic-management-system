"""审批任务接口（03_02）：转办端点 `POST /api/v1/wf/tasks/{task_id}/transfer`。

- 鉴权：登录态 + `wf:approve`；操作人取当前登录用户，由服务层校验任务归属与状态；
- 请求体 `TaskTransferRequest`（目标用户 + 转办意见）；响应 `ProcessInstanceSummary`；
- 业务失败统一 HTTP 200 + 工作流段业务码（60003 / 60004 / 60009）；幂等头强制归 03_04。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Path

from bms_core.api.base import BaseRouter, require_auth
from bms_core.api.deps import get_uow, get_workflow_engine
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.serialization import normalize_collections
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.workflow.base import BaseWorkflowEngine
from bms_core.workflow.errors import WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceSummary
from bms_workflow.domains.workflow.schemas.task import TaskTransferRequest

__all__ = ["router"]

router = BaseRouter(
    key="wf_task",
    prefix="/wf",
    tags=["wf-task"],
    dependencies=[Depends(require_auth)],
)

_REQUIRE_APPROVE = Depends(require_permission("wf:approve"))

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
EngineDep = Annotated[BaseWorkflowEngine, Depends(get_workflow_engine)]
TaskIdPath = Annotated[int, Path(ge=1, description="审批任务主键（雪花 ID，正整数）")]


def _error_data(reason: str, **extra: object) -> object:
    """构造业务异常随附数据（规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 标识字段。

    Returns:
        object: 内置容器数据映射。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def _to_summary(row: WfInstance) -> ProcessInstanceSummary:
    """ORM 实例行 → 实例摘要契约。

    Args:
        row: 实例行。

    Returns:
        ProcessInstanceSummary: 实例摘要。
    """
    return ProcessInstanceSummary(
        id=int(row.id),
        definition_key=str(row.definition_key),
        definition_version=int(row.definition_version),
        business_type=str(row.business_type),
        business_id=str(row.business_id),
        initiator_id=int(row.initiator_id),
        initiator_name=str(row.initiator_name),
        status=str(row.status),
        current_node_id=str(row.current_node_id),
        current_node_name=str(row.current_node_name),
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


@router.post("/tasks/{task_id}/transfer", dependencies=[_REQUIRE_APPROVE])
async def transfer_task(
    engine: EngineDep,
    uow: UowDep,
    task_id: TaskIdPath,
    req: TaskTransferRequest,
) -> ApiResponse[ProcessInstanceSummary]:
    """转办待办任务（旧任务取消、同节点新建目标任务并写转办记录）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        task_id: 原任务主键。
        req: 转办请求（目标审批人 / 意见）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 实例摘要。

    Raises:
        WorkflowTaskNotFoundError: 转办后实例摘要读取不到（数据不一致，60003）。
    """
    transferred = await engine.transfer_task(
        str(task_id),
        target_user_id=int(req.target_user_id),
        comment=req.comment,
    )
    instance_id = int(transferred.process_id)
    async with uow.begin():
        row = await WfInstanceRepository(uow.session).get(instance_id)
    if row is None:
        raise WorkflowTaskNotFoundError(
            "流程实例不存在",
            data=_error_data("instance_not_found", instance_id=str(instance_id)),
        )
    return ApiResponse.ok(_to_summary(row))
