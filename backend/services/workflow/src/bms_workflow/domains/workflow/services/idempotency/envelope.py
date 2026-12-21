"""工作流写接口幂等信封纯函数（03_04）：版本化信封、请求指纹、匹配与投影还原。

- Redis 值统一写入版本化信封（`schema` / `operation` / `scope` / `actor_id` / `fingerprint` /
  `result` / `summary`），重复请求按操作 / 范围 / 操作人 / 指纹比对后回放首次结果；
- 数据库仍保留原始请求头幂等键，唯一约束兜底；Redis 失效或过期时由服务层双向查
  `wf_record` / `wf_instance` 回放或识别冲突；
- 本模块只做纯数据构造与校验（不触碰数据库 / Redis），投影与摘要还原为引擎契约对象。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.objects import BaseValueObject
from bms_core.core.serialization import normalize_collections
from bms_core.workflow.base import ProcessInstance

__all__ = [
    "IDEMPOTENCY_ENVELOPE_SCHEMA",
    "OP_ABORT",
    "OP_APPROVE",
    "OP_COMMENT",
    "OP_REJECT",
    "OP_RESUME",
    "OP_START",
    "OP_TRANSFER",
    "OP_WITHDRAW",
    "OP_WITHDRAW_TASK",
    "SCOPE_INSTANCE",
    "SCOPE_START",
    "SCOPE_TASK",
    "IdempotencyEnvelope",
    "build_idempotency_envelope",
    "compute_request_fingerprint",
    "envelope_matches",
    "envelope_to_instance",
    "parse_idempotency_envelope",
    "projection_from_payload",
    "projection_to_payload",
]

IDEMPOTENCY_ENVELOPE_SCHEMA = "wf-idem-v1"
"""幂等信封结构版本（结构演进时递增并在解析器兼容旧版本）。"""

OP_START = "start"
"""幂等操作：流程实例启动。"""

OP_APPROVE = "approve"
"""幂等操作：任务同意。"""

OP_REJECT = "reject"
"""幂等操作：任务驳回。"""

OP_COMMENT = "comment"
"""幂等操作：任务评论。"""

OP_TRANSFER = "transfer"
"""幂等操作：任务转办。"""

OP_WITHDRAW = "withdraw"
"""幂等操作：实例撤回。"""

OP_WITHDRAW_TASK = "withdraw_task"
"""幂等操作：任务级兼容撤回（记录动作仍为 `withdraw`，按任务范围匹配）。"""

OP_ABORT = "abort"
"""幂等操作：异常实例人工中止。"""

OP_RESUME = "resume"
"""幂等操作：异常实例人工恢复。"""

SCOPE_TASK = "task"
"""幂等范围：任务级（同意 / 驳回 / 评论 / 转办 / 任务级兼容撤回）。"""

SCOPE_INSTANCE = "instance"
"""幂等范围：实例级（实例撤回 / 中止 / 恢复）。"""

SCOPE_START = "start"
"""幂等范围：启动业务键（业务类型 + 业务单据）。"""


@dataclass(frozen=True)
class IdempotencyEnvelope(BaseValueObject):
    """解析后的幂等信封（不可变值对象）。"""

    operation: str
    """操作类型（见 `OP_*` 常量）。"""

    scope_kind: str
    """范围类型（`task` / `instance` / `start`）。"""

    scope_id: str
    """范围标识（任务 ID / 实例 ID / 启动业务键）。"""

    actor_id: str
    """操作人用户标识字符串（无上下文为空串）。"""

    fingerprint: str
    """规范化请求指纹（SHA-256 十六进制）。"""

    result: ConcurrentStableDict[str, object]
    """首次结果实例投影载荷。"""

    summary: ConcurrentStableDict[str, object] | None = None
    """首次完整实例摘要载荷（缺省 None 时由调用方回落读库）。"""


def compute_request_fingerprint(fields: ConcurrentStableDict[str, object]) -> str:
    """计算规范化请求指纹（排序 JSON + SHA-256）。

    Args:
        fields: 请求参数映射（操作 / 范围 / 操作人 / 动作特有参数）。

    Returns:
        str: 64 位小写十六进制摘要。
    """
    normalized = normalize_collections(fields)
    raw = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_idempotency_envelope(
    *,
    operation: str,
    scope_kind: str,
    scope_id: str,
    actor_id: str,
    fingerprint: str,
    result: ConcurrentStableDict[str, object],
    summary: ConcurrentStableDict[str, object] | None,
) -> ConcurrentStableDict[str, object]:
    """组装版本化幂等信封。

    Args:
        operation: 操作类型。
        scope_kind: 范围类型。
        scope_id: 范围标识。
        actor_id: 操作人用户标识字符串。
        fingerprint: 请求指纹。
        result: 首次结果实例投影载荷。
        summary: 首次完整实例摘要载荷（可空）。

    Returns:
        ConcurrentStableDict[str, object]: 可写入 Redis 的信封映射（调用方保存前再规整）。
    """
    scope: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    scope.set("kind", scope_kind)
    scope.set("id", scope_id)
    envelope: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    envelope.set("schema", IDEMPOTENCY_ENVELOPE_SCHEMA)
    envelope.set("operation", operation)
    envelope.set("scope", scope)
    envelope.set("actor_id", actor_id)
    envelope.set("fingerprint", fingerprint)
    envelope.set("result", result)
    envelope.set("summary", summary)
    return envelope


def _stable_mapping(raw: object) -> ConcurrentStableDict[str, object]:
    """把普通映射规整为并发安全插入序字典（嵌套值保持 JSON 纯数据）。

    Args:
        raw: 普通映射（来自 JSON 解析或内存载荷）。

    Returns:
        ConcurrentStableDict[str, object]: 并发安全字典。
    """
    normalized = cast("Mapping[str, object]", normalize_collections(raw))
    return ConcurrentStableDict(normalized)


def parse_idempotency_envelope(payload: object) -> IdempotencyEnvelope | None:
    """解析并校验版本化幂等信封（非法 / 结构不符返回 None）。

    Args:
        payload: `IdempotencyStore.load` 返回的原始载荷。

    Returns:
        IdempotencyEnvelope | None: 合法信封；非法返回 None。
    """
    if not isinstance(payload, Mapping):
        return None
    data = cast("Mapping[str, object]", payload)
    if data.get("schema") != IDEMPOTENCY_ENVELOPE_SCHEMA:
        return None
    operation = data.get("operation")
    actor_id = data.get("actor_id")
    fingerprint = data.get("fingerprint")
    if not isinstance(operation, str) or not isinstance(actor_id, str) or not isinstance(fingerprint, str):
        return None
    scope_raw = data.get("scope")
    result_raw = data.get("result")
    if not isinstance(scope_raw, Mapping) or not isinstance(result_raw, Mapping):
        return None
    scope = cast("Mapping[str, object]", scope_raw)
    scope_kind = scope.get("kind")
    scope_id = scope.get("id")
    if not isinstance(scope_kind, str) or not isinstance(scope_id, str):
        return None
    result = _stable_mapping(cast("Mapping[str, object]", result_raw))
    summary_raw = data.get("summary")
    summary: ConcurrentStableDict[str, object] | None = None
    if summary_raw is not None:
        if not isinstance(summary_raw, Mapping):
            return None
        summary = _stable_mapping(cast("Mapping[str, object]", summary_raw))
    return IdempotencyEnvelope(
        operation=operation,
        scope_kind=scope_kind,
        scope_id=scope_id,
        actor_id=actor_id,
        fingerprint=fingerprint,
        result=result,
        summary=summary,
    )


def envelope_matches(
    envelope: IdempotencyEnvelope,
    *,
    operation: str,
    scope_kind: str,
    scope_id: str,
    actor_id: str,
    fingerprint: str,
) -> bool:
    """校验信封是否对应本次请求（操作 / 范围 / 操作人 / 指纹全部一致）。

    Args:
        envelope: 已解析信封。
        operation: 本次操作类型。
        scope_kind: 本次范围类型。
        scope_id: 本次范围标识。
        actor_id: 本次操作人字符串。
        fingerprint: 本次请求指纹。

    Returns:
        bool: 全部一致返回 True。
    """
    return (
        envelope.operation == operation
        and envelope.scope_kind == scope_kind
        and envelope.scope_id == scope_id
        and envelope.actor_id == actor_id
        and envelope.fingerprint == fingerprint
    )


def projection_to_payload(instance: ProcessInstance) -> ConcurrentStableDict[str, object]:
    """实例契约为投影映射（首次结果 `result` 载荷）。

    Args:
        instance: 实例契约投影。

    Returns:
        ConcurrentStableDict[str, object]: 投影载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("process_id", instance.process_id)
    payload.set("definition_key", instance.definition_key)
    payload.set("business_type", instance.business_type)
    payload.set("business_id", instance.business_id)
    payload.set("current_node", instance.current_node)
    payload.set("status", instance.status)
    return payload


def projection_from_payload(payload: ConcurrentStableDict[str, object]) -> ProcessInstance:
    """投影载荷还原为实例契约（缺失字段回落空串 / running）。

    Args:
        payload: 投影映射。

    Returns:
        ProcessInstance: 实例契约投影。
    """
    return ProcessInstance(
        process_id=str(payload.get("process_id") or ""),
        definition_key=str(payload.get("definition_key") or ""),
        business_type=str(payload.get("business_type") or ""),
        business_id=str(payload.get("business_id") or ""),
        current_node=str(payload.get("current_node") or ""),
        status=str(payload.get("status") or "running"),
    )


def envelope_to_instance(envelope: IdempotencyEnvelope) -> ProcessInstance:
    """信封还原为附带首次摘要的实例契约投影。

    Args:
        envelope: 已解析信封。

    Returns:
        ProcessInstance: 实例契约投影（有摘要时附带 `summary_payload`）。
    """
    projection = projection_from_payload(envelope.result)
    if envelope.summary is None:
        return projection
    return replace(projection, summary_payload=envelope.summary)
