"""审批任务接口（03_02 / 03_03 / 03_04）：任务审批动作与转办端点。

- `POST /api/v1/wf/tasks/{task_id}/approve`：登录态 + `wf:approve`，`action=approve/reject/comment`，
  驳回用 `reject_mode`（`previous` / `node` / `terminate`）与 `target_node_id` 表达三种去向；
- `POST /api/v1/wf/tasks/{task_id}/transfer`：转办待办；
- `Idempotency-Key` 请求头必填（03_04 起缺失 / 空白 / 超长 10001；重复提交回放首次结果）；
- 响应统一 `ProcessInstanceSummary`（优先取引擎首次摘要载荷）；业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Path

from bms_core.api.base import BaseRouter, require_auth
from bms_core.api.deps import get_uow, get_workflow_engine
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.serialization import normalize_collections
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_HEADER
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.workflow.base import BaseWorkflowEngine, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.api.action_support import attachment_payload, require_operator
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceSummary
from bms_workflow.domains.workflow.schemas.task import TaskApproveRequest, TaskTransferRequest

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
IdempotencyKeyHeader = Annotated[
    str,
    Header(
        alias=IDEMPOTENCY_HEADER,
        min_length=1,
        max_length=128,
        description="写接口幂等键（必填；缺失 / 空白 / 超长 10001）",
    ),
]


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


async def _read_summary(uow: DbUnitOfWork, instance_id: int) -> ProcessInstanceSummary:
    """读取动作完成后的实例摘要。

    Args:
        uow: 请求级工作单元。
        instance_id: 实例主键。

    Returns:
        ProcessInstanceSummary: 实例摘要。

    Raises:
        WorkflowTaskNotFoundError: 读取不到实例行（数据不一致，60003）。
    """
    async with uow.begin():
        row = await WfInstanceRepository(uow.session).get(instance_id)
    if row is None:
        raise WorkflowTaskNotFoundError(
            "流程实例不存在",
            data=_error_data("instance_not_found", instance_id=str(instance_id)),
        )
    return _to_summary(row)


async def _summary_from_result(performed: ProcessInstance, uow: DbUnitOfWork) -> ProcessInstanceSummary:
    """优先从引擎首次摘要载荷还原响应，缺失时回落读库组装。

    Args:
        performed: 引擎返回的实例投影。
        uow: 请求级工作单元。

    Returns:
        ProcessInstanceSummary: 实例摘要（幂等回放返回首次完整摘要）。
    """
    payload = performed.summary_payload
    if payload is not None:
        return ProcessInstanceSummary.model_validate(payload)
    return await _read_summary(uow, int(performed.process_id))


@router.post("/tasks/{task_id}/approve", dependencies=[_REQUIRE_APPROVE])
async def approve_task(
    engine: EngineDep,
    uow: UowDep,
    task_id: TaskIdPath,
    req: TaskApproveRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[ProcessInstanceSummary]:
    """任务审批动作（同意 / 驳回 / 评论；驳回支持三种去向；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        task_id: 任务主键。
        req: 审批动作请求。
        idempotency_key: 写接口幂等键（必填）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 操作后的实例摘要。
    """
    operator = require_operator("task_not_found")
    performed = await engine.complete_task(
        str(task_id),
        action=WorkflowAction(req.action),
        variables=req.variables,
        comment=req.comment,
        attachments=attachment_payload(req.attachments),
        reject_mode=req.reject_mode,
        target_node_id=req.target_node_id,
        operator_id=operator,
        idempotency_key=idempotency_key,
    )
    summary = await _summary_from_result(performed, uow)
    return ApiResponse.ok(summary)


@router.post("/tasks/{task_id}/transfer", dependencies=[_REQUIRE_APPROVE])
async def transfer_task(
    engine: EngineDep,
    uow: UowDep,
    task_id: TaskIdPath,
    req: TaskTransferRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[ProcessInstanceSummary]:
    """转办待办任务（旧任务取消、同节点新建目标任务并写转办记录；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        task_id: 原任务主键。
        req: 转办请求（目标审批人 / 意见）。
        idempotency_key: 写接口幂等键（必填）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 实例摘要。
    """
    operator = require_operator("task_not_found")
    transferred = await engine.transfer_task(
        str(task_id),
        target_user_id=int(req.target_user_id),
        comment=req.comment,
        operator_id=operator,
        idempotency_key=idempotency_key,
    )
    summary = await _summary_from_result(transferred, uow)
    return ApiResponse.ok(summary)
