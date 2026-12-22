"""工作流事件驱动编排（03_05）：消息 / 信号内部触发、定时到期扫描与等待记录生命周期。

- 复用 `WorkflowEngineService` 的会话开启器 / 实例锁 / 线程池 / 快照编解码 / 审批人解析 /
  CAS 与条件更新 / 发件箱 / 指标与异常置位；本模块只编排事件匹配、投递、结果汇总与幂等回执；
- 触发接口强制幂等键时使用租户隔离 Redis 回执信封（`wf-event-trigger-v1`）；最终幂等由
  `wf_event_wait` 条件更新（仅 `waiting` 可迁移）+ 实例锁兜底；未匹配返回成功 `unmatched`；
- 定时扫描按 `due_at <= now` 取到期等待行，逐行同事务推进并登记下一周期等待；保留期清理
  仅软删除终态等待行。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportMissingTypeStubs=false

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import get_current_tenant
from bms_core.core.exceptions import ParamError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.idempotency.base import IdempotencyStore, build_idempotency_key
from bms_core.models.base import utc_now
from bms_core.workflow.base import (
    WorkflowEventInstanceResultValue,
    WorkflowEventTriggerResultValue,
)
from bms_core.workflow.errors import (
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowTaskActionError,
)
from bms_workflow.domains.workflow.models.instance import WfEventWait
from bms_workflow.domains.workflow.repositories.event import WfEventWaitRepository
from bms_workflow.domains.workflow.repositories.instance import WfInstanceNodeRepository, WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.errors import AssigneeResolutionError
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.snapshot import SNAPSHOT_SCHEMA_VERSION
from bms_workflow.domains.workflow.services.engine.spiff_runtime import classify_expression_error
from bms_workflow.domains.workflow.services.event.envelope import (
    build_event_trigger_envelope,
    compute_event_fingerprint,
    event_envelope_to_result,
    event_result_to_payload,
    parse_event_trigger_envelope,
)
from bms_workflow.domains.workflow.services.event.waits import sync_event_waits
from bms_workflow.domains.workflow.services.publishing import (
    INSTANCE_FINISHED_EVENT,
    InstanceEventContext,
    build_instance_finished_payload,
)

__all__ = [
    "EVENT_RETENTION_DEFAULT_DAYS",
    "EVENT_SCAN_BATCH_DEFAULT",
    "EVENT_TRIGGER_MAX_MATCHES_DEFAULT",
    "EVENT_TYPE_MESSAGE",
    "EVENT_TYPE_SIGNAL",
    "EventScanSummary",
    "WorkflowEventService",
]

EVENT_TYPE_MESSAGE = "message"
"""内部触发事件类型：定向消息。"""

EVENT_TYPE_SIGNAL = "signal"
"""内部触发事件类型：广播信号。"""

EVENT_SCAN_BATCH_DEFAULT = 200
"""单次定时扫描到期等待行默认上限。"""

EVENT_TRIGGER_MAX_MATCHES_DEFAULT = 200
"""单次触发匹配等待行默认上限。"""

EVENT_RETENTION_DEFAULT_DAYS = 30
"""终态等待行默认保留天数。"""

IDEMPOTENCY_KEY_MAX_LENGTH = 128
"""写接口幂等键长度上限（与请求头契约一致）。"""

EVENT_PAYLOAD_MAX_CHARS = 65536
"""事件触发负载 JSON 文本长度上限。"""

_FINISHED_EVENT = "wf.instance.finished"
"""实例完成事件类型（现有契约 v1.0.0）。"""

_FINISHED_RESULT = "finished"
"""实例完成事件 `result` 取值。"""

_LOGGER = get_logger("bms.workflow.event")


@dataclass(frozen=True)
class EventScanSummary(BaseValueObject):
    """定时事件扫描摘要（作业输出与日志 / 指标同源）。"""

    scanned: int = 0
    """本轮到期候选等待行数。"""

    triggered: int = 0
    """成功推进并置 `triggered` 的等待行数。"""

    skipped: int = 0
    """锁内复判已非等待 / 无需推进的等待行数。"""

    expired: int = 0
    """实例非运行 / 快照无匹配而置 `expired` 的等待行数。"""

    failed: int = 0
    """引擎 / 快照 / 审批人解析失败并置实例 `abnormal` 的等待行数。"""

    cleaned: int = 0
    """按保留期软删除的终态等待行数。"""


@dataclass(frozen=True)
class _EventRequest(BaseValueObject):
    """规范化后的触发请求（服务层校验产物）。"""

    event_type: str
    event_name: str
    correlation_key: str | None
    business_type: str | None
    business_id: str | None
    payload: ConcurrentStableDict[str, object] | None
    trigger_ref: str | None
    fingerprint: str
    idempotency_key: str | None = None

    @property
    def effective_trigger_ref(self) -> str | None:
        """落等待行的触发引用（请求 `trigger_ref` 优先，缺省取幂等键原文）。"""
        return self.trigger_ref if self.trigger_ref is not None else self.idempotency_key


class _EventWaitConsumed(Exception, BaseFrameworkObject):
    """内部信号：写事务内候选等待行均已被并发处理（回滚并按当前状态回报）。"""


@dataclass(frozen=True)
class _DeliveryResult(BaseValueObject):
    """单个实例的事件投递结果（等待行结果映射 + 处理后的实例投影）。"""

    outcomes: ConcurrentStableDict[int, str]
    """等待行主键 → 结果分类（triggered / expired / canceled / skipped / failed）。"""

    instance_status: str = ""
    """处理后的实例状态（未知为空串）。"""

    current_node_id: str = ""
    """处理后的当前节点标识（未知为空串）。"""


def _param_error(reason: str, message: str) -> ParamError:
    """构造参数错误（10001，规整 data 为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        message: 中文提示。

    Returns:
        ParamError: 10001 参数异常。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    return ParamError(message, data=normalize_collections(data))


