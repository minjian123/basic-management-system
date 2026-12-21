"""工作流查询接口（04_01 / 05_03）：个人任务中心、实例列表、内部待办计数与产品按业务反查。

- 个人任务中心 `GET /api/v1/wf/tasks/todo`、`GET /api/v1/wf/tasks/done`、`GET /api/v1/wf/instances/mine`：
  登录态 + `wf:query`，按当前登录用户固有过滤；
- 实例列表 `GET /api/v1/wf/instances`：登录态 + `wf:query`，支持状态多值 IN 与多条件精确筛选；
- 内部待办计数 `GET /api/v1/wf/internal/todo-count`：能力或 `platform` 服务白名单，按显式 `user_id`
  返回 `{count}`（与待办列表可见集合同口径）；
- 产品按业务反查 `GET /api/v1/wf/internal/instances`：能力分配鉴权 `workflow.workflow.instance-query`，
  必填 `business_type` / `business_id`，可选状态多值 / 流程标识 / 分页，返回实例摘要分页；
- 统一响应 `ApiResponse`、分页 `BasePageResponse`；参数非法 `10001`；本模块查询路由须先于详情路由登记。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Query

from bms_core.api.base import BaseRouter, page_query, require_auth
from bms_core.api.capability import require_capability, require_capability_or_service
from bms_core.api.deps import get_uow
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_core.workflow.base import WORKFLOW_STATUS
from bms_workflow.capabilities import CAPABILITY_WORKFLOW_INSTANCE_QUERY, CAPABILITY_WORKFLOW_TODO_COUNT
from bms_workflow.domains.workflow.api.action_support import require_operator
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceSummary
from bms_workflow.domains.workflow.schemas.process import PROCESS_DEFINITION_KEY_PATTERN
from bms_workflow.domains.workflow.schemas.query import TodoCountResponse, WorkflowTaskItem

__all__ = ["business_router", "internal_router", "router"]

router = BaseRouter(
    key="wf_query",
    prefix="/wf",
    tags=["wf-query"],
    dependencies=[Depends(require_auth)],
)

internal_router = BaseRouter(
    key="wf_query_internal",
    prefix="/wf",
    tags=["wf-query-internal"],
    dependencies=[Depends(require_capability_or_service(CAPABILITY_WORKFLOW_TODO_COUNT, "platform"))],
)

business_router = BaseRouter(
    key="wf_business_internal",
    prefix="/wf",
    tags=["wf-business-internal"],
    dependencies=[Depends(require_capability(CAPABILITY_WORKFLOW_INSTANCE_QUERY))],
)

_REQUIRE_QUERY = Depends(require_permission("wf:query"))

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]

BusinessTypeQuery = Annotated[str | None, Query(min_length=1, max_length=64, description="业务类型（精确筛选）")]
BusinessIdQuery = Annotated[str | None, Query(min_length=1, max_length=64, description="业务单据标识（精确筛选）")]
RequiredBusinessTypeQuery = Annotated[str, Query(min_length=1, max_length=64, description="业务类型（必填，精确匹配）")]
RequiredBusinessIdQuery = Annotated[
    str, Query(min_length=1, max_length=64, description="业务单据标识（必填，精确匹配）")
]
DefinitionKeyQuery = Annotated[
    str | None,
    Query(pattern=PROCESS_DEFINITION_KEY_PATTERN, max_length=64, description="流程标识（精确筛选）"),
]
StatusQuery = Annotated[
    str | None,
    Query(
        max_length=128,
        description="实例状态（逗号分隔多值 IN：running / finished / rejected / abnormal）",
    ),
]
InitiatorIdQuery = Annotated[int | None, Query(gt=0, description="发起人用户标识（正整数）")]
StartAtQuery = Annotated[datetime | None, Query(description="时间下限（ISO 8601 UTC）")]
EndAtQuery = Annotated[datetime | None, Query(description="时间上限（ISO 8601 UTC）")]
UserIdQuery = Annotated[int, Query(gt=0, description="用户主键（由调用方服务身份担保）")]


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


def _task_item(task: WfTask, instance: WfInstance) -> WorkflowTaskItem:
    """任务行 + 实例行 → 个人任务中心条目契约。

    Args:
        task: 任务行。
        instance: 所属实例行。

    Returns:
        WorkflowTaskItem: 任务条目（嵌套实例摘要）。
    """
    return WorkflowTaskItem(
        id=int(task.id),
        instance_id=int(task.instance_id),
        node_instance_id=int(task.node_instance_id),
        node_id=str(task.node_id),
        node_name=str(task.node_name),
        assignee_id=int(task.assignee_id),
        assignee_name=str(task.assignee_name),
        status=str(task.status),
        deadline=task.deadline,
        completed_at=task.completed_at,
        created_at=task.created_at,
        instance=_to_summary(instance),
    )


def _normalize_utc(value: datetime | None) -> datetime | None:
    """把请求时间归一为 UTC 无时区值（与数据库 UTC 存储口径一致）。

    Args:
        value: 请求时间（可空；带时区则转换为 UTC，无时区按 UTC 处理）。

    Returns:
        datetime | None: 归一后的 UTC 时间。
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _parse_range(start_at: datetime | None, end_at: datetime | None) -> tuple[datetime | None, datetime | None]:
    """归一时间区间并校验上下界顺序。

    Args:
        start_at: 时间下限。
        end_at: 时间上限。

    Returns:
        tuple[datetime | None, datetime | None]: （归一后的下限, 上限）。

    Raises:
        ParamError: `start_at > end_at`（10001）。
    """
    start = _normalize_utc(start_at)
    end = _normalize_utc(end_at)
    if start is not None and end is not None and start > end:
        raise ParamError("时间范围非法：start_at 不能晚于 end_at")
    return start, end


