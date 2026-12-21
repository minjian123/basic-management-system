"""工作流引擎最小闭环持久化与异常处置（Kiwi 3565）。

覆盖：`deploy` 解析校验 / 幂等落库 / 并发冲突 / 超时；`start` 版本固定、重复运行拒绝、
用户上下文校验、任务 / 节点物化与无任务完成；`approve` 顺序 / 并行 / 完成条件闭环；
`reject` / `withdraw` / `comment` / `transfer` 动作语义；快照缺失 / 损坏 / 不兼容 / 索引缺失 /
超时 / 引擎异常置 `abnormal` 且不脏写；乐观锁冲突回滚；指标与日志旁路。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import time
from collections.abc import AsyncGenerator, Generator
from typing import Any, cast

import pytest
from SpiffWorkflow.util.task import TaskState

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowEngineError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import (
    METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS,
    METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL,
    METRIC_WORKFLOW_SNAPSHOT_ERROR_TOTAL,
    WorkflowEngineService,
    _reason_of,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SNAPSHOT_SCHEMA_VERSION, SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3565)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _seq_xml(name: str = "请假审批") -> str:
    """顺序两用户任务流程：first → second。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_seq" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _parallel_xml() -> str:
    """并行网关两用户任务流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_par" name="并行审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        '<bpmn:userTask id="finance" name="财务"/>'
        '<bpmn:userTask id="legal" name="法务"/>'
        '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="fork"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="fork" targetRef="finance"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="fork" targetRef="legal"/>'
        '<bpmn:sequenceFlow id="d" sourceRef="finance" targetRef="join"/>'
        '<bpmn:sequenceFlow id="e" sourceRef="legal" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f" sourceRef="join" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _three_parallel_xml() -> str:
    """并行网关三用户任务流程：用于验证剩余多个既有待办同时就绪。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_par3" name="并行审批三路" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        '<bpmn:userTask id="finance" name="财务"/>'
        '<bpmn:userTask id="legal" name="法务"/>'
        '<bpmn:userTask id="ops" name="运营"/>'
        '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="fork"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="fork" targetRef="finance"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="fork" targetRef="legal"/>'
        '<bpmn:sequenceFlow id="d" sourceRef="fork" targetRef="ops"/>'
        '<bpmn:sequenceFlow id="e" sourceRef="finance" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f" sourceRef="legal" targetRef="join"/>'
        '<bpmn:sequenceFlow id="g" sourceRef="ops" targetRef="join"/>'
        '<bpmn:sequenceFlow id="h" sourceRef="join" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _any_mi_xml() -> str:
    """或签语义多实例：任一完成条件命中后其余分支取消。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_any" name="或签" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="omi" name="或签审批">'
        '<bpmn:multiInstanceLoopCharacteristics isSequential="false">'
        "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
        "<bpmn:completionCondition>approved == True</bpmn:completionCondition>"
        "</bpmn:multiInstanceLoopCharacteristics>"
        "</bpmn:userTask>"
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="omi"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="omi" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _empty_xml() -> str:
    """无用户任务流程：启动即完成。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_empty" name="空流程" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _single_xml() -> str:
    """单用户任务流程：first → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_single" name="单节点审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="only" name="唯一审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接（与生产一样每次操作独立会话）。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


@contextlib.contextmanager
def _as_user(user_id: int | None) -> Generator[None]:
    """在当前用户上下文内执行测试步骤。"""
    token = set_current_user_id(user_id)
    try:
        yield
    finally:
        reset_current_user_id(token)


class _FixedResolver(BaseFrameworkObject):
    """测试审批人解析器：返回预置审批人清单（空清单用于模拟缺失）。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee]) -> None:
        self.assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self.assignees)


