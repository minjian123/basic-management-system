"""事件等待与事件节点同步辅助（03_05）：所有写路径同事务维护等待行与节点行。

- `sync_event_waits`：按引擎当前等待描述对齐 `wf_event_wait` 与事件节点 `wf_instance_node`
  （缺失创建、匹配保留刷新到期 / 关联键、消失取消、触发节点完成、剩余事件节点跳过）；
- `cancel_event_waits`：实例终态动作取消全部等待行并跳过事件节点；
- 本模块只做仓储读写编排，事务边界归调用方写事务。
"""

from __future__ import annotations

from datetime import datetime

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.db.session import DbSession
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstanceNode
from bms_workflow.domains.workflow.repositories.event import WfEventWaitRepository
from bms_workflow.domains.workflow.repositories.instance import WfInstanceNodeRepository
from bms_workflow.domains.workflow.services.engine.spiff_runtime import WaitingEvent

__all__ = [
    "EVENT_NODE_TYPES",
    "cancel_event_waits",
    "sync_event_waits",
]

EVENT_NODE_TYPES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"startEvent", "intermediateCatchEvent", "boundaryEvent", "receiveTask", "eventBasedGateway"}
)
"""等待事件节点类型集合（与 `wf_instance_node.node_type` 对齐）。"""


def _values(**fields: object) -> ConcurrentStableDict[str, object]:
    """把关键字字段组装为仓储更新映射。

    Args:
        **fields: 字段名与取值。

    Returns:
        ConcurrentStableDict[str, object]: 更新值映射。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in fields.items():
        values.set(key, value)
    return values


def _wait_key(node_instance_id: int, event_type: str, event_name: str) -> str:
    """等待匹配键（节点实例 + 事件类型 + 事件名）。

    Args:
        node_instance_id: 事件节点实例主键。
        event_type: 事件类型。
        event_name: 事件名（定时为空串）。

    Returns:
        str: 内部匹配键。
    """
    return f"{node_instance_id}|{event_type}|{event_name}"


def _correlation_key_of(descriptor: WaitingEvent, business_id: str) -> str:
    """计算等待行关联键：定时空串；消息 / 信号自定义变量优先，否则业务单据标识。

    Args:
        descriptor: 等待事件描述。
        business_id: 实例业务单据标识。

    Returns:
        str: 关联键（≤128）。
    """
    if descriptor.event_type == "timer":
        return ""
    raw = descriptor.correlation_value if descriptor.correlation_value else business_id
    return str(raw)[:128]


async def sync_event_waits(
    session: DbSession,
    *,
    instance_id: int,
    descriptors: ConcurrentStableList[WaitingEvent],
    business_id: str,
    now: datetime,
    completed_node_instance_ids: ConcurrentStableSet[int] | None = None,
) -> None:
    """按等待描述同步等待行与事件节点行（同一业务写事务内调用）。

    Args:
        session: 业务写事务会话。
        instance_id: 流程实例主键。
        descriptors: 引擎当前等待事件描述（遍历序）。
        business_id: 实例业务单据标识（默认关联键）。
        now: 当前 UTC naive 时刻。
        completed_node_instance_ids: 本次已触发完成的节点实例主键集合（可空；仅不再被描述复用时置完成）。
    """
    node_repo = WfInstanceNodeRepository(session)
    wait_repo = WfEventWaitRepository(session)
    existing_nodes = await node_repo.list_for_instance(instance_id)
    existing_waits = await wait_repo.list_waiting_for_instance(instance_id)
    grouped_descriptors: ConcurrentStableDict[str, ConcurrentStableList[WaitingEvent]] = ConcurrentStableDict()
    for descriptor in descriptors:
        bucket: ConcurrentStableList[WaitingEvent] | None = grouped_descriptors.get(descriptor.node_id)
        if bucket is None:
            bucket = ConcurrentStableList()
            grouped_descriptors.set(descriptor.node_id, bucket)
        bucket.add(descriptor)
    active_event_nodes: ConcurrentStableDict[str, ConcurrentStableList[WfInstanceNode]] = ConcurrentStableDict()
    occurrences: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    max_sequence = 0
    for node in existing_nodes:
        node_id = str(node.node_id)
        max_sequence = max(max_sequence, int(node.sequence_no))
        occurrences.set(node_id, max(occurrences.get(node_id, 0), int(node.occurrence)))
        if str(node.status) == "active" and str(node.node_type) in EVENT_NODE_TYPES:
            bucket_nodes: ConcurrentStableList[WfInstanceNode] | None = active_event_nodes.get(node_id)
            if bucket_nodes is None:
                bucket_nodes = ConcurrentStableList()
                active_event_nodes.set(node_id, bucket_nodes)
            bucket_nodes.add(node)
    waits_by_key: ConcurrentStableDict[str, ConcurrentStableList[WfEventWait]] = ConcurrentStableDict()
    for wait in existing_waits:
        key = _wait_key(int(wait.node_instance_id), str(wait.event_type), str(wait.event_name))
        bucket_waits: ConcurrentStableList[WfEventWait] | None = waits_by_key.get(key)
        if bucket_waits is None:
            bucket_waits = ConcurrentStableList()
            waits_by_key.set(key, bucket_waits)
        bucket_waits.add(wait)
    kept_wait_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
    used_node_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
    for node_id, group in grouped_descriptors.items():
        node_row: WfInstanceNode | None = None
        reusable = active_event_nodes.get(node_id)
        if reusable and len(reusable) > 0:
            node_row = reusable.pop(0)
        if node_row is None:
            first = group[0]
            next_occurrence = occurrences.get(node_id, 0) + 1
            occurrences.set(node_id, next_occurrence)
            max_sequence += 1
            node_row = await node_repo.create(
                instance_id=instance_id,
                node_id=node_id,
                node_name=first.node_name[:128],
                node_type=first.node_type,
                occurrence=next_occurrence,
                sequence_no=max_sequence,
                status="active",
                sign_type="any",
                signed_total=0,
                signed_done=0,
                assignees=ConcurrentStableList(),
                rejected_target_node_id=None,
                entered_at=now,
                completed_at=None,
            )
        used_node_ids.add(int(node_row.id))
        for descriptor in group:
            key = _wait_key(int(node_row.id), descriptor.event_type, descriptor.event_name)
            wait_bucket: ConcurrentStableList[WfEventWait] | None = waits_by_key.get(key)
            wait_row: WfEventWait | None = None
            if wait_bucket and len(wait_bucket) > 0:
                wait_row = wait_bucket.pop(0)
            correlation_key = _correlation_key_of(descriptor, business_id)
            due_at = descriptor.due_at if descriptor.event_type == "timer" else None
            if wait_row is not None:
                kept_wait_ids.add(int(wait_row.id))
                if str(wait_row.due_at) != str(due_at) or str(wait_row.correlation_key) != correlation_key:
                    await wait_repo.update(int(wait_row.id), due_at=due_at, correlation_key=correlation_key)
                continue
            created: WfEventWait = await wait_repo.create(
                instance_id=instance_id,
                node_instance_id=int(node_row.id),
                node_id=descriptor.node_id,
                event_type=descriptor.event_type,
                event_name=descriptor.event_name[:128],
                correlation_key=correlation_key,
                due_at=due_at,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict[str, object](),
            )
            kept_wait_ids.add(int(created.id))
    for wait in existing_waits:
        if int(wait.id) in kept_wait_ids:
            continue
        await wait_repo.transition_if_waiting(
            int(wait.id),
            values=_values(status="canceled"),
        )
    completed = completed_node_instance_ids if completed_node_instance_ids is not None else ConcurrentStableSet()
    for node in existing_nodes:
        if str(node.status) != "active" or str(node.node_type) not in EVENT_NODE_TYPES:
            continue
        node_pk = int(node.id)
        if node_pk in used_node_ids:
            continue
        if node_pk in completed:
            await node_repo.update_if_active(node_pk, values=_values(status="done", completed_at=now))
            continue
        await node_repo.update_if_active(node_pk, values=_values(status="skipped", completed_at=now))


async def cancel_event_waits(session: DbSession, *, instance_id: int, now: datetime) -> None:
    """实例终态动作取消全部等待行并跳过仍 active 的事件节点行。

    Args:
        session: 业务写事务会话。
        instance_id: 流程实例主键。
        now: 当前 UTC naive 时刻。
    """
    wait_repo = WfEventWaitRepository(session)
    node_repo = WfInstanceNodeRepository(session)
    waits = await wait_repo.list_waiting_for_instance(instance_id)
    for wait in waits:
        await wait_repo.transition_if_waiting(int(wait.id), values=_values(status="canceled"))
    nodes = await node_repo.list_for_instance(instance_id)
    for node in nodes:
        if str(node.status) != "active" or str(node.node_type) not in EVENT_NODE_TYPES:
            continue
        await node_repo.update_if_active(int(node.id), values=_values(status="skipped", completed_at=now))
