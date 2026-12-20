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

import json
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import get_current_tenant, get_current_trace_id, get_current_user_id
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.core.id import id_generator
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_id_str
from bms_core.events.base import EventEnvelope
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
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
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
    classify_expression_error,
)
from bms_workflow.domains.workflow.services.expression.schema import validate_variable_values
from bms_workflow.domains.workflow.services.expression.xml_schema import extract_schema_from_xml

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

START_EVENT = "wf.instance.started"
"""实例启动事件类型（现有契约 v1.0.0）。"""

FINISHED_EVENT = "wf.instance.finished"
"""实例完成事件类型（现有契约 v1.0.0）。"""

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


@dataclass(frozen=True)
class SyncedTasks(BaseValueObject):
    """任务 / 节点物化同步结果。"""

    task_index: ConcurrentStableDict[str, str]
    """新的 `wf_task.id` → SpiffWorkflow 任务 UUID 映射。"""

    current_node_id: str
    """当前节点标识（无就绪任务为空串）。"""

    current_node_name: str
    """当前节点名称（无就绪任务为空串）。"""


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
        idem_redis_key: str | None = None
        if idempotency_key is not None and self._idempotency is not None:
            idem_redis_key = build_idempotency_key(key=idempotency_key, tenant=get_current_tenant())
            if not await self._idempotency.begin(idem_redis_key):
                cached = await self._idempotency.load(idem_redis_key)
                if cached is None:
                    raise WorkflowDuplicateSubmissionError(
                        "启动请求正在处理中，请勿重复提交",
                        data=_error_data(reason="duplicate_submission", definition_key=definition_key),
                    )
                return self._instance_from_cached(cached)
        try:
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
            if idem_redis_key is not None and self._idempotency is not None:
                try:
                    await self._idempotency.release(idem_redis_key)
                except Exception:
                    _LOGGER.warning("workflow_engine_idempotency_release_failed", reason="redis_error")
            raise
        if idem_redis_key is not None and self._idempotency is not None:
            payload = ConcurrentStableDict[str, object]()
            payload.set("process_id", instance.process_id)
            payload.set("definition_key", instance.definition_key)
            payload.set("business_type", instance.business_type)
            payload.set("business_id", instance.business_id)
            payload.set("current_node", instance.current_node)
            payload.set("status", instance.status)
            await self._idempotency.save(idem_redis_key, cast("dict[str, object]", normalize_collections(payload)))
        return instance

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
            prepared = await self._run_prepare_start(bpmn_xml, start_context)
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
                    if prepared.ready_tasks:
                        synced = await self._sync_ready_tasks(
                            session=session,
                            instance_id=new_instance_id,
                            ready_tasks=prepared.ready_tasks,
                            existing_nodes=ConcurrentStableList(),
                            pending_tasks=ConcurrentStableList(),
                            previous_task_index=ConcurrentStableDict(),
                            current_task_id=None,
                            initiator_id=resolved_initiator,
                            now=now,
                            node_configs=prepared.node_configs,
                            resolved_assignees=resolved_assignees,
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
                    await self._enqueue_instance_event(
                        session,
                        START_EVENT,
                        aggregate_key=str(new_instance_id),
                        fields={
                            "instance_id": str(new_instance_id),
                            "business_type": business_type,
                            "business_id": business_id,
                        },
                    )
                    if status == "finished":
                        await self._enqueue_instance_event(
                            session,
                            FINISHED_EVENT,
                            aggregate_key=str(new_instance_id),
                            fields={
                                "instance_id": str(new_instance_id),
                                "result": FINISHED_RESULT,
                            },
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
    def _instance_from_cached(payload: object) -> ProcessInstance:
        """幂等键首次结果载荷 → 契约投影。

        Args:
            payload: `IdempotencyStore.load` 返回的首次结果映射。

        Returns:
            ProcessInstance: 首次结果投影。
        """
        raw = cast("dict[str, object]", payload) if isinstance(payload, dict) else {}

        def _text(key: str) -> str:
            value = raw.get(key)
            return value if isinstance(value, str) else ""

        return ProcessInstance(
            process_id=_text("process_id"),
            definition_key=_text("definition_key"),
            business_type=_text("business_type"),
            business_id=_text("business_id"),
            current_node=_text("current_node"),
            status=_text("status") or "running",
        )

    async def _enqueue_instance_event(
        self,
        session: DbSession,
        event_type: str,
        *,
        aggregate_key: str,
        fields: dict[str, object],  # bare-collections:allow（内部事件负载构造，调用即规整为并发集合）
    ) -> None:
        """在业务事务内写实例事件到发件箱（未注入发件箱时跳过）。

        Args:
            session: 业务写事务会话。
            event_type: 事件类型（现有契约 `wf.instance.started` / `wf.instance.finished`）。
            aggregate_key: 聚合键（实例主键字符串）。
            fields: 事件负载字段。
        """
        if self._outbox is None:
            return
        payload = ConcurrentStableDict[str, object]()
        for key, value in fields.items():
            payload.set(key, value)
        await self._outbox.enqueue(
            session,
            EventEnvelope(
                event_type=event_type,
                payload=payload,
                tenant_id=current_tenant_id_str(),
                trace_id=get_current_trace_id(),
                aggregate_key=aggregate_key,
            ),
        )

    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
    ) -> ProcessInstance:
        """完成待办任务并推进 / 终止 / 返回实例。

        Args:
            task_id: `wf_task.id` 十进制字符串。
            action: 审批动作（五类）。
            variables: 动作携带变量（可选）。

        Returns:
            ProcessInstance: 推进后的实例投影。

        Raises:
            WorkflowTaskNotFoundError: 任务或关联实例不存在（60003）。
            WorkflowTaskActionError: 状态 / 动作不允许或并发冲突（60004）。
            WorkflowEngineError: 引擎 / 快照 / 超时异常（60009，实例置 abnormal）。
        """
        started = time.perf_counter()
        task_id_int = self._parse_task_id(task_id)
        self._validate_variables(variables)
        async with self._sessions() as session:
            task = await WfTaskRepository(session).get(task_id_int)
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
            if task.status != "pending" or instance.status != "running":
                raise WorkflowTaskActionError(
                    "任务或实例当前状态不允许该动作",
                    data=_error_data(
                        reason="state_not_allowed",
                        task_id=str(task_id_int),
                        instance_id=str(int(instance.id)),
                    ),
                )
            (
                instance_id,
                instance_version,
                instance_status,
                definition_key,
                business_type,
                business_id,
                initiator_id,
                current_node_id,
                snapshot_version,
                raw_snapshot,
            ) = (
                int(instance.id),
                int(instance.version),
                str(instance.status),
                str(instance.definition_key),
                str(instance.business_type),
                str(instance.business_id),
                int(instance.initiator_id),
                str(instance.current_node_id),
                int(instance.snapshot_version),
                instance.engine_snapshot,
            )
            task_node_instance_id = int(task.node_instance_id)
            current_node_row = await WfInstanceNodeRepository(session).get(task_node_instance_id)
            node_sign_type = str(current_node_row.sign_type) if current_node_row is not None else "any"
            partial_countersign = False
            if action == WorkflowAction.APPROVE and node_sign_type == "all":
                node_pending = await WfTaskRepository(session).list_pending_for_node(task_node_instance_id)
                partial_countersign = any(int(item.id) != task_id_int for item in node_pending)
        if action == WorkflowAction.COMMENT:
            await self._observe(operation="complete_task", result="ok", started=started)
            _LOGGER.info(
                "workflow_engine_complete",
                instance_id=instance_id,
                task_id=str(task_id_int),
                action=action.value,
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
        if action == WorkflowAction.TRANSFER:
            raise WorkflowTaskActionError(
                "转办动作暂未接入（归 03 域）",
                data=_error_data(reason="action_not_supported", task_id=str(task_id_int), action=action.value),
            )
        if action in (WorkflowAction.REJECT, WorkflowAction.WITHDRAW):
            if not is_valid_workflow_transition(instance_status, "rejected"):
                raise WorkflowTaskActionError(
                    "流程实例状态迁移不允许",
                    data=_error_data(
                        reason="state_not_allowed",
                        task_id=str(task_id_int),
                        instance_id=str(instance_id),
                    ),
                )
            now = self._clock()
            rejected = action == WorkflowAction.REJECT
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                pending_tasks = await task_repo.list_pending_for_instance(instance_id)
                existing_nodes = await node_repo.list_for_instance(instance_id)
                for pending in pending_tasks:
                    await task_repo.update(int(pending.id), status="canceled")
                for node in existing_nodes:
                    if node.status != "active":
                        continue
                    if rejected and int(node.id) == task_node_instance_id:
                        await node_repo.update(int(node.id), status="rejected", completed_at=now)
                    else:
                        await node_repo.update(int(node.id), status="skipped", completed_at=now)
                updated = await instance_repo.cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status="rejected",
                        ended_at=now,
                    ),
                )
                if not updated:
                    raise WorkflowTaskActionError(
                        "流程实例已被并发更新，终止动作已回滚",
                        data=_error_data(
                            reason="concurrent_conflict",
                            task_id=str(task_id_int),
                            instance_id=str(instance_id),
                        ),
                    )
            await self._observe(operation="complete_task", result="ok", started=started)
            _LOGGER.info(
                "workflow_engine_complete",
                instance_id=instance_id,
                task_id=str(task_id_int),
                action=action.value,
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
                business_type=business_type,
                business_id=business_id,
                current_node_id=current_node_id,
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
        try:
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                task_repo = WfTaskRepository(session)
                node_repo = WfInstanceNodeRepository(session)
                pending_tasks = await task_repo.list_pending_for_instance(instance_id)
                existing_nodes = await node_repo.list_for_instance(instance_id)
                synced = await self._sync_ready_tasks(
                    session=session,
                    instance_id=instance_id,
                    ready_tasks=prepared.ready_tasks,
                    existing_nodes=existing_nodes,
                    pending_tasks=pending_tasks,
                    previous_task_index=prepared.previous_task_index,
                    current_task_id=task_id_int,
                    initiator_id=initiator_id,
                    now=now,
                    node_configs=prepared.node_configs,
                    resolved_assignees=resolved_assignees,
                )
                node_by_id: ConcurrentStableDict[int, WfInstanceNode] = ConcurrentStableDict()
                for node in existing_nodes:
                    node_by_id.set(int(node.id), node)
                current_node = cast("WfInstanceNode", node_by_id.get(task_node_instance_id))
                await task_repo.update(task_id_int, status="done", completed_at=now)
                await node_repo.update(
                    task_node_instance_id,
                    status="done",
                    signed_done=int(current_node.signed_done) + 1,
                    completed_at=now,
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
                current_node_id = "" if prepared.completed else synced.current_node_id
                current_node_name = "" if prepared.completed else synced.current_node_name
                prepared.snapshot.set("task_index", synced.task_index)
                updated = await instance_repo.cas_update(
                    instance_id,
                    instance_version,
                    _values(
                        status=status,
                        current_node_id=current_node_id,
                        current_node_name=current_node_name,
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
                if status == "finished":
                    await self._enqueue_instance_event(
                        session,
                        FINISHED_EVENT,
                        aggregate_key=str(instance_id),
                        fields={
                            "instance_id": str(instance_id),
                            "result": FINISHED_RESULT,
                        },
                    )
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
            result=status,
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status=status,
        )

    async def _complete_partial_countersign(
        self,
        *,
        task_id: int,
        instance_id: int,
        instance_version: int,
        instance_status: str,
        definition_key: str,
        business_type: str,
        business_id: str,
        current_node_id: str,
        started: float,
    ) -> ProcessInstance:
        """会签部分完成：当前任务置已办、节点累加已签数，不推进引擎、不改实例当前节点。"""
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
                await task_repo.update(task_id, status="done", completed_at=now)
                await node_repo.update(int(node.id), signed_done=int(node.signed_done) + 1)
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
        except WorkflowTaskActionError:
            raise
        await self._observe(operation="complete_task", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_complete",
            instance_id=instance_id,
            task_id=str(task_id),
            action="approve",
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

    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
    ) -> ProcessInstance:
        """转办待办任务：校验归属与目标用户，旧任务取消、同节点新建目标任务并写转办记录。

        Args:
            task_id: `wf_task.id` 十进制字符串。
            target_user_id: 目标审批人用户标识。
            comment: 转办意见（可选）。

        Returns:
            ProcessInstance: 实例投影（不推进引擎、不改变实例状态与快照）。

        Raises:
            WorkflowTaskNotFoundError: 任务不存在或当前用户非该任务审批人（60003）。
            WorkflowTaskActionError: 状态不允许 / 目标非法 / 目标已在该节点有待办 / 并发冲突（60004）。
            WorkflowEngineError: 平台用户只读出口不可达或响应非法（60009）。
        """
        started = time.perf_counter()
        task_id_int = self._parse_task_id(task_id)
        operator = get_current_user_id()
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
                await task_repo.update(task_id_int, status="canceled")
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
                await node_repo.update(
                    int(node.id),
                    assignees=_replace_node_assignee(
                        node.assignees,
                        original_id=original_assignee_id,
                        target_id=target_user_id,
                        target_name=target_name[:128],
                    ),
                )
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
                    idempotency_key=f"transfer-{uuid4().hex}",
                )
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

    async def _run_prepare_start(
        self,
        bpmn_xml: str,
        context: ConcurrentStableDict[str, object] | None = None,
    ) -> PreparedWorkflow:
        """在线程池创建工作流并编码初版快照。

        Args:
            bpmn_xml: BPMN XML。
            context: 初始上下文（内置上下文等，可选）。

        Returns:
            PreparedWorkflow: 初版快照与就绪任务。
        """
        return await self._runner.run(
            lambda: self._prepare_start(bpmn_xml, context),
            timeout_seconds=self._timeout_seconds,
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
        return await self._runner.run(
            lambda: self._advance(snapshot_version, raw_snapshot, wf_task_id, variables, instance_id=instance_id),
            timeout_seconds=self._timeout_seconds,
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
        )

    async def _sync_ready_tasks(
        self,
        *,
        session: DbSession,
        instance_id: int,
        ready_tasks: ConcurrentStableList[ReadyUserTask],
        existing_nodes: ConcurrentStableList[WfInstanceNode],
        pending_tasks: ConcurrentStableList[WfTask],
        previous_task_index: ConcurrentStableDict[str, str],
        current_task_id: int | None,
        initiator_id: int | None,
        now: datetime,
        node_configs: ConcurrentStableDict[str, ConcurrentStableDict[str, object]],
        resolved_assignees: ConcurrentStableDict[str, ConcurrentStableList[TaskAssignee]],
    ) -> SyncedTasks:
        """把引擎就绪用户任务与既有任务 / 节点对齐（复用、取消、新建）。

        Args:
            session: 当前写事务会话。
            instance_id: 实例主键。
            ready_tasks: 引擎就绪用户任务。
            existing_nodes: 实例既有节点行。
            pending_tasks: 实例当前待处理任务行。
            previous_task_index: 推进前任务索引。
            current_task_id: 本次动作对应的任务主键（启动为 None）。
            initiator_id: 发起人用户标识（服务身份启动无当前用户上下文时占位审批人回落）。
            now: 当前 UTC 时间。
            node_configs: 运行态节点配置（快照 `node_configs` 原文映射）。
            resolved_assignees: 写事务外已解析的审批人（`spiff_task_id → 审批人清单`）。

        Returns:
            SyncedTasks: 新任务索引与当前节点快照。

        Raises:
            WorkflowEngineError: 审批人解析为空（60009，reason=assignee_missing）。
        """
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
            for assignee in normalized_assignees:
                task = await task_repo.create(
                    instance_id=instance_id,
                    node_instance_id=int(node.id),
                    node_id=ready.node_id,
                    node_name=node_name,
                    assignee_id=assignee.user_id,
                    assignee_name=assignee.name[:128],
                    status="pending",
                    deadline=None,
                    completed_at=None,
                )
                new_index.set(str(int(task.id)), ready.spiff_task_id)
            if not current_node_id:
                current_node_id = str(node.node_id)
                current_node_name = str(node.node_name)
        for pending in candidates:
            pending_id = str(int(pending.id))
            if pending_id in kept_ids:
                continue
            await task_repo.update(int(pending.id), status="canceled")
            node_id = int(pending.node_instance_id)
            await node_repo.update(node_id, status="skipped", completed_at=now)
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