def _parse_statuses(raw: str | None) -> ConcurrentStableList[str] | None:
    """解析实例状态多值参数（逗号分隔 IN 语义，去重并校验闭集）。

    Args:
        raw: 原始 `status` 查询参数（可空）。

    Returns:
        ConcurrentStableList[str] | None: 去重后的状态清单；未传返回 None。

    Raises:
        ParamError: 空值 / 含闭集外状态（10001）。
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        raise ParamError("status 不能为空")
    statuses: ConcurrentStableList[str] = ConcurrentStableList()
    for part in text.split(","):
        value = part.strip()
        if not value or value not in WORKFLOW_STATUS:
            raise ParamError(f"实例状态非法：{part}")
        if value not in statuses:
            statuses.add(value)
    return statuses


@router.get("/tasks/todo", dependencies=[_REQUIRE_QUERY])
async def list_my_todo_tasks(
    uow: UowDep,
    page: PageDep,
    business_type: BusinessTypeQuery = None,
    business_id: BusinessIdQuery = None,
    definition_key: DefinitionKeyQuery = None,
    start_at: StartAtQuery = None,
    end_at: EndAtQuery = None,
) -> ApiResponse[BasePageResponse[WorkflowTaskItem]]:
    """我的待办分页查询（当前用户 pending 任务且实例 running）。

    Args:
        uow: 请求级工作单元。
        page: 分页与排序参数。
        business_type: 业务类型精确筛选。
        business_id: 业务单据标识精确筛选。
        definition_key: 流程标识精确筛选。
        start_at: 任务创建时间下限（UTC）。
        end_at: 任务创建时间上限（UTC）。

    Returns:
        ApiResponse[BasePageResponse[WorkflowTaskItem]]: 待办分页条目。
    """
    operator = require_operator("operator_missing")
    start, end = _parse_range(start_at, end_at)
    async with uow.begin():
        rows, total = await WfTaskRepository(uow.session).page_todo_for_assignee(
            page,
            assignee_id=operator,
            business_type=business_type,
            business_id=business_id,
            definition_key=definition_key,
            start_at=start,
            end_at=end,
        )
        items = ConcurrentStableList(_task_item(task, instance) for task, instance in rows)
    return ApiResponse.ok(BasePageResponse[WorkflowTaskItem](list=items, total=total, page=page.page, size=page.size))


@router.get("/tasks/done", dependencies=[_REQUIRE_QUERY])
async def list_my_done_tasks(
    uow: UowDep,
    page: PageDep,
    business_type: BusinessTypeQuery = None,
    business_id: BusinessIdQuery = None,
    definition_key: DefinitionKeyQuery = None,
    start_at: StartAtQuery = None,
    end_at: EndAtQuery = None,
) -> ApiResponse[BasePageResponse[WorkflowTaskItem]]:
    """我的已办分页查询（当前用户已完成任务，不限实例状态）。

    Args:
        uow: 请求级工作单元。
        page: 分页与排序参数。
        business_type: 业务类型精确筛选。
        business_id: 业务单据标识精确筛选。
        definition_key: 流程标识精确筛选。
        start_at: 任务完成时间下限（UTC）。
        end_at: 任务完成时间上限（UTC）。

    Returns:
        ApiResponse[BasePageResponse[WorkflowTaskItem]]: 已办分页条目。
    """
    operator = require_operator("operator_missing")
    start, end = _parse_range(start_at, end_at)
    async with uow.begin():
        rows, total = await WfTaskRepository(uow.session).page_done_for_assignee(
            page,
            assignee_id=operator,
            business_type=business_type,
            business_id=business_id,
            definition_key=definition_key,
            start_at=start,
            end_at=end,
        )
        items = ConcurrentStableList(_task_item(task, instance) for task, instance in rows)
    return ApiResponse.ok(BasePageResponse[WorkflowTaskItem](list=items, total=total, page=page.page, size=page.size))


@router.get("/instances/mine", dependencies=[_REQUIRE_QUERY])
async def list_my_instances(
    uow: UowDep,
    page: PageDep,
    status: StatusQuery = None,
    business_type: BusinessTypeQuery = None,
    business_id: BusinessIdQuery = None,
    definition_key: DefinitionKeyQuery = None,
    start_at: StartAtQuery = None,
    end_at: EndAtQuery = None,
) -> ApiResponse[BasePageResponse[ProcessInstanceSummary]]:
    """我发起的流程实例分页查询（当前用户 initiator_id 固有过滤）。

    Args:
        uow: 请求级工作单元。
        page: 分页与排序参数。
        status: 实例状态（逗号分隔多值 IN）。
        business_type: 业务类型精确筛选。
        business_id: 业务单据标识精确筛选。
        definition_key: 流程标识精确筛选。
        start_at: 启动时间下限（UTC）。
        end_at: 启动时间上限（UTC）。

    Returns:
        ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页。
    """
    operator = require_operator("operator_missing")
    statuses = _parse_statuses(status)
    start, end = _parse_range(start_at, end_at)
    async with uow.begin():
        rows, total = await WfInstanceRepository(uow.session).page_filtered(
            page,
            statuses=statuses,
            business_type=business_type,
            business_id=business_id,
            initiator_id=operator,
            definition_key=definition_key,
            start_at=start,
            end_at=end,
        )
        items = ConcurrentStableList(_to_summary(row) for row in rows)
    return ApiResponse.ok(
        BasePageResponse[ProcessInstanceSummary](list=items, total=total, page=page.page, size=page.size)
    )


@router.get("/instances", dependencies=[_REQUIRE_QUERY])
async def list_process_instances(
    uow: UowDep,
    page: PageDep,
    status: StatusQuery = None,
    business_type: BusinessTypeQuery = None,
    business_id: BusinessIdQuery = None,
    initiator_id: InitiatorIdQuery = None,
    definition_key: DefinitionKeyQuery = None,
    start_at: StartAtQuery = None,
    end_at: EndAtQuery = None,
) -> ApiResponse[BasePageResponse[ProcessInstanceSummary]]:
    """管理端流程实例分页查询（状态多值 IN 与多条件精确筛选）。

    Args:
        uow: 请求级工作单元。
        page: 分页与排序参数。
        status: 实例状态（逗号分隔多值 IN）。
        business_type: 业务类型精确筛选。
        business_id: 业务单据标识精确筛选。
        initiator_id: 发起人用户标识精确筛选。
        definition_key: 流程标识精确筛选。
        start_at: 启动时间下限（UTC）。
        end_at: 启动时间上限（UTC）。

    Returns:
        ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页。
    """
    statuses = _parse_statuses(status)
    start, end = _parse_range(start_at, end_at)
    async with uow.begin():
        rows, total = await WfInstanceRepository(uow.session).page_filtered(
            page,
            statuses=statuses,
            business_type=business_type,
            business_id=business_id,
            initiator_id=initiator_id,
            definition_key=definition_key,
            start_at=start,
            end_at=end,
        )
        items = ConcurrentStableList(_to_summary(row) for row in rows)
    return ApiResponse.ok(
        BasePageResponse[ProcessInstanceSummary](list=items, total=total, page=page.page, size=page.size)
    )


@business_router.get("/internal/instances")
async def query_business_instances(
    uow: UowDep,
    page: PageDep,
    business_type: RequiredBusinessTypeQuery,
    business_id: RequiredBusinessIdQuery,
    status: StatusQuery = None,
    definition_key: DefinitionKeyQuery = None,
) -> ApiResponse[BasePageResponse[ProcessInstanceSummary]]:
    """按业务单据反查流程实例分页（产品能力契约：业务键必填，状态 / 流程标识可选筛选）。

    Args:
        uow: 请求级工作单元。
        page: 分页与排序参数。
        business_type: 业务类型（必填，精确匹配）。
        business_id: 业务单据标识（必填，精确匹配）。
        status: 实例状态（逗号分隔多值 IN）。
        definition_key: 流程标识精确筛选。

    Returns:
        ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页（结果 = status + ended_at）。
    """
    statuses = _parse_statuses(status)
    async with uow.begin():
        rows, total = await WfInstanceRepository(uow.session).page_filtered(
            page,
            statuses=statuses,
            business_type=business_type,
            business_id=business_id,
            definition_key=definition_key,
        )
        items = ConcurrentStableList(_to_summary(row) for row in rows)
    return ApiResponse.ok(
        BasePageResponse[ProcessInstanceSummary](list=items, total=total, page=page.page, size=page.size)
    )


@internal_router.get("/internal/todo-count")
async def internal_todo_count(
    uow: UowDep,
    user_id: UserIdQuery,
) -> ApiResponse[TodoCountResponse]:
    """按显式用户取待办计数（服务间专用，与待办列表可见集合同口径）。

    Args:
        uow: 请求级工作单元。
        user_id: 用户主键（由调用方服务身份担保）。

    Returns:
        ApiResponse[TodoCountResponse]: 统一响应，data 为 `{count}`。
    """
    async with uow.begin():
        count = await WfTaskRepository(uow.session).count_pending_for_assignee(int(user_id))
    return ApiResponse.ok(TodoCountResponse(count=count))
