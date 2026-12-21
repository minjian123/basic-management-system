"""流程实例接口（03_01 / 03_03 / 03_04）：启动、详情节点序列、撤回、异常中止恢复与审批记录查询。

- 管理端启动 `POST /api/v1/wf/instances`：登录态 + `wf:approve`；`Idempotency-Key` 请求头必填，
  发起人取当前登录用户；
- 内部启动 `POST /api/v1/wf/internal/instances`：纯服务身份 JWT（拒绝用户令牌 / 网关代发票据 /
  空主体），发起人由请求体 `initiator_id` 指定；
- 实例详情 `GET /api/v1/wf/instances/{instance_id}`：登录态 + `wf:query`，摘要 + 固定版本
  `bpmn_xml`（含 DI）+ `abnormal_reason` + 人工节点序列 `nodes` + `withdrawable` / `approvable`；
- 实例撤回 `POST /api/v1/wf/instances/{instance_id}/withdraw`：登录态 + `wf:approve`，仅发起人；
- 异常实例人工中止 / 恢复 `POST /api/v1/wf/instances/{instance_id}/abort`、`.../resume`：
  登录态 + `wf:manage`，仅 `abnormal` 实例可调用，幂等键必填；
- 审批记录 `GET /api/v1/wf/instances/{instance_id}/records`：登录态 + `wf:query`，分页 / 排序；
- 全部写接口 `Idempotency-Key` 必填，响应摘要优先取引擎首次摘要载荷；统一响应 `ApiResponse`；
  业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Path

from bms_core.api.base import (
    DEFAULT_GATEWAY_SERVICE_IDENTITY,
    BaseRouter,
    page_query,
    require_auth,
    require_service,
)
from bms_core.api.deps import get_uow, get_workflow_engine
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import get_current_user_id
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_HEADER
from bms_core.oauth.verify import VerifiedToken
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.schemas.pagination import BasePageQuery, BasePageResponse
from bms_core.workflow.base import BaseWorkflowEngine, ProcessInstance
from bms_core.workflow.errors import WorkflowDefinitionNotFoundError
from bms_workflow.domains.workflow.api.action_support import (
    attachment_payload,
    mark_approve_audit_action,
    require_operator,
)
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.instance import (
    InstanceNodeItem,
    ProcessInstanceDetail,
    ProcessInstanceInternalStartRequest,
    ProcessInstanceManageRequest,
    ProcessInstanceStartRequest,
    ProcessInstanceSummary,
    ProcessInstanceWithdrawRequest,
)
from bms_workflow.domains.workflow.schemas.record import ApprovalAttachment, WorkflowRecordItem
from bms_workflow.domains.workflow.services.sequence.graph import parse_sequence_graph
from bms_workflow.domains.workflow.services.sequence.nodes import build_instance_nodes

__all__ = ["internal_router", "router"]

router = BaseRouter(
    key="wf_instance",
    prefix="/wf",
    tags=["wf-instance"],
    dependencies=[Depends(require_auth)],
)

internal_router = BaseRouter(
    key="wf_instance_internal",
    prefix="/wf",
    tags=["wf-instance-internal"],
)

_REQUIRE_APPROVE = Depends(require_permission("wf:approve"))
_REQUIRE_QUERY = Depends(require_permission("wf:query"))
_REQUIRE_MANAGE = Depends(require_permission("wf:manage"))

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
EngineDep = Annotated[BaseWorkflowEngine, Depends(get_workflow_engine)]
PageDep = Annotated[BasePageQuery, Depends(page_query)]
InstanceIdPath = Annotated[int, Path(ge=1, description="流程实例主键（雪花 ID，正整数）")]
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


async def _verify_service_caller(
    verified: Annotated[VerifiedToken, Depends(require_service())],
) -> None:
    """校验内部启动调用方为纯服务身份（拒绝网关代发票据与空主体）。

    Args:
        verified: 服务身份声明（`require_service()` 仅接受 `aud=service` 服务 JWT）。

    Raises:
        PermissionError: 服务身份缺少服务标识，或为网关代发票据。
    """
    service = str(verified.service or "").strip()
    if not service or service == DEFAULT_GATEWAY_SERVICE_IDENTITY:
        raise BizPermissionError("服务身份无效或为网关代发票据，不得调用内部启动接口")


async def _summary_from_result(uow: DbUnitOfWork, performed: ProcessInstance) -> ProcessInstanceSummary:
    """优先从引擎首次摘要载荷还原响应，缺失时回落读库组装。

    Args:
        uow: 请求级工作单元。
        performed: 引擎返回的实例投影（幂等回放附带首次摘要）。

    Returns:
        ProcessInstanceSummary: 实例摘要。
    """
    payload = performed.summary_payload
    if payload is not None:
        return ProcessInstanceSummary.model_validate(payload)
    instance_id = int(performed.process_id)
    async with uow.begin():
        row = await WfInstanceRepository(uow.session).get(instance_id)
    if row is None:
        raise WorkflowDefinitionNotFoundError(
            "流程实例不存在",
            data=_error_data("instance_not_found", instance_id=str(instance_id)),
        )
    return _to_summary(row)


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


def _to_detail(
    row: WfInstance,
    bpmn_xml: str,
    *,
    nodes: ConcurrentStableList[InstanceNodeItem],
    withdrawable: bool,
    approvable: bool,
) -> ProcessInstanceDetail:
    """ORM 实例行 + 固定版本 XML + 节点序列 → 实例详情契约。

    Args:
        row: 实例行。
        bpmn_xml: 固定版本定义 XML（含 DI）。
        nodes: 人工审批节点序列。
        withdrawable: 当前用户可撤回。
        approvable: 当前用户可审批。

    Returns:
        ProcessInstanceDetail: 实例详情。
    """
    summary = _to_summary(row)
    return ProcessInstanceDetail(
        **summary.model_dump(),
        bpmn_xml=bpmn_xml,
        abnormal_reason=row.abnormal_reason,
        nodes=nodes,
        withdrawable=withdrawable,
        approvable=approvable,
    )


def _is_withdrawable(instance: WfInstance, user_id: int | None) -> bool:
    """判定当前用户可否撤回实例（发起人且实例运行中）。

    Args:
        instance: 实例行。
        user_id: 当前用户标识（可空）。

    Returns:
        bool: 可撤回返回 True。
    """
    return str(instance.status) == "running" and user_id is not None and int(instance.initiator_id) == user_id


async def _is_approvable(session: DbSession, instance: WfInstance, user_id: int | None) -> bool:
    """判定当前用户可否审批实例（存在该实例待办且实例运行中）。

    Args:
        session: 请求级会话。
        instance: 实例行。
        user_id: 当前用户标识（可空）。

    Returns:
        bool: 可审批返回 True。
    """
    if str(instance.status) != "running" or user_id is None:
        return False
    return await WfTaskRepository(session).exists_pending_for_assignee(int(instance.id), user_id)


def _record_to_item(row: WfRecord) -> WorkflowRecordItem:
    """ORM 审批记录行 → 记录查询契约条目。

    Args:
        row: 审批记录行。

    Returns:
        WorkflowRecordItem: 记录条目（雪花 ID 字符串输出、附件对象数组）。
    """
    attachments: ConcurrentStableList[ApprovalAttachment] = ConcurrentStableList()
    for raw in row.attachments:
        attachments.add(ApprovalAttachment.model_validate(normalize_collections(raw)))
    return WorkflowRecordItem(
        id=int(row.id),
        instance_id=int(row.instance_id),
        task_id=int(row.task_id) if row.task_id is not None else None,
        node_instance_id=int(row.node_instance_id) if row.node_instance_id is not None else None,
        node_id=str(row.node_id) if row.node_id is not None else "",
        node_name=str(row.node_name) if row.node_name is not None else "",
        assignee_id=int(row.assignee_id),
        assignee_name=str(row.assignee_name),
        action=str(row.action),
        comment=row.comment,
        attachments=attachments,
        target_node_id=row.target_node_id,
        transfer_to_id=int(row.transfer_to_id) if row.transfer_to_id is not None else None,
        transfer_to_name=row.transfer_to_name,
        target_task_id=int(row.target_task_id) if row.target_task_id is not None else None,
        created_at=row.created_at,
    )


async def _start_and_read_summary(
    *,
    engine: BaseWorkflowEngine,
    uow: DbUnitOfWork,
    proxy: ProcessInstanceStartRequest,
    initiator_id: int | None,
    idempotency_key: str,
) -> ProcessInstanceSummary:
    """调用引擎启动实例并读取实例摘要（含幂等首次结果回放后的既有实例）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元（读取实例摘要）。
        proxy: 启动请求。
        initiator_id: 发起人用户标识（管理端 None 由引擎取当前用户）。
        idempotency_key: 启动幂等键。

    Returns:
        ProcessInstanceSummary: 实例摘要。

    Raises:
        WorkflowDefinitionNotFoundError: 启动后读取不到实例行（数据不一致）。
    """
    started: ProcessInstance = await engine.start(
        proxy.definition_key,
        business_type=proxy.business_type,
        business_id=proxy.business_id,
        variables=proxy.variables,
        idempotency_key=idempotency_key,
        initiator_id=initiator_id,
        initiator_name=proxy.initiator_name,
    )
    return await _summary_from_result(uow, started)


@router.post("/instances", dependencies=[_REQUIRE_APPROVE])
async def start_process_instance(
    engine: EngineDep,
    uow: UowDep,
    req: ProcessInstanceStartRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[ProcessInstanceSummary]:
    """管理端启动流程实例（最新已发布版本；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        req: 启动请求。
        idempotency_key: 启动幂等键请求头。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 实例摘要。
    """
    summary = await _start_and_read_summary(
        engine=engine,
        uow=uow,
        proxy=req,
        initiator_id=None,
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(summary)


@internal_router.post(
    "/internal/instances",
    dependencies=[Depends(mark_approve_audit_action), Depends(_verify_service_caller)],
)
async def internal_start_process_instance(
    engine: EngineDep,
    uow: UowDep,
    req: ProcessInstanceInternalStartRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[ProcessInstanceSummary]:
    """内部服务身份启动流程实例（发起人由请求体提供；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        req: 内部启动请求。
        idempotency_key: 启动幂等键请求头。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 实例摘要。
    """
    summary = await _start_and_read_summary(
        engine=engine,
        uow=uow,
        proxy=req,
        initiator_id=int(req.initiator_id),
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(summary)


@router.get("/instances/{instance_id}", dependencies=[_REQUIRE_QUERY])
async def get_process_instance(
    uow: UowDep,
    instance_id: InstanceIdPath,
) -> ApiResponse[ProcessInstanceDetail]:
    """取流程实例详情（摘要 + 固定版本 XML + 异常原因 + 人工节点序列 + 可操作标记）。

    Args:
        uow: 请求级工作单元。
        instance_id: 实例主键。

    Returns:
        ApiResponse[ProcessInstanceDetail]: 实例详情。

    Raises:
        WorkflowDefinitionNotFoundError: 实例或固定版本定义行不存在（60001）。
    """
    async with uow.begin():
        instance = await WfInstanceRepository(uow.session).get(instance_id)
        if instance is None:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data("instance_not_found", instance_id=str(instance_id)),
            )
        process = await WfProcessRepository(uow.session).get(int(instance.process_id))
        if process is None:
            raise WorkflowDefinitionNotFoundError(
                "流程定义的固定版本不存在",
                data=_error_data(
                    "definition_not_found",
                    instance_id=str(instance_id),
                    definition_key=str(instance.definition_key),
                    definition_version=int(instance.definition_version),
                ),
            )
        rows = await WfInstanceNodeRepository(uow.session).list_for_instance(instance_id)
        graph = parse_sequence_graph(str(process.bpmn_xml))
        task_deadlines = await WfTaskRepository(uow.session).deadlines_by_node_instance(instance_id)
        nodes = build_instance_nodes(graph, rows, instance.engine_snapshot, task_deadlines=task_deadlines)
        current_user = get_current_user_id()
        detail = _to_detail(
            instance,
            str(process.bpmn_xml),
            nodes=nodes,
            withdrawable=_is_withdrawable(instance, current_user),
            approvable=await _is_approvable(uow.session, instance, current_user),
        )
        return ApiResponse.ok(detail)


@router.post("/instances/{instance_id}/withdraw", dependencies=[_REQUIRE_APPROVE])
async def withdraw_process_instance(
    engine: EngineDep,
    uow: UowDep,
    instance_id: InstanceIdPath,
    req: ProcessInstanceWithdrawRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[ProcessInstanceSummary]:
    """撤回流程实例（仅发起人且实例运行中；写 withdraw 记录并置 rejected；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        instance_id: 实例主键。
        req: 撤回请求（意见 / 附件）。
        idempotency_key: 写接口幂等键（必填）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 撤回后的实例摘要。
    """
    operator = require_operator("not_initiator")
    withdrawn = await engine.withdraw_instance(
        str(instance_id),
        operator_id=operator,
        comment=req.comment,
        attachments=attachment_payload(req.attachments),
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(await _summary_from_result(uow, withdrawn))


@router.post("/instances/{instance_id}/abort", dependencies=[_REQUIRE_MANAGE])
async def abort_process_instance(
    engine: EngineDep,
    uow: UowDep,
    instance_id: InstanceIdPath,
    idempotency_key: IdempotencyKeyHeader,
    req: ProcessInstanceManageRequest | None = None,
) -> ApiResponse[ProcessInstanceSummary]:
    """人工中止异常实例（仅 abnormal 可中止；取消待办、跳过节点、置 rejected 并保留诊断；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        instance_id: 实例主键。
        idempotency_key: 写接口幂等键（必填）。
        req: 可选管理操作意见（仅入操作日志参数）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 中止后的实例摘要（`status="rejected"`）。
    """
    operator = require_operator("operator_missing")
    aborted = await engine.abort_instance(
        str(instance_id),
        operator_id=operator,
        comment=req.comment if req is not None else None,
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(await _summary_from_result(uow, aborted))


@router.post("/instances/{instance_id}/resume", dependencies=[_REQUIRE_MANAGE])
async def resume_process_instance(
    engine: EngineDep,
    uow: UowDep,
    instance_id: InstanceIdPath,
    idempotency_key: IdempotencyKeyHeader,
    req: ProcessInstanceManageRequest | None = None,
) -> ApiResponse[ProcessInstanceSummary]:
    """人工恢复异常实例（仅 abnormal 可恢复；基于快照重放并对齐待办；幂等键必填）。

    Args:
        engine: 应用装配的工作流引擎。
        uow: 请求级工作单元。
        instance_id: 实例主键。
        idempotency_key: 写接口幂等键（必填）。
        req: 可选管理操作意见（仅入操作日志参数）。

    Returns:
        ApiResponse[ProcessInstanceSummary]: 恢复后的实例摘要（`status="running"` / `"finished"`）。
    """
    operator = require_operator("operator_missing")
    resumed = await engine.resume_instance(
        str(instance_id),
        operator_id=operator,
        comment=req.comment if req is not None else None,
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(await _summary_from_result(uow, resumed))


@router.get("/instances/{instance_id}/records", dependencies=[_REQUIRE_QUERY])
async def list_instance_records(
    uow: UowDep,
    instance_id: InstanceIdPath,
    page: PageDep,
) -> ApiResponse[BasePageResponse[WorkflowRecordItem]]:
    """实例审批记录分页查询（按推进顺序，支持排序白名单）。

    Args:
        uow: 请求级工作单元。
        instance_id: 实例主键。
        page: 分页与排序参数。

    Returns:
        ApiResponse[BasePageResponse[WorkflowRecordItem]]: 审批记录分页。

    Raises:
        WorkflowDefinitionNotFoundError: 实例不存在（60001）。
    """
    async with uow.begin():
        instance = await WfInstanceRepository(uow.session).get(instance_id)
        if instance is None:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data("instance_not_found", instance_id=str(instance_id)),
            )
        rows, total = await WfRecordRepository(uow.session).page_for_instance(page, instance_id)
        items = ConcurrentStableList(_record_to_item(row) for row in rows)
    return ApiResponse.ok(BasePageResponse[WorkflowRecordItem](list=items, total=total, page=page.page, size=page.size))
