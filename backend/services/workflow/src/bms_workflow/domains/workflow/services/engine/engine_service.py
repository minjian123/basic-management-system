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
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import get_current_user_id
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics
from bms_core.models.base import utc_now
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import (
    WORKFLOW_ENGINE_ERROR,
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowEngineError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.instance import WfInstanceNode
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    CurrentUserAssigneeResolver,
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
    if isinstance(raw_data, ConcurrentStableDict):
        data = cast("ConcurrentStableDict[str, object]", raw_data)
        raw = data.get("reason")
        if isinstance(raw, str):
            return raw
    return "engine_error"


def _error_data(*, reason: str, **extra: object) -> ConcurrentStableDict[str, object]:
    """构造异常随附数据（原因 + 标识）。

    Args:
        reason: 原因分类。
        **extra: 额外标识字段。

    Returns:
        ConcurrentStableDict[str, object]: 数据映射。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    for key, value in extra.items():
        data.set(key, value)
    return data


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
        metrics: BaseMetrics | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        """初始化编排服务。

        Args:
            sessions: 会话开启器（每次短读 / 写事务新建会话）。
            runtime: SpiffWorkflow 同步适配内核。
            codec: 版本化快照编解码器。
            runner: 专用线程池执行器。
            timeout_seconds: 单次引擎操作超时（秒）。
            assignee_resolver: 审批人解析器（缺省当前用户占位实现）。
            metrics: 指标出口（可选；None 不记录）。
            clock: UTC 时钟（测试可注入固定时间）。
        """
        self._sessions = sessions
        self._runtime = runtime
        self._codec = codec
        self._runner = runner
        self._timeout_seconds = timeout_seconds
        self._assignee_resolver: AssigneeResolver = (
            assignee_resolver if assignee_resolver is not None else CurrentUserAssigneeResolver()
        )
        self._metrics = metrics
        self._clock = clock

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
    ) -> ProcessInstance:
        """启动流程实例（最小闭环四表物化 + 初版快照）。

        Args:
            definition_key: 流程标识。
            business_type: 业务类型。
            business_id: 业务单据标识。

        Returns:
            ProcessInstance: 新实例契约投影。

        Raises:
            WorkflowInstanceStartError: 启动失败（60002）。
            WorkflowDefinitionNotFoundError: 定义不存在或未发布（60001）。
        """
        started = time.perf_counter()
        if not definition_key or not business_type or not business_id:
            raise WorkflowInstanceStartError(
                "启动流程实例的参数不完整",
                data=_error_data(reason="invalid_param", definition_key=definition_key),
            )
        initiator_id = get_current_user_id()
        if initiator_id is None:
            raise WorkflowInstanceStartError(
                "缺少当前用户上下文，无法启动流程实例",
                data=_error_data(reason="initiator_missing", definition_key=definition_key),
            )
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
        start_context: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        start_context.set("business_type", business_type)
        start_context.set("business_id", business_id)
        start_context.set("initiator_id", str(initiator_id))
        start_context.set("initiator_name", "")
        start_context.set("definition_key", definition_key)
        start_context.set("definition_version", definition_version)
        try:
            prepared = await self._run_prepare_start(bpmn_xml, start_context)
        except Exception as exc:
            reason = (
                _reason_of(exc)
                if isinstance(exc, WorkflowEngineError)
                else classify_expression_error(exc) or "engine_error"
            )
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
        now = self._clock()
        status = "running" if prepared.ready_tasks else "finished"
        try:
            async with self._sessions() as session, session.begin():
                instance_repo = WfInstanceRepository(session)
                if await instance_repo.exists_running_business(business_type, business_id):
                    raise WorkflowInstanceStartError(
                        "同一业务单据已有运行中流程实例",
                        data=_error_data(
                            reason="duplicate_running",
                            definition_key=definition_key,
                            business_type=business_type,
                            business_id=business_id,
                        ),
                    )
                instance = await instance_repo.create(
                    process_id=process_row_id,
                    definition_key=definition_key,
                    definition_version=definition_version,
                    business_type=business_type,
                    business_id=business_id,
                    initiator_id=initiator_id,
                    initiator_name="",
                    current_node_id="",
                    current_node_name="",
                    status=status,
                    snapshot_version=SNAPSHOT_SCHEMA_VERSION,
                    engine_snapshot=prepared.snapshot,
                    abnormal_reason=None,
                    idempotency_key=f"start-{time.time_ns()}",
                    started_at=now,
                    ended_at=now if status == "finished" else None,
                )
                instance_id = int(instance.id)
                current_node_id = ""
                current_node_name = ""
                if prepared.ready_tasks:
                    synced = await self._sync_ready_tasks(
                        session=session,
                        instance_id=instance_id,
                        ready_tasks=prepared.ready_tasks,
                        existing_nodes=ConcurrentStableList(),
                        pending_tasks=ConcurrentStableList(),
                        previous_task_index=ConcurrentStableDict(),
                        current_task_id=None,
                        now=now,
                    )
                    final_snapshot = ConcurrentStableDict(prepared.snapshot)
                    final_snapshot.set("task_index", synced.task_index)
                    current_node_id = synced.current_node_id
                    current_node_name = synced.current_node_name
                    await instance_repo.update(
                        instance_id,
                        current_node_id=current_node_id,
                        current_node_name=current_node_name,
                        engine_snapshot=final_snapshot,
                    )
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
        await self._observe(operation="start", result="ok", started=started)
        _LOGGER.info(
            "workflow_engine_start",
            definition_key=definition_key,
            instance_id=instance_id,
            process_id=process_row_id,
            definition_version=definition_version,
            status=status,
        )
        return ProcessInstance(
            process_id=str(instance_id),
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            current_node=current_node_id,
            status=status,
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
                str(instance.current_node_id),
                int(instance.snapshot_version),
                instance.engine_snapshot,
            )
            task_node_instance_id = int(task.node_instance_id)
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
        try:
            prepared = await self._run_advance(snapshot_version, raw_snapshot, task_id_int, variables)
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
                    now=now,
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
        workflow = self._runtime.create_workflow(bpmn_xml, context=context)
        snapshot = self._codec.encode(workflow, ConcurrentStableDict())
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=self._runtime.ready_user_tasks(workflow),
            completed=self._runtime.is_completed(workflow),
            previous_task_index=ConcurrentStableDict(),
        )

    async def _run_advance(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        wf_task_id: int,
        variables: ConcurrentStableDict[str, object] | None,
    ) -> PreparedWorkflow:
        """在线程池解码快照并完成用户任务。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            wf_task_id: BMS 任务主键。
            variables: 动作携带变量。

        Returns:
            PreparedWorkflow: 推进后的快照与就绪任务。
        """
        return await self._runner.run(
            lambda: self._advance(snapshot_version, raw_snapshot, wf_task_id, variables),
            timeout_seconds=self._timeout_seconds,
        )

    def _advance(
        self,
        snapshot_version: int,
        raw_snapshot: ConcurrentStableDict[str, object],
        wf_task_id: int,
        variables: ConcurrentStableDict[str, object] | None,
    ) -> PreparedWorkflow:
        """解码快照、查找引擎任务并推进（同步纯计算）。

        Args:
            snapshot_version: 列快照版本。
            raw_snapshot: 快照 JSON 映射。
            wf_task_id: BMS 任务主键。
            variables: 动作携带变量。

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
        snapshot = self._codec.encode(decoded.workflow, ConcurrentStableDict())
        return PreparedWorkflow(
            snapshot=snapshot,
            ready_tasks=self._runtime.ready_user_tasks(decoded.workflow),
            completed=self._runtime.is_completed(decoded.workflow),
            previous_task_index=decoded.task_index,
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
        now: datetime,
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
            now: 当前 UTC 时间。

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
            assignees = self._assignee_resolver.resolve(
                AssignmentContext(node_id=ready.node_id, node_name=ready.node_name)
            )
            if not assignees:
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
            for assignee in assignees:
                item = ConcurrentStableDict[str, object]()
                item.set("user_id", assignee.user_id)
                item.set("name", assignee.name)
                assignee_payload.add(item)
            node = await node_repo.create(
                instance_id=instance_id,
                node_id=ready.node_id,
                node_name=node_name,
                node_type="userTask",
                occurrence=next_occurrence,
                sequence_no=max_sequence,
                status="active",
                sign_type="any",
                signed_total=len(assignees),
                signed_done=0,
                assignees=assignee_payload,
                rejected_target_node_id=None,
                entered_at=now,
                completed_at=None,
            )
            for assignee in assignees:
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
