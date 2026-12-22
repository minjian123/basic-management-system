"""内部事件触发幂等回执信封纯函数（03_05）：版本化回执、指纹与结果拼装 / 还原。

- Redis 值统一写入 `wf-event-trigger-v1` 信封（`schema` / `fingerprint` / `result`），
  同键同指纹回放首次结构化触发结果；同键异请求按冲突处理（60005）；
- 本模块只做纯数据构造与校验，不触碰数据库 / Redis。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.objects import BaseValueObject
from bms_core.core.serialization import normalize_collections
from bms_core.workflow.base import WorkflowEventInstanceResultValue, WorkflowEventTriggerResultValue

__all__ = [
    "EVENT_TRIGGER_ENVELOPE_SCHEMA",
    "EventTriggerEnvelope",
    "build_event_trigger_envelope",
    "compute_event_fingerprint",
    "event_envelope_to_result",
    "event_result_to_payload",
    "parse_event_trigger_envelope",
    "result_from_payload",
]

EVENT_TRIGGER_ENVELOPE_SCHEMA = "wf-event-trigger-v1"
"""事件触发幂等回执信封结构版本。"""


@dataclass(frozen=True)
class EventTriggerEnvelope(BaseValueObject):
    """解析后的事件触发幂等回执信封。"""

    fingerprint: str
    """规范化请求指纹（SHA-256 十六进制）。"""

    result: ConcurrentStableDict[str, object]
    """首次触发结果载荷（与 `WorkflowEventTriggerResultValue` 字段对齐）。"""


def compute_event_fingerprint(fields: ConcurrentStableDict[str, object]) -> str:
    """计算事件触发请求指纹（排序 JSON + SHA-256）。

    Args:
        fields: 请求参数规范化映射（事件类型 / 名称 / 关联键 / 业务绑定 / 负载 / 引用）。

    Returns:
        str: 64 位小写十六进制摘要。
    """
    from bms_workflow.domains.workflow.services.idempotency.envelope import compute_request_fingerprint

    return compute_request_fingerprint(fields)


def event_result_to_payload(result: WorkflowEventTriggerResultValue) -> ConcurrentStableDict[str, object]:
    """触发结果值对象 → JSON 纯数据载荷。

    Args:
        result: 触发结果值对象。

    Returns:
        ConcurrentStableDict[str, object]: 可写入 Redis / JSON 的结果载荷。
    """
    instances: ConcurrentStableList[object] = ConcurrentStableList()
    for item in result.instances:
        entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        entry.set("wait_id", item.wait_id)
        entry.set("instance_id", item.instance_id)
        entry.set("node_id", item.node_id)
        entry.set("outcome", item.outcome)
        entry.set("instance_status", item.instance_status)
        entry.set("current_node_id", item.current_node_id)
        instances.add(entry)
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("event_type", result.event_type)
    payload.set("event_name", result.event_name)
    payload.set("status", result.status)
    payload.set("matched", result.matched)
    payload.set("triggered", result.triggered)
    payload.set("skipped", result.skipped)
    payload.set("expired", result.expired)
    payload.set("canceled", result.canceled)
    payload.set("failed", result.failed)
    payload.set("truncated", result.truncated)
    payload.set("instances", instances)
    normalized = normalize_collections(payload)
    return cast("ConcurrentStableDict[str, object]", normalized)


def build_event_trigger_envelope(
    *,
    fingerprint: str,
    result: ConcurrentStableDict[str, object],
) -> ConcurrentStableDict[str, object]:
    """组装版本化触发回执信封。

    Args:
        fingerprint: 请求指纹。
        result: 首次触发结果载荷。

    Returns:
        ConcurrentStableDict[str, object]: 可写入 Redis 的信封映射。
    """
    envelope: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    envelope.set("schema", EVENT_TRIGGER_ENVELOPE_SCHEMA)
    envelope.set("fingerprint", fingerprint)
    envelope.set("result", result)
    return envelope


def _int_of(value: object) -> int | None:
    """读取非负整数（非法返回 None）。

    Args:
        value: 原始字段值。

    Returns:
        int | None: 合法非负整数；非法返回 None。
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return int(value)


