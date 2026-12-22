"""工作流引擎业务编排：四表最小闭环、版本化快照同写事务与异常处置。

职责（01_02 详细设计 §7 / §8）：
- `deploy`：线程池解析校验 BPMN 并幂等写 `wf_process`（`published`）；
- `start`：取最新已发布定义、固定版本、物化用户任务与节点并写初版快照；
- `complete_task`：同意推进 / 驳回撤回终止 / 评论只读 / 转办暂不支持；引擎计算在线程池，
  写回在乐观锁保护的同一写事务内完成快照与业务事实；
- 快照缺失 / 损坏 / 不兼容、超时、引擎异常统一映射 60009 并置实例 `abnormal`（不脏写事实表）；
- 日志、指标旁路记录，失败不掩盖业务异常。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import get_current_tenant, get_current_user_id
from bms_core.core.exceptions import ConcurrentConflictError, ParamError
from bms_core.core.id import id_generator
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_id_str
from bms_core.idempotency.base import IdempotencyStore, build_idempotency_key
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.metrics.base import BaseMetrics
from bms_core.models.base import utc_now
from bms_core.outbox.base import BaseOutboxStore
from bms_core.workflow.base import (
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
    is_valid_workflow_transition,
)
from bms_core.workflow.errors import (
    WORKFLOW_ENGINE_ERROR,
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.instance import WfInstance, WfInstanceNode
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.task import (
    APPROVE_ACTION_APPROVE,
    APPROVE_ACTION_COMMENT,
    APPROVE_ACTION_REJECT,
    REJECT_MODE_NODE,
    REJECT_MODE_TERMINATE,
)
from bms_workflow.domains.workflow.services.action.rules import (
    validate_action_parameters,
    validate_attachments,
    validate_comment,
)
from bms_workflow.domains.workflow.services.assignee.clients import (
    AssigneeCapabilityGateway,
    PlatformUser,
)
from bms_workflow.domains.workflow.services.assignee.config import (
    NodeConfig,
    extract_node_configs,
    node_config_from_mapping,
    node_config_to_mapping,
)
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_MISSING,
    AssigneeResolutionError,
)
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    CurrentUserAssigneeResolver,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import (
    SNAPSHOT_REASON_CORRUPT,
    SNAPSHOT_SCHEMA_VERSION,
    SnapshotCodec,
)
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    ReadyUserTask,
    SpiffRuntime,
    WaitingEvent,
    classify_expression_error,
)
from bms_workflow.domains.workflow.services.engine.timeout import WorkflowTimeoutPolicy, compute_task_deadline
from bms_workflow.domains.workflow.services.event.waits import cancel_event_waits, sync_event_waits
from bms_workflow.domains.workflow.services.expression.schema import validate_variable_values
from bms_workflow.domains.workflow.services.expression.xml_schema import extract_schema_from_xml
from bms_workflow.domains.workflow.services.idempotency.envelope import (
    OP_ABORT,
    OP_APPROVE,
    OP_COMMENT,
    OP_REJECT,
    OP_RESUME,
    OP_START,
    OP_TRANSFER,
    OP_WITHDRAW,
    OP_WITHDRAW_TASK,
    SCOPE_INSTANCE,
    SCOPE_START,
    SCOPE_TASK,
    build_idempotency_envelope,
    compute_request_fingerprint,
    envelope_matches,
    envelope_to_instance,
    parse_idempotency_envelope,
    projection_to_payload,
)
from bms_workflow.domains.workflow.services.publishing import (
    INSTANCE_FINISHED_EVENT,
    INSTANCE_REJECTED_EVENT,
    INSTANCE_STARTED_EVENT,
    INSTANCE_WITHDRAWN_EVENT,
    TASK_COMPLETED_EVENT,
    TASK_CREATED_EVENT,
    InstanceEventContext,
    build_instance_finished_payload,
    build_instance_rejected_payload,
    build_instance_started_payload,
    build_instance_withdrawn_payload,
    build_task_completed_payload,
    build_task_created_payload,
    enqueue_task_notification,
    enqueue_workflow_event,
    node_notify_enabled,
)
from bms_workflow.domains.workflow.services.sequence.graph import parse_sequence_graph
from bms_workflow.domains.workflow.services.service_task.builtin import default_service_task_registry
from bms_workflow.domains.workflow.services.service_task.executor import ServiceTaskExecutor
from bms_workflow.domains.workflow.services.service_task.runtime import using_service_task_context

__all__ = [
    "METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS",
    "METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL",
    "METRIC_WORKFLOW_SNAPSHOT_ERROR_TOTAL",
    "PreparedWorkflow",
    "SessionOpener",
    "SyncedTasks",
    "WorkflowEngineService",
]

type SessionOpener = Callable[[], AbstractAsyncContextManager[DbSession]]
"""会话开启器：返回异步上下文管理器（退出自动释放会话）。"""

METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL = "bms_workflow_engine_execute_total"
"""工作流引擎操作计数（标签 operation / result）。"""

METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS = "bms_workflow_engine_execute_seconds"
"""工作流引擎操作耗时直方图（标签 operation）。"""

METRIC_WORKFLOW_SNAPSHOT_ERROR_TOTAL = "bms_workflow_snapshot_error_total"
"""工作流快照错误计数（标签 reason）。"""

_LOGGER = get_logger("bms.workflow.engine")

START_LOCK_TTL = 30
"""启动写事务分布式锁租约（秒）。"""

START_LOCK_WAIT = 3.0
"""启动写事务分布式锁等待（秒）。"""

ACTION_LOCK_TTL = 30
"""动作临界区实例级分布式锁租约（秒；实际取与引擎超时对齐的更大值）。"""

ACTION_LOCK_WAIT = 3.0
"""动作临界区实例级分布式锁等待（秒）。"""

IDEMPOTENCY_KEY_MAX_LENGTH = 128
"""写接口幂等键长度上限（与请求头契约一致）。"""

FINISHED_RESULT = "finished"
"""实例完成事件 `result` 取值。"""


@asynccontextmanager
async def _maybe_lock(lock: BaseDistributedLock | None, lock_key: str) -> AsyncGenerator[None]:
    """按需持有分布式锁（锁未注入时为空操作，兼容直调测试）。

    Args:
        lock: 分布式锁（可空）。
        lock_key: 锁资源键。

    Yields:
        None: 持锁作用域。
    """
    if lock is None:
        yield
        return
    async with lock.hold(lock_key, ttl=START_LOCK_TTL, wait=START_LOCK_WAIT):
        yield


def _empty_waiting_events() -> ConcurrentStableList[WaitingEvent]:
    """构造空的等待事件描述列表（dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableList[WaitingEvent]: 空列表。
    """
    return ConcurrentStableList()


@dataclass(frozen=True)
class PreparedWorkflow(BaseValueObject):
    """线程池计算产物（纯数据，写回前不触碰数据库）。"""

    snapshot: ConcurrentStableDict[str, object]
    """新快照映射（`task_index` 暂为空，写事务内补全）。"""

    ready_tasks: ConcurrentStableList[ReadyUserTask]
    """推进后的就绪用户任务（遍历序）。"""

    completed: bool
    """工作流是否已完成。"""

    previous_task_index: ConcurrentStableDict[str, str]
    """推进前任务索引（用于复用仍待处理的既有任务）。"""

    node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]]
    """运行态节点配置（快照 schema v2 `node_configs` 原文映射）。"""

    waiting_events: ConcurrentStableList[WaitingEvent] = field(default_factory=_empty_waiting_events)
    """推进后等待中的定时 / 消息 / 信号事件描述（03_05）。"""

    delivered: int = 0
    """本次事件投递实际命中的等待任务数（事件推进专用；常规推进为 0）。"""


@dataclass(frozen=True)
class SyncedTasks(BaseValueObject):
    """任务 / 节点物化同步结果。"""

    task_index: ConcurrentStableDict[str, str]
    """新的 `wf_task.id` → SpiffWorkflow 任务 UUID 映射。"""

    current_node_id: str
    """当前节点标识（无就绪任务为空串）。"""

    current_node_name: str
    """当前节点名称（无就绪任务为空串）。"""


@dataclass(frozen=True)
class _IdempotencyLease(BaseValueObject):
    """单次幂等包装的租约（Redis 前置键占用状态 + 请求指纹与范围）。"""

    operation: str
    """操作类型（`OP_*`）。"""

    scope_kind: str
    """范围类型（`task` / `instance` / `start`）。"""

    scope_id: str
    """范围标识（任务 ID / 实例 ID / 启动业务键）。"""

    actor_key: str
    """操作人用户标识字符串（无上下文为空串）。"""

    actor_id: int | None
    """操作人用户标识（数据库兜底匹配用；无上下文为 None）。"""

    fingerprint: str
    """规范化请求指纹。"""

    db_key: str
    """业务库幂等键（原始请求头或内部生成唯一键）。"""

    redis_key: str | None
    """Redis 前置幂等键（未注入存储时为 None）。"""

    acquired: bool
    """本次是否已占用 Redis 前置键（失败时需释放）。"""

    replay: ProcessInstance | None = None
    """幂等回放结果（非 None 时直接返回，不执行业务）。"""


class _RecordIdempotencyCollision(Exception, BaseFrameworkObject):
    """审批记录唯一约束碰撞内部信号（由公开包装回滚后按数据库兜底回放或报冲突）。"""


def _reason_of(error: WorkflowEngineError) -> str:
    """取引擎异常原因分类（未提供时回落 engine_error）。

    Args:
        error: 引擎异常。

    Returns:
        str: 原因分类（timeout / missing / corrupt / incompatible / engine_error 等）。
    """
    raw_data = error.data
    if isinstance(raw_data, Mapping):
        raw = cast("Mapping[str, object]", raw_data).get("reason")
        if isinstance(raw, str):
            return raw
    return "engine_error"


def _error_data(*, reason: str, **extra: object) -> Any:
    """构造异常随附数据（原因 + 标识；规整为 JSON 内置容器）。

    Args:
        reason: 原因分类。
        **extra: 额外标识字段。

    Returns:
        Any: 数据映射（内置 dict，可被统一异常响应直接序列化）。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


