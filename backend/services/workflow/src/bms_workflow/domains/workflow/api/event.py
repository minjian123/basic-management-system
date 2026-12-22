"""内部事件触发接口（03_05）：纯服务身份 + 必填 `Idempotency-Key`。

- `POST /api/v1/wf/internal/events/trigger`：消息定向匹配 / 信号广播唤醒等待中的捕获事件；
- 鉴权 `require_capability("workflow.workflow.event-trigger")`（能力分配 + 域归属；拒绝用户令牌 /
  网关代发票据 / 空主体）；
- 统一响应 `ApiResponse[WorkflowEventTriggerResult]`；业务失败 HTTP 200 + 工作流段业务码。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header

from bms_core.api.base import BaseRouter
from bms_core.api.capability import require_capability
from bms_core.api.deps import get_workflow_engine
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.idempotency.base import IDEMPOTENCY_HEADER
from bms_core.schemas.common import ApiResponse
from bms_core.workflow.base import BaseWorkflowEngine
from bms_core.workflow.base import WorkflowEventTriggerResultValue as CoreTriggerResult
from bms_workflow.capabilities import CAPABILITY_WORKFLOW_EVENT_TRIGGER
from bms_workflow.domains.workflow.api.action_support import mark_approve_audit_action
from bms_workflow.domains.workflow.schemas.event import (
    EventTriggerRequest,
    WorkflowEventInstanceResult,
    WorkflowEventTriggerResult,
)

__all__ = ["internal_router"]

internal_router = BaseRouter(
    key="wf_event_internal",
    prefix="/wf",
    tags=["wf-event-internal"],
)

EngineDep = Annotated[BaseWorkflowEngine, Depends(get_workflow_engine)]
IdempotencyKeyHeader = Annotated[
    str,
    Header(
        alias=IDEMPOTENCY_HEADER,
        min_length=1,
        max_length=128,
        description="写接口幂等键（必填；缺失 / 空白 / 超长 10001）",
    ),
]


def _to_result_schema(result: CoreTriggerResult) -> WorkflowEventTriggerResult:
    """核心契约触发结果 → 接口响应模型。

    Args:
        result: 核心契约触发结果（值对象）。

    Returns:
        WorkflowEventTriggerResult: API 响应模型。
    """
    instances: ConcurrentStableList[WorkflowEventInstanceResult] = ConcurrentStableList()
    for item in result.instances:
        instances.add(
            WorkflowEventInstanceResult(
                wait_id=int(item.wait_id),
                instance_id=int(item.instance_id),
                node_id=item.node_id,
                outcome=item.outcome,
                instance_status=item.instance_status,
                current_node_id=item.current_node_id,
            )
        )
    return WorkflowEventTriggerResult(
        event_type=result.event_type,
        event_name=result.event_name,
        status=result.status,
        matched=result.matched,
        triggered=result.triggered,
        skipped=result.skipped,
        expired=result.expired,
        canceled=result.canceled,
        failed=result.failed,
        truncated=result.truncated,
        instances=instances,
    )


@internal_router.post(
    "/internal/events/trigger",
    dependencies=[
        Depends(mark_approve_audit_action),
        Depends(require_capability(CAPABILITY_WORKFLOW_EVENT_TRIGGER)),
    ],
)
async def trigger_workflow_event(
    engine: EngineDep,
    req: EventTriggerRequest,
    idempotency_key: IdempotencyKeyHeader,
) -> ApiResponse[WorkflowEventTriggerResult]:
    """内部事件触发（消息定向匹配 / 信号广播；能力分配鉴权 + 必填幂等键）。

    Args:
        engine: 应用装配的工作流引擎。
        req: 触发请求（事件类型 / 名称 / 关联键 / 业务绑定 / 负载 / 触发引用）。
        idempotency_key: 写接口幂等键请求头（必填）。

    Returns:
        ApiResponse[WorkflowEventTriggerResult]: 逐等待行触发结果摘要。
    """
    result = await engine.trigger_event(
        req.event_type,
        req.event_name,
        correlation_key=req.correlation_key,
        business_type=req.business_type,
        business_id=req.business_id,
        payload=req.payload,
        trigger_ref=req.trigger_ref,
        idempotency_key=idempotency_key,
    )
    return ApiResponse.ok(_to_result_schema(result))