def _error_data(reason: str, **extra: object) -> Any:
    """构造业务异常随附数据（规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 标识字段。

    Returns:
        Any: 内置容器数据映射。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def _values(**fields: object) -> ConcurrentStableDict[str, object]:
    """把关键字字段组装为仓储更新映射。

    Args:
        **fields: 字段名与取值。

    Returns:
        ConcurrentStableDict[str, object]: 更新值映射。
    """
    values = ConcurrentStableDict[str, object]()
    for key, value in fields.items():
        values.set(key, value)
    return values


def _reason_of(error: WorkflowEngineError) -> str:
    """取引擎异常原因分类（未提供时回落 engine_error）。

    Args:
        error: 引擎异常。

    Returns:
        str: 原因分类。
    """
    raw_data = error.data
    if isinstance(raw_data, Mapping):
        raw = cast("Mapping[str, object]", raw_data).get("reason")
        if isinstance(raw, str):
            return raw
    return "engine_error"


def _outcome_of_status(status: str) -> str:
    """把等待行当前状态映射为结果分类（非 waiting 时）。

    Args:
        status: 等待行状态。

    Returns:
        str: `canceled` / `expired` / `skipped`。
    """
    if status == "canceled":
        return "canceled"
    if status == "expired":
        return "expired"
    return "skipped"


class WorkflowEventService(BaseFrameworkObject):
    """工作流事件驱动编排服务（内部触发 + 定时扫描 + 保留期清理）。"""

    def __init__(
        self,
        *,
        engine: WorkflowEngineService,
        idempotency: IdempotencyStore | None = None,
        max_matches: int = EVENT_TRIGGER_MAX_MATCHES_DEFAULT,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """初始化事件编排服务。

        Args:
            engine: 工作流引擎编排服务（复用会话 / 锁 / 运行时 / 发件箱 / 异常置位）。
            idempotency: 平台幂等存储（可选；None 跳过 Redis 回执）。
            max_matches: 单次触发最多匹配等待行数（≥1）。
            clock: UTC 时钟（测试可注入固定时间）。
        """
        self._engine = engine
        self._idempotency = idempotency
        self._max_matches = max(1, int(max_matches))
        self._clock = clock

    async def trigger_event(
        self,
        event_type: str,
        event_name: str,
        *,
        correlation_key: str | None = None,
        business_type: str | None = None,
        business_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
        trigger_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkflowEventTriggerResultValue:
        """内部事件触发入口（消息定向匹配 / 信号广播；强制幂等回执 + 等待状态幂等兜底）。

        Args:
            event_type: 事件类型（`message` / `signal`）。
            event_name: 事件名（1~128）。
            correlation_key: 关联键（消息自定义 / 业务关联键；可空）。
            business_type: 业务类型（与 business_id 成对时按业务绑定匹配消息）。
            business_id: 业务单据标识（与 business_type 成对时按业务绑定匹配消息）。
            payload: 事件负载（JSON 对象；可空）。
            trigger_ref: 外部触发引用（可空）。
            idempotency_key: 幂等键（HTTP 必填；服务直调可空）。

        Returns:
            WorkflowEventTriggerResultValue: 逐等待行结果与计数汇总。

        Raises:
            ParamError: 参数 / 幂等键非法（10001）。
            WorkflowDuplicateSubmissionError: 同键处理中 / 冲突（60005）。
        """
        started = time.perf_counter()
        request = self._validate_request(
            event_type=event_type,
            event_name=event_name,
            correlation_key=correlation_key,
            business_type=business_type,
            business_id=business_id,
            payload=payload,
            trigger_ref=trigger_ref,
            idempotency_key=idempotency_key,
        )
        redis_key: str | None = None
        acquired = False
        if idempotency_key is not None and self._idempotency is not None:
            redis_key = build_idempotency_key(key=idempotency_key, tenant=get_current_tenant())
            store = self._idempotency
            if not await store.begin(redis_key):
                cached = await store.load(redis_key)
                if cached is None:
                    raise WorkflowDuplicateSubmissionError(
                        "事件触发请求正在处理中，请勿重复提交",
                        data=_error_data(
                            reason="duplicate_submission",
                            event_type=request.event_type,
                            event_name=request.event_name,
                        ),
                    )
                envelope = parse_event_trigger_envelope(cached)
                if envelope is None or envelope.fingerprint != request.fingerprint:
                    raise WorkflowDuplicateSubmissionError(
                        "事件触发幂等键已被其他请求使用",
                        data=_error_data(
                            reason="idempotency_conflict",
                            event_type=request.event_type,
                            event_name=request.event_name,
                        ),
                    )
                replayed = cast("WorkflowEventTriggerResultValue", event_envelope_to_result(envelope))
                return replayed
            acquired = True
        try:
            result = await self._execute_trigger(request)
        except BaseException:
            if acquired and redis_key is not None:
                await self._release_key(redis_key)
            raise
        await self._observe_trigger(started=started, result=result)
        if acquired and redis_key is not None:
            envelope_payload = build_event_trigger_envelope(
                fingerprint=request.fingerprint,
                result=event_result_to_payload(result),
            )
            store = cast("IdempotencyStore", self._idempotency)
            try:
                await store.save(
                    redis_key,
                    cast("dict[str, object]", normalize_collections(envelope_payload)),
                )
            except BaseException:
                await self._release_key(redis_key)
                raise
        return result

    async def scan_due_timers(
        self,
        *,
        job_ref: str = "",
        limit: int = EVENT_SCAN_BATCH_DEFAULT,
        retention_days: int = EVENT_RETENTION_DEFAULT_DAYS,
    ) -> EventScanSummary:
        """扫描到期定时等待行并推进，顺带清理保留期到期的终态等待行。

        Args:
            job_ref: 作业引用（落等待行 `trigger_ref` 与日志）。
            limit: 单轮最多处理到期等待行数（≥1）。
            retention_days: 终态等待行保留天数（≥1）。

        Returns:
            EventScanSummary: 扫描摘要（候选 / 触发 / 跳过 / 过期 / 失败 / 清理数）。
        """
        started = time.perf_counter()
        now = self._clock()
        async with self._engine._sessions() as session:
            due_rows = await WfEventWaitRepository(session).list_due_timers(now, limit=max(1, int(limit)))
        scanned = 0
        triggered = 0
        skipped = 0
        expired = 0
        failed = 0
        for row in due_rows:
            scanned += 1
            outcome = await self._process_timer_wait(row, job_ref=job_ref)
            if outcome == "triggered":
                triggered += 1
            elif outcome == "expired":
                expired += 1
            elif outcome == "failed":
                failed += 1
            else:
                skipped += 1
        cleaned = await self.cleanup_terminal_waits(retention_days=retention_days, limit=max(1, int(limit)))
        summary = EventScanSummary(
            scanned=scanned,
            triggered=triggered,
            skipped=skipped,
            expired=expired,
            failed=failed,
            cleaned=cleaned,
        )
        result_label = "error" if failed > 0 else "ok"
        await self._engine._observe(
            operation="event_scan",
            result=result_label,
            started=started,
            reason="engine_error" if failed > 0 else None,
        )
        _LOGGER.info(
            "workflow_event_scan",
            job_ref=job_ref,
            scanned=scanned,
            triggered=triggered,
            skipped=skipped,
            expired=expired,
            failed=failed,
            cleaned=cleaned,
        )
        return summary

    async def cleanup_terminal_waits(
        self, *, retention_days: int = EVENT_RETENTION_DEFAULT_DAYS, limit: int = 500
    ) -> int:
        """按保留期软删除终态等待行（不影响 waiting 行与事件节点）。

        Args:
            retention_days: 终态等待行保留天数（≥1）。
            limit: 单轮最多清理条数。

        Returns:
            int: 实际软删除条数。
        """
        cutoff = self._clock() - timedelta(days=max(1, int(retention_days)))
        cleaned = 0
        async with self._engine._sessions() as session, session.begin():
            repo = WfEventWaitRepository(session)
            rows = await repo.list_terminal_before(cutoff, limit=max(1, int(limit)))
            for row in rows:
                if await repo.soft_delete(int(row.id)):
                    cleaned += 1
        return cleaned

    def _validate_request(
        self,
        *,
        event_type: str,
        event_name: str,
        correlation_key: str | None,
        business_type: str | None,
        business_id: str | None,
        payload: ConcurrentStableDict[str, object] | None,
        trigger_ref: str | None,
        idempotency_key: str | None,
    ) -> _EventRequest:
        """校验并规范化触发入参（参数错误统一 10001）。

        Args:
            event_type: 事件类型。
            event_name: 事件名。
            correlation_key: 关联键。
            business_type: 业务类型。
            business_id: 业务单据标识。
            payload: 事件负载。
            trigger_ref: 触发引用。
            idempotency_key: 幂等键。

        Returns:
            _EventRequest: 规范化请求与指纹。

        Raises:
            ParamError: 任一参数非法（10001）。
        """
        if event_type not in (EVENT_TYPE_MESSAGE, EVENT_TYPE_SIGNAL):
            raise _param_error("event_type_invalid", "事件类型非法（仅支持 message / signal）")
        normalized_name = event_name.strip()
        if not normalized_name or len(normalized_name) > 128:
            raise _param_error("event_name_invalid", "事件名非法（1~128 字符非空白）")
        normalized_correlation: str | None = None
        if correlation_key is not None:
            candidate = correlation_key.strip()
            if not candidate or len(candidate) > 128:
                raise _param_error("correlation_key_invalid", "事件关联键非法（1~128 字符非空白）")
            normalized_correlation = candidate
        normalized_business_type: str | None = None
        normalized_business_id: str | None = None
        if business_type is not None or business_id is not None:
            left = business_type.strip() if isinstance(business_type, str) else ""
            right = business_id.strip() if isinstance(business_id, str) else ""
            if not left or not right or len(left) > 64 or len(right) > 64:
                raise _param_error(
                    "business_binding_invalid",
                    "业务绑定非法（business_type 与 business_id 须成对 1~64）",
                )
            normalized_business_type = left
            normalized_business_id = right
        if event_type == EVENT_TYPE_MESSAGE and normalized_correlation is None and normalized_business_type is None:
            raise _param_error("correlation_missing", "消息事件必须提供关联键或业务绑定")
        normalized_payload: ConcurrentStableDict[str, object] | None = None
        if payload is not None:
            raw_payload: object = cast("object", payload)
            if not isinstance(raw_payload, Mapping):
                raise _param_error("event_payload_invalid", "事件负载必须为 JSON 对象")
            normalized = normalize_collections(raw_payload)
            normalized_payload = ConcurrentStableDict(cast("Mapping[str, object]", normalized))
            try:
                dumped = json.dumps(normalize_collections(normalized_payload), ensure_ascii=False, default=str)
            except (TypeError, ValueError) as exc:
                raise _param_error("event_payload_invalid", "事件负载不可序列化") from exc
            if len(dumped) > EVENT_PAYLOAD_MAX_CHARS:
                raise _param_error("event_payload_invalid", "事件负载超过长度上限")
        normalized_ref: str | None = None
        if trigger_ref is not None:
            candidate_ref = trigger_ref.strip()
            if not candidate_ref or len(candidate_ref) > 128:
                raise _param_error("trigger_ref_invalid", "触发引用非法（1~128 字符非空白）")
            normalized_ref = candidate_ref
        if idempotency_key is not None and (
            not idempotency_key.strip() or len(idempotency_key) > IDEMPOTENCY_KEY_MAX_LENGTH
        ):
            raise _param_error("idempotency_key_invalid", "写接口幂等键非法")
        fingerprint_fields = ConcurrentStableDict[str, object]()
        fingerprint_fields.set("event_type", event_type)
        fingerprint_fields.set("event_name", normalized_name)
        fingerprint_fields.set("correlation_key", normalized_correlation)
        fingerprint_fields.set("business_type", normalized_business_type)
        fingerprint_fields.set("business_id", normalized_business_id)
        fingerprint_fields.set("payload", normalized_payload)
        fingerprint_fields.set("trigger_ref", normalized_ref)
        return _EventRequest(
            event_type=event_type,
            event_name=normalized_name,
            correlation_key=normalized_correlation,
            business_type=normalized_business_type,
            business_id=normalized_business_id,
            payload=normalized_payload,
            trigger_ref=normalized_ref,
            fingerprint=compute_event_fingerprint(fingerprint_fields),
            idempotency_key=idempotency_key.strip() if idempotency_key is not None else None,
        )

    async def _execute_trigger(self, request: _EventRequest) -> WorkflowEventTriggerResultValue:
        """执行触发主体（候选匹配 → 逐实例串行处理 → 汇总）。

        Args:
            request: 规范化触发请求。

        Returns:
            WorkflowEventTriggerResultValue: 逐等待行结果摘要。
        """
        candidates, truncated = await self._find_candidates(request)
        if not candidates:
            result = WorkflowEventTriggerResultValue(
                event_type=request.event_type,
                event_name=request.event_name,
                status="unmatched",
            )
            _LOGGER.info(
                "workflow_event_trigger",
                event_type=request.event_type,
                event_name=request.event_name,
                status="unmatched",
                matched=0,
                triggered=0,
                skipped=0,
                expired=0,
                canceled=0,
                failed=0,
                truncated=False,
                trigger_ref=request.effective_trigger_ref,
            )
            return result
        grouped: ConcurrentStableDict[int, ConcurrentStableList[WfEventWait]] = ConcurrentStableDict()
        for row in candidates:
            key = int(row.instance_id)
            bucket: ConcurrentStableList[WfEventWait] | None = grouped.get(key)
            if bucket is None:
                bucket = ConcurrentStableList()
                grouped.set(key, bucket)
            bucket.add(row)
        results: ConcurrentStableList[WorkflowEventInstanceResultValue] = ConcurrentStableList()
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for _key, outcome in (
            ("triggered", 0),
            ("skipped", 0),
            ("expired", 0),
            ("canceled", 0),
            ("failed", 0),
        ):
            counts.set(_key, outcome)
        for _instance_id, group in grouped.items():
            group_results = await self._process_instance_group(request, group)
            for item in group_results:
                results.add(item)
                counts.set(item.outcome, counts.get(item.outcome, 0) + 1)
        triggered = counts.get("triggered", 0)
        skipped = counts.get("skipped", 0)
        expired = counts.get("expired", 0)
        canceled = counts.get("canceled", 0)
        failed = counts.get("failed", 0)
        if triggered > 0:
            status = "triggered"
        elif expired > 0:
            status = "expired"
        elif canceled > 0:
            status = "canceled"
        elif failed > 0:
            status = "failed"
        else:
            status = "skipped"
        result = WorkflowEventTriggerResultValue(
            event_type=request.event_type,
            event_name=request.event_name,
            status=status,
            matched=len(candidates),
            triggered=triggered,
            skipped=skipped,
            expired=expired,
            canceled=canceled,
            failed=failed,
            truncated=truncated,
            instances=results,
        )
        _LOGGER.info(
            "workflow_event_trigger",
            event_type=request.event_type,
            event_name=request.event_name,
            status=status,
            matched=len(candidates),
            triggered=triggered,
            skipped=skipped,
            expired=expired,
            canceled=canceled,
            failed=failed,
            truncated=truncated,
            trigger_ref=request.effective_trigger_ref,
        )
        return result

    async def _find_candidates(self, request: _EventRequest) -> tuple[ConcurrentStableList[WfEventWait], bool]:
        """查询匹配的等待中候选行（最多上限 + 1 判定截断）。

        Args:
            request: 规范化触发请求。

        Returns:
            tuple[ConcurrentStableList[WfEventWait], bool]: （候选行, 是否截断）。
        """
        query_limit = self._max_matches + 1
        async with self._engine._sessions() as session:
            repo = WfEventWaitRepository(session)
            if request.event_type == EVENT_TYPE_MESSAGE:
                rows = await repo.list_waiting_messages(
                    request.event_name,
                    correlation_key=request.correlation_key,
                    business_type=request.business_type,
                    business_id=request.business_id,
                    limit=query_limit,
                )
            else:
                rows = await repo.list_waiting_signals(request.event_name, limit=query_limit)
        truncated = len(rows) > self._max_matches
        if not truncated:
            return rows, False
        limited: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
        for index in range(self._max_matches):
            limited.add(rows[index])
        return limited, True

    async def _process_instance_group(
        self,
        request: _EventRequest,
        candidates: ConcurrentStableList[WfEventWait],
    ) -> ConcurrentStableList[WorkflowEventInstanceResultValue]:
        """在实例锁内处理同一实例的候选等待行（并发串行与状态复判）。

        Args:
            request: 规范化触发请求。
            candidates: 同一实例的候选等待行（按主键升序）。

        Returns:
            ConcurrentStableList[WorkflowEventInstanceResultValue]: 逐等待行结果。
        """
        instance_id = int(candidates[0].instance_id)
        async with self._engine._instance_lock_scope(instance_id):
            delivery = await self._deliver_locked(
                instance_id=instance_id,
                wait_rows=candidates,
                event_type=request.event_type,
                event_name=request.event_name,
                node_id=None,
                payload=request.payload,
                trigger_ref=request.effective_trigger_ref,
            )
        results: ConcurrentStableList[WorkflowEventInstanceResultValue] = ConcurrentStableList()
        for wait in candidates:
            wait_id = int(wait.id)
            outcome = delivery.outcomes.get(wait_id, "skipped")
            results.add(
                WorkflowEventInstanceResultValue(
                    wait_id=str(wait_id),
                    instance_id=str(instance_id),
                    node_id=str(wait.node_id),
                    outcome=outcome,
                    instance_status=delivery.instance_status,
                    current_node_id=delivery.current_node_id,
                )
            )
        return results

    async def _process_timer_wait(self, wait: WfEventWait, *, job_ref: str) -> str:
        """在实例锁内处理单个到期定时等待行并返回结果分类。

        Args:
            wait: 到期等待行。
            job_ref: 作业引用。

        Returns:
            str: `triggered` / `expired` / `canceled` / `skipped` / `failed`。
        """
        wait_id = int(wait.id)
        instance_id = int(wait.instance_id)
        trigger_ref = f"timer_scan:{job_ref}" if job_ref else f"timer_scan:{uuid4().hex[:12]}"
        async with self._engine._instance_lock_scope(instance_id):
            delivery = await self._deliver_locked(
                instance_id=instance_id,
                wait_rows=ConcurrentStableList((wait,)),
                event_type="timer",
                event_name="",
                node_id=str(wait.node_id),
                payload=None,
                trigger_ref=trigger_ref,
            )
        outcome = delivery.outcomes.get(wait_id, "skipped")
        if outcome == "failed":
            _LOGGER.warning(
                "workflow_event_scan_item_failed",
                instance_id=str(instance_id),
                wait_id=str(wait_id),
                reason="engine_error",
                error_code=60009,
            )
        return outcome

    async def _deliver_locked(
        self,
        *,
        instance_id: int,
        wait_rows: ConcurrentStableList[WfEventWait],
        event_type: str,
        event_name: str,
        node_id: str | None,
        payload: ConcurrentStableDict[str, object] | None,
        trigger_ref: str | None,
    ) -> _DeliveryResult:
        """实例锁内执行事件投递全流程（短读 → 线程池计算 → 审批人解析 → 单写事务）。

        Args:
            instance_id: 流程实例主键。
            wait_rows: 候选等待行。
            event_type: 事件类型。
            event_name: 事件名。
            node_id: 定时等待节点标识（消息 / 信号为 None）。
            payload: 触发负载。
            trigger_ref: 触发引用（落等待行 `trigger_ref`）。

        Returns:
            _DeliveryResult: 逐等待行结果与处理后的实例状态 / 当前节点。
        """
        now = self._clock()
        wait_ids = ConcurrentStableList(int(row.id) for row in wait_rows)
        outcomes: ConcurrentStableDict[int, str] = ConcurrentStableDict()
        current: ConcurrentStableDict[int, WfEventWait | None] = ConcurrentStableDict()
        async with self._engine._sessions() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            wait_repo = WfEventWaitRepository(session)
            for wait_id in wait_ids:
                current.set(wait_id, await wait_repo.get(wait_id))
        if instance is None:
            updated = await self._expire_wait_ids(
                wait_ids,
                now=now,
                trigger_ref=trigger_ref,
                reason="instance_not_found",
                instance_status="",
            )
            for wait_id in wait_ids:
                row = current.get(wait_id)
                if wait_id in updated:
                    outcomes.set(wait_id, "expired")
                elif row is None:
                    outcomes.set(wait_id, "skipped")
                else:
                    outcomes.set(wait_id, _outcome_of_status(str(row.status)))
            return _DeliveryResult(outcomes=outcomes, instance_status="", current_node_id="")
        instance_status = str(instance.status)
        current_node_id = str(instance.current_node_id)
        instance_version = int(instance.version)
        snapshot_version = int(instance.snapshot_version)
        raw_snapshot = instance.engine_snapshot
        initiator_id = int(instance.initiator_id)
        business_id = str(instance.business_id)
        if instance_status != "running":
            waiting_ids = ConcurrentStableList(
                wait_id
                for wait_id in wait_ids
                if (row := current.get(wait_id)) is not None and str(row.status) == "waiting"
            )
            updated = await self._expire_wait_ids(
                waiting_ids,
                now=now,
                trigger_ref=trigger_ref,
                reason="instance_not_running",
                instance_status=instance_status,
            )
            for wait_id in wait_ids:
                row = current.get(wait_id)
                if row is None:
                    outcomes.set(wait_id, "skipped")
                elif wait_id in updated:
                    outcomes.set(wait_id, "expired")
                else:
                    outcomes.set(wait_id, _outcome_of_status(str(row.status)))
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status=instance_status,
                current_node_id=current_node_id,
            )
        active_rows: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
        for wait_id in wait_ids:
            row = current.get(wait_id)
            if row is None:
                outcomes.set(wait_id, "skipped")
            elif str(row.status) != "waiting":
                outcomes.set(wait_id, _outcome_of_status(str(row.status)))
            else:
                active_rows.add(row)
        if not active_rows:
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status=instance_status,
                current_node_id=current_node_id,
            )
        try:
            prepared = await self._engine._run_wait_event(
                snapshot_version,
                raw_snapshot,
                event_type=event_type,
                event_name=event_name,
                node_id=node_id,
                payload=payload,
                instance_id=instance_id,
            )
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._mark_failed(
                instance_id=instance_id,
                expected_version=instance_version,
                reason=reason,
                error=exc,
                event_type=event_type,
                event_name=event_name,
            )
            for row in active_rows:
                outcomes.set(int(row.id), "failed")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status="abnormal",
                current_node_id=current_node_id,
            )
        except Exception as exc:
            reason = classify_expression_error(exc) or "engine_error"
            error = WorkflowEngineError(
                "工作流引擎事件推进异常",
                data=_error_data(
                    reason=reason,
                    instance_id=str(instance_id),
                    event_type=event_type,
                    event_name=event_name,
                ),
            )
            await self._mark_failed(
                instance_id=instance_id,
                expected_version=instance_version,
                reason=reason,
                error=error,
                event_type=event_type,
                event_name=event_name,
            )
            for row in active_rows:
                outcomes.set(int(row.id), "failed")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status="abnormal",
                current_node_id=current_node_id,
            )
        if prepared.delivered == 0:
            active_ids = ConcurrentStableList(int(row.id) for row in active_rows)
            updated = await self._expire_wait_ids(
                active_ids,
                now=now,
                trigger_ref=trigger_ref,
                reason="wait_not_in_snapshot",
                instance_status=instance_status,
            )
            for row in active_rows:
                wait_id = int(row.id)
                outcomes.set(wait_id, "expired" if wait_id in updated else "skipped")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status=instance_status,
                current_node_id=current_node_id,
            )
        try:
            resolved_assignees = await self._resolve_for_event(
                instance_id=instance_id,
                prepared=prepared,
                initiator_id=initiator_id,
            )
        except AssigneeResolutionError as exc:
            error = WorkflowEngineError(
                "用户任务无法解析审批人",
                data=_error_data(reason=exc.reason, instance_id=str(instance_id)),
            )
            await self._mark_failed(
                instance_id=instance_id,
                expected_version=instance_version,
                reason=exc.reason,
                error=error,
                event_type=event_type,
                event_name=event_name,
            )
            for row in active_rows:
                outcomes.set(int(row.id), "failed")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status="abnormal",
                current_node_id=current_node_id,
            )
        payload_obj: ConcurrentStableDict[str, object] = (
            payload if payload is not None else ConcurrentStableDict[str, object]()
        )
        final_status = instance_status
        final_node_id = current_node_id
        global_timeout_days = await self._engine.resolve_global_timeout_days()
        try:
            async with self._engine._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                wait_repo = WfEventWaitRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                instance_row = await instance_repo.get(instance_id)
                if instance_row is None or str(instance_row.status) != "running":
                    raise WorkflowTaskActionError(
                        "流程实例状态已变化",
                        data=_error_data(reason="state_not_allowed", instance_id=str(instance_id)),
                    )
                if int(instance_row.version) != instance_version:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新",
                        data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id)),
                    )
                triggered_rows: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
                for row in active_rows:
                    wait_id = int(row.id)
                    updated_wait = await wait_repo.transition_if_waiting(
                        wait_id,
                        values=_values(
                            status="triggered",
                            triggered_at=now,
                            trigger_ref=trigger_ref,
                            payload=payload_obj,
                        ),
                    )
                    if updated_wait:
                        triggered_rows.add(row)
                        outcomes.set(wait_id, "triggered")
                    else:
                        row_after = await wait_repo.get(wait_id)
                        outcomes.set(
                            wait_id,
                            _outcome_of_status(str(row_after.status) if row_after is not None else ""),
                        )
                if not triggered_rows:
                    raise _EventWaitConsumed()
                event_context = InstanceEventContext(
                    instance_id=instance_id,
                    definition_key=str(instance_row.definition_key),
                    definition_version=int(instance_row.definition_version),
                    business_type=str(instance_row.business_type),
                    business_id=str(instance_row.business_id),
                    initiator_id=int(instance_row.initiator_id),
                )
                pending_tasks = await task_repo.list_pending_for_instance(instance_id)
                existing_nodes = await node_repo.list_for_instance(instance_id)
                synced = await self._engine._sync_ready_tasks(
                    session=session,
                    context=event_context,
                    ready_tasks=prepared.ready_tasks,
                    existing_nodes=existing_nodes,
                    pending_tasks=pending_tasks,
                    previous_task_index=prepared.previous_task_index,
                    current_task_id=None,
                    initiator_id=initiator_id,
                    now=now,
                    node_configs=prepared.node_configs,
                    resolved_assignees=resolved_assignees,
                    global_timeout_days=global_timeout_days,
                )
                completed_node_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
                for row in triggered_rows:
                    completed_node_ids.add(int(row.node_instance_id))
                await sync_event_waits(
                    session,
                    instance_id=instance_id,
                    descriptors=prepared.waiting_events,
                    business_id=business_id,
                    now=now,
                    completed_node_instance_ids=completed_node_ids,
                )
                status = "finished" if prepared.completed else "running"
                final_node_id = "" if prepared.completed else synced.current_node_id
                final_node_name = "" if prepared.completed else synced.current_node_name
                prepared.snapshot.set("task_index", synced.task_index)
                updated = await instance_repo.cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status=status,
                        current_node_id=final_node_id,
                        current_node_name=final_node_name,
                        engine_snapshot=prepared.snapshot,
                        snapshot_version=SNAPSHOT_SCHEMA_VERSION,
                        ended_at=now if status == "finished" else None,
                        abnormal_reason=None,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新",
                        data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id)),
                    )
                if status == "finished":
                    finished_payload = build_instance_finished_payload(event_context, result=_FINISHED_RESULT)
                    await self._engine._enqueue_instance_event(
                        session,
                        INSTANCE_FINISHED_EVENT,
                        aggregate_key=str(instance_id),
                        payload=finished_payload,
                    )
                final_status = status
        except _EventWaitConsumed:
            final_status = instance_status
            final_node_id = current_node_id
        except WorkflowTaskActionError:
            for row in active_rows:
                wait_id = int(row.id)
                if outcomes.get(wait_id) in (None, "triggered"):
                    outcomes.set(wait_id, "skipped")
            _LOGGER.warning(
                "workflow_event_trigger_concurrent_skip",
                instance_id=str(instance_id),
                event_type=event_type,
                event_name=event_name,
            )
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status=instance_status,
                current_node_id=current_node_id,
            )
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._mark_failed(
                instance_id=instance_id,
                expected_version=instance_version,
                reason=reason,
                error=exc,
                event_type=event_type,
                event_name=event_name,
            )
            for row in active_rows:
                outcomes.set(int(row.id), "failed")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status="abnormal",
                current_node_id=current_node_id,
            )
        except Exception as exc:
            reason = classify_expression_error(exc) or "engine_error"
            error = WorkflowEngineError(
                "工作流事件落库异常",
                data=_error_data(reason=reason, instance_id=str(instance_id)),
            )
            await self._mark_failed(
                instance_id=instance_id,
                expected_version=instance_version,
                reason=reason,
                error=error,
                event_type=event_type,
                event_name=event_name,
            )
            for row in active_rows:
                outcomes.set(int(row.id), "failed")
            return _DeliveryResult(
                outcomes=outcomes,
                instance_status="abnormal",
                current_node_id=current_node_id,
            )
        return _DeliveryResult(
            outcomes=outcomes,
            instance_status=final_status,
            current_node_id=final_node_id,
        )

    async def _resolve_for_event(
        self,
        *,
        instance_id: int,
        prepared: Any,
        initiator_id: int,
    ) -> ConcurrentStableDict[str, ConcurrentStableList[Any]]:
        """写事务外解析新增就绪任务的审批人（复用既有待办排除已映射任务）。

        Args:
            instance_id: 流程实例主键。
            prepared: 事件推进产物（含 `previous_task_index` / `ready_tasks` / `node_configs`）。
            initiator_id: 发起人用户标识。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableList[Any]]: 新就绪任务审批人映射。
        """
        async with self._engine._sessions() as session:
            pending_now = await WfTaskRepository(session).list_pending_for_instance(instance_id)
        pending_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
        for item in pending_now:
            pending_ids.add(str(int(item.id)))
        reverse_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for task_id_str, spiff_uuid in prepared.previous_task_index.items():
            if task_id_str in pending_ids:
                reverse_index.set(spiff_uuid, task_id_str)
        new_ready = ConcurrentStableList(
            ready for ready in prepared.ready_tasks if ready.spiff_task_id not in reverse_index
        )
        return await self._engine._resolve_ready_assignees(
            ready_tasks=new_ready,
            node_configs=prepared.node_configs,
            initiator_id=initiator_id,
        )

    async def _expire_wait_ids(
        self,
        wait_ids: ConcurrentStableList[int],
        *,
        now: datetime,
        trigger_ref: str | None,
        reason: str,
        instance_status: str,
    ) -> ConcurrentStableSet[int]:
        """条件更新等待行 `waiting → expired`（条件失败忽略，返回实际命中集合）。

        Args:
            wait_ids: 等待行主键清单。
            now: 当前 UTC naive 时刻。
            trigger_ref: 触发引用。
            reason: 过期原因分类。
            instance_status: 实例状态（附加负载，可空串）。

        Returns:
            ConcurrentStableSet[int]: 实际条件更新成功的等待行主键集合。
        """
        updated_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
        if not wait_ids:
            return updated_ids
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        payload.set("reason", reason)
        if instance_status:
            payload.set("instance_status", instance_status)
        async with self._engine._sessions() as session, session.begin():
            repo = WfEventWaitRepository(session)
            for wait_id in wait_ids:
                changed = await repo.transition_if_waiting(
                    int(wait_id),
                    values=_values(
                        status="expired",
                        triggered_at=now,
                        trigger_ref=trigger_ref,
                        payload=payload,
                    ),
                )
                if changed:
                    updated_ids.add(int(wait_id))
        return updated_ids

    async def _mark_failed(
        self,
        *,
        instance_id: int,
        expected_version: int,
        reason: str,
        error: WorkflowEngineError,
        event_type: str,
        event_name: str,
    ) -> None:
        """事件推进失败：条件置实例 `abnormal` 并记录告警日志（失败不掩盖主体结果）。

        Args:
            instance_id: 流程实例主键。
            expected_version: 期望实例版本（CAS）。
            reason: 异常原因分类。
            error: 引擎异常（诊断消息来源）。
            event_type: 事件类型。
            event_name: 事件名。
        """
        try:
            await self._engine._mark_abnormal(instance_id, expected_version, reason, error)
        except Exception:
            _LOGGER.warning(
                "workflow_event_mark_abnormal_failed",
                instance_id=str(instance_id),
                reason=reason,
                error_code=60009,
            )
        _LOGGER.warning(
            "workflow_event_trigger_failed",
            instance_id=str(instance_id),
            reason=reason,
            error_code=60009,
            event_type=event_type,
            event_name=event_name,
        )

    async def _release_key(self, redis_key: str) -> None:
        """释放 Redis 幂等键（失败只告警，不掩盖原始异常）。

        Args:
            redis_key: Redis 幂等键。
        """
        try:
            store = cast("IdempotencyStore", self._idempotency)
            await store.release(redis_key)
        except Exception:
            _LOGGER.warning("workflow_event_idempotency_release_failed", reason="redis_error")

    async def _observe_trigger(self, *, started: float, result: WorkflowEventTriggerResultValue) -> None:
        """记录触发指标（复用引擎操作指标，旁路失败只告警）。

        Args:
            started: 开始时刻（`time.perf_counter()`）。
            result: 触发结果（取结果分类）。
        """
        label = "unmatched" if result.status == "unmatched" else ("error" if result.failed > 0 else "ok")
        await self._engine._observe(
            operation="event_trigger",
            result=label,
            started=started,
            reason="engine_error" if result.failed > 0 else None,
        )
