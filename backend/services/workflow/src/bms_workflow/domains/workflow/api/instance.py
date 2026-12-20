"""流程实例接口（03_01）：管理端 / 内部服务身份启动与最小实例详情。

- 管理端启动 `POST /api/v1/wf/instances`：登录态 + `wf:approve`；`Idempotency-Key` 请求头必填，
  发起人取当前登录用户；
- 内部启动 `POST /api/v1/wf/internal/instances`：纯服务身份 JWT（拒绝用户令牌 / 网关代发票据 /
  空主体），发起人由请求体 `initiator_id` 指定；
- 实例详情 `GET /api/v1/wf/instances/{instance_id}`：登录态 + `wf:query`，返回摘要 + 固定版本
  `bpmn_xml`（含 DI）+ `abnormal_reason`；节点序列由 03_03 增量扩展、审批记录由 04_01 增加；
- 统一响应 `ApiResponse`；业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Path

from bms_core.api.base import (
    DEFAULT_GATEWAY_SERVICE_IDENTITY,
    BaseRouter,
    require_auth,
    require_service,
)
from bms_core.api.deps import get_uow, get_workflow_engine
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.core.serialization import normalize_collections
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.base import IDEMPOTENCY_HEADER
from bms_core.oauth.verify import VerifiedToken
from bms_core.permission.base import require_permission
from bms_core.schemas.common import ApiResponse
from bms_core.workflow.base import BaseWorkflowEngine, ProcessInstance
from bms_core.workflow.errors import WorkflowDefinitionNotFoundError
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.schemas.instance import (
    ProcessInstanceDetail,
    ProcessInstanceInternalStartRequest,
    ProcessInstanceStartRequest,
    ProcessInstanceSummary,
)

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

UowDep = Annotated[DbUnitOfWork, Depends(get_uow)]
EngineDep = Annotated[BaseWorkflowEngine, Depends(get_workflow_engine)]
InstanceIdPath = Annotated[int, Path(ge=1, description="流程实例主键（雪花 ID，正整数）")]
IdempotencyKeyHeader = Annotated[
    str,
    Header(alias=IDEMPOTENCY_HEADER, min_length=1, max_length=128, description="启动幂等键（必填）"),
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


def _to_detail(row: WfInstance, bpmn_xml: str) -> ProcessInstanceDetail:
    """ORM 实例行 + 固定版本 XML → 实例详情契约。

    Args:
        row: 实例行。
        bpmn_xml: 固定版本定义 XML（含 DI）。

    Returns:
        ProcessInstanceDetail: 实例详情。
    """
    summary = _to_summary(row)
    return ProcessInstanceDetail(
        **summary.model_dump(),
        bpmn_xml=bpmn_xml,
        abnormal_reason=row.abnormal_reason,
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
    instance_id = int(started.process_id)
    async with uow.begin():
        row = await WfInstanceRepository(uow.session).get(instance_id)
    if row is None:
        raise WorkflowDefinitionNotFoundError(
            "流程实例不存在",
            data=_error_data("instance_not_found", instance_id=str(instance_id)),
        )
    return _to_summary(row)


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


@internal_router.post("/internal/instances", dependencies=[Depends(_verify_service_caller)])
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
    """取流程实例最小详情（摘要 + 固定版本定义 XML + 异常原因）。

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
        return ApiResponse.ok(_to_detail(instance, str(process.bpmn_xml)))