class WorkflowEngineService(BaseFrameworkObject):
    """工作流引擎编排服务（依赖注入：会话开启器 / 运行时 / 编解码 / 执行器 / 审批人解析 / 指标）。"""

    def __init__(
        self,
        *,
        sessions: SessionOpener,
        runtime: SpiffRuntime,
        codec: SnapshotCodec,
        runner: AsyncThreadRunner,
        timeout_seconds: float,
        assignee_resolver: AssigneeResolver | None = None,
        capability_gateway: AssigneeCapabilityGateway | None = None,
        metrics: BaseMetrics | None = None,
        clock: Callable[[], datetime] = utc_now,
        outbox: BaseOutboxStore | None = None,
        idempotency: IdempotencyStore | None = None,
        lock: BaseDistributedLock | None = None,
        service_tasks: ServiceTaskExecutor | None = None,
        timeout_policy: WorkflowTimeoutPolicy | None = None,
    ) -> None:
        """初始化编排服务。

        Args:
            sessions: 会话开启器（每次短读 / 写事务新建会话）。
            runtime: SpiffWorkflow 同步适配内核。
            codec: 版本化快照编解码器。
            runner: 专用线程池执行器。
            timeout_seconds: 单次引擎操作超时（秒）。
            assignee_resolver: 审批人解析器（缺省当前用户占位实现）。
            capability_gateway: 跨服务能力客户端（转办目标校验用；可空）。
            metrics: 指标出口（可选；None 不记录）。
            clock: UTC 时钟（测试可注入固定时间）。
            outbox: 事务性发件箱（可选；None 不写事件，兼容直调测试）。
            idempotency: 平台幂等存储（可选；None 跳过 Redis 前置去重）。
            lock: 分布式锁（可选；None 不加锁）。
            service_tasks: 服务任务执行器（缺省默认注册表 + 无客户端；能力调用按不可用失败）。
            timeout_policy: 待办超时阈值策略（可选；None 表示不启用超时计算）。
        """
        self._sessions = sessions
        self._runtime = runtime
        self._codec = codec
        self._runner = runner
        self._timeout_seconds = timeout_seconds
        self._assignee_resolver: AssigneeResolver = (
            assignee_resolver if assignee_resolver is not None else CurrentUserAssigneeResolver()
        )
        self._capability_gateway = capability_gateway
        self._metrics = metrics
        self._clock = clock
        self._outbox = outbox
        self._idempotency = idempotency
        self._lock = lock
        self._service_tasks = (
            service_tasks
            if service_tasks is not None
            else ServiceTaskExecutor(registry=default_service_task_registry())
        )
        self._timeout_policy = timeout_policy

    async def resolve_global_timeout_days(self) -> int:
        """解析全局待办超时阈值天数（未装配策略返回 0，不启用超时计算）。

        Returns:
            int: 正整数天数；未配置 / 降级返回 0。
        """
        policy = self._timeout_policy
        if policy is None:
            return 0
        return await policy.global_timeout_days()

    async def deploy(self, definition: ProcessDefinition) -> None:
        """部署流程定义：解析校验后幂等写 `wf_process`（不发事件）。

        Args:
            definition: 流程定义契约。

        Raises:
            WorkflowDefinitionInvalidError: BPMN 解析失败（60006）。
            WorkflowEngineError: 解析超时（60009）。
        """
        started = time.perf_counter()
        definition_key = definition.definition_key
        version = definition.version
        try:
            parsed = await self._run_parse(definition.bpmn_xml)
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            result = "timeout" if reason == "timeout" else "error"
            await self._observe(operation="deploy", result=result, started=started)
            _LOGGER.warning(
                "workflow_engine_deploy_failed",
                definition_key=definition_key,
                version=version,
                error_code=WORKFLOW_ENGINE_ERROR,
                reason=reason,
            )
            raise
        except Exception as exc:
            await self._observe(operation="deploy", result="error", started=started)
            _LOGGER.warning(
                "workflow_engine_deploy_failed",
                definition_key=definition_key,
                version=version,
                error_code=WORKFLOW_ENGINE_ERROR,
                reason="parse_error",
            )
            raise WorkflowDefinitionInvalidError(
                "流程定义解析失败",
                data=_error_data(reason="parse_error", definition_key=definition_key, version=version),
            ) from exc
        now = self._clock()
        name = parsed.name[:128]
        try:
            async with self._sessions() as session, session.begin():
                repo = WfProcessRepository(session)
                existing = await repo.get_by_key_version(definition_key, version)
                if existing is not None:
                    published_at = (
                        existing.published_at
                        if existing.status == "published" and existing.published_at is not None
                        else now
                    )
                    await repo.update(
                        int(existing.id),
                        name=name,
                        bpmn_xml=definition.bpmn_xml,
                        status="published",
                        published_at=published_at,
                    )
                else:
                    await repo.create(
                        definition_key=definition_key,
                        name=name,
                        bpmn_xml=definition.bpmn_xml,
                        definition_version=version,
                        status="published",
                        published_at=now,
                        offline_at=None,
                        remark=None,
                    )
        except ConcurrentConflictError as exc:
            await self._observe(operation="deploy", result="error", started=started)
            _LOGGER.warning(
                "workflow_engine_deploy_failed",
                definition_key=definition_key,
                version=version,
                error_code=WORKFLOW_ENGINE_ERROR,
                reason="concurrent_conflict",
            )
            raise WorkflowDefinitionInvalidError(
                "流程定义并发更新冲突",
                data=_error_data(reason="concurrent_conflict", definition_key=definition_key, version=version),
            ) from exc
        await self._observe(operation="deploy", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_deploy",
            definition_key=definition_key,
            version=version,
            process_id=parsed.process_id,
            name=name,
        )

    async def start(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
        idempotency_key: str | None = None,
        initiator_id: int | None = None,
        initiator_name: str | None = None,
    ) -> ProcessInstance:
        """启动流程实例（最新已发布版本固定 + 变量校验 + 幂等 + 事务事件）。

        Args:
            definition_key: 流程标识。
            business_type: 业务类型。
            business_id: 业务单据标识。
            variables: 启动流程变量（可选；按入口 `bms:variables` schema 校验）。
            idempotency_key: 启动幂等键（可选；缺省自动生成 `start-<uuid>`）。
            initiator_id: 发起人用户标识（可选；缺省取当前用户上下文）。
            initiator_name: 发起人展示名（可选）。

        Returns:
            ProcessInstance: 新实例契约投影（重复幂等键返回首次结果投影）。

        Raises:
            WorkflowInstanceStartError: 启动失败（60002）。
            WorkflowDefinitionNotFoundError: 定义不存在或未发布（60001）。
            WorkflowDuplicateSubmissionError: 同幂等键处理中或键冲突（60005）。
        """
        started = time.perf_counter()
        if idempotency_key is not None:
            self._validate_idempotency_key(idempotency_key)
        resolved_initiator = initiator_id if initiator_id is not None else get_current_user_id()
        actor_key = str(resolved_initiator) if resolved_initiator is not None else ""
        scope_id = f"{business_type}:{business_id}"
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("definition_key", definition_key)
        fingerprint_fields.set("business_type", business_type)
        fingerprint_fields.set("business_id", business_id)
        fingerprint_fields.set("variables", normalize_collections(variables) if variables is not None else None)
        fingerprint_fields.set("initiator_id", resolved_initiator)
        fingerprint_fields.set("initiator_name", initiator_name)
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        redis_key: str | None = None
        acquired = False
        if idempotency_key is not None and self._idempotency is not None:
            redis_key = build_idempotency_key(key=idempotency_key, tenant=get_current_tenant())
            if not await self._idempotency.begin(redis_key):
                cached = await self._idempotency.load(redis_key)
                if cached is None:
                    raise WorkflowDuplicateSubmissionError(
                        "启动请求正在处理中，请勿重复提交",
                        data=_error_data(reason="duplicate_submission", definition_key=definition_key),
                    )
                envelope = parse_idempotency_envelope(cached)
                if envelope is None or not envelope_matches(
                    envelope,
                    operation=OP_START,
                    scope_kind=SCOPE_START,
                    scope_id=scope_id,
                    actor_id=actor_key,
                    fingerprint=fingerprint,
                ):
                    raise WorkflowDuplicateSubmissionError(
                        "启动幂等键已被其他请求使用",
                        data=_error_data(reason="idempotency_conflict", definition_key=definition_key),
                    )
                return envelope_to_instance(envelope)
            acquired = True
        lease = _IdempotencyLease(
            operation=OP_START,
            scope_kind=SCOPE_START,
            scope_id=scope_id,
            actor_key=actor_key,
            actor_id=resolved_initiator,
            fingerprint=fingerprint,
            db_key=idempotency_key or "",
            redis_key=redis_key,
            acquired=acquired,
        )
        try:
            if idempotency_key is not None:
                await self._ensure_no_record_idempotency_key(idempotency_key)
            instance = await self._start_instance(
                definition_key,
                business_type=business_type,
                business_id=business_id,
                variables=variables,
                idempotency_key=idempotency_key,
                initiator_id=initiator_id,
                initiator_name=initiator_name,
                started=started,
            )
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, instance)

    async def _start_instance(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: ConcurrentStableDict[str, object] | None,
        idempotency_key: str | None,
        initiator_id: int | None,
        initiator_name: str | None,
        started: float,
    ) -> ProcessInstance:
        """启动实例主体（校验、引擎准备、写事务与事件）。

        Args:
            definition_key: 流程标识。
            business_type: 业务类型。
            business_id: 业务单据标识。
            variables: 启动流程变量（可空）。
            idempotency_key: 原始启动幂等键（可空，缺省自动生成）。
            initiator_id: 发起人用户标识（可空，缺省当前用户）。
            initiator_name: 发起人展示名（可空）。
            started: 操作开始时刻（`time.perf_counter()`）。

        Returns:
            ProcessInstance: 新实例契约投影（或幂等复核得到的既有实例投影）。

        Raises:
            WorkflowInstanceStartError: 启动失败（60002）。
            WorkflowDefinitionNotFoundError: 定义不存在或未发布（60001）。
            WorkflowDuplicateSubmissionError: 幂等键冲突（60005）。
        """
        if not definition_key or not business_type or not business_id:
            raise WorkflowInstanceStartError(
                "启动流程实例的参数不完整",
                data=_error_data(reason="invalid_param", definition_key=definition_key),
            )
        resolved_initiator = initiator_id if initiator_id is not None else get_current_user_id()
        if resolved_initiator is None:
            raise WorkflowInstanceStartError(
                "缺少当前用户上下文，无法启动流程实例",
                data=_error_data(reason="initiator_missing", definition_key=definition_key),
            )
        if resolved_initiator <= 0:
            raise WorkflowInstanceStartError(
                "流程实例发起人标识非法",
                data=_error_data(reason="invalid_param", definition_key=definition_key),
            )
        resolved_name = (initiator_name or "").strip()[:128]
        instance_idem_key = idempotency_key if idempotency_key is not None else f"start-{uuid4().hex}"
        async with self._sessions() as session:
            process = await WfProcessRepository(session).get_latest_published(definition_key)
            if process is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程定义不存在或未发布",
                    data=_error_data(reason="definition_not_found", definition_key=definition_key),
                )
            process_row_id = int(process.id)
            definition_version = int(process.definition_version)
            bpmn_xml = str(process.bpmn_xml)
        schema_result = extract_schema_from_xml(bpmn_xml)
        if schema_result.issue is not None:
            raise WorkflowInstanceStartError(
                "流程定义变量声明非法",
                data=_error_data(reason="invalid_definition", definition_key=definition_key),
            )
        variable_values: ConcurrentStableDict[str, object] = (
            variables if variables is not None else ConcurrentStableDict()
        )
        normalized_variables = cast("ConcurrentStableDict[str, object]", normalize_collections(variable_values))
        variable_check = validate_variable_values(
            normalized_variables,
            schema_result.schema,
            has_declaration=schema_result.has_declaration,
        )
        if not variable_check.valid:
            raise WorkflowInstanceStartError(
                variable_check.message or "启动流程变量校验失败",
                data=_error_data(
                    reason="invalid_variables",
                    definition_key=definition_key,
                    field=variable_check.field,
                ),
            )
        new_instance_id = id_generator.next_id()
        start_context = ConcurrentStableDict[str, object]()
        start_context.set("business_type", business_type)
        start_context.set("business_id", business_id)
        start_context.set("initiator_id", str(resolved_initiator))
        start_context.set("initiator_name", resolved_name)
        start_context.set("definition_key", definition_key)
        start_context.set("definition_version", definition_version)
        start_context.set("instance_id", str(new_instance_id))
        start_context.set("current_node_id", "")
        start_context.set("current_node_name", "")
        for key, value in normalized_variables.items():
            start_context.set(str(key), value)
        try:
            prepared = await self._run_prepare_start(bpmn_xml, start_context, instance_id=int(new_instance_id))
        except Exception as exc:
            if isinstance(exc, AssigneeResolutionError):
                reason = exc.reason
            elif isinstance(exc, WorkflowEngineError):
                reason = _reason_of(exc)
            else:
                reason = classify_expression_error(exc) or "engine_error"
            result = "timeout" if reason == "timeout" else "error"
            await self._observe(operation="start", result=result, started=started)
            _LOGGER.warning(
                "workflow_engine_start_failed",
                definition_key=definition_key,
                business_type=business_type,
                business_id=business_id,
                reason=reason,
            )
            raise WorkflowInstanceStartError(
                "流程实例启动失败",
                data=_error_data(reason=reason, definition_key=definition_key),
            ) from exc
        try:
            resolved_assignees = await self._resolve_ready_assignees(
                ready_tasks=prepared.ready_tasks,
                node_configs=prepared.node_configs,
                initiator_id=resolved_initiator,
            )
        except AssigneeResolutionError as exc:
            await self._observe(operation="start", result="error", started=started)
            _LOGGER.warning(
                "workflow_engine_start_failed",
                definition_key=definition_key,
                business_type=business_type,
                business_id=business_id,
                reason=exc.reason,
            )
            raise WorkflowInstanceStartError(
                "流程实例启动失败",
                data=_error_data(reason=exc.reason, definition_key=definition_key),
            ) from exc
        now = self._clock()
        global_timeout_days = await self.resolve_global_timeout_days()
        status = "finished" if prepared.completed else "running"
        result_instance: ProcessInstance | None = None
        try:
            lock_key = build_lock_key(
                tenant=get_current_tenant(),
                resource=f"workflow:instance:{business_type}:{business_id}",
            )
            async with _maybe_lock(self._lock, lock_key), self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                existing = await instance_repo.get_by_idempotency_key(instance_idem_key)
                if existing is not None:
                    if str(existing.business_type) != business_type or str(existing.business_id) != business_id:
                        raise WorkflowDuplicateSubmissionError(
                            "启动幂等键已被其他业务单据使用",
                            data=_error_data(
                                reason="idempotency_conflict",
                                definition_key=definition_key,
                            ),
                        )
                    result_instance = self._projection_of_row(existing)
                else:
                    active = await instance_repo.get_active_business(business_type, business_id)
                    if active is not None:
                        reason = "duplicate_abnormal" if str(active.status) == "abnormal" else "duplicate_running"
                        raise WorkflowInstanceStartError(
                            "同一业务单据已有活跃流程实例",
                            data=_error_data(
                                reason=reason,
                                definition_key=definition_key,
                                business_type=business_type,
                                business_id=business_id,
                            ),
                        )
                    await instance_repo.create_with_id(
                        new_instance_id,
                        process_id=process_row_id,
                        definition_key=definition_key,
                        definition_version=definition_version,
                        business_type=business_type,
                        business_id=business_id,
                        initiator_id=resolved_initiator,
                        initiator_name=resolved_name,
                        current_node_id="",
                        current_node_name="",
                        status=status,
                        snapshot_version=SNAPSHOT_SCHEMA_VERSION,
                        engine_snapshot=prepared.snapshot,
                        abnormal_reason=None,
                        idempotency_key=instance_idem_key,
                        started_at=now,
                        ended_at=now if status == "finished" else None,
                    )
                    current_node_id = ""
                    current_node_name = ""
                    event_context = InstanceEventContext(
                        instance_id=int(new_instance_id),
                        definition_key=definition_key,
                        definition_version=definition_version,
                        business_type=business_type,
                        business_id=business_id,
                        initiator_id=resolved_initiator,
                    )
                    first_ready = prepared.ready_tasks[0] if prepared.ready_tasks else None
                    started_payload = build_instance_started_payload(
                        event_context,
                        node_id=first_ready.node_id if first_ready is not None else "",
                        node_name=first_ready.node_name if first_ready is not None else "",
                    )
                    await self._enqueue_instance_event(
                        session,
                        INSTANCE_STARTED_EVENT,
                        aggregate_key=str(new_instance_id),
                        payload=started_payload,
                    )
                    if prepared.ready_tasks:
                        synced = await self._sync_ready_tasks(
                            session=session,
                            context=event_context,
                            ready_tasks=prepared.ready_tasks,
                            existing_nodes=ConcurrentStableList(),
                            pending_tasks=ConcurrentStableList(),
                            previous_task_index=ConcurrentStableDict(),
                            current_task_id=None,
                            initiator_id=resolved_initiator,
                            now=now,
                            node_configs=prepared.node_configs,
                            resolved_assignees=resolved_assignees,
                            global_timeout_days=global_timeout_days,
                        )
                        final_snapshot = ConcurrentStableDict(prepared.snapshot)
                        final_snapshot.set("task_index", synced.task_index)
                        current_node_id = synced.current_node_id
                        current_node_name = synced.current_node_name
                        await instance_repo.update(
                            new_instance_id,
                            current_node_id=current_node_id,
                            current_node_name=current_node_name,
                            engine_snapshot=final_snapshot,
                        )
                    if prepared.waiting_events:
                        await sync_event_waits(
                            session,
                            instance_id=new_instance_id,
                            descriptors=prepared.waiting_events,
                            business_id=business_id,
                            now=now,
                        )
                    if status == "finished":
                        finished_payload = build_instance_finished_payload(event_context, result=FINISHED_RESULT)
                        await self._enqueue_instance_event(
                            session,
                            INSTANCE_FINISHED_EVENT,
                            aggregate_key=str(new_instance_id),
                            payload=finished_payload,
                        )
                    result_instance = ProcessInstance(
                        process_id=str(new_instance_id),
                        definition_key=definition_key,
                        business_type=business_type,
                        business_id=business_id,
                        current_node=current_node_id,
                        status=status,
                    )
        except WorkflowInstanceStartError:
            raise
        except WorkflowDuplicateSubmissionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._observe(operation="start", result="error", started=started)
            _LOGGER.warning(
                "workflow_engine_start_failed",
                definition_key=definition_key,
                business_type=business_type,
                business_id=business_id,
                reason=reason,
            )
            raise WorkflowInstanceStartError(
                "流程实例启动失败",
                data=_error_data(reason=reason, definition_key=definition_key),
            ) from exc
        except ConcurrentConflictError as exc:
            await self._observe(operation="start", result="error", started=started)
            _LOGGER.warning(
                "workflow_engine_start_failed",
                definition_key=definition_key,
                business_type=business_type,
                business_id=business_id,
                reason="concurrent_conflict",
            )
            raise WorkflowInstanceStartError(
                "流程实例启动并发冲突，请稍后重试",
                data=_error_data(reason="concurrent_conflict", definition_key=definition_key),
            ) from exc
        except IntegrityError as exc:
            existing = await self._find_idempotent_instance(instance_idem_key)
            if (
                existing is not None
                and str(existing.business_type) == business_type
                and str(existing.business_id) == business_id
            ):
                result_instance = self._projection_of_row(existing)
            else:
                await self._observe(operation="start", result="error", started=started)
                _LOGGER.warning(
                    "workflow_engine_start_failed",
                    definition_key=definition_key,
                    business_type=business_type,
                    business_id=business_id,
                    reason="idempotency_conflict",
                )
                raise WorkflowDuplicateSubmissionError(
                    "启动幂等键冲突",
                    data=_error_data(
                        reason="idempotency_conflict",
                        definition_key=definition_key,
                    ),
                ) from exc
        assert result_instance is not None  # 事务内两个分支均赋值或已抛错；供类型收窄
        await self._observe(operation="start", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_start",
            definition_key=definition_key,
            instance_id=int(result_instance.process_id),
            process_id=process_row_id,
            definition_version=definition_version,
            status=result_instance.status,
        )
        return result_instance

    async def _find_idempotent_instance(self, idempotency_key: str) -> WfInstance | None:
        """幂等键唯一约束冲突后短读已落库实例（同键并发兜底）。

        Args:
            idempotency_key: 启动幂等键。

        Returns:
            WfInstance | None: 已存在实例；无则 None。
        """
        try:
            async with self._sessions() as session:
                return await WfInstanceRepository(session).get_by_idempotency_key(idempotency_key)
        except Exception:
            return None

    @staticmethod
    def _projection_of_row(row: WfInstance) -> ProcessInstance:
        """ORM 实例行 → 契约投影。

        Args:
            row: 实例行。

        Returns:
            ProcessInstance: 契约投影。
        """
        return ProcessInstance(
            process_id=str(int(row.id)),
            definition_key=str(row.definition_key),
            business_type=str(row.business_type),
            business_id=str(row.business_id),
            current_node=str(row.current_node_id),
            status=str(row.status),
        )

    @staticmethod
    def _validate_idempotency_key(raw_key: str) -> None:
        """校验写接口幂等键语法（空白或超长映射参数错误 10001）。

        Args:
            raw_key: 请求头幂等键原文。

        Raises:
            ParamError: 空白或长度超过 128（10001 `idempotency_key_invalid`）。
        """
        if not raw_key.strip() or len(raw_key) > IDEMPOTENCY_KEY_MAX_LENGTH:
            raise ParamError(
                "写接口幂等键非法",
                data=_error_data(reason="idempotency_key_invalid"),
            )

    @staticmethod
    def _summary_payload_of_row(row: WfInstance) -> ConcurrentStableDict[str, object]:
        """ORM 实例行 → 完整实例摘要载荷（HTTP 首次结果与幂等回放同源）。

        Args:
            row: 实例行。

        Returns:
            ConcurrentStableDict[str, object]: 与 `ProcessInstanceSummary` 字段对齐的载荷。
        """
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        payload.set("id", str(int(row.id)))
        payload.set("definition_key", str(row.definition_key))
        payload.set("definition_version", int(row.definition_version))
        payload.set("business_type", str(row.business_type))
        payload.set("business_id", str(row.business_id))
        payload.set("initiator_id", str(int(row.initiator_id)))
        payload.set("initiator_name", str(row.initiator_name))
        payload.set("status", str(row.status))
        payload.set("current_node_id", str(row.current_node_id))
        payload.set("current_node_name", str(row.current_node_name))
        payload.set("started_at", row.started_at.isoformat())
        ended_at = row.ended_at
        payload.set("ended_at", ended_at.isoformat() if ended_at is not None else None)
        return payload

    @classmethod
    def _instance_with_summary_of_row(cls, row: WfInstance) -> ProcessInstance:
        """ORM 实例行 → 附带首次摘要的契约投影（数据库兜底回放用）。

        Args:
            row: 实例行。

        Returns:
            ProcessInstance: 附带 `summary_payload` 的契约投影。
        """
        projection = cls._projection_of_row(row)
        return replace(projection, summary_payload=cls._summary_payload_of_row(row))

    async def _summary_payload_for(self, instance_id: int) -> ConcurrentStableDict[str, object] | None:
        """短读实例行并构造完整摘要载荷（首次结果回填）。

        Args:
            instance_id: 实例主键。

        Returns:
            ConcurrentStableDict[str, object] | None: 摘要载荷；实例行缺失返回 None。
        """
        async with self._sessions() as session:
            row = await WfInstanceRepository(session).get(instance_id)
        if row is None:
            return None
        return self._summary_payload_of_row(row)

    async def _release_redis_key(self, redis_key: str) -> None:
        """释放 Redis 幂等前置键（失败只告警，不掩盖原始异常）。

        Args:
            redis_key: Redis 幂等键。
        """
        try:
            store = cast("IdempotencyStore", self._idempotency)
            await store.release(redis_key)
        except Exception:
            _LOGGER.warning("workflow_engine_idempotency_release_failed", reason="redis_error")

    async def _abort_idempotency(self, lease: _IdempotencyLease) -> None:
        """业务提交前失败时释放已占用 Redis 前置键（允许同键重试）。

        Args:
            lease: 本次幂等租约。
        """
        if lease.acquired and lease.redis_key is not None:
            await self._release_redis_key(lease.redis_key)

    async def _finish_idempotency(
        self,
        lease: _IdempotencyLease,
        result: ProcessInstance,
    ) -> ProcessInstance:
        """补齐首次摘要、写入 Redis 信封并返回附带摘要的投影。

        Args:
            lease: 本次幂等租约。
            result: 业务结果投影。

        Returns:
            ProcessInstance: 附带 `summary_payload` 的投影。

        Raises:
            RedisUnavailableError: 提交成功后保存首次结果失败（先尽力释放键）。
        """
        summary = result.summary_payload
        if summary is None:
            try:
                instance_id_int = int(result.process_id)
            except ValueError:
                instance_id_int = None
            if instance_id_int is not None:
                summary = await self._summary_payload_for(instance_id_int)
        enriched = replace(result, summary_payload=summary) if summary is not None else result
        if lease.redis_key is None or not lease.acquired:
            return enriched
        envelope = build_idempotency_envelope(
            operation=lease.operation,
            scope_kind=lease.scope_kind,
            scope_id=lease.scope_id,
            actor_id=lease.actor_key,
            fingerprint=lease.fingerprint,
            result=projection_to_payload(enriched),
            summary=summary,
        )
        store = cast("IdempotencyStore", self._idempotency)
        try:
            await store.save(lease.redis_key, cast("dict[str, object]", normalize_collections(envelope)))
        except BaseException:
            await self._release_redis_key(lease.redis_key)
            raise
        return enriched

    async def _ensure_no_record_idempotency_key(self, raw_key: str) -> None:
        """启动幂等键跨表冲突检查：同键已存在审批记录即拒绝。

        Args:
            raw_key: 启动幂等键原文。

        Raises:
            WorkflowDuplicateSubmissionError: 同键已被审批动作记录占用（60005 `idempotency_conflict`）。
        """
        async with self._sessions() as session:
            existing = await WfRecordRepository(session).get_by_idempotency_key(raw_key)
        if existing is not None:
            raise WorkflowDuplicateSubmissionError(
                "启动幂等键已被其他请求使用",
                data=_error_data(reason="idempotency_conflict"),
            )

    @staticmethod
    def _record_action_for_operation(operation: str) -> str | None:
        """语义操作类型 → `wf_record.action` 期望值（无须记录的动作返回 None）。

        Args:
            operation: 语义操作类型。

        Returns:
            str | None: 期望记录动作；中止 / 恢复 / 启动返回 None。
        """
        if operation == OP_WITHDRAW_TASK:
            return "withdraw"
        if operation == OP_APPROVE:
            return "approve"
        if operation == OP_REJECT:
            return "reject"
        if operation == OP_COMMENT:
            return "comment"
        if operation == OP_TRANSFER:
            return "transfer"
        if operation == OP_WITHDRAW:
            return "withdraw"
        return None

    @staticmethod
    def _record_matches(
        record: WfRecord,
        *,
        record_action: str,
        scope_kind: str,
        scope_id: str,
        actor_id: int | None,
    ) -> bool:
        """判断既有 `wf_record` 是否对应本次请求（同动作 / 同目标范围 / 同操作人）。

        Args:
            record: `WfRecord` 行。
            record_action: 期望记录动作。
            scope_kind: 范围类型（任务 / 实例）。
            scope_id: 范围标识。
            actor_id: 操作人（None 时跳过操作人比对，兼容直调）。

        Returns:
            bool: 匹配返回 True。
        """
        if str(record.action) != record_action:
            return False
        if scope_kind == SCOPE_TASK:
            if record.task_id is None or str(int(record.task_id)) != scope_id:
                return False
        else:
            if record.task_id is not None or str(int(record.instance_id)) != scope_id:
                return False
        return not (actor_id is not None and int(record.assignee_id) != actor_id)

    async def _lookup_db_action_replay(
        self,
        *,
        operation: str,
        scope_kind: str,
        scope_id: str,
        actor_id: int | None,
        record_action: str | None,
        db_key: str,
    ) -> ProcessInstance | None:
        """数据库幂等兜底：按原始键双向查 `wf_instance` 与 `wf_record` 回放或识别冲突。

        Args:
            operation: 语义操作类型。
            scope_kind: 范围类型。
            scope_id: 范围标识。
            actor_id: 操作人（可空）。
            record_action: 期望记录动作（中止 / 恢复 / 启动为 None）。
            db_key: 原始幂等键。

        Returns:
            ProcessInstance | None: 匹配同动作 / 同目标 / 同操作人的持久化投影（带摘要）；
            无命中返回 None。

        Raises:
            WorkflowDuplicateSubmissionError: 同键命中其他操作（60005 `idempotency_conflict`）。
        """
        async with self._sessions() as session:
            instance_by_key = await WfInstanceRepository(session).get_by_idempotency_key(db_key)
        if instance_by_key is not None:
            raise WorkflowDuplicateSubmissionError(
                "幂等键已被其他请求使用",
                data=_error_data(reason="idempotency_conflict", operation=operation, scope_id=scope_id),
            )
        if record_action is None:
            return None
        async with self._sessions() as session:
            record = await WfRecordRepository(session).get_by_idempotency_key(db_key)
            if record is None:
                return None
            if not self._record_matches(
                record,
                record_action=record_action,
                scope_kind=scope_kind,
                scope_id=scope_id,
                actor_id=actor_id,
            ):
                raise WorkflowDuplicateSubmissionError(
                    "幂等键已被其他请求使用",
                    data=_error_data(reason="idempotency_conflict", operation=operation, scope_id=scope_id),
                )
            instance = await WfInstanceRepository(session).get(int(record.instance_id))
        if instance is None:
            return None
        return self._instance_with_summary_of_row(instance)

    async def _begin_action_idempotency(
        self,
        *,
        operation: str,
        scope_kind: str,
        scope_id: str,
        actor_id: int | None,
        actor_key: str,
        fingerprint: str,
        raw_key: str | None,
        record_action: str | None,
    ) -> _IdempotencyLease:
        """动作类写接口统一幂等入口（Redis 前置去重 + 数据库兜底 + 回放识别）。

        Args:
            operation: 语义操作类型。
            scope_kind: 范围类型。
            scope_id: 范围标识。
            actor_id: 操作人用户标识（可空）。
            actor_key: 操作人字符串（空上下文为空串）。
            fingerprint: 请求指纹。
            raw_key: 请求头原始幂等键（None 时内部生成唯一键）。
            record_action: 期望 `wf_record.action`（中止 / 恢复为 None）。

        Returns:
            _IdempotencyLease: 租约（`replay` 非空时直接返回回放结果，不执行业务）。

        Raises:
            ParamError: 幂等键空白或超长（10001）。
            WorkflowDuplicateSubmissionError: 处理中或冲突（60005）。
        """
        if raw_key is not None:
            self._validate_idempotency_key(raw_key)
            db_key = raw_key
        else:
            db_key = f"{operation}-{uuid4().hex}"
        redis_key: str | None = None
        if raw_key is not None and self._idempotency is not None:
            redis_key = build_idempotency_key(key=raw_key, tenant=get_current_tenant())
        lease = _IdempotencyLease(
            operation=operation,
            scope_kind=scope_kind,
            scope_id=scope_id,
            actor_key=actor_key,
            actor_id=actor_id,
            fingerprint=fingerprint,
            db_key=db_key,
            redis_key=redis_key,
            acquired=False,
        )
        if redis_key is not None:
            store = cast("IdempotencyStore", self._idempotency)
            if not await store.begin(redis_key):
                cached = await store.load(redis_key)
                if cached is None:
                    raise WorkflowDuplicateSubmissionError(
                        "请求正在处理中，请勿重复提交",
                        data=_error_data(reason="duplicate_submission", operation=operation, scope_id=scope_id),
                    )
                envelope = parse_idempotency_envelope(cached)
                if envelope is None or not envelope_matches(
                    envelope,
                    operation=operation,
                    scope_kind=scope_kind,
                    scope_id=scope_id,
                    actor_id=actor_key,
                    fingerprint=fingerprint,
                ):
                    raise WorkflowDuplicateSubmissionError(
                        "幂等键已被其他请求使用",
                        data=_error_data(reason="idempotency_conflict", operation=operation, scope_id=scope_id),
                    )
                return replace(lease, replay=envelope_to_instance(envelope))
            lease = replace(lease, acquired=True)
        try:
            replay = await self._lookup_db_action_replay(
                operation=operation,
                scope_kind=scope_kind,
                scope_id=scope_id,
                actor_id=actor_id,
                record_action=record_action,
                db_key=db_key,
            )
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        if replay is not None:
            if lease.acquired:
                return replace(lease, replay=await self._finish_idempotency(lease, replay))
            return replace(lease, replay=replay)
        return lease

    async def _replay_after_record_collision(self, lease: _IdempotencyLease) -> ProcessInstance:
        """审批记录唯一约束碰撞回滚后按数据库兜底回放或报冲突。

        Args:
            lease: 本次幂等租约。

        Returns:
            ProcessInstance: 匹配既有记录的持久化投影（带摘要）。

        Raises:
            WorkflowDuplicateSubmissionError: 无匹配记录或跨目标冲突（60005）。
        """
        record_action = self._record_action_for_operation(lease.operation)
        replay = await self._lookup_db_action_replay(
            operation=lease.operation,
            scope_kind=lease.scope_kind,
            scope_id=lease.scope_id,
            actor_id=lease.actor_id,
            record_action=record_action,
            db_key=lease.db_key,
        )
        if replay is None:
            raise WorkflowDuplicateSubmissionError(
                "审批重复提交被拦截",
                data=_error_data(reason="duplicate_submission", operation=lease.operation, scope_id=lease.scope_id),
            )
        return replay

    @staticmethod
    def _resolve_actor(operator_id: int | None) -> tuple[int | None, str]:
        """解析操作人上下文（传入优先，否则当前登录用户；均无为空）。

        Args:
            operator_id: 显式操作人用户标识（可空）。

        Returns:
            tuple[int | None, str]: （操作人整数标识, 字符串键）。
        """
        actor = operator_id if operator_id is not None else get_current_user_id()
        return actor, str(actor) if actor is not None else ""

    async def _instance_id_for_task(self, task_id: str) -> int | None:
        """短读任务定位所属实例主键（锁定位用；非法 / 不存在返回 None）。

        Args:
            task_id: 任务主键字符串。

        Returns:
            int | None: 实例主键；非法或任务不存在返回 None。
        """
        try:
            task_id_int = int(task_id)
        except ValueError:
            return None
        async with self._sessions() as session:
            task = await WfTaskRepository(session).get(task_id_int)
        if task is None:
            return None
        return int(task.instance_id)

    @staticmethod
    def _instance_id_for_lock(raw_instance_id: str) -> int | None:
        """解析实例主键用于加锁（非法 / 非正数返回 None，由主体原校验报 60001）。

        Args:
            raw_instance_id: 实例主键字符串。

        Returns:
            int | None: 合法正整数实例主键；非法返回 None。
        """
        try:
            parsed = int(raw_instance_id)
        except ValueError:
            return None
        return parsed if parsed > 0 else None

    @asynccontextmanager
    async def _instance_lock_scope(self, instance_id: int | None) -> AsyncGenerator[None]:
        """实例级分布式锁临界区（未注入锁或实例未知时放行，获取失败映射 60004）。

        Args:
            instance_id: 实例主键（可空）。

        Yields:
            None: 持锁作用域。

        Raises:
            WorkflowTaskActionError: 锁竞争超时 / 未取到锁（60004 `concurrent_conflict`）。
        """
        if instance_id is None or self._lock is None:
            yield
            return
        lock_key = build_lock_key(
            tenant=get_current_tenant(),
            resource=f"workflow:instance:{instance_id}:action",
        )
        ttl = max(ACTION_LOCK_TTL, int(self._timeout_seconds) + 5)
        token = await self._lock.acquire(lock_key, ttl=ttl, wait=ACTION_LOCK_WAIT)
        if token is None:
            raise WorkflowTaskActionError(
                "流程实例正在处理其他操作，请稍后重试",
                data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id)),
            )
        try:
            yield
        finally:
            await self._lock.release(lock_key, token)

    async def _mark_task_pending_exit(
        self,
        task_repo: WfTaskRepository,
        task_id: int,
        *,
        status: str,
        completed_at: datetime | None = None,
    ) -> None:
        """写事务内条件完成任务 / 取消待办（仅 pending 可改；未命中映射 60004）。

        Args:
            task_repo: 任务仓储。
            task_id: 任务主键。
            status: 目标状态（`done` / `canceled`）。
            completed_at: 完成时间（取消可为空）。

        Raises:
            WorkflowTaskActionError: 任务状态已被并发更新（60004 `concurrent_conflict`）。
        """
        values = _values(status=status)
        if completed_at is not None:
            values.set("completed_at", completed_at)
        if not await task_repo.update_if_pending(task_id, values=values):
            raise WorkflowTaskActionError(
                "任务状态已被并发更新",
                data=_error_data(reason="concurrent_conflict", task_id=str(task_id)),
            )

    async def _mark_node_active_exit(
        self,
        node_repo: WfInstanceNodeRepository,
        node_id: int,
        *,
        values: ConcurrentStableDict[str, object],
    ) -> None:
        """写事务内条件完成 / 跳过 / 驳回节点（仅 active 可改；未命中映射 60004）。

        Args:
            node_repo: 节点仓储。
            node_id: 节点实例主键。
            values: 待更新字段（状态 / 计数 / 审批人 / 完成时间 / 驳回目标等）。

        Raises:
            WorkflowTaskActionError: 节点状态已被并发更新（60004 `concurrent_conflict`）。
        """
        if not await node_repo.update_if_active(node_id, values=values):
            raise WorkflowTaskActionError(
                "节点状态已被并发更新",
                data=_error_data(reason="concurrent_conflict", node_instance_id=str(node_id)),
            )

    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """完成任务写入口（统一幂等信封 + 实例级锁串行；内部调用 `_complete_task_impl`）。"""
        action_text = str(getattr(action, "value", action))
        if action_text == OP_WITHDRAW:
            operation = OP_WITHDRAW_TASK
        elif action_text in (OP_APPROVE, OP_REJECT, OP_COMMENT, OP_TRANSFER):
            operation = action_text
        else:
            operation = action_text
        actor, actor_key = self._resolve_actor(operator_id)
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("action", action_text)
        fingerprint_fields.set("task_id", str(task_id))
        fingerprint_fields.set("actor_id", actor_key)
        fingerprint_fields.set("comment", comment)
        fingerprint_fields.set(
            "attachments",
            normalize_collections(attachments) if attachments is not None else None,
        )
        fingerprint_fields.set(
            "variables",
            normalize_collections(variables) if variables is not None else None,
        )
        if action_text == OP_REJECT:
            fingerprint_fields.set("reject_mode", reject_mode or "previous")
        else:
            fingerprint_fields.set("reject_mode", reject_mode)
        fingerprint_fields.set("target_node_id", target_node_id)
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        lease = await self._begin_action_idempotency(
            operation=operation,
            scope_kind=SCOPE_TASK,
            scope_id=str(task_id),
            actor_id=actor,
            actor_key=actor_key,
            fingerprint=fingerprint,
            raw_key=idempotency_key,
            record_action=self._record_action_for_operation(operation),
        )
        if lease.replay is not None:
            return lease.replay
        try:
            try:
                lock_target = await self._instance_id_for_task(task_id)
                async with self._instance_lock_scope(lock_target):
                    result = await self._complete_task_impl(
                        task_id,
                        action=action,
                        variables=variables,
                        comment=comment,
                        attachments=attachments,
                        reject_mode=reject_mode,
                        target_node_id=target_node_id,
                        operator_id=operator_id,
                        idempotency_key=lease.db_key,
                    )
            except _RecordIdempotencyCollision:
                result = await self._replay_after_record_collision(lease)
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, result)

    async def _enqueue_instance_event(
        self,
        session: DbSession,
        event_type: str,
        *,
        aggregate_key: str,
        payload: ConcurrentStableDict[str, object],
    ) -> None:
        """在业务事务内经统一发布入口写一条 `wf.*` 事件（未注入发件箱时跳过）。

        Args:
            session: 业务写事务会话。
            event_type: 事件类型（七事件之一）。
            aggregate_key: 聚合键（实例主键字符串 / 定义键）。
            payload: 事件载荷（经载荷构造器构造并由契约校验）。
        """
        await enqueue_workflow_event(
            session,
            self._outbox,
            event_type=event_type,
            aggregate_key=aggregate_key,
            payload=payload,
        )

    async def _write_record(
        self,
        session: DbSession,
        *,
        instance_id: int,
        action: str,
        task_id: int | None,
        node_instance_id: int | None,
        node_id: str | None,
        node_name: str | None,
        assignee_id: int,
        assignee_name: str,
        comment: str | None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        target_node_id: str | None,
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
    ) -> None:
        """在业务写事务内写入一条审批动作记录（唯一约束冲突映射 60005）。

        Args:
            session: 业务写事务会话。
            instance_id: 流程实例主键。
            action: 动作（`approve` / `reject` / `withdraw` / `comment`）。
            task_id: 关联任务主键（实例级为空）。
            node_instance_id: 节点实例主键（实例级为空）。
            node_id: BPMN 节点标识。
            node_name: 节点名称快照。
            assignee_id: 动作执行人用户标识。
            assignee_name: 动作执行人展示名快照。
            comment: 审批意见 / 评论原文。
            attachments: 归一后的附件对象数组。
            target_node_id: 驳回退回目标节点 ID。
            variables: 动作携带变量。
            idempotency_key: 请求头幂等键（None 时内部生成唯一键）。

        Raises:
            WorkflowDuplicateSubmissionError: 记录幂等键唯一约束冲突（60005）。
        """
        key = idempotency_key if idempotency_key is not None else f"{action}-{uuid4().hex}"
        try:
            await WfRecordRepository(session).record_action(
                instance_id=instance_id,
                task_id=task_id,
                node_instance_id=node_instance_id,
                node_id=node_id,
                node_name=node_name,
                assignee_id=assignee_id,
                assignee_name=assignee_name,
                action=action,
                comment=comment,
                attachments=attachments,
                target_node_id=target_node_id,
                variables=variables,
                idempotency_key=key,
            )
        except IntegrityError as exc:
            raise _RecordIdempotencyCollision() from exc

    async def _enqueue_task_created(
        self,
        session: DbSession,
        context: InstanceEventContext,
        *,
        task_id: int,
        node_id: str,
        node_name: str,
        approver_id: int,
    ) -> None:
        """在业务事务内写 `wf.task.created` 事件（每个新建待办一条）。

        Args:
            session: 业务写事务会话。
            context: 实例事件上下文。
            task_id: 新建任务主键。
            node_id: BPMN 节点标识。
            node_name: 节点名称。
            approver_id: 审批人用户主键。
        """
        payload = build_task_created_payload(
            context,
            task_id=task_id,
            node_id=node_id,
            node_name=node_name,
            approver_id=approver_id,
        )
        await self._enqueue_instance_event(
            session,
            TASK_CREATED_EVENT,
            aggregate_key=str(context.instance_id),
            payload=payload,
        )

    async def _enqueue_task_completed(
        self,
        session: DbSession,
        context: InstanceEventContext,
        *,
        task_id: int,
        node_id: str,
        node_name: str,
        approver_id: int,
        action: str,
        comment: str | None,
    ) -> None:
        """在业务事务内写 `wf.task.completed` 事件（契约 1.1.0）。

        Args:
            session: 业务写事务会话。
            context: 实例事件上下文。
            task_id: 审批任务主键。
            node_id: BPMN 节点标识。
            node_name: 节点名称。
            approver_id: 审批人用户标识。
            action: 动作（`approve` / `reject`）。
            comment: 审批意见（事件载荷内脱敏截断，可空）。
        """
        payload = build_task_completed_payload(
            context,
            task_id=task_id,
            node_id=node_id,
            node_name=node_name,
            approver_id=approver_id,
            action=action,
            comment=comment,
        )
        await self._enqueue_instance_event(
            session,
            TASK_COMPLETED_EVENT,
            aggregate_key=str(context.instance_id),
            payload=payload,
        )

    async def _enqueue_instance_rejected(
        self,
        session: DbSession,
        context: InstanceEventContext,
        *,
        task_id: int,
        node_id: str,
        comment: str,
        approver_id: int,
    ) -> None:
        """在业务事务内写 `wf.instance.rejected` 事件（契约 1.1.0）。

        Args:
            session: 业务写事务会话。
            context: 实例事件上下文。
            task_id: 驳回动作任务主键。
            node_id: 被驳回节点标识。
            comment: 驳回意见原文（事件载荷内脱敏截断）。
            approver_id: 驳回审批人用户标识。
        """
        payload = build_instance_rejected_payload(
            context,
            task_id=task_id,
            node_id=node_id,
            comment=comment,
            approver_id=approver_id,
        )
        await self._enqueue_instance_event(
            session,
            INSTANCE_REJECTED_EVENT,
            aggregate_key=str(context.instance_id),
            payload=payload,
        )

    async def _enqueue_instance_withdrawn(
        self,
        session: DbSession,
        context: InstanceEventContext,
        *,
        operator_id: int,
        node_id: str,
        node_name: str,
        comment: str | None,
    ) -> None:
        """在业务事务内写 `wf.instance.withdrawn` 事件（新契约 1.0.0）。

        Args:
            session: 业务写事务会话。
            context: 实例事件上下文。
            operator_id: 撤回操作人用户标识。
            node_id: 撤回前当前 / 任务节点标识（可空）。
            node_name: 节点名称（可空）。
            comment: 撤回意见（事件载荷内脱敏截断，可空）。
        """
        payload = build_instance_withdrawn_payload(
            context,
            operator_id=operator_id,
            node_id=node_id,
            node_name=node_name,
            comment=comment,
        )
        await self._enqueue_instance_event(
            session,
            INSTANCE_WITHDRAWN_EVENT,
            aggregate_key=str(context.instance_id),
            payload=payload,
        )

    async def _complete_task_impl(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """完成待办任务主体（同意 / 驳回 / 评论 / 撤回兼容；转办走转办端点）。"""
        started = time.perf_counter()
        task_id_int = self._parse_task_id(task_id)
        self._validate_variables(variables)
        action_text = str(getattr(action, "value", action))
        params = validate_action_parameters(
            action_text,
            comment=comment,
            reject_mode=reject_mode,
            target_node_id=target_node_id,
        )
        normalized_attachments = validate_attachments(attachments)
        normalized_variables = _stable_variables(variables)
        if action == WorkflowAction.TRANSFER:
            raise WorkflowTaskActionError(
                "转办动作请使用转办端点",
                data=_error_data(reason="action_not_supported", task_id=str(task_id_int), action=action_text),
            )
        async with self._sessions() as session:
            task_repo = WfTaskRepository(session)
            node_repo = WfInstanceNodeRepository(session)
            task = await task_repo.get(task_id_int)
            if task is None:
                raise WorkflowTaskNotFoundError(
                    "审批任务不存在",
                    data=_error_data(reason="task_not_found", task_id=str(task_id_int)),
                )
            instance = await WfInstanceRepository(session).get(int(task.instance_id))
            if instance is None:
                raise WorkflowTaskNotFoundError(
                    "审批任务关联的流程实例不存在",
                    data=_error_data(reason="instance_not_found", task_id=str(task_id_int)),
                )
            if operator_id is not None and int(task.assignee_id) != operator_id:
                raise WorkflowTaskNotFoundError(
                    "当前用户不是该任务审批人",
                    data=_error_data(reason="task_not_owner", task_id=str(task_id_int)),
                )
            if task.status != "pending" or instance.status != "running":
                raise WorkflowTaskActionError(
                    "任务或实例当前状态不允许该动作",
                    data=_error_data(
                        reason="state_not_allowed",
                        task_id=str(task_id_int),
                        instance_id=str(int(instance.id)),
                    ),
                )
            task_node_instance_id = int(task.node_instance_id)
            node = await node_repo.get(task_node_instance_id)
            if node is None or node.status != "active":
                raise WorkflowTaskActionError(
                    "任务所在节点当前状态不允许该动作",
                    data=_error_data(reason="state_not_allowed", task_id=str(task_id_int)),
                )
            instance_id = int(instance.id)
            instance_version = int(instance.version)
            instance_status = str(instance.status)
            definition_key = str(instance.definition_key)
            definition_version = int(instance.definition_version)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            initiator_id = int(instance.initiator_id)
            event_context = InstanceEventContext(
                instance_id=instance_id,
                definition_key=definition_key,
                definition_version=definition_version,
                business_type=business_type,
                business_id=business_id,
                initiator_id=initiator_id,
            )
            current_node_id = str(instance.current_node_id)
            snapshot_version = int(instance.snapshot_version)
            raw_snapshot = instance.engine_snapshot
            node_sign_type = str(node.sign_type)
            task_node_id = str(task.node_id)
            task_node_name = str(task.node_name)
            task_assignee_id = int(task.assignee_id)
            task_assignee_name = str(task.assignee_name)
            partial_countersign = False
            if action == WorkflowAction.APPROVE and node_sign_type == "all":
                node_pending = await task_repo.list_pending_for_node(task_node_instance_id)
                partial_countersign = any(int(item.id) != task_id_int for item in node_pending)
            reject_target: str | None = None
            reject_target_name = ""
            if action == WorkflowAction.REJECT and params.reject_mode != REJECT_MODE_TERMINATE:
                process = await WfProcessRepository(session).get(int(instance.process_id))
                if process is None:
                    raise WorkflowDefinitionNotFoundError(
                        "流程定义的固定版本不存在",
                        data=_error_data(reason="definition_not_found", instance_id=str(instance_id)),
                    )
                graph = parse_sequence_graph(str(process.bpmn_xml))
                rows = await node_repo.list_for_instance(instance_id)
                walked_names: ConcurrentStableDict[str, str] = ConcurrentStableDict()
                for row in rows:
                    row_node_id = str(row.node_id)
                    if str(row.status) == "done" and row_node_id in graph.human_ids:
                        walked_names.set(row_node_id, str(row.node_name)[:128])
                walked = ConcurrentStableSet(walked_names)
                if params.reject_mode == REJECT_MODE_NODE:
                    candidate = params.target_node_id or ""
                    if candidate == task_node_id or candidate not in walked:
                        raise WorkflowTaskActionError(
                            "驳回目标节点不在可退回范围",
                            data=_error_data(
                                reason="reject_target_invalid",
                                task_id=str(task_id_int),
                                target_node_id=candidate,
                            ),
                        )
                    reject_target = candidate
                else:
                    previous = graph.resolve_previous_human_node(task_node_id, walked)
                    if previous is None:
                        previous = _fallback_previous_node(
                            rows,
                            current_node_id=task_node_id,
                            current_node_instance_id=task_node_instance_id,
                            walked=walked,
                        )
                    reject_target = previous
                if reject_target is not None:
                    reject_target_name = cast("str", walked_names.get(reject_target))
        if action == WorkflowAction.COMMENT:
            return await self._complete_comment(
                task_id=task_id_int,
                instance_id=instance_id,
                instance_version=instance_version,
                task_node_instance_id=task_node_instance_id,
                task_node_id=task_node_id,
                task_node_name=task_node_name,
                task_assignee_id=task_assignee_id,
                task_assignee_name=task_assignee_name,
                definition_key=definition_key,
                business_type=business_type,
                business_id=business_id,
                current_node_id=current_node_id,
                instance_status=instance_status,
                comment=params.comment,
                attachments=normalized_attachments,
                variables=normalized_variables,
                idempotency_key=idempotency_key,
                started=started,
            )
        if action == WorkflowAction.REJECT:
            if reject_target is None:
                return await self._complete_reject_terminate(
                    task_id=task_id_int,
                    instance_id=instance_id,
                    instance_version=instance_version,
                    instance_status=instance_status,
                    definition_key=definition_key,
                    definition_version=definition_version,
                    business_type=business_type,
                    business_id=business_id,
                    current_node_id=current_node_id,
                    task_node_instance_id=task_node_instance_id,
                    task_node_id=task_node_id,
                    task_node_name=task_node_name,
                    task_assignee_id=task_assignee_id,
                    task_assignee_name=task_assignee_name,
                    comment=cast("str", params.comment),
                    attachments=normalized_attachments,
                    variables=normalized_variables,
                    idempotency_key=idempotency_key,
                    started=started,
                )
            return await self._complete_reject_to_node(
                task_id=task_id_int,
                instance_id=instance_id,
                instance_version=instance_version,
                definition_key=definition_key,
                definition_version=definition_version,
                business_type=business_type,
                business_id=business_id,
                initiator_id=initiator_id,
                task_node_instance_id=task_node_instance_id,
                task_node_id=task_node_id,
                task_node_name=task_node_name,
                task_assignee_id=task_assignee_id,
                task_assignee_name=task_assignee_name,
                snapshot_version=snapshot_version,
                raw_snapshot=raw_snapshot,
                target=reject_target,
                target_node_name=reject_target_name,
                comment=cast("str", params.comment),
                attachments=normalized_attachments,
                variables=normalized_variables,
                idempotency_key=idempotency_key,
                started=started,
            )
        if action == WorkflowAction.WITHDRAW:
            return await self._complete_withdraw_by_task(
                task_id=task_id_int,
                instance_id=instance_id,
                instance_version=instance_version,
                instance_status=instance_status,
                definition_key=definition_key,
                definition_version=definition_version,
                business_type=business_type,
                business_id=business_id,
                task_node_instance_id=task_node_instance_id,
                task_node_id=task_node_id,
                task_node_name=task_node_name,
                task_assignee_id=task_assignee_id,
                task_assignee_name=task_assignee_name,
                comment=params.comment,
                attachments=normalized_attachments,
                variables=normalized_variables,
                idempotency_key=idempotency_key,
                started=started,
            )
        if action != WorkflowAction.APPROVE:
            raise WorkflowTaskActionError(
                "不支持的审批动作",
                data=_error_data(reason="action_invalid", task_id=str(task_id_int), action=str(action)),
            )
        if partial_countersign:
            return await self._complete_partial_countersign(
                task_id=task_id_int,
                instance_id=instance_id,
                instance_version=instance_version,
                instance_status=instance_status,
                definition_key=definition_key,
                definition_version=definition_version,
                business_type=business_type,
                business_id=business_id,
                current_node_id=current_node_id,
                task_node_instance_id=task_node_instance_id,
                task_node_id=task_node_id,
                task_node_name=task_node_name,
                task_assignee_id=task_assignee_id,
                task_assignee_name=task_assignee_name,
                comment=params.comment,
                attachments=normalized_attachments,
                variables=normalized_variables,
                idempotency_key=idempotency_key,
                started=started,
            )
        try:
            prepared = await self._run_advance(
                snapshot_version,
                raw_snapshot,
                task_id_int,
                variables,
                instance_id=instance_id,
            )
        except WorkflowTaskActionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            result = "timeout" if reason == "timeout" else "error"
            await self._observe(operation="complete_task", result=result, started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, exc)
            raise
        except Exception as exc:
            reason = classify_expression_error(exc) or "engine_error"
            error = WorkflowEngineError(
                "工作流引擎执行异常",
                data=_error_data(reason=reason, instance_id=str(instance_id), task_id=str(task_id_int)),
            )
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, error)
            raise error from exc
        try:
            async with self._sessions() as session:
                pending_now = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            pending_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
            for item in pending_now:
                pending_ids.add(str(int(item.id)))
            reverse_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
            for task_id_str, spiff_uuid in prepared.previous_task_index.items():
                if task_id_str in pending_ids and task_id_str != str(task_id_int):
                    reverse_index.set(spiff_uuid, task_id_str)
            new_ready = ConcurrentStableList(
                ready for ready in prepared.ready_tasks if ready.spiff_task_id not in reverse_index
            )
            resolved_assignees = await self._resolve_ready_assignees(
                ready_tasks=new_ready,
                node_configs=prepared.node_configs,
                initiator_id=initiator_id,
            )
        except AssigneeResolutionError as exc:
            reason = exc.reason
            resolution_error = WorkflowEngineError(
                "用户任务无法解析审批人",
                data=_error_data(reason=reason, instance_id=str(instance_id), task_id=str(task_id_int)),
            )
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, resolution_error)
            raise resolution_error from exc
        now = self._clock()
        global_timeout_days = await self.resolve_global_timeout_days()
        final_node_id = ""
        final_status = "running"
        try:
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                pending_tasks = await task_repo.list_pending_for_instance(instance_id)
                existing_nodes = await node_repo.list_for_instance(instance_id)
                node_by_id: ConcurrentStableDict[int, WfInstanceNode] = ConcurrentStableDict()
                for node_row in existing_nodes:
                    node_by_id.set(int(node_row.id), node_row)
                current_node = cast("WfInstanceNode", node_by_id.get(task_node_instance_id))
                await self._mark_task_pending_exit(task_repo, task_id_int, status="done", completed_at=now)
                await self._mark_node_active_exit(
                    node_repo,
                    task_node_instance_id,
                    values=_values(
                        status="done",
                        signed_done=int(current_node.signed_done) + 1,
                        completed_at=now,
                    ),
                )
                await self._enqueue_task_completed(
                    session,
                    event_context,
                    task_id=task_id_int,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    approver_id=task_assignee_id,
                    action=APPROVE_ACTION_APPROVE,
                    comment=params.comment,
                )
                synced = await self._sync_ready_tasks(
                    session=session,
                    context=event_context,
                    ready_tasks=prepared.ready_tasks,
                    existing_nodes=existing_nodes,
                    pending_tasks=pending_tasks,
                    previous_task_index=prepared.previous_task_index,
                    current_task_id=task_id_int,
                    initiator_id=initiator_id,
                    now=now,
                    node_configs=prepared.node_configs,
                    resolved_assignees=resolved_assignees,
                    global_timeout_days=global_timeout_days,
                )
                await sync_event_waits(
                    session,
                    instance_id=instance_id,
                    descriptors=prepared.waiting_events,
                    business_id=business_id,
                    now=now,
                )
                status = "finished" if prepared.completed else "running"
                if status != instance_status and not is_valid_workflow_transition(instance_status, status):
                    raise WorkflowTaskActionError(
                        "流程实例状态迁移不允许",
                        data=_error_data(
                            reason="state_not_allowed",
                            task_id=str(task_id_int),
                            instance_id=str(instance_id),
                        ),
                    )
                final_node_id = "" if prepared.completed else synced.current_node_id
                final_node_name = "" if prepared.completed else synced.current_node_name
                final_status = status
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
                        "流程实例已被并发更新，推进结果已回滚",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id_int),
                            instance_id=str(instance_id),
                        ),
                    )
                await self._write_record(
                    session,
                    instance_id=instance_id,
                    action=APPROVE_ACTION_APPROVE,
                    task_id=task_id_int,
                    node_instance_id=task_node_instance_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    assignee_id=task_assignee_id,
                    assignee_name=task_assignee_name,
                    comment=params.comment,
                    attachments=normalized_attachments,
                    target_node_id=None,
                    variables=normalized_variables,
                    idempotency_key=idempotency_key,
                )
                if status == "finished":
                    finished_payload = build_instance_finished_payload(event_context, result=FINISHED_RESULT)
                    await self._enqueue_instance_event(
                        session,
                        INSTANCE_FINISHED_EVENT,
                        aggregate_key=str(instance_id),
                        payload=finished_payload,
                    )
        except WorkflowTaskActionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, exc)
            raise
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id_int),
            action=action.value,
            result=final_status,
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=final_node_id,
            status=final_status,
        )

    async def _complete_comment(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        task_node_instance_id: int,
        task_node_id: str,
        task_node_name: str,
        task_assignee_id: int,
        task_assignee_name: str,
        definition_key: str,
        business_type: str,
        business_id: str,
        current_node_id: str,
        instance_status: str,
        comment: str | None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
        started: float,
    ) -> ProcessInstance:
        """评论动作：仅写审批记录并递增实例乐观锁版本，不推进引擎、不改任务 / 节点 / 实例业务字段。"""
        async with self._sessions() as session, session.begin():
            updated = await WfInstanceRepository(session).cas_update(
                instance_id,
                instance_version,
                _values(status=instance_status, current_node_id=current_node_id),
            )
            if not updated:
                raise WorkflowTaskActionError(
                    "流程实例已被并发更新，评论已回滚",
                    data=_error_data(reason="concurrent_conflict", task_id=str(task_id), instance_id=str(instance_id)),
                )
            await self._write_record(
                session,
                instance_id=instance_id,
                action=APPROVE_ACTION_COMMENT,
                task_id=task_id,
                node_instance_id=task_node_instance_id,
                node_id=task_node_id,
                node_name=task_node_name,
                assignee_id=task_assignee_id,
                assignee_name=task_assignee_name,
                comment=comment,
                attachments=attachments,
                target_node_id=None,
                variables=variables,
                idempotency_key=idempotency_key,
            )
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action=APPROVE_ACTION_COMMENT,
            result="commented",
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status=instance_status,
        )

    async def _complete_withdraw_by_task(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        instance_status: str,
        definition_key: str,
        definition_version: int,
        business_type: str,
        business_id: str,
        task_node_instance_id: int,
        task_node_id: str,
        task_node_name: str,
        task_assignee_id: int,
        task_assignee_name: str,
        comment: str | None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
        started: float,
    ) -> ProcessInstance:
        """任务级兼容撤回：终止实例、取消待办、节点跳过、写 withdraw 记录与 withdrawn 事件。"""
        if not is_valid_workflow_transition(instance_status, "rejected"):
            raise WorkflowTaskActionError(
                "流程实例状态迁移不允许",
                data=_error_data(reason="state_not_allowed", task_id=str(task_id), instance_id=str(instance_id)),
            )
        event_context = InstanceEventContext(
            instance_id=instance_id,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
        )
        now = self._clock()
        async with self._sessions() as session, session.begin():
            instance_repo = WfInstanceRepository(session)
            task_repo = WfTaskRepository(session)
            node_repo = WfInstanceNodeRepository(session)
            pending_tasks = await task_repo.list_pending_for_instance(instance_id)
            for pending in pending_tasks:
                await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
            existing_nodes = await node_repo.list_for_instance(instance_id)
            for node in existing_nodes:
                if node.status != "active":
                    continue
                await self._mark_node_active_exit(
                    node_repo,
                    int(node.id),
                    values=_values(status="skipped", completed_at=now),
                )
            await cancel_event_waits(session, instance_id=instance_id, now=now)
            updated = await instance_repo.cas_update(
                instance_id,
                instance_version,
                _values(status="rejected", ended_at=now, current_node_id="", current_node_name=""),
            )
            if not updated:
                raise WorkflowTaskActionError(
                    "流程实例已被并发更新，撤回已回滚",
                    data=_error_data(reason="concurrent_conflict", task_id=str(task_id), instance_id=str(instance_id)),
                )
            await self._write_record(
                session,
                instance_id=instance_id,
                action="withdraw",
                task_id=task_id,
                node_instance_id=task_node_instance_id,
                node_id=task_node_id,
                node_name=task_node_name,
                assignee_id=task_assignee_id,
                assignee_name=task_assignee_name,
                comment=comment,
                attachments=attachments,
                target_node_id=None,
                variables=variables,
                idempotency_key=idempotency_key,
            )
            await self._enqueue_instance_withdrawn(
                session,
                event_context,
                operator_id=task_assignee_id,
                node_id=task_node_id,
                node_name=task_node_name,
                comment=comment,
            )
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action="withdraw",
            result="rejected",
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node="",
            status="rejected",
        )

    async def _complete_reject_terminate(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        instance_status: str,
        definition_key: str,
        definition_version: int,
        business_type: str,
        business_id: str,
        current_node_id: str,
        task_node_instance_id: int,
        task_node_id: str,
        task_node_name: str,
        task_assignee_id: int,
        task_assignee_name: str,
        comment: str,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
        started: float,
    ) -> ProcessInstance:
        """驳回终止：当前任务已办、其余待办取消、当前节点 rejected、其余 active 节点 skipped、实例 rejected。"""
        if not is_valid_workflow_transition(instance_status, "rejected"):
            raise WorkflowTaskActionError(
                "流程实例状态迁移不允许",
                data=_error_data(reason="state_not_allowed", task_id=str(task_id), instance_id=str(instance_id)),
            )
        event_context = InstanceEventContext(
            instance_id=instance_id,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
        )
        now = self._clock()
        async with self._sessions() as session, session.begin():
            instance_repo = WfInstanceRepository(session)
            task_repo = WfTaskRepository(session)
            node_repo = WfInstanceNodeRepository(session)
            pending_tasks = await task_repo.list_pending_for_instance(instance_id)
            for pending in pending_tasks:
                if int(pending.id) == task_id:
                    await self._mark_task_pending_exit(task_repo, task_id, status="done", completed_at=now)
                else:
                    await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
            existing_nodes = await node_repo.list_for_instance(instance_id)
            for node in existing_nodes:
                if node.status != "active":
                    continue
                if int(node.id) == task_node_instance_id:
                    await self._mark_node_active_exit(
                        node_repo,
                        int(node.id),
                        values=_values(status="rejected", completed_at=now),
                    )
                else:
                    await self._mark_node_active_exit(
                        node_repo,
                        int(node.id),
                        values=_values(status="skipped", completed_at=now),
                    )
            await cancel_event_waits(session, instance_id=instance_id, now=now)
            updated = await instance_repo.cas_update(
                instance_id,
                instance_version,
                _values(status="rejected", ended_at=now),
            )
            if not updated:
                raise WorkflowTaskActionError(
                    "流程实例已被并发更新，驳回终止已回滚",
                    data=_error_data(reason="concurrent_conflict", task_id=str(task_id), instance_id=str(instance_id)),
                )
            await self._write_record(
                session,
                instance_id=instance_id,
                action=APPROVE_ACTION_REJECT,
                task_id=task_id,
                node_instance_id=task_node_instance_id,
                node_id=task_node_id,
                node_name=task_node_name,
                assignee_id=task_assignee_id,
                assignee_name=task_assignee_name,
                comment=comment,
                attachments=attachments,
                target_node_id=None,
                variables=variables,
                idempotency_key=idempotency_key,
            )
            await self._enqueue_task_completed(
                session,
                event_context,
                task_id=task_id,
                node_id=task_node_id,
                node_name=task_node_name,
                approver_id=task_assignee_id,
                action=APPROVE_ACTION_REJECT,
                comment=comment,
            )
            await self._enqueue_instance_rejected(
                session,
                event_context,
                task_id=task_id,
                node_id=task_node_id,
                comment=comment,
                approver_id=task_assignee_id,
            )
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action=APPROVE_ACTION_REJECT,
            result="rejected",
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status="rejected",
        )

    async def _complete_reject_to_node(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        definition_key: str,
        definition_version: int,
        business_type: str,
        business_id: str,
        initiator_id: int,
        task_node_instance_id: int,
        task_node_id: str,
        task_node_name: str,
        task_assignee_id: int,
        task_assignee_name: str,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        target: str,
        target_node_name: str,
        comment: str,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
        started: float,
    ) -> ProcessInstance:
        """驳回退回节点：引擎级重置到目标节点并重新物化待办，实例保持 running。"""
        event_context = InstanceEventContext(
            instance_id=instance_id,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
            initiator_id=initiator_id,
        )
        try:
            prepared = await self._run_reject_reset(
                snapshot_version,
                raw_snapshot,
                target,
                target_node_name,
                variables,
                instance_id=instance_id,
            )
        except WorkflowTaskActionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            result = "timeout" if reason == "timeout" else "error"
            await self._observe(operation="complete_task", result=result, started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, exc)
            raise
        except Exception as exc:
            reason = classify_expression_error(exc) or "engine_error"
            error = WorkflowEngineError(
                "工作流引擎执行异常",
                data=_error_data(reason=reason, instance_id=str(instance_id), task_id=str(task_id)),
            )
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, error)
            raise error from exc
        target_ready = ConcurrentStableList(ready for ready in prepared.ready_tasks if ready.node_id == target)
        try:
            resolved_assignees = await self._resolve_ready_assignees(
                ready_tasks=target_ready,
                node_configs=prepared.node_configs,
                initiator_id=initiator_id,
            )
        except AssigneeResolutionError as exc:
            reason = exc.reason
            resolution_error = WorkflowEngineError(
                "用户任务无法解析审批人",
                data=_error_data(reason=reason, instance_id=str(instance_id), task_id=str(task_id)),
            )
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, resolution_error)
            raise resolution_error from exc
        now = self._clock()
        global_timeout_days = await self.resolve_global_timeout_days()
        try:
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                pending_tasks = await task_repo.list_pending_for_instance(instance_id)
                existing_nodes = await node_repo.list_for_instance(instance_id)
                for pending in pending_tasks:
                    if int(pending.id) == task_id:
                        await self._mark_task_pending_exit(task_repo, task_id, status="done", completed_at=now)
                    else:
                        await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
                for node in existing_nodes:
                    if node.status != "active":
                        continue
                    if int(node.id) == task_node_instance_id:
                        await self._mark_node_active_exit(
                            node_repo,
                            int(node.id),
                            values=_values(
                                status="rejected",
                                rejected_target_node_id=target,
                                completed_at=now,
                            ),
                        )
                    else:
                        await self._mark_node_active_exit(
                            node_repo,
                            int(node.id),
                            values=_values(status="skipped", completed_at=now),
                        )
                await self._enqueue_task_completed(
                    session,
                    event_context,
                    task_id=task_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    approver_id=task_assignee_id,
                    action=APPROVE_ACTION_REJECT,
                    comment=comment,
                )
                synced = await self._sync_ready_tasks(
                    session=session,
                    context=event_context,
                    ready_tasks=target_ready,
                    existing_nodes=existing_nodes,
                    pending_tasks=ConcurrentStableList(),
                    previous_task_index=ConcurrentStableDict(),
                    current_task_id=None,
                    initiator_id=initiator_id,
                    now=now,
                    node_configs=prepared.node_configs,
                    resolved_assignees=resolved_assignees,
                    global_timeout_days=global_timeout_days,
                )
                await sync_event_waits(
                    session,
                    instance_id=instance_id,
                    descriptors=prepared.waiting_events,
                    business_id=business_id,
                    now=now,
                )
                prepared.snapshot.set("task_index", synced.task_index)
                updated = await instance_repo.cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status="running",
                        current_node_id=target,
                        current_node_name=target_node_name,
                        engine_snapshot=prepared.snapshot,
                        snapshot_version=SNAPSHOT_SCHEMA_VERSION,
                        ended_at=None,
                        abnormal_reason=None,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新，驳回退回已回滚",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id),
                            instance_id=str(instance_id),
                        ),
                    )
                await self._write_record(
                    session,
                    instance_id=instance_id,
                    action=APPROVE_ACTION_REJECT,
                    task_id=task_id,
                    node_instance_id=task_node_instance_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    assignee_id=task_assignee_id,
                    assignee_name=task_assignee_name,
                    comment=comment,
                    attachments=attachments,
                    target_node_id=target,
                    variables=variables,
                    idempotency_key=idempotency_key,
                )
        except WorkflowTaskActionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._observe(operation="complete_task", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id, instance_version, reason, exc)
            raise
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action=APPROVE_ACTION_REJECT,
            result="returned",
            target_node_id=target,
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=target,
            status="running",
        )

    async def _run_reject_reset(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        target_node_id: str,
        target_node_name: str,
        variables: ConcurrentStableDict[str, object],
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """在线程池解码快照并回退到目标节点。"""
        return await self._run_engine_step(
            lambda: self._reset_to_node(
                snapshot_version,
                raw_snapshot,
                target_node_id,
                target_node_name,
                variables,
                instance_id=instance_id,
            ),
            instance_id=instance_id,
        )

    def _reset_to_node(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        target_node_id: str,
        target_node_name: str,
        variables: ConcurrentStableDict[str, object],
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """解码快照、引擎回退到目标节点并编码新快照（同步纯计算）。"""
        decoded = self._codec.decode(snapshot_version, raw_snapshot)
        self._runtime.reset_to_user_task(decoded.workflow, target_node_id, variables)
        ready_tasks = self._runtime.ready_user_tasks(decoded.workflow)
        completed = self._runtime.is_completed(decoded.workflow)
        context = ConcurrentStableDict[str, object]()
        context.set("instance_id", str(instance_id))
        context.set("current_node_id", target_node_id)
        context.set("current_node_name", target_node_name[:128])
        self._runtime.apply_context(decoded.workflow, context)
        snapshot = self._codec.encode(decoded.workflow, ConcurrentStableDict(), decoded.node_configs)
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=ready_tasks,
            completed=completed,
            previous_task_index=ConcurrentStableDict(),
            node_configs=decoded.node_configs,
            waiting_events=self._runtime.waiting_events(decoded.workflow),
        )

    async def _complete_partial_countersign(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        instance_status: str,
        definition_key: str,
        definition_version: int,
        business_type: str,
        business_id: str,
        current_node_id: str,
        task_node_instance_id: int,
        task_node_id: str,
        task_node_name: str,
        task_assignee_id: int,
        task_assignee_name: str,
        comment: str | None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]],
        variables: ConcurrentStableDict[str, object],
        idempotency_key: str | None,
        started: float,
    ) -> ProcessInstance:
        """会签部分完成：当前任务置已办、节点累加已签数，不推进引擎、不改实例当前节点。"""
        event_context = InstanceEventContext(
            instance_id=instance_id,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
        )
        now = self._clock()
        try:
            async with self._sessions() as session, session.begin():
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                task = await task_repo.get(task_id)
                if task is None or task.status != "pending":
                    raise WorkflowTaskActionError(
                        "任务状态不允许会签部分完成",
                        data=_error_data(reason="state_not_allowed", task_id=str(task_id)),
                    )
                node = await node_repo.get(int(task.node_instance_id))
                if node is None or node.status != "active":
                    raise WorkflowTaskActionError(
                        "节点状态不允许会签部分完成",
                        data=_error_data(reason="state_not_allowed", task_id=str(task_id)),
                    )
                node_pending_now = await task_repo.list_pending_for_node(task_node_instance_id)
                if not any(int(item.id) != task_id for item in node_pending_now):
                    raise WorkflowTaskActionError(
                        "会签节点已无其他待办，请重试最后一人推进",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id),
                            instance_id=str(instance_id),
                        ),
                    )
                await self._mark_task_pending_exit(task_repo, task_id, status="done", completed_at=now)
                await self._mark_node_active_exit(
                    node_repo,
                    int(node.id),
                    values=_values(signed_done=int(node.signed_done) + 1),
                )
                updated = await WfInstanceRepository(session).cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status=instance_status,
                        current_node_id=current_node_id,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新，会签部分完成已回滚",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id),
                            instance_id=str(instance_id),
                        ),
                    )
                await self._write_record(
                    session,
                    instance_id=instance_id,
                    action=APPROVE_ACTION_APPROVE,
                    task_id=task_id,
                    node_instance_id=task_node_instance_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    assignee_id=task_assignee_id,
                    assignee_name=task_assignee_name,
                    comment=comment,
                    attachments=attachments,
                    target_node_id=None,
                    variables=variables,
                    idempotency_key=idempotency_key,
                )
                await self._enqueue_task_completed(
                    session,
                    event_context,
                    task_id=task_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    approver_id=task_assignee_id,
                    action=APPROVE_ACTION_APPROVE,
                    comment=comment,
                )
        except WorkflowTaskActionError:
            raise
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action=APPROVE_ACTION_APPROVE,
            result="partially_approved",
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status=instance_status,
        )

    async def withdraw_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """撤回实例写入口（统一幂等信封 + 实例级锁串行；内部调用 `_withdraw_instance_impl`）。"""
        actor, actor_key = self._resolve_actor(operator_id)
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("instance_id", str(instance_id))
        fingerprint_fields.set("actor_id", actor_key)
        fingerprint_fields.set("comment", comment)
        fingerprint_fields.set(
            "attachments",
            normalize_collections(attachments) if attachments is not None else None,
        )
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        lease = await self._begin_action_idempotency(
            operation=OP_WITHDRAW,
            scope_kind=SCOPE_INSTANCE,
            scope_id=str(instance_id),
            actor_id=actor,
            actor_key=actor_key,
            fingerprint=fingerprint,
            raw_key=idempotency_key,
            record_action="withdraw",
        )
        if lease.replay is not None:
            return lease.replay
        try:
            try:
                async with self._instance_lock_scope(self._instance_id_for_lock(instance_id)):
                    result = await self._withdraw_instance_impl(
                        instance_id,
                        operator_id=operator_id,
                        comment=comment,
                        attachments=attachments,
                        idempotency_key=lease.db_key,
                    )
            except _RecordIdempotencyCollision:
                result = await self._replay_after_record_collision(lease)
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, result)

    async def _withdraw_instance_impl(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """撤回流程实例主体（仅发起人且实例 running；取消待办、节点跳过、写 withdraw 记录）。"""
        started = time.perf_counter()
        try:
            instance_id_int = int(instance_id)
        except ValueError as exc:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data(reason="instance_not_found", instance_id=instance_id),
            ) from exc
        if instance_id_int <= 0:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data(reason="instance_not_found", instance_id=instance_id),
            )
        comment_text = validate_comment(comment, required=False)
        normalized_attachments = validate_attachments(attachments)
        async with self._sessions() as session:
            instance = await WfInstanceRepository(session).get(instance_id_int)
            if instance is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程实例不存在",
                    data=_error_data(reason="instance_not_found", instance_id=str(instance_id_int)),
                )
            if operator_id is None or int(instance.initiator_id) != operator_id:
                raise WorkflowTaskNotFoundError(
                    "仅流程发起人可撤回实例",
                    data=_error_data(reason="not_initiator", instance_id=str(instance_id_int)),
                )
            if str(instance.status) != "running":
                raise WorkflowTaskActionError(
                    "流程实例当前状态不允许撤回",
                    data=_error_data(reason="state_not_allowed", instance_id=str(instance_id_int)),
                )
            instance_version = int(instance.version)
            definition_key = str(instance.definition_key)
            definition_version = int(instance.definition_version)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            initiator_name = str(instance.initiator_name)[:128]
            previous_node_id = str(instance.current_node_id)
            previous_node_name = str(instance.current_node_name)
        if not is_valid_workflow_transition("running", "rejected"):
            raise WorkflowTaskActionError(
                "流程实例状态迁移不允许",
                data=_error_data(reason="state_not_allowed", instance_id=str(instance_id_int)),
            )
        event_context = InstanceEventContext(
            instance_id=instance_id_int,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
        )
        now = self._clock()
        async with self._sessions() as session, session.begin():
            instance_repo = WfInstanceRepository(session)
            task_repo = WfTaskRepository(session)
            node_repo = WfInstanceNodeRepository(session)
            pending_tasks = await task_repo.list_pending_for_instance(instance_id_int)
            for pending in pending_tasks:
                await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
            existing_nodes = await node_repo.list_for_instance(instance_id_int)
            for node in existing_nodes:
                if node.status != "active":
                    continue
                await self._mark_node_active_exit(
                    node_repo,
                    int(node.id),
                    values=_values(status="skipped", completed_at=now),
                )
            await cancel_event_waits(session, instance_id=instance_id_int, now=now)
            updated = await instance_repo.cas_update(
                instance_id_int,
                instance_version,
                _values(status="rejected", ended_at=now, current_node_id="", current_node_name=""),
            )
            if not updated:
                raise WorkflowTaskActionError(
                    "流程实例已被并发更新，撤回已回滚",
                    data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id_int)),
                )
            await self._write_record(
                session,
                instance_id=instance_id_int,
                action="withdraw",
                task_id=None,
                node_instance_id=None,
                node_id=previous_node_id if previous_node_id else None,
                node_name=previous_node_name if previous_node_name else None,
                assignee_id=operator_id,
                assignee_name=initiator_name,
                comment=comment_text,
                attachments=normalized_attachments,
                target_node_id=None,
                variables=ConcurrentStableDict(),
                idempotency_key=idempotency_key,
            )
            await self._enqueue_instance_withdrawn(
                session,
                event_context,
                operator_id=operator_id,
                node_id=previous_node_id,
                node_name=previous_node_name,
                comment=comment_text,
            )
        await self._observe(operation="withdraw_instance", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id_int,
            action="withdraw",
            result="rejected",
        )
        return ProcessInstance(
            process_id=str(instance_id_int),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node="",
            status="rejected",
        )

    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """转办任务写入口（统一幂等信封 + 实例级锁串行；内部调用 `_transfer_task_impl`）。"""
        actor, actor_key = self._resolve_actor(operator_id)
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("task_id", str(task_id))
        fingerprint_fields.set("target_user_id", str(target_user_id))
        fingerprint_fields.set("comment", comment)
        fingerprint_fields.set("actor_id", actor_key)
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        lease = await self._begin_action_idempotency(
            operation=OP_TRANSFER,
            scope_kind=SCOPE_TASK,
            scope_id=str(task_id),
            actor_id=actor,
            actor_key=actor_key,
            fingerprint=fingerprint,
            raw_key=idempotency_key,
            record_action="transfer",
        )
        if lease.replay is not None:
            return lease.replay
        try:
            try:
                lock_target = await self._instance_id_for_task(task_id)
                async with self._instance_lock_scope(lock_target):
                    result = await self._transfer_task_impl(
                        task_id,
                        target_user_id=target_user_id,
                        comment=comment,
                        operator_id=operator_id,
                        idempotency_key=lease.db_key,
                    )
            except _RecordIdempotencyCollision:
                result = await self._replay_after_record_collision(lease)
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, result)

    async def _transfer_task_impl(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """转办待办任务主体：校验归属与目标用户，旧任务取消、同节点新建目标任务并写转办记录。"""
        started = time.perf_counter()
        task_id_int = self._parse_task_id(task_id)
        operator = operator_id if operator_id is not None else get_current_user_id()
        if operator is None:
            raise WorkflowTaskNotFoundError(
                "缺少当前审批人上下文",
                data=_error_data(reason="task_not_found", task_id=str(task_id_int)),
            )
        if target_user_id <= 0:
            raise WorkflowTaskActionError(
                "转办目标用户标识非法",
                data=_error_data(reason="transfer_target_invalid", task_id=str(task_id_int)),
            )
        async with self._sessions() as session:
            task = await WfTaskRepository(session).get(task_id_int)
            if task is None:
                raise WorkflowTaskNotFoundError(
                    "审批任务不存在",
                    data=_error_data(reason="task_not_found", task_id=str(task_id_int)),
                )
            if int(task.assignee_id) != operator:
                raise WorkflowTaskNotFoundError(
                    "当前用户不是该任务审批人",
                    data=_error_data(reason="task_not_owner", task_id=str(task_id_int)),
                )
            instance = await WfInstanceRepository(session).get(int(task.instance_id))
            if instance is None:
                raise WorkflowTaskNotFoundError(
                    "审批任务关联的流程实例不存在",
                    data=_error_data(reason="task_not_found", task_id=str(task_id_int)),
                )
            instance_id = int(instance.id)
            instance_version = int(instance.version)
            if task.status != "pending" or instance.status != "running":
                raise WorkflowTaskActionError(
                    "任务或实例当前状态不允许转办",
                    data=_error_data(
                        reason="state_not_allowed",
                        task_id=str(task_id_int),
                        instance_id=str(instance_id),
                    ),
                )
            original_assignee_id = int(task.assignee_id)
            if target_user_id == original_assignee_id:
                raise WorkflowTaskActionError(
                    "转办目标用户不能与原审批人相同",
                    data=_error_data(
                        reason="transfer_target_invalid",
                        task_id=str(task_id_int),
                        target_user_id=str(target_user_id),
                    ),
                )
            task_node_instance_id = int(task.node_instance_id)
            node_pending = await WfTaskRepository(session).list_pending_for_node(task_node_instance_id)
            for pending in node_pending:
                if int(pending.id) != task_id_int and int(pending.assignee_id) == target_user_id:
                    raise WorkflowTaskActionError(
                        "目标用户在该节点已有待处理任务",
                        data=_error_data(
                            reason="transfer_target_already_assigned",
                            task_id=str(task_id_int),
                            target_user_id=str(target_user_id),
                        ),
                    )
            instance_status = str(instance.status)
            definition_key = str(instance.definition_key)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            current_node_id = str(instance.current_node_id)
            current_node_name = str(instance.current_node_name)
            task_node_id = str(task.node_id)
            task_node_name = str(task.node_name)
            original_assignee_name = str(task.assignee_name)
            deadline = task.deadline
        gateway = self._capability_gateway
        if gateway is None:
            raise WorkflowEngineError(
                "审批人来源不可用",
                data=_error_data(
                    reason="assignee_source_unavailable",
                    instance_id=str(instance_id),
                    task_id=str(task_id_int),
                ),
            )
        try:
            page = await gateway.query_users(
                ids=ConcurrentStableList((target_user_id,)),
                status="enabled",
                page=1,
                size=1,
            )
        except AssigneeResolutionError as exc:
            raise WorkflowEngineError(
                "审批人来源不可用",
                data=_error_data(
                    reason="assignee_source_unavailable",
                    instance_id=str(instance_id),
                    task_id=str(task_id_int),
                ),
            ) from exc
        target_user: PlatformUser | None = None
        for user in page.users:
            if user.user_id == target_user_id and user.status == "enabled":
                target_user = user
                break
        if target_user is None:
            raise WorkflowTaskActionError(
                "转办目标用户不存在或未启用",
                data=_error_data(
                    reason="transfer_target_invalid",
                    task_id=str(task_id_int),
                    target_user_id=str(target_user_id),
                ),
            )
        target_name = target_user.name
        new_task_id = 0
        try:
            async with self._sessions() as session, session.begin():
                task_repo = WfTaskRepository(session)
                instance_repo = WfInstanceRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                current_task = await task_repo.get(task_id_int)
                if current_task is None or current_task.status != "pending":
                    raise WorkflowTaskActionError(
                        "任务当前状态不允许转办",
                        data=_error_data(reason="state_not_allowed", task_id=str(task_id_int)),
                    )
                current_instance = await instance_repo.get(instance_id)
                if current_instance is None or current_instance.status != "running":
                    raise WorkflowTaskActionError(
                        "实例当前状态不允许转办",
                        data=_error_data(
                            reason="state_not_allowed",
                            task_id=str(task_id_int),
                            instance_id=str(instance_id),
                        ),
                    )
                node = await node_repo.get(task_node_instance_id)
                if node is None or node.status != "active":
                    raise WorkflowTaskActionError(
                        "节点当前状态不允许转办",
                        data=_error_data(reason="state_not_allowed", task_id=str(task_id_int)),
                    )
                event_context = InstanceEventContext(
                    instance_id=instance_id,
                    definition_key=str(current_instance.definition_key),
                    definition_version=int(current_instance.definition_version),
                    business_type=str(current_instance.business_type),
                    business_id=str(current_instance.business_id),
                )
                notify_enabled = node_notify_enabled(current_instance.engine_snapshot, task_node_id)
                latest_pending = await task_repo.list_pending_for_node(task_node_instance_id)
                for pending in latest_pending:
                    if int(pending.id) != task_id_int and int(pending.assignee_id) == target_user_id:
                        raise WorkflowTaskActionError(
                            "目标用户在该节点已有待处理任务",
                            data=_error_data(
                                reason="transfer_target_already_assigned",
                                task_id=str(task_id_int),
                                target_user_id=str(target_user_id),
                            ),
                        )
                await self._mark_task_pending_exit(task_repo, task_id_int, status="canceled")
                new_task = await task_repo.create(
                    instance_id=instance_id,
                    node_instance_id=task_node_instance_id,
                    node_id=task_node_id,
                    node_name=task_node_name,
                    assignee_id=target_user_id,
                    assignee_name=target_name[:128],
                    status="pending",
                    deadline=deadline,
                    completed_at=None,
                )
                new_task_id = int(new_task.id)
                if notify_enabled:
                    await enqueue_task_notification(
                        session,
                        self._outbox,
                        context=event_context,
                        task_id=new_task_id,
                        node_id=task_node_id,
                        node_name=task_node_name,
                        assignee_id=target_user_id,
                    )
                await self._mark_node_active_exit(
                    node_repo,
                    int(node.id),
                    values=_values(
                        assignees=_replace_node_assignee(
                            node.assignees,
                            original_id=original_assignee_id,
                            target_id=target_user_id,
                            target_name=target_name[:128],
                        )
                    ),
                )
                updated = await instance_repo.cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status=instance_status,
                        current_node_id=current_node_id,
                        current_node_name=current_node_name,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新，转办已回滚",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id_int),
                            instance_id=str(instance_id),
                        ),
                    )
                record_key = idempotency_key if idempotency_key is not None else f"transfer-{uuid4().hex}"
                try:
                    await WfRecordRepository(session).record_transfer(
                        instance_id=instance_id,
                        task_id=task_id_int,
                        node_instance_id=task_node_instance_id,
                        node_id=task_node_id,
                        node_name=task_node_name,
                        assignee_id=operator,
                        assignee_name=original_assignee_name[:128],
                        comment=comment,
                        transfer_to_id=target_user_id,
                        transfer_to_name=target_name[:128],
                        target_task_id=new_task_id,
                        idempotency_key=record_key,
                    )
                except IntegrityError as exc:
                    raise _RecordIdempotencyCollision() from exc
        except WorkflowTaskActionError:
            raise
        await self._observe(operation="transfer_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_transfer",
            instance_id=instance_id,
            task_id=str(task_id_int),
            target_user_id=str(target_user_id),
            target_task_id=str(new_task_id),
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status=instance_status,
        )

    async def abort_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工中止异常实例写入口（统一幂等信封 + 实例级锁串行；内部调用 `_abort_instance_impl`）。"""
        actor, actor_key = self._resolve_actor(operator_id)
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("instance_id", str(instance_id))
        fingerprint_fields.set("actor_id", actor_key)
        fingerprint_fields.set("comment", comment)
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        lease = await self._begin_action_idempotency(
            operation=OP_ABORT,
            scope_kind=SCOPE_INSTANCE,
            scope_id=str(instance_id),
            actor_id=actor,
            actor_key=actor_key,
            fingerprint=fingerprint,
            raw_key=idempotency_key,
            record_action=None,
        )
        if lease.replay is not None:
            return lease.replay
        try:
            async with self._instance_lock_scope(self._instance_id_for_lock(instance_id)):
                result = await self._abort_instance_impl(
                    instance_id,
                    operator_id=operator_id,
                    comment=comment,
                )
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, result)

    async def _abort_instance_impl(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
    ) -> ProcessInstance:
        """人工中止异常实例主体：取消待办、跳过 active 节点、置 rejected 并保留节点 / 快照 / 诊断。"""
        started = time.perf_counter()
        instance_id_int = self._parse_instance_id(instance_id)
        validate_comment(comment, required=False)
        if operator_id is None:
            raise WorkflowTaskNotFoundError(
                "缺少当前操作人上下文",
                data=_error_data(reason="operator_missing", instance_id=str(instance_id_int)),
            )
        async with self._sessions() as session:
            instance = await WfInstanceRepository(session).get(instance_id_int)
            if instance is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程实例不存在",
                    data=_error_data(reason="instance_not_found", instance_id=str(instance_id_int)),
                )
            if str(instance.status) != "abnormal":
                raise WorkflowTaskActionError(
                    "流程实例当前状态不允许中止",
                    data=_error_data(reason="state_not_allowed", instance_id=str(instance_id_int)),
                )
            instance_version = int(instance.version)
            definition_key = str(instance.definition_key)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            current_node_id = str(instance.current_node_id)
        now = self._clock()
        async with self._sessions() as session, session.begin():
            instance_repo = WfInstanceRepository(session)
            task_repo = WfTaskRepository(session)
            node_repo = WfInstanceNodeRepository(session)
            pending_tasks = await task_repo.list_pending_for_instance(instance_id_int)
            for pending in pending_tasks:
                await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
            existing_nodes = await node_repo.list_for_instance(instance_id_int)
            for node in existing_nodes:
                if node.status != "active":
                    continue
                await self._mark_node_active_exit(
                    node_repo,
                    int(node.id),
                    values=_values(status="skipped", completed_at=now),
                )
            await cancel_event_waits(session, instance_id=instance_id_int, now=now)
            updated = await instance_repo.cas_update(
                instance_id_int,
                instance_version,
                _values(status="rejected", ended_at=now),
            )
            if not updated:
                raise WorkflowTaskActionError(
                    "流程实例已被并发更新，中止已回滚",
                    data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id_int)),
                )
        await self._observe(operation="abort_instance", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_abort",
            instance_id=instance_id_int,
            action="abort",
            result="rejected",
        )
        return ProcessInstance(
            process_id=str(instance_id_int),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status="rejected",
        )

    async def resume_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工恢复异常实例写入口（统一幂等信封 + 实例级锁串行；内部调用 `_resume_instance_impl`）。"""
        actor, actor_key = self._resolve_actor(operator_id)
        fingerprint_fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fingerprint_fields.set("instance_id", str(instance_id))
        fingerprint_fields.set("actor_id", actor_key)
        fingerprint_fields.set("comment", comment)
        fingerprint = compute_request_fingerprint(fingerprint_fields)
        lease = await self._begin_action_idempotency(
            operation=OP_RESUME,
            scope_kind=SCOPE_INSTANCE,
            scope_id=str(instance_id),
            actor_id=actor,
            actor_key=actor_key,
            fingerprint=fingerprint,
            raw_key=idempotency_key,
            record_action=None,
        )
        if lease.replay is not None:
            return lease.replay
        try:
            async with self._instance_lock_scope(self._instance_id_for_lock(instance_id)):
                result = await self._resume_instance_impl(
                    instance_id,
                    operator_id=operator_id,
                    comment=comment,
                )
        except BaseException:
            await self._abort_idempotency(lease)
            raise
        return await self._finish_idempotency(lease, result)

    async def _resume_instance_impl(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
    ) -> ProcessInstance:
        """人工恢复异常实例主体：快照重放 + 待办对齐 + 清诊断恢复状态（不重放最后失败动作）。"""
        started = time.perf_counter()
        instance_id_int = self._parse_instance_id(instance_id)
        validate_comment(comment, required=False)
        if operator_id is None:
            raise WorkflowTaskNotFoundError(
                "缺少当前操作人上下文",
                data=_error_data(reason="operator_missing", instance_id=str(instance_id_int)),
            )
        async with self._sessions() as session:
            instance = await WfInstanceRepository(session).get(instance_id_int)
            if instance is None:
                raise WorkflowDefinitionNotFoundError(
                    "流程实例不存在",
                    data=_error_data(reason="instance_not_found", instance_id=str(instance_id_int)),
                )
            if str(instance.status) != "abnormal":
                raise WorkflowTaskActionError(
                    "流程实例当前状态不允许恢复",
                    data=_error_data(reason="state_not_allowed", instance_id=str(instance_id_int)),
                )
            instance_version = int(instance.version)
            definition_key = str(instance.definition_key)
            definition_version = int(instance.definition_version)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            initiator_id = int(instance.initiator_id)
            snapshot_version = int(instance.snapshot_version)
            raw_snapshot = instance.engine_snapshot
        event_context = InstanceEventContext(
            instance_id=instance_id_int,
            definition_key=definition_key,
            definition_version=definition_version,
            business_type=business_type,
            business_id=business_id,
            initiator_id=initiator_id,
        )
        try:
            prepared = await self._run_resume(snapshot_version, raw_snapshot, instance_id=instance_id_int)
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            result_label = "timeout" if reason == "timeout" else "error"
            await self._observe(operation="resume_instance", result=result_label, started=started, reason=reason)
            await self._mark_abnormal(instance_id_int, instance_version, reason, exc)
            raise
        except Exception as exc:
            reason = classify_expression_error(exc) or "engine_error"
            error = WorkflowEngineError(
                "工作流引擎恢复重放异常",
                data=_error_data(reason=reason, instance_id=str(instance_id_int)),
            )
            await self._observe(operation="resume_instance", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id_int, instance_version, reason, error)
            raise error from exc
        try:
            async with self._sessions() as session:
                pending_now = await WfTaskRepository(session).list_pending_for_instance(instance_id_int)
            pending_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
            for item in pending_now:
                pending_ids.add(str(int(item.id)))
            matched_spiff_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
            for task_id_str, spiff_uuid in prepared.previous_task_index.items():
                if task_id_str in pending_ids:
                    matched_spiff_ids.add(spiff_uuid)
            new_ready = ConcurrentStableList(
                ready for ready in prepared.ready_tasks if ready.spiff_task_id not in matched_spiff_ids
            )
            resolved_assignees = await self._resolve_ready_assignees(
                ready_tasks=new_ready,
                node_configs=prepared.node_configs,
                initiator_id=initiator_id,
            )
        except AssigneeResolutionError as exc:
            reason = exc.reason
            resolution_error = WorkflowEngineError(
                "用户任务无法解析审批人",
                data=_error_data(reason=reason, instance_id=str(instance_id_int)),
            )
            await self._observe(operation="resume_instance", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id_int, instance_version, reason, resolution_error)
            raise resolution_error from exc
        now = self._clock()
        global_timeout_days = await self.resolve_global_timeout_days()
        final_node_id = ""
        final_node_name = ""
        final_status = "running"
        try:
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                pending_tasks = await task_repo.list_pending_for_instance(instance_id_int)
                existing_nodes = await node_repo.list_for_instance(instance_id_int)
                synced = await self._sync_ready_tasks(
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
                await sync_event_waits(
                    session,
                    instance_id=instance_id_int,
                    descriptors=prepared.waiting_events,
                    business_id=business_id,
                    now=now,
                )
                final_status = "finished" if prepared.completed else "running"
                final_node_id = "" if prepared.completed else synced.current_node_id
                final_node_name = "" if prepared.completed else synced.current_node_name
                prepared.snapshot.set("task_index", synced.task_index)
                updated = await instance_repo.cas_update(
                    instance_id_int,
                    instance_version,
                    _values(
                        status=final_status,
                        current_node_id=final_node_id,
                        current_node_name=final_node_name,
                        engine_snapshot=prepared.snapshot,
                        snapshot_version=SNAPSHOT_SCHEMA_VERSION,
                        ended_at=now if final_status == "finished" else None,
                        abnormal_reason=None,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新，恢复已回滚",
                        data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id_int)),
                    )
                if final_status == "finished":
                    finished_payload = build_instance_finished_payload(event_context, result=FINISHED_RESULT)
                    await self._enqueue_instance_event(
                        session,
                        INSTANCE_FINISHED_EVENT,
                        aggregate_key=str(instance_id_int),
                        payload=finished_payload,
                    )
        except WorkflowTaskActionError:
            raise
        except WorkflowEngineError as exc:
            reason = _reason_of(exc)
            await self._observe(operation="resume_instance", result="error", started=started, reason=reason)
            await self._mark_abnormal(instance_id_int, instance_version, reason, exc)
            raise
        await self._observe(operation="resume_instance", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_resume",
            instance_id=instance_id_int,
            result=final_status,
        )
        return ProcessInstance(
            process_id=str(instance_id_int),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=final_node_id,
            status=final_status,
        )

    async def _run_wait_event(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        *,
        event_type: str,
        event_name: str = "",
        node_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
        instance_id: int,
    ) -> PreparedWorkflow:
        """在线程池解码快照、投递等待事件并编码新快照（03_05）。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            event_type: 事件类型（timer / message / signal）。
            event_name: 消息 / 信号名。
            node_id: 定时等待节点标识（可空）。
            payload: 触发负载（可空）。
            instance_id: 流程实例主键（补充内置上下文）。

        Returns:
            PreparedWorkflow: 推进后的快照、就绪任务、新等待描述与命中数。
        """
        return await self._run_engine_step(
            lambda: self._event_advance(
                snapshot_version,
                raw_snapshot,
                event_type=event_type,
                event_name=event_name,
                node_id=node_id,
                payload=payload,
                instance_id=instance_id,
            ),
            instance_id=instance_id,
        )

    def _event_advance(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        *,
        event_type: str,
        event_name: str,
        node_id: str | None,
        payload: ConcurrentStableDict[str, object] | None,
        instance_id: int,
    ) -> PreparedWorkflow:
        """解码快照、投递事件并推进引擎步（同步纯计算）。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            event_type: 事件类型。
            event_name: 事件名。
            node_id: 定时等待节点标识。
            payload: 触发负载。
            instance_id: 流程实例主键。

        Returns:
            PreparedWorkflow: 推进结果（`delivered` 为实际命中任务数）。
        """
        decoded = self._codec.decode(snapshot_version, raw_snapshot)
        delivered = self._runtime.deliver_wait_event(
            decoded.workflow,
            event_type=event_type,
            event_name=event_name,
            node_id=node_id,
            payload=payload,
        )
        ready_tasks = self._runtime.ready_user_tasks(decoded.workflow)
        completed = self._runtime.is_completed(decoded.workflow)
        current_node_id = "" if completed or not ready_tasks else ready_tasks[0].node_id
        current_node_name = "" if completed or not ready_tasks else ready_tasks[0].node_name[:128]
        context = ConcurrentStableDict[str, object]()
        context.set("instance_id", str(instance_id))
        context.set("current_node_id", current_node_id)
        context.set("current_node_name", current_node_name)
        self._runtime.apply_context(decoded.workflow, context)
        snapshot = self._codec.encode(decoded.workflow, ConcurrentStableDict(), decoded.node_configs)
        waiting_events: ConcurrentStableList[WaitingEvent] = (
            self._runtime.waiting_events(decoded.workflow) if delivered > 0 else _empty_waiting_events()
        )
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=ready_tasks,
            completed=completed,
            previous_task_index=decoded.task_index,
            node_configs=decoded.node_configs,
            waiting_events=waiting_events,
            delivered=delivered,
        )

    async def _resolve_ready_assignees(
        self,
        *,
        ready_tasks: ConcurrentStableList[ReadyUserTask],
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]],
        initiator_id: int | None,
    ) -> ConcurrentStableDict[str, ConcurrentStableList[TaskAssignee]]:
        """在写事务外解析全部待新建就绪任务的审批人清单。"""
        resolved: ConcurrentStableDict[str, ConcurrentStableList[TaskAssignee]] = ConcurrentStableDict()
        for ready in ready_tasks:
            raw_config = node_configs.get(ready.node_id)
            config = node_config_from_mapping(raw_config) if raw_config is not None else NodeConfig()
            context = AssignmentContext(
                node_id=ready.node_id,
                node_name=ready.node_name,
                variables=ready.variables,
                initiator_id=initiator_id,
                config=config,
            )
            assignees = await self._assignee_resolver.resolve(context)
            normalized = _normalize_assignees(assignees)
            if not normalized:
                raise AssigneeResolutionError(
                    ASSIGNEE_REASON_MISSING,
                    f"用户任务无法解析审批人：{ready.node_id}",
                )
            resolved.set(ready.spiff_task_id, normalized)
        return resolved

    async def _run_parse(self, bpmn_xml: str) -> Any:
        """在线程池解析 BPMN 定义。

        Args:
            bpmn_xml: BPMN XML。

        Returns:
            Any: ParsedDefinition。
        """
        return await self._runner.run(
            lambda: self._runtime.parse_definition(bpmn_xml), timeout_seconds=self._timeout_seconds
        )

    async def _run_engine_step[ResultT](
        self,
        function: Callable[[], ResultT],
        *,
        instance_id: int | str,
    ) -> ResultT:
        """在线程池执行引擎步并绑定服务任务运行时上下文。

        Args:
            function: 同步纯计算工作单元（推进 / 重置 / 恢复 / 事件投递）。
            instance_id: 流程实例主键（日志 / 幂等键兜底）。

        Returns:
            ResultT: 工作单元返回值。
        """
        loop = asyncio.get_running_loop()
        resolved_instance = str(instance_id)
        tenant_id = current_tenant_id_str() or None

        def _execute() -> ResultT:
            with using_service_task_context(
                executor=self._service_tasks,
                event_loop=loop,
                instance_id=resolved_instance,
                tenant_id=tenant_id,
            ):
                return function()

        return await self._runner.run(_execute, timeout_seconds=self._timeout_seconds)

    async def _run_prepare_start(
        self,
        bpmn_xml: str,
        context: ConcurrentStableDict[str, object] | None = None,
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """在线程池创建工作流并编码初版快照。

        Args:
            bpmn_xml: BPMN XML。
            context: 初始上下文（内置上下文等，可选）。
            instance_id: 预分配流程实例主键。

        Returns:
            PreparedWorkflow: 初版快照与就绪任务。
        """
        return await self._run_engine_step(
            lambda: self._prepare_start(bpmn_xml, context),
            instance_id=instance_id,
        )

    def _prepare_start(
        self,
        bpmn_xml: str,
        context: ConcurrentStableDict[str, object] | None = None,
    ) -> PreparedWorkflow:
        """创建并推进工作流（同步纯计算）。

        Args:
            bpmn_xml: BPMN XML。
            context: 初始上下文（内置上下文等，可选）。

        Returns:
            PreparedWorkflow: 初版快照与就绪任务。
        """
        extracted_configs = extract_node_configs(bpmn_xml)
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
        for node_id, config in extracted_configs.items():
            node_configs.set(node_id, node_config_to_mapping(config))
        workflow = self._runtime.create_workflow(bpmn_xml, context=context)
        ready_tasks = self._runtime.ready_user_tasks(workflow)
        completed = self._runtime.is_completed(workflow)
        current_node_id = "" if completed or not ready_tasks else ready_tasks[0].node_id
        current_node_name = "" if completed or not ready_tasks else ready_tasks[0].node_name[:128]
        self._runtime.apply_context(
            workflow,
            ConcurrentStableDict({"current_node_id": current_node_id, "current_node_name": current_node_name}),
        )
        snapshot = self._codec.encode(workflow, ConcurrentStableDict(), node_configs)
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=ready_tasks,
            completed=completed,
            previous_task_index=ConcurrentStableDict(),
            node_configs=node_configs,
            waiting_events=self._runtime.waiting_events(workflow),
        )

    async def _run_advance(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        wf_task_id: int,
        variables: ConcurrentStableDict[str, object] | None,
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """在线程池解码快照并完成用户任务。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            wf_task_id: BMS 任务主键。
            variables: 动作携带变量。
            instance_id: 流程实例主键（补充内置上下文）。

        Returns:
            PreparedWorkflow: 推进后的快照与就绪任务。
        """
        return await self._run_engine_step(
            lambda: self._advance(snapshot_version, raw_snapshot, wf_task_id, variables, instance_id=instance_id),
            instance_id=instance_id,
        )

    def _advance(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        wf_task_id: int,
        variables: ConcurrentStableDict[str, object] | None,
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """解码快照、查找引擎任务并推进（同步纯计算）。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            wf_task_id: BMS 任务主键。
            variables: 动作携带变量。
            instance_id: 流程实例主键（补充内置上下文）。

        Returns:
            PreparedWorkflow: 推进后的快照与就绪任务。

        Raises:
            WorkflowEngineError: 任务索引缺少当前任务（快照损坏 60009）。
        """
        decoded = self._codec.decode(snapshot_version, raw_snapshot)
        spiff_task_id = decoded.task_index.get(str(wf_task_id))
        if spiff_task_id is None:
            raise WorkflowEngineError(
                "工作流快照任务索引缺少当前任务",
                data=_error_data(reason=SNAPSHOT_REASON_CORRUPT, task_id=str(wf_task_id)),
            )
        self._runtime.complete_user_task(decoded.workflow, spiff_task_id, variables)
        ready_tasks = self._runtime.ready_user_tasks(decoded.workflow)
        completed = self._runtime.is_completed(decoded.workflow)
        current_node_id = "" if completed or not ready_tasks else ready_tasks[0].node_id
        current_node_name = "" if completed or not ready_tasks else ready_tasks[0].node_name[:128]
        context = ConcurrentStableDict[str, object]()
        context.set("instance_id", str(instance_id))
        context.set("current_node_id", current_node_id)
        context.set("current_node_name", current_node_name)
        self._runtime.apply_context(decoded.workflow, context)
        snapshot = self._codec.encode(decoded.workflow, ConcurrentStableDict(), decoded.node_configs)
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=ready_tasks,
            completed=completed,
            previous_task_index=decoded.task_index,
            node_configs=decoded.node_configs,
            waiting_events=self._runtime.waiting_events(decoded.workflow),
        )

    async def _run_resume(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """在线程池解码快照并重跑确定性引擎步（异常恢复重放）。"""
        return await self._run_engine_step(
            lambda: self._resume_decode(snapshot_version, raw_snapshot, instance_id=instance_id),
            instance_id=instance_id,
        )

    def _resume_decode(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        *,
        instance_id: int,
    ) -> PreparedWorkflow:
        """解码固定版本快照、重跑引擎步并编码新快照（同步纯计算；不重放失败动作）。"""
        decoded = self._codec.decode(snapshot_version, raw_snapshot)
        outcome = self._runtime.resume_workflow(decoded.workflow, instance_id=str(instance_id))
        snapshot = self._codec.encode(decoded.workflow, ConcurrentStableDict(), decoded.node_configs)
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=outcome.ready_tasks,
            completed=outcome.completed,
            previous_task_index=decoded.task_index,
            node_configs=decoded.node_configs,
            waiting_events=self._runtime.waiting_events(decoded.workflow),
        )

    async def _sync_ready_tasks(
        self,
        *,
        session: DbSession,
        context: InstanceEventContext,
        ready_tasks: ConcurrentStableList[ReadyUserTask],
        existing_nodes: ConcurrentStableList[WfInstanceNode],
        pending_tasks: ConcurrentStableList[WfTask],
        previous_task_index: ConcurrentStableDict[str, str],
        current_task_id: int | None,
        initiator_id: int | None,
        now: datetime,
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]],
        resolved_assignees: ConcurrentStableDict[str, ConcurrentStableList[TaskAssignee]],
        global_timeout_days: int = 0,
    ) -> SyncedTasks:
        """把引擎就绪用户任务与既有任务 / 节点对齐（复用、取消、新建）。

        Args:
            session: 当前写事务会话。
            context: 实例事件上下文（事件与通知载荷来源）。
            ready_tasks: 引擎就绪用户任务。
            existing_nodes: 实例既有节点行。
            pending_tasks: 实例当前待处理任务行。
            previous_task_index: 推进前任务索引。
            current_task_id: 本次动作对应的任务主键（启动为 None）。
            initiator_id: 发起人用户标识（服务身份启动无当前用户上下文时占位审批人回落）。
            now: 当前 UTC 时间。
            node_configs: 运行态节点配置（快照 `node_configs` 原文映射）。
            resolved_assignees: 写事务外已解析的审批人（`spiff_task_id → 审批人清单`）。
            global_timeout_days: 全局待办超时阈值天数（≤0 不启用；缺省 0 兼容既有直调；节点级优先）。

        Returns:
            SyncedTasks: 新任务索引与当前节点快照。

        Raises:
            WorkflowEngineError: 审批人解析为空（60009，reason=assignee_missing）。
        """
        instance_id = context.instance_id
        node_repo = WfInstanceNodeRepository(session)
        task_repo = WfTaskRepository(session)
        candidates = ConcurrentStableList[WfTask]()
        for pending in pending_tasks:
            if current_task_id is not None and int(pending.id) == current_task_id:
                continue
            candidates.add(pending)
        pending_by_id: ConcurrentStableDict[str, WfTask] = ConcurrentStableDict()
        for pending in candidates:
            pending_by_id.set(str(int(pending.id)), pending)
        reverse_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for task_id_str, spiff_uuid in previous_task_index.items():
            if task_id_str in pending_by_id:
                reverse_index.set(spiff_uuid, task_id_str)
        existing_node_by_id: ConcurrentStableDict[int, WfInstanceNode] = ConcurrentStableDict()
        occurrences: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        max_sequence = max((int(node.sequence_no) for node in existing_nodes), default=0)
        for node in existing_nodes:
            existing_node_by_id.set(int(node.id), node)
            key = str(node.node_id)
            occurrences.set(key, max(occurrences.get(key, 0), int(node.occurrence)))
        new_index: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        kept_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
        current_node_id = ""
        current_node_name = ""
        for ready in ready_tasks:
            matched_id = reverse_index.get(ready.spiff_task_id)
            if matched_id is not None and matched_id in pending_by_id:
                new_index.set(matched_id, ready.spiff_task_id)
                kept_ids.add(matched_id)
                matched_task = cast("WfTask", pending_by_id.get(matched_id))
                matched_node = cast("WfInstanceNode", existing_node_by_id.get(int(matched_task.node_instance_id)))
                if not current_node_id:
                    current_node_id = str(matched_node.node_id)
                    current_node_name = str(matched_node.node_name)
                continue
            raw_config = node_configs.get(ready.node_id)
            config = node_config_from_mapping(raw_config) if raw_config is not None else NodeConfig()
            assignees = resolved_assignees.get(ready.spiff_task_id)
            normalized_assignees = _normalize_assignees(assignees) if assignees is not None else ConcurrentStableList()
            if not normalized_assignees:
                raise WorkflowEngineError(
                    "用户任务无法解析审批人",
                    data=_error_data(
                        reason="assignee_missing",
                        instance_id=str(instance_id),
                        spiff_task_id=ready.spiff_task_id,
                    ),
                )
            next_occurrence = occurrences.get(ready.node_id, 0) + 1
            occurrences.set(ready.node_id, next_occurrence)
            max_sequence += 1
            node_name = ready.node_name[:128]
            assignee_payload = ConcurrentStableList[object]()
            for assignee in normalized_assignees:
                item = ConcurrentStableDict[str, object]()
                item.set("user_id", assignee.user_id)
                item.set("name", assignee.name[:128])
                assignee_payload.add(item)
            node = await node_repo.create(
                instance_id=instance_id,
                node_id=ready.node_id,
                node_name=node_name,
                node_type="userTask",
                occurrence=next_occurrence,
                sequence_no=max_sequence,
                status="active",
                sign_type=config.multi_rule,
                signed_total=len(normalized_assignees),
                signed_done=0,
                assignees=assignee_payload,
                rejected_target_node_id=None,
                entered_at=now,
                completed_at=None,
            )
            node_deadline = compute_task_deadline(config, now=now, global_timeout_days=global_timeout_days)
            for assignee in normalized_assignees:
                task = await task_repo.create(
                    instance_id=instance_id,
                    node_instance_id=int(node.id),
                    node_id=ready.node_id,
                    node_name=node_name,
                    assignee_id=assignee.user_id,
                    assignee_name=assignee.name[:128],
                    status="pending",
                    deadline=node_deadline,
                    completed_at=None,
                )
                new_index.set(str(int(task.id)), ready.spiff_task_id)
                await self._enqueue_task_created(
                    session,
                    context,
                    task_id=int(task.id),
                    node_id=ready.node_id,
                    node_name=node_name,
                    approver_id=assignee.user_id,
                )
                if config.notify:
                    await enqueue_task_notification(
                        session,
                        self._outbox,
                        context=context,
                        task_id=int(task.id),
                        node_id=ready.node_id,
                        node_name=node_name,
                        assignee_id=assignee.user_id,
                    )
            if not current_node_id:
                current_node_id = str(node.node_id)
                current_node_name = str(node.node_name)
        for pending in candidates:
            pending_id = str(int(pending.id))
            if pending_id in kept_ids:
                continue
            await self._mark_task_pending_exit(task_repo, int(pending.id), status="canceled")
            node_id = int(pending.node_instance_id)
            await node_repo.update_if_active(node_id, values=_values(status="skipped", completed_at=now))
        return SyncedTasks(task_index=new_index, current_node_id=current_node_id, current_node_name=current_node_name)

    async def _mark_abnormal(
        self,
        instance_id: int,
        expected_version: int,
        reason: str,
        error: WorkflowEngineError,
    ) -> None:
        """把实例置异常（仅条件更新实例行，不写快照 / 任务 / 节点）。

        Args:
            instance_id: 实例主键。
            expected_version: 读取时乐观锁版本。
            reason: 失败原因分类。
            error: 原始引擎异常（取消息拼入 `abnormal_reason`）。

        Raises:
            WorkflowTaskActionError: 并发冲突导致异常状态未落库（60004）。
        """
        detail = error.message if error.message else str(error)
        abnormal_reason = f"{reason}: {detail}"[:512]
        now = self._clock()
        async with self._sessions() as session, session.begin():
            updated = await WfInstanceRepository(session).cas_update(
                instance_id,
                expected_version,
                _values(
                    status="abnormal",
                    abnormal_reason=abnormal_reason,
                    ended_at=now,
                ),
            )
        if not updated:
            raise WorkflowTaskActionError(
                "流程实例已被并发更新，异常状态未落库",
                data=_error_data(reason="concurrent_conflict", instance_id=str(instance_id)),
            )
        _LOGGER.warning(
            "workflow_engine_abnormal",
            instance_id=instance_id,
            reason=reason,
            error_code=WORKFLOW_ENGINE_ERROR,
        )

    async def _observe(
        self,
        *,
        operation: str,
        result: str,
        started: float,
        reason: str | None = None,
    ) -> None:
        """记录操作计数 / 耗时与快照错误指标（旁路，失败只告警）。

        Args:
            operation: 操作名（deploy / start / complete_task）。
            result: 结果（ok / error / timeout）。
            started: 开始时刻（`time.perf_counter()`）。
            reason: 失败原因分类（快照错误计数标签；None 不记）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        duration = max(time.perf_counter() - started, 0.0)
        try:
            total_labels = ConcurrentStableDict[str, str]()
            total_labels.set("operation", operation)
            total_labels.set("result", result)
            await metrics.counter(METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL, labels=total_labels)
            duration_labels = ConcurrentStableDict[str, str]()
            duration_labels.set("operation", operation)
            await metrics.histogram(METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS, value=duration, labels=duration_labels)
            if reason is not None:
                reason_labels = ConcurrentStableDict[str, str]()
                reason_labels.set("reason", reason)
                await metrics.counter(METRIC_WORKFLOW_SNAPSHOT_ERROR_TOTAL, labels=reason_labels)
        except Exception:
            _LOGGER.warning("workflow_engine_metrics_failed", operation=operation, result=result)

    @staticmethod
    def _parse_instance_id(instance_id: str) -> int:
        """解析实例主键（非法 / 非正数映射实例不存在 60001）。

        Args:
            instance_id: 实例主键字符串。

        Returns:
            int: 正整数实例主键。

        Raises:
            WorkflowDefinitionNotFoundError: 主键非法或非正整数（60001 `instance_not_found`）。
        """
        try:
            parsed = int(instance_id)
        except ValueError as exc:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data(reason="instance_not_found", instance_id=instance_id),
            ) from exc
        if parsed <= 0:
            raise WorkflowDefinitionNotFoundError(
                "流程实例不存在",
                data=_error_data(reason="instance_not_found", instance_id=instance_id),
            )
        return parsed

    @staticmethod
    def _parse_task_id(task_id: str) -> int:
        """解析任务主键（非法映射任务不存在 60003）。

        Args:
            task_id: 任务主键字符串。

        Returns:
            int: 任务主键。

        Raises:
            WorkflowTaskNotFoundError: 主键非十进制整数（60003）。
        """
        try:
            parsed = int(task_id)
        except ValueError as exc:
            raise WorkflowTaskNotFoundError(
                "审批任务标识非法",
                data=_error_data(reason="task_not_found", task_id=task_id),
            ) from exc
        return parsed

    @staticmethod
    def _validate_variables(variables: ConcurrentStableDict[str, object] | None) -> None:
        """校验流程变量可 JSON 序列化（非法映射 60004）。

        Args:
            variables: 动作携带变量（可选）。

        Raises:
            WorkflowTaskActionError: 变量不可 JSON 序列化（60004）。
        """
        if variables is None:
            return
        try:
            json.dumps(normalize_collections(variables), ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise WorkflowTaskActionError(
                "流程变量包含不可序列化值",
                data=_error_data(reason="invalid_variables"),
            ) from exc


def _stable_variables(
    variables: ConcurrentStableDict[str, object] | None,
) -> ConcurrentStableDict[str, object]:
    """把动作携带变量规整为内置容器映射（None 返回空映射）。

    Args:
        variables: 原始变量映射（可空）。

    Returns:
        ConcurrentStableDict[str, object]: 规整后的变量映射。
    """
    if variables is None:
        return ConcurrentStableDict()
    return cast("ConcurrentStableDict[str, object]", normalize_collections(variables))


def _fallback_previous_node(
    rows: ConcurrentStableList[WfInstanceNode],
    *,
    current_node_id: str,
    current_node_instance_id: int,
    walked: ConcurrentStableSet[str],
) -> str | None:
    """实例节点序列兜底解析上一人工节点（链图中当前行之前最近一个已完成节点）。

    Args:
        rows: 实例节点行（按进入顺序升序）。
        current_node_id: 当前任务节点标识（排除自身）。
        current_node_instance_id: 当前节点实例主键。
        walked: 已走过（`done`）人工节点标识集合。

    Returns:
        str | None: 上一人工节点标识；无命中返回 None。
    """
    current_seq = max(
        (int(row.sequence_no) for row in rows if int(row.id) == current_node_instance_id),
        default=0,
    )
    candidate: str | None = None
    for row in rows:
        node_id = str(row.node_id)
        if (
            int(row.sequence_no) < current_seq
            and str(row.status) == "done"
            and node_id in walked
            and node_id != current_node_id
        ):
            candidate = node_id
    return candidate


def _normalize_assignees(assignees: ConcurrentStableList[TaskAssignee]) -> ConcurrentStableList[TaskAssignee]:
    """审批人清单去重并按用户主键升序排列（同名用户去重保留首个）。

    Args:
        assignees: 原始审批人清单。

    Returns:
        ConcurrentStableList[TaskAssignee]: 去重升序清单。
    """
    by_id: ConcurrentStableDict[int, TaskAssignee] = ConcurrentStableDict()
    for assignee in assignees:
        if assignee.user_id not in by_id:
            by_id.set(assignee.user_id, assignee)
    return ConcurrentStableList(assignee for _user_id, assignee in sorted(by_id.items()))


def _replace_node_assignee(
    raw_assignees: object,
    *,
    original_id: int,
    target_id: int,
    target_name: str,
) -> ConcurrentStableList[object]:
    """更新节点审批人快照：移除原审批人、加入目标审批人并按用户主键升序去重。

    Args:
        raw_assignees: 节点行 `assignees` 原始快照列表。
        original_id: 原审批人用户标识。
        target_id: 目标审批人用户标识。
        target_name: 目标审批人展示名（已截断）。

    Returns:
        ConcurrentStableList[object]: 更新后的审批人快照列表。
    """
    entries: ConcurrentStableDict[int, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
    if isinstance(raw_assignees, list | tuple | ConcurrentStableList):
        for item in cast("list[object] | tuple[object, ...] | ConcurrentStableList[object]", raw_assignees):
            if not isinstance(item, Mapping):
                continue
            row = cast("Mapping[str, object]", item)
            raw_uid = row.get("user_id")
            try:
                user_id = int(str(raw_uid))
            except ValueError:
                continue
            if user_id <= 0 or user_id == original_id:
                continue
            name = row.get("name")
            entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            entry.set("user_id", user_id)
            entry.set("name", name if isinstance(name, str) else "")
            entries.set(user_id, entry)
    target_entry: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    target_entry.set("user_id", target_id)
    target_entry.set("name", target_name)
    entries.set(target_id, target_entry)
    return ConcurrentStableList(entry for _user_id, entry in sorted(entries.items()))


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