class _RecordingMetrics(BaseMetrics):
    """指标记录替身：收集计数 / 直方图调用供断言（不污染插件注册表）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        del value
        stored: ConcurrentStableDict[str, str] = ConcurrentStableDict(labels or ConcurrentStableDict())
        self.counters.add((name, stored))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        stored: ConcurrentStableDict[str, str] = ConcurrentStableDict(labels or ConcurrentStableDict())
        self.histograms.add((name, value, stored))


class _FailingMetrics(BaseMetrics):
    """指标失败替身：验证指标旁路失败不影响业务。"""

    auto_register = False
    plugin_name = "failing"

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")


class _RecordingLogger(BaseFrameworkObject):
    """结构化日志记录替身：收集 info / warning 事件与字段。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        self.events.add(("info", event, ConcurrentStableDict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        self.events.add(("warning", event, ConcurrentStableDict(fields)))


class _EngineCase(WorkflowDbCase):
    """工作流引擎服务用例基类：独立会话开启器、线程池清理与固定用户上下文。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(
        self,
        *,
        runtime: SpiffRuntime | None = None,
        codec: SnapshotCodec | None = None,
        assignee_resolver: AssigneeResolver | None = None,
        metrics: BaseMetrics | None = None,
        timeout_seconds: float = 10.0,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=runtime or SpiffRuntime(),
            codec=codec or SnapshotCodec(),
            runner=runner,
            timeout_seconds=timeout_seconds,
            assignee_resolver=assignee_resolver,
            metrics=metrics,
        )

    def _key(self, suffix: str) -> str:
        return self.slug(suffix)

    def _biz(self, suffix: str) -> str:
        return self.slug(f"biz_{suffix}")

    async def _start_running(
        self,
        service: WorkflowEngineService,
        *,
        suffix: str,
        xml: str | None = None,
    ) -> ProcessInstance:
        key = self._key(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml or _seq_xml()))
        return await service.start(key, business_type="test_bill", business_id=self._biz(suffix))

    async def _pending_tasks(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _service_error_data(self, reason: str) -> ConcurrentStableDict[str, object]:
        data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        data.set("reason", reason)
        return data

    async def _mutate_instance(self, instance_id: int, **values: object) -> None:
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, **values)

    async def _mutate_process(self, process_id: int, **values: object) -> None:
        async with _open_session() as session, session.begin():
            await WfProcessRepository(session).update(process_id, **values)


def _decoded_ready_count(row: WfInstance) -> int:
    """解码实例快照并返回当前就绪人工任务数（校验快照可恢复）。"""
    decoded = SnapshotCodec().decode(int(row.snapshot_version), row.engine_snapshot)
    return len(
        [
            task
            for task in decoded.workflow.get_tasks()
            if getattr(task.task_spec, "manual", False) and task.state == TaskState.READY
        ]
    )


class TestDeploy(_EngineCase):
    """`deploy` 解析校验与幂等落库。"""

    async def test_deploy_published_and_idempotent(self) -> None:
        """首次部署发布落库；重复部署同版本更新且保留首次发布时间；草稿行部署补发布时间。"""
        service = self._service()
        key = self._key("deploy")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))
        async with _open_session() as session:
            first = await WfProcessRepository(session).get_latest_published(key)
            assert first is not None
            first_id = int(first.id)
            first_published = first.published_at
            assert first.status == "published"
            assert first.name == "请假审批"
            assert first.definition_version == 1
            assert first_published is not None

        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml("请假审批二版")))
        async with _open_session() as session:
            second = await WfProcessRepository(session).get_latest_published(key)
            assert second is not None
            assert int(second.id) == first_id
            assert second.name == "请假审批二版"
            assert second.published_at == first_published
            second_id = int(second.id)
        await self._mutate_process(second_id, status="draft", published_at=None)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml("请假审批三版")))
        async with _open_session() as session:
            latest = await WfProcessRepository(session).get_latest_published(key)
            assert latest is not None
            assert latest.name == "请假审批三版"
            assert latest.published_at is not None

    async def test_deploy_invalid_xml_maps_60006(self) -> None:
        """非法 XML 解析失败映射 60006 且不落库。"""
        service = self._service()
        key = self._key("badxml")

        with pytest.raises(WorkflowDefinitionInvalidError) as caught:
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml="<not-bpmn"))

        assert caught.value.code == 60006
        async with _open_session() as session:
            assert await WfProcessRepository(session).get_latest_published(key) is None

    async def test_deploy_conflict_and_timeout_paths(self) -> None:
        """已存在行并发冲突映射 60006；解析超时 / 引擎异常 60009 分支覆盖。"""
        service = self._service()
        key = self._key("deploytimeout")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))

        async def conflict(*_args: object, **_kwargs: object) -> None:
            raise ConcurrentConflictError("conflict")

        self.monkeypatch.setattr(WfProcessRepository, "update", conflict)
        with pytest.raises(WorkflowDefinitionInvalidError) as conflict_error:
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))
        assert conflict_error.value.code == 60006

        timeout_data = await self._service_error_data("timeout")

        def raise_timeout(_xml: str) -> Any:
            raise WorkflowEngineError("timeout", data=timeout_data)

        self.monkeypatch.setattr(service._runtime, "parse_definition", raise_timeout)
        with pytest.raises(WorkflowEngineError) as timeout_error:
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))
        assert timeout_error.value.code == 60009

        engine_data = await self._service_error_data("engine_error")

        def raise_engine(_xml: str) -> Any:
            raise WorkflowEngineError("engine", data=engine_data)

        self.monkeypatch.setattr(service._runtime, "parse_definition", raise_engine)
        with pytest.raises(WorkflowEngineError):
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))


class TestStartAndApprove(_EngineCase):
    """`start` 物化与 `approve` 推进闭环。"""

    async def test_start_validation_and_not_found(self) -> None:
        """参数不全 / 无当前用户 / 定义不存在分别映射 60002 / 60001。"""
        service = self._service()
        with pytest.raises(WorkflowInstanceStartError) as missing_param:
            await service.start("", business_type="test_bill", business_id=self._biz("p"))
        assert missing_param.value.code == 60002

        with _as_user(None), pytest.raises(WorkflowInstanceStartError) as no_user:
            await service.start(self._key("nou"), business_type="test_bill", business_id=self._biz("u"))
        assert no_user.value.code == 60002

        with pytest.raises(WorkflowDefinitionNotFoundError) as missing_def:
            await service.start(self._key("missing"), business_type="test_bill", business_id=self._biz("m"))
        assert missing_def.value.code == 60001

    async def test_start_prepare_failure_paths(self) -> None:
        """线程池创建流程异常 / 超时 / 引擎错误均映射启动失败 60002 且无实例残留。"""
        service = self._service()
        key = self._key("prepfail")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))

        def plain_fail(_xml: str) -> Any:
            raise RuntimeError("boom")

        self.monkeypatch.setattr(service._runtime, "create_workflow", plain_fail)
        with pytest.raises(WorkflowInstanceStartError) as plain_error:
            await service.start(key, business_type="test_bill", business_id=self._biz("p1"))
        assert plain_error.value.code == 60002

        timeout_data = await self._service_error_data("timeout")

        def timeout_fail(_xml: str) -> Any:
            raise WorkflowEngineError("timeout", data=timeout_data)

        self.monkeypatch.setattr(service._runtime, "create_workflow", timeout_fail)
        with pytest.raises(WorkflowInstanceStartError) as timeout_error:
            await service.start(key, business_type="test_bill", business_id=self._biz("p2"))
        assert timeout_error.value.code == 60002

        engine_data = await self._service_error_data("engine_error")

        def engine_fail(_xml: str) -> Any:
            raise WorkflowEngineError("engine", data=engine_data)

        self.monkeypatch.setattr(service._runtime, "create_workflow", engine_fail)
        with pytest.raises(WorkflowInstanceStartError):
            await service.start(key, business_type="test_bill", business_id=self._biz("p3"))

    async def test_start_assignee_missing_rolls_back(self) -> None:
        """启动物化缺审批人：事务回滚（无实例 / 任务残留），补齐后可重新启动。"""
        resolver = _FixedResolver(ConcurrentStableList())
        service = self._service(assignee_resolver=resolver)
        key = self._key("startnoassignee")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_single_xml()))

        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key, business_type="test_bill", business_id=self._biz("startnoassignee"))
        assert caught.value.code == 60002
        data = cast("ConcurrentStableDict[str, object]", caught.value.data)
        assert data.get("reason") == "assignee_missing"

        resolver.assignees.add(TaskAssignee(user_id=self.user_id()))
        restarted = await service.start(key, business_type="test_bill", business_id=self._biz("startnoassignee"))
        assert restarted.status == "running"

    async def test_start_finished_without_user_tasks(self) -> None:
        """无用户任务流程启动即完成（无节点 / 任务行）。"""
        service = self._service()
        key = self._key("empty")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_empty_xml()))

        instance = await service.start(key, business_type="test_bill", business_id=self._biz("empty"))

        assert instance.status == "finished"
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(int(instance.process_id))
            assert row is not None
            assert row.status == "finished"
            assert row.ended_at is not None
            assert row.current_node_id == ""
            assert await WfTaskRepository(session).list_pending_for_instance(int(row.id)) == []

    async def test_start_sequential_approve_to_finished(self) -> None:
        """顺序审批：四表物化、任务索引快照、同意推进至完成并支持快照恢复。"""
        service = self._service()
        instance = await self._start_running(service, suffix="seq")
        instance_id = int(instance.process_id)
        assert instance.status == "running" and instance.current_node == "first"

        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            assert row.definition_key == self._key("seq")
            assert row.status == "running" and row.snapshot_version == SNAPSHOT_SCHEMA_VERSION
            assert row.abnormal_reason is None and row.ended_at is None
            assert row.initiator_id == self.user_id()
            assert row.idempotency_key.startswith("start-")
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert len(nodes) == 1
            node = nodes[0]
            assert (node.node_id, node.node_name, node.node_type, node.sequence_no) == (
                "first",
                "第一步",
                "userTask",
                1,
            )
            assert (node.status, node.sign_type, node.signed_total, node.signed_done) == ("active", "any", 1, 0)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 1
            first_task = tasks[0]
            first_task_id = int(first_task.id)
            assert first_task.node_instance_id == int(node.id)
            assert first_task.assignee_id == self.user_id() and first_task.status == "pending"
            assert row.engine_snapshot.get("schema_version") == SNAPSHOT_SCHEMA_VERSION
            index = cast("ConcurrentStableDict[str, str]", row.engine_snapshot.get("task_index"))
            assert str(first_task_id) in index
            assert _decoded_ready_count(row) == 1

        with pytest.raises(WorkflowInstanceStartError) as duplicate_error:
            await service.start(self._key("seq"), business_type="test_bill", business_id=self._biz("seq"))
        assert duplicate_error.value.code == 60002
        async with _open_session() as session:
            assert len(await WfTaskRepository(session).list_pending_for_instance(instance_id)) == 1

        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 100})
        progressed = await service.complete_task(str(first_task_id), action=WorkflowAction.APPROVE, variables=variables)
        assert progressed.status == "running" and progressed.current_node == "second"

        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert [(node.node_id, node.status, node.sequence_no) for node in nodes] == [
                ("first", "done", 1),
                ("second", "active", 2),
            ]
            assert nodes[0].completed_at is not None and nodes[0].signed_done == 1
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 1 and tasks[0].node_id == "second"
            second_task_id = int(tasks[0].id)
            index = cast("ConcurrentStableDict[str, str]", row.engine_snapshot.get("task_index"))
            assert str(second_task_id) in index and str(first_task_id) not in index
            assert _decoded_ready_count(row) == 1

        finished = await service.complete_task(str(second_task_id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished" and finished.current_node == ""

        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            assert row.status == "finished" and row.ended_at is not None and row.current_node_id == ""
            assert list(cast("ConcurrentStableDict[str, str]", row.engine_snapshot.get("task_index"))) == []
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert all(node.status == "done" for node in nodes)
            assert await WfTaskRepository(session).list_pending_for_instance(instance_id) == []

        with pytest.raises(WorkflowTaskActionError) as finished_error:
            await service.complete_task(str(second_task_id), action=WorkflowAction.APPROVE)
        assert finished_error.value.code == 60004

    async def test_parallel_approve_reuses_remaining_pending_task(self) -> None:
        """并行网关：同意其一后保留另一待办并复用既有节点 / 任务索引。"""
        service = self._service()
        instance = await self._start_running(service, suffix="par", xml=_parallel_xml())
        instance_id = int(instance.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 2
            by_node = {task.node_id: int(task.id) for task in tasks}
        progressed = await service.complete_task(str(by_node["finance"]), action=WorkflowAction.APPROVE)
        assert progressed.status == "running" and progressed.current_node == "legal"
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 1 and tasks[0].node_id == "legal"
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            index = cast("ConcurrentStableDict[str, str]", row.engine_snapshot.get("task_index"))
            assert str(tasks[0].id) in index and str(by_node["finance"]) not in index
        finished = await service.complete_task(str(tasks[0].id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"

    async def test_parallel_three_branches_approve_first_reuses_other_two_tasks(self) -> None:
        """并行三路：同意其一后另两路待办同时复用既有节点与任务索引。"""
        service = self._service()
        instance = await self._start_running(service, suffix="par3", xml=_three_parallel_xml())
        instance_id = int(instance.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 3
            by_node = {task.node_id: int(task.id) for task in tasks}
        progressed = await service.complete_task(str(by_node["finance"]), action=WorkflowAction.APPROVE)
        assert progressed.status == "running" and progressed.current_node in ("legal", "ops")
        async with _open_session() as session:
            remaining = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert sorted(task.node_id for task in remaining) == ["legal", "ops"]
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            index = cast("ConcurrentStableDict[str, str]", row.engine_snapshot.get("task_index"))
            assert sorted(int(task_id) for task_id in index) == sorted(int(task.id) for task in remaining)

    async def test_multi_instance_completion_condition_cancels_siblings(self) -> None:
        """或签完成条件命中：其余待办取消、节点跳过、实例完成。"""
        service = self._service()
        instance = await self._start_running(service, suffix="any", xml=_any_mi_xml())
        instance_id = int(instance.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 2
            chosen_id = int(tasks[0].id)
            other_id = int(tasks[1].id)
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"approved": True})
        finished = await service.complete_task(str(chosen_id), action=WorkflowAction.APPROVE, variables=variables)
        assert finished.status == "finished"
        async with _open_session() as session:
            assert await WfTaskRepository(session).list_pending_for_instance(instance_id) == []
            other = await WfTaskRepository(session).get(other_id)
            chosen = await WfTaskRepository(session).get(chosen_id)
            assert other is not None and other.status == "canceled"
            assert chosen is not None and chosen.status == "done"
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            statuses = sorted(node.status for node in nodes)
            assert statuses == ["done", "skipped"]


class TestActions(_EngineCase):
    """五类动作语义与状态校验。"""

    async def test_comment_transfer_invalid_action_and_variables(self) -> None:
        """评论只读、转办 / 未知动作 / 非法变量 60004、不存在任务 60003。"""
        service = self._service()
        instance = await self._start_running(service, suffix="actions", xml=_single_xml())
        instance_id = int(instance.process_id)
        tasks = await self._pending_tasks(instance_id)
        assert len(tasks) == 1
        task_id = int(tasks[0].id)
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(instance_id)
            assert before is not None
            before_version = int(before.version)

        commented = await service.complete_task(str(task_id), action=WorkflowAction.COMMENT, comment="补充说明")
        assert commented.status == "running" and commented.current_node == "only"
        async with _open_session() as session:
            after = await WfInstanceRepository(session).get(instance_id)
            tasks_after = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert after is not None and int(after.version) == before_version + 1
            assert len(tasks_after) == 1 and tasks_after[0].status == "pending"

        bad_variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"bad": object()})
        with pytest.raises(WorkflowTaskActionError) as bad_var:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, variables=bad_variables)
        assert bad_var.value.code == 60004

        with pytest.raises(WorkflowTaskActionError) as transferred:
            await service.complete_task(str(task_id), action=WorkflowAction.TRANSFER)
        assert transferred.value.code == 60004

        with pytest.raises(WorkflowTaskActionError) as unknown_action:
            await service.complete_task(str(task_id), action=cast("Any", "unknown"))
        assert unknown_action.value.code == 60004

        with pytest.raises(WorkflowTaskNotFoundError) as bad_id:
            await service.complete_task("abc", action=WorkflowAction.APPROVE)
        assert bad_id.value.code == 60003

        with pytest.raises(WorkflowTaskNotFoundError) as missing:
            await service.complete_task(str(time.time_ns()), action=WorkflowAction.APPROVE)
        assert missing.value.code == 60003

    async def test_orphan_task_instance_missing(self) -> None:
        """任务指向不存在的实例时映射任务关联实例不存在 60003。"""
        service = self._service()
        orphan_instance_id = time.time_ns()
        async with _open_session() as session, session.begin():
            task = await WfTaskRepository(session).create(
                instance_id=orphan_instance_id,
                node_instance_id=orphan_instance_id + 1,
                node_id="orphan",
                node_name="孤儿任务",
                assignee_id=self.user_id(),
                status="pending",
            )
            orphan_task_id = int(task.id)

        with pytest.raises(WorkflowTaskNotFoundError) as caught:
            await service.complete_task(str(orphan_task_id), action=WorkflowAction.APPROVE)

        assert caught.value.code == 60003

    async def test_reject_and_withdraw_semantics(self) -> None:
        """驳回置节点 rejected；撤回跳过在途节点；快照不变且终态任务不可再操作。"""
        service = self._service()
        reject_instance = await self._start_running(service, suffix="reject", xml=_single_xml())
        reject_id = int(reject_instance.process_id)
        reject_tasks = await self._pending_tasks(reject_id)
        reject_task_id = int(reject_tasks[0].id)
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(reject_id)
            assert before is not None
            before_snapshot = ConcurrentStableDict(before.engine_snapshot)
        rejected = await service.complete_task(str(reject_task_id), action=WorkflowAction.REJECT, comment="驳回终止")
        assert rejected.status == "rejected"
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(reject_id)
            assert row is not None
            assert row.status == "rejected" and row.ended_at is not None
            assert row.engine_snapshot == before_snapshot
            task = await WfTaskRepository(session).get(reject_task_id)
            assert task is not None and task.status == "done"
            nodes = await WfInstanceNodeRepository(session).list_for_instance(reject_id)
            assert [(node.status, node.completed_at is not None) for node in nodes] == [("rejected", True)]
        with pytest.raises(WorkflowTaskActionError) as rejected_again:
            await service.complete_task(str(reject_task_id), action=WorkflowAction.COMMENT, comment="再次评论")
        assert rejected_again.value.code == 60004

        withdraw_instance = await self._start_running(service, suffix="withdraw")
        withdraw_id = int(withdraw_instance.process_id)
        first_task = (await self._pending_tasks(withdraw_id))[0]
        await service.complete_task(int(first_task.id).__str__(), action=WorkflowAction.APPROVE)
        second_tasks = await self._pending_tasks(withdraw_id)
        second_task_id = int(second_tasks[0].id)
        async with _open_session() as session:
            before_withdraw = await WfInstanceRepository(session).get(withdraw_id)
            assert before_withdraw is not None
            withdraw_snapshot = ConcurrentStableDict(before_withdraw.engine_snapshot)
        withdrawn = await service.complete_task(
            str(second_task_id), action=WorkflowAction.WITHDRAW, comment="发起人撤回"
        )
        assert withdrawn.status == "rejected"
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(withdraw_id)
            assert row is not None and row.status == "rejected" and row.ended_at is not None
            assert row.engine_snapshot == withdraw_snapshot
            task = await WfTaskRepository(session).get(second_task_id)
            assert task is not None and task.status == "canceled"
            nodes = await WfInstanceNodeRepository(session).list_for_instance(withdraw_id)
            assert sorted(node.status for node in nodes) == ["done", "skipped"]
            for node in nodes:
                if node.status == "skipped":
                    assert node.completed_at is not None

    async def test_concurrent_conflict_rolls_back_approve_and_reject(self) -> None:
        """乐观锁 CAS 失败时事务整体回滚：任务 / 节点 / 实例 / 快照均保持原状。"""
        service = self._service()
        approve_instance = await self._start_running(service, suffix="casapp", xml=_single_xml())
        approve_id = int(approve_instance.process_id)
        approve_task_id = int((await self._pending_tasks(approve_id))[0].id)
        reject_instance = await self._start_running(service, suffix="casrej", xml=_single_xml())
        reject_id = int(reject_instance.process_id)
        reject_task_id = int((await self._pending_tasks(reject_id))[0].id)
        async with _open_session() as session:
            approve_before = await WfInstanceRepository(session).get(approve_id)
            reject_before = await WfInstanceRepository(session).get(reject_id)
            assert approve_before is not None and reject_before is not None
            approve_snapshot = ConcurrentStableDict(approve_before.engine_snapshot)
            reject_snapshot = ConcurrentStableDict(reject_before.engine_snapshot)

        async def cas_false(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        with pytest.raises(WorkflowTaskActionError) as approve_error:
            await service.complete_task(str(approve_task_id), action=WorkflowAction.APPROVE)
        assert approve_error.value.code == 60004
        with pytest.raises(WorkflowTaskActionError) as reject_error:
            await service.complete_task(str(reject_task_id), action=WorkflowAction.REJECT, comment="驳回终止")
        assert reject_error.value.code == 60004

        async with _open_session() as session:
            for instance_id, task_id, snapshot in (
                (approve_id, approve_task_id, approve_snapshot),
                (reject_id, reject_task_id, reject_snapshot),
            ):
                row = await WfInstanceRepository(session).get(instance_id)
                assert row is not None
                assert row.status == "running" and row.engine_snapshot == snapshot
                task = await WfTaskRepository(session).get(task_id)
                assert task is not None and task.status == "pending"
                nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
                assert all(node.status == "active" for node in nodes)


class TestSnapshotAndEngineFailures(_EngineCase):
    """快照缺失 / 损坏 / 不兼容 / 索引缺失 / 超时 / 引擎异常置 abnormal 且不脏写。"""

    async def _prepare_broken(
        self,
        *,
        suffix: str,
        change: str,
    ) -> tuple[WorkflowEngineService, int, int, ConcurrentStableDict[str, object]]:
        """建立运行中实例并制造指定快照故障，返回 (service, instance_id, task_id, snapshot副本)。"""
        service = self._service()
        instance = await self._start_running(service, suffix=suffix, xml=_single_xml())
        instance_id = int(instance.process_id)
        task_id = int((await self._pending_tasks(instance_id))[0].id)
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            before = ConcurrentStableDict(row.engine_snapshot)
        if change == "missing":
            await self._mutate_instance(instance_id, engine_snapshot=ConcurrentStableDict())
        elif change == "corrupt":
            await self._mutate_instance(instance_id, engine_snapshot="not-a-dict")
        elif change == "incompatible":
            await self._mutate_instance(instance_id, snapshot_version=SNAPSHOT_SCHEMA_VERSION + 1)
        elif change == "index":
            broken = ConcurrentStableDict(before)
            broken.set("task_index", ConcurrentStableDict())
            await self._mutate_instance(instance_id, engine_snapshot=broken)
            before = broken
        return service, instance_id, task_id, before

    async def _assert_abnormal_no_dirty(
        self,
        *,
        instance_id: int,
        task_id: int,
        reason: str,
        snapshot_before: object,
    ) -> None:
        """断言实例置 abnormal 且快照 / 任务 / 节点未被脏写。"""
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            assert row.status == "abnormal"
            assert row.abnormal_reason is not None and row.abnormal_reason.startswith(f"{reason}:")
            assert row.ended_at is not None
            assert row.engine_snapshot == snapshot_before
            task = await WfTaskRepository(session).get(task_id)
            assert task is not None and task.status == "pending" and task.completed_at is None
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert len(nodes) == 1 and nodes[0].status == "active"

    async def test_snapshot_missing_corrupt_incompatible_index(self) -> None:
        """快照缺失 / 损坏 / 不兼容 / 任务索引缺失统一 60009 并置 abnormal。"""
        cases = (
            ("missing", "missing", ConcurrentStableDict()),
            ("corrupt", "corrupt", "not-a-dict"),
            ("incompatible", "incompatible", "valid"),
            ("index", "corrupt", "valid"),
        )
        for suffix, reason, expected_snapshot in cases:
            service, instance_id, task_id, before = await self._prepare_broken(suffix=suffix, change=suffix)
            expected = before if expected_snapshot == "valid" else expected_snapshot
            with pytest.raises(WorkflowEngineError) as caught:
                await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
            assert caught.value.code == 60009
            await self._assert_abnormal_no_dirty(
                instance_id=instance_id,
                task_id=task_id,
                reason=reason,
                snapshot_before=expected,
            )

    async def test_timeout_and_engine_error_mark_abnormal(self) -> None:
        """超时 / 引擎异常 / 运行时动作异常分支：60009 置 abnormal；60004 不改状态。"""
        timeout_data = await self._service_error_data("timeout")
        timeout_service, timeout_id, timeout_task_id, timeout_before = await self._prepare_broken(
            suffix="timeout", change="none"
        )

        def raise_timeout(*_args: object, **_kwargs: object) -> None:
            raise WorkflowEngineError("timeout", data=timeout_data)

        self.monkeypatch.setattr(timeout_service._runtime, "complete_user_task", raise_timeout)
        with pytest.raises(WorkflowEngineError) as timeout_error:
            await timeout_service.complete_task(str(timeout_task_id), action=WorkflowAction.APPROVE)
        assert timeout_error.value.code == 60009
        await self._assert_abnormal_no_dirty(
            instance_id=timeout_id,
            task_id=timeout_task_id,
            reason="timeout",
            snapshot_before=timeout_before,
        )

        engine_service, engine_id, engine_task_id, engine_before = await self._prepare_broken(
            suffix="engineerr", change="none"
        )

        def raise_plain(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("engine boom")

        self.monkeypatch.setattr(engine_service._runtime, "complete_user_task", raise_plain)
        with pytest.raises(WorkflowEngineError) as engine_error:
            await engine_service.complete_task(str(engine_task_id), action=WorkflowAction.APPROVE)
        assert engine_error.value.code == 60009
        await self._assert_abnormal_no_dirty(
            instance_id=engine_id,
            task_id=engine_task_id,
            reason="engine_error",
            snapshot_before=engine_before,
        )

        action_service, action_id, action_task_id, action_before = await self._prepare_broken(
            suffix="actionerr", change="none"
        )
        action_data = await self._service_error_data("state_changed")

        def raise_action(*_args: object, **_kwargs: object) -> None:
            raise WorkflowTaskActionError("engine task not ready", data=action_data)

        self.monkeypatch.setattr(action_service._runtime, "complete_user_task", raise_action)
        with pytest.raises(WorkflowTaskActionError) as action_error:
            await action_service.complete_task(str(action_task_id), action=WorkflowAction.APPROVE)
        assert action_error.value.code == 60004
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(action_id)
            assert row is not None and row.status == "running" and row.engine_snapshot == action_before
            task = await WfTaskRepository(session).get(action_task_id)
            assert task is not None and task.status == "pending"

    async def test_assignee_missing_during_approve_rolls_back_and_abnormal(self) -> None:
        """推进物化新任务缺审批人：写事务回滚、实例置 abnormal、旧任务与快照不变。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(user_id=self.user_id()),)))
        service = self._service(assignee_resolver=resolver)
        key = self._key("noassignee")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_seq_xml()))
        instance = await service.start(key, business_type="test_bill", business_id=self._biz("noassignee"))
        instance_id = int(instance.process_id)
        first_task = (await self._pending_tasks(instance_id))[0]
        first_task_id = int(first_task.id)
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            before = ConcurrentStableDict(row.engine_snapshot)
            nodes_before = len(await WfInstanceNodeRepository(session).list_for_instance(instance_id))

        resolver.assignees.clear()
        with pytest.raises(WorkflowEngineError) as caught:
            await service.complete_task(str(first_task_id), action=WorkflowAction.APPROVE)

        assert caught.value.code == 60009
        data = cast("ConcurrentStableDict[str, object]", caught.value.data)
        assert data.get("reason") == "assignee_missing"
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            assert row.status == "abnormal"
            assert row.abnormal_reason is not None and row.abnormal_reason.startswith("assignee_missing:")
            assert row.engine_snapshot == before
            task = await WfTaskRepository(session).get(first_task_id)
            assert task is not None and task.status == "pending"
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert len(nodes) == nodes_before and nodes[0].status == "active"

    async def test_mark_abnormal_conflict_raises_60004(self) -> None:
        """异常落库时乐观锁冲突：不覆盖他人写，映射 60004。"""
        service = self._service()
        instance = await self._start_running(service, suffix="abncas", xml=_single_xml())
        instance_id = int(instance.process_id)
        task_id = int((await self._pending_tasks(instance_id))[0].id)
        engine_data = await self._service_error_data("engine_error")

        def raise_plain(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("boom") from WorkflowEngineError("wrapped", data=engine_data)

        async def cas_false(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(service._runtime, "complete_user_task", raise_plain)
        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        with pytest.raises(WorkflowTaskActionError) as caught:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        assert caught.value.code == 60004
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None and row.status == "running"
            task = await WfTaskRepository(session).get(task_id)
            assert task is not None and task.status == "pending"


class TestMultiAssigneeMetricsAndHelpers(_EngineCase):
    """多审批人物化、指标旁路与私有辅助分支。"""

    async def test_multi_assignee_materialization(self) -> None:
        """解析返回多审批人：同一节点实例生成多条待办且 signed_total 为人数。"""
        first = TaskAssignee(user_id=self.user_id(), name="审批甲")
        second = TaskAssignee(user_id=self.user_id() + 1, name="审批乙")
        resolver = _FixedResolver(ConcurrentStableList((first, second)))
        service = self._service(assignee_resolver=resolver)
        key = self._key("multiassignee")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_single_xml()))
        instance = await service.start(key, business_type="test_bill", business_id=self._biz("multiassignee"))
        instance_id = int(instance.process_id)
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert len(nodes) == 1
            assert nodes[0].signed_total == 2
            assert len(nodes[0].assignees) == 2
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks) == 2
            assert {task.assignee_id for task in tasks} == {self.user_id(), self.user_id() + 1}
            assert {task.node_instance_id for task in tasks} == {int(nodes[0].id)}

    async def test_metrics_success_error_timeout_and_failure_isolation(self) -> None:
        """指标记录 ok / snapshot 错误 / 超时标签；指标异常旁路不影响业务；日志事件落盘。"""
        metrics = _RecordingMetrics()
        service = self._service(metrics=metrics)
        key = self._key("metrics")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_single_xml()))
        assert any(
            name == METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL and labels.get("operation") == "deploy"
            for name, labels in metrics.counters.to_list()
        )
        assert any(
            name == METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS for name, _value, _labels in metrics.histograms.to_list()
        )

        instance = await service.start(key, business_type="test_bill", business_id=self._biz("metrics"))
        instance_id = int(instance.process_id)
        task_id = int((await self._pending_tasks(instance_id))[0].id)
        await self._mutate_instance(instance_id, engine_snapshot=ConcurrentStableDict())
        with pytest.raises(WorkflowEngineError):
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        assert any(
            name == METRIC_WORKFLOW_SNAPSHOT_ERROR_TOTAL and labels.get("reason") == "missing"
            for name, labels in metrics.counters.to_list()
        )

        timeout_service = self._service(metrics=metrics)
        timeout_instance = await timeout_service.start(
            key, business_type="test_bill", business_id=self._biz("metrics_timeout")
        )
        timeout_task_id = int((await self._pending_tasks(int(timeout_instance.process_id)))[0].id)
        timeout_data = await self._service_error_data("timeout")

        def raise_timeout(*_args: object, **_kwargs: object) -> None:
            raise WorkflowEngineError("timeout", data=timeout_data)

        self.monkeypatch.setattr(timeout_service._runtime, "complete_user_task", raise_timeout)
        with pytest.raises(WorkflowEngineError):
            await timeout_service.complete_task(str(timeout_task_id), action=WorkflowAction.APPROVE)
        assert any(
            name == METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL
            and labels.get("operation") == "complete_task"
            and labels.get("result") == "timeout"
            for name, labels in metrics.counters.to_list()
        )

        failing = self._service(metrics=_FailingMetrics())
        failing_key = self._key("metricsfail")
        await failing.deploy(ProcessDefinition(definition_key=failing_key, bpmn_xml=_single_xml()))
        async with _open_session() as session:
            assert await WfProcessRepository(session).get_latest_published(failing_key) is not None

    async def test_structured_logs_recorded(self) -> None:
        """部署 / 启动 / 推进 / 异常记录结构化日志事件与标识字段。"""
        from bms_workflow.domains.workflow.services.engine import engine_service as service_module

        logger = _RecordingLogger()
        self.monkeypatch.setattr(service_module, "_LOGGER", logger)
        service = self._service()
        key = self._key("logs")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_single_xml()))
        instance = await service.start(key, business_type="test_bill", business_id=self._biz("logs"))
        task_id = int((await self._pending_tasks(int(instance.process_id)))[0].id)
        await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        events = [(level, event) for level, event, _fields in logger.events.to_list()]
        assert ("info", "workflow_engine_deploy") in events
        assert ("info", "workflow_engine_start") in events
        assert ("info", "workflow_engine_complete") in events
        deploy_fields = [
            fields for _level, event, fields in logger.events.to_list() if event == "workflow_engine_deploy"
        ]
        assert deploy_fields[0].get("definition_key") == key

    async def test_private_reason_helper_fallbacks(self) -> None:
        """异常原因提取兜底分支：非映射 data / 非字符串 reason 回落 engine_error。"""
        no_data = WorkflowEngineError("x")
        bad_reason_data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        bad_reason_data.set("reason", 123)
        bad_reason = WorkflowEngineError("x", data=bad_reason_data)

        assert _reason_of(no_data) == "engine_error"
        assert _reason_of(bad_reason) == "engine_error"