def result_from_payload(payload: object) -> WorkflowEventTriggerResultValue | None:
    """把结果载荷还原为触发结果值对象（非法结构返回 None）。

    Args:
        payload: 结果载荷映射（object；非映射按非法处理）。

    Returns:
        WorkflowEventTriggerResultValue | None: 合法结果；结构非法返回 None。
    """
    if not isinstance(payload, Mapping):
        return None
    mapping = cast("Mapping[str, object]", payload)
    event_type = mapping.get("event_type")
    event_name = mapping.get("event_name")
    status = mapping.get("status")
    truncated = mapping.get("truncated")
    if (
        not isinstance(event_type, str)
        or not isinstance(event_name, str)
        or not isinstance(status, str)
        or not isinstance(truncated, bool)
    ):
        return None
    counters: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for key in ("matched", "triggered", "skipped", "expired", "canceled", "failed"):
        parsed = _int_of(mapping.get(key))
        if parsed is None:
            return None
        counters.set(key, parsed)
    raw_instances = mapping.get("instances")
    if not isinstance(raw_instances, list | tuple | ConcurrentStableList):
        return None
    instances: ConcurrentStableList[WorkflowEventInstanceResultValue] = ConcurrentStableList()
    for raw in cast("list[object] | tuple[object, ...] | ConcurrentStableList[object]", raw_instances):
        if not isinstance(raw, Mapping):
            return None
        item = cast("Mapping[str, object]", raw)
        wait_id = item.get("wait_id")
        instance_id = item.get("instance_id")
        node_id = item.get("node_id")
        outcome = item.get("outcome")
        instance_status = item.get("instance_status")
        current_node_id = item.get("current_node_id")
        if not all(
            isinstance(value, str)
            for value in (wait_id, instance_id, node_id, outcome, instance_status, current_node_id)
        ):
            return None
        instances.add(
            WorkflowEventInstanceResultValue(
                wait_id=cast("str", wait_id),
                instance_id=cast("str", instance_id),
                node_id=cast("str", node_id),
                outcome=cast("str", outcome),
                instance_status=cast("str", instance_status),
                current_node_id=cast("str", current_node_id),
            )
        )
    return WorkflowEventTriggerResultValue(
        event_type=event_type,
        event_name=event_name,
        status=status,
        matched=counters.get("matched", 0),
        triggered=counters.get("triggered", 0),
        skipped=counters.get("skipped", 0),
        expired=counters.get("expired", 0),
        canceled=counters.get("canceled", 0),
        failed=counters.get("failed", 0),
        truncated=truncated,
        instances=instances,
    )


def parse_event_trigger_envelope(payload: object) -> EventTriggerEnvelope | None:
    """解析并校验触发幂等回执信封（非法 / 结构不符返回 None）。

    Args:
        payload: `IdempotencyStore.load` 返回的原始载荷。

    Returns:
        EventTriggerEnvelope | None: 合法信封；非法返回 None。
    """
    if not isinstance(payload, Mapping):
        return None
    data = cast("Mapping[str, object]", payload)
    if data.get("schema") != EVENT_TRIGGER_ENVELOPE_SCHEMA:
        return None
    fingerprint = data.get("fingerprint")
    raw_result = data.get("result")
    if not isinstance(fingerprint, str) or not fingerprint or not isinstance(raw_result, Mapping):
        return None
    normalized_raw = normalize_collections(cast("Mapping[object, object]", raw_result))
    result = ConcurrentStableDict(cast("Mapping[str, object]", normalized_raw))
    if result_from_payload(result) is None:
        return None
    return EventTriggerEnvelope(fingerprint=fingerprint, result=result)


def event_envelope_to_result(envelope: EventTriggerEnvelope) -> WorkflowEventTriggerResultValue | None:
    """回执信封还原为触发结果（非法结果返回 None）。

    Args:
        envelope: 已解析信封。

    Returns:
        WorkflowEventTriggerResultValue | None: 触发结果；结果非法返回 None。
    """
    return result_from_payload(envelope.result)
