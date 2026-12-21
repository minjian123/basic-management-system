"""工作流统一发件箱入口：事件载荷契约校验 + 信封构造 + 待办通知入队。

- 事件写入复用业务写事务会话与注入的发件箱；发件箱未注入时跳过（沿用既有单测口径）；
- 事件载荷按平台登记契约经 `validate_event_payload` 校验，不合规抛 `EventContractError` 随事务回滚；
- 通知请求复用 `enqueue_notification_request`（同事务）；无租户上下文跳过并告警，不阻断业务。
"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.context import get_current_trace_id
from bms_core.core.exceptions import EventContractError
from bms_core.core.logging import get_logger
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_id_str
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.notification.request import enqueue_notification_request
from bms_core.outbox.base import BaseOutboxStore
from bms_workflow.domains.workflow.services.publishing.catalog import (
    InstanceEventContext,
    build_task_notification,
)

__all__ = ["enqueue_task_notification", "enqueue_workflow_event"]

_LOGGER = get_logger("bms.workflow.engine")

# 进程内首个事件写入前确保平台默认事件契约已登记（应用装配已登记时幂等；直调服务层单测无装配时兜底）。
register_platform_event_contracts()


async def enqueue_workflow_event(
    session: DbSession,
    outbox: BaseOutboxStore | None,
    *,
    event_type: str,
    aggregate_key: str,
    payload: ConcurrentStableDict[str, object],
) -> None:
    """在业务事务内校验载荷契约并写一条 `wf.*` 事件到发件箱。

    Args:
        session: 业务写事务会话。
        outbox: 发件箱存储（None 跳过）。
        event_type: 事件类型（须已登记平台契约）。
        aggregate_key: 聚合键（实例主键字符串 / 定义键）。
        payload: 事件载荷（按契约字段规格构造）。

    Raises:
        EventContractError: 事件未登记契约或载荷不符合契约字段规格。
    """
    if outbox is None:
        return
    contract = resolve_event_contract(event_type)
    if contract is None:
        raise EventContractError(f"事件未登记契约：{event_type}")
    errors = validate_event_payload(contract, payload)
    if errors:
        raise EventContractError(f"事件载荷不符合契约（{event_type}）：" + "；".join(errors))
    await outbox.enqueue(
        session,
        EventEnvelope(
            event_type=event_type,
            payload=ConcurrentStableDict(payload),
            tenant_id=current_tenant_id_str(),
            trace_id=get_current_trace_id(),
            aggregate_key=aggregate_key,
        ),
    )


async def enqueue_task_notification(
    session: DbSession,
    outbox: BaseOutboxStore | None,
    *,
    context: InstanceEventContext,
    task_id: int,
    node_id: str,
    node_name: str,
    assignee_id: int,
) -> None:
    """在业务事务内为待办任务写一条 `notification.requested` 审批通知请求。

    Args:
        session: 业务写事务会话。
        outbox: 发件箱存储（None 跳过）。
        context: 实例事件上下文。
        task_id: 待办任务主键（`biz_id`）。
        node_id: BPMN 节点标识（日志用）。
        node_name: 节点名称（标题 / 正文）。
        assignee_id: 收件审批人用户主键。
    """
    if outbox is None:
        return
    tenant_id = current_tenant_id_str()
    if not tenant_id:
        _LOGGER.warning(
            "workflow_task_notification_skipped",
            reason="tenant_missing",
            instance_id=context.instance_id,
            task_id=task_id,
            node_id=node_id,
            user_id=assignee_id,
        )
        return
    request = build_task_notification(
        context,
        task_id=task_id,
        node_name=node_name,
        assignee_id=assignee_id,
    )
    await enqueue_notification_request(session, request, tenant_id=tenant_id, outbox=outbox)
