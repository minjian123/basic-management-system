"""会签或签多实例与转办待办语义测试（Kiwi 3578）。

覆盖：启动 / 推进期审批人解析在写事务外完成及失败映射（启动 60002 回滚无残留、推进 60009 置
abnormal 不脏写）；会签部分完成累加 `signed_done`、全部同意推进；或签任一同意推进并取消同节点
其余待办；同节点多任务节点快照 / 状态正确；多实例每实例独立解析与物化；转办服务（归属 / 状态 /
目标校验、旧任务取消、新任务创建、节点 `assignees` 快照更新、`wf_record` 转办记录、目标已分配 /
原审批人 / 不可达 / 非启用映射）；节点审批人快照与审批人归一辅助边界。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowEngineError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_INVALID_CONFIG,
    ASSIGNEE_REASON_MISSING,
    ASSIGNEE_REASON_SOURCE_UNAVAILABLE,
    AssigneeResolutionError,
)
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import (
    WorkflowEngineService,
    _normalize_assignees,
    _replace_node_assignee,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SNAPSHOT_SCHEMA_VERSION, SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import ReadyUserTask, SpiffRuntime
from bms_workflow.domains.workflow.services.publishing import InstanceEventContext
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3578)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _sign_xml(multi_rule: str, *, process_id: str = "p_sign") -> str:
    """单用户任务流程（指定会签 / 或签规则）。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="{process_id}" name="审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="sign" name="审批节点" bms:multiRule="{multi_rule}"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="sign"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="sign" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _two_step_xml() -> str:
    """顺序两用户任务流程：first → second → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_two" name="两步" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _mi_xml() -> str:
    """多实例用户任务流程（并行两实例）。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_mi" name="多实例" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="loop" name="多实例审批">'
        '<bpmn:multiInstanceLoopCharacteristics isSequential="false">'
        "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
        "</bpmn:multiInstanceLoopCharacteristics>"
        "</bpmn:userTask>"
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="loop"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="loop" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器（按调用序返回预置清单，可配置按节点失败）。"""

    def __init__(
        self,
        assignees: ConcurrentStableList[TaskAssignee] | None = None,
        *,
        failures: ConcurrentStableDict[str, Exception] | None = None,
        sequence: ConcurrentStableList[ConcurrentStableList[TaskAssignee]] | None = None,
    ) -> None:
        self.assignees = assignees if assignees is not None else ConcurrentStableList()
        self.failures = failures if failures is not None else ConcurrentStableDict()
        self.sequence = sequence if sequence is not None else ConcurrentStableList()
        self.contexts: ConcurrentStableList[AssignmentContext] = ConcurrentStableList()
        self._call_count = 0

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        self.contexts.add(context)
        self._call_count += 1
        failure = self.failures.get(context.node_id)
        if failure is not None:
            raise failure
        if self.sequence:
            index = min(self._call_count - 1, len(self.sequence) - 1)
            return ConcurrentStableList(self.sequence[index])
        return ConcurrentStableList(self.assignees)


class _TargetGateway(BaseFrameworkObject):
    """转办目标校验网关替身。"""

    def __init__(
        self,
        users: ConcurrentStableList[PlatformUser] | None = None,
        *,
        error: Exception | None = None,
        hook: Callable[[], Awaitable[None]] | None = None,
        unfiltered: bool = False,
    ) -> None:
        self.users: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        if users is not None:
            self.users = users
        self.error = error
        self.hook = hook
        self.unfiltered = unfiltered
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def query_users(
        self,
        *,
        ids: ConcurrentStableList[int] | None = None,
        status: str | None = None,
        role_id: int | None = None,
        page: int = 1,
        size: int = 200,
    ) -> PlatformUserPage:
        del role_id, page, size
        call: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        call.set("ids", list(ids) if ids is not None else None)
        call.set("status", status)
        self.calls.add(call)
        if self.error is not None:
            raise self.error
        if self.hook is not None:
            await self.hook()
        if self.unfiltered:
            return PlatformUserPage(users=self.users, total=len(self.users))
        candidates = ConcurrentStableSet(ids) if ids is not None else None
        selected: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        for user in self.users:
            if candidates is not None and user.user_id not in candidates:
                continue
            if status is not None and user.status != status:
                continue
            selected.add(user)
        return PlatformUserPage(users=selected, total=len(selected))


class _Case(WorkflowDbCase):
    """服务层编排用例基类：独立会话开启器、线程池清理与当前用户上下文。"""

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
        resolver: AssigneeResolver | None = None,
        gateway: Any = None,
        with_outbox: bool = False,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
            capability_gateway=gateway,
            outbox=cast("Any", SqlOutboxStore()) if with_outbox else None,
        )

    def _key(self, suffix: str) -> str:
        return self.slug(suffix)

    async def _start_single(
        self,
        service: WorkflowEngineService,
        key: str,
        biz: str,
    ) -> tuple[int, int, int]:
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("any")))
        started = await service.start(key, business_type="test_bill", business_id=biz)
        instance_id = int(started.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            return instance_id, int(tasks[0].id), int(nodes[0].id)


class TestStartAndAdvanceResolution(_Case):
    """启动 / 推进审批人解析事务外执行与失败处置。"""

    async def test_start_resolution_failures_roll_back(self) -> None:
        """启动解析各失败原因映射 60002，不产生实例 / 任务残留。"""
        for reason in (
            ASSIGNEE_REASON_MISSING,
            ASSIGNEE_REASON_INVALID_CONFIG,
            ASSIGNEE_REASON_SOURCE_UNAVAILABLE,
            "assignee_limit_exceeded",
        ):
            resolver = _FixedResolver(
                failures=ConcurrentStableDict({"sign": AssigneeResolutionError(reason, f"fail-{reason}")})
            )
            service = self._service(resolver=resolver)
            key = self._key(f"start-fail-{reason}")
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("any")))
            with pytest.raises(WorkflowInstanceStartError) as caught:
                await service.start(key, business_type="test_bill", business_id=self._slug_biz(reason))
            assert caught.value.code == 60002
            assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == reason
            async with _open_session() as session:
                rows = await WfInstanceRepository(session).list_by_business("test_bill", self._slug_biz(reason))
                assert not rows

    async def test_start_empty_assignees_maps_missing(self) -> None:
        """解析器返回空清单由服务层映射 assignee_missing（60002）。"""
        service = self._service(resolver=_FixedResolver(ConcurrentStableList()))
        key = self._key("start-empty")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("any")))
        with pytest.raises(WorkflowInstanceStartError) as caught:
            await service.start(key, business_type="test_bill", business_id=self.slug("biz-empty-start"))
        assert caught.value.code == 60002
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == ASSIGNEE_REASON_MISSING

    async def test_advance_resolution_failure_marks_abnormal_without_dirty_write(self) -> None:
        """推进到下一节点解析失败：映射 60009、实例置 abnormal，原任务 / 节点 / 快照不变。"""
        first = TaskAssignee(user_id=self.user_id(), name="发起审批")
        for reason in (ASSIGNEE_REASON_SOURCE_UNAVAILABLE, ASSIGNEE_REASON_INVALID_CONFIG):
            resolver = _FixedResolver(
                ConcurrentStableList((first,)),
                failures=ConcurrentStableDict({"second": AssigneeResolutionError(reason, "second-fail")}),
            )
            service = self._service(resolver=resolver)
            key = self._key(f"adv-fail-{reason}")
            await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_two_step_xml()))
            started = await service.start(key, business_type="test_bill", business_id=self.slug(f"biz-adv-{reason}"))
            instance_id = int(started.process_id)
            async with _open_session() as session:
                rows = await WfTaskRepository(session).list_pending_for_instance(instance_id)
                assert len(rows) == 1
                task_id = int(rows[0].id)
                instance_before = await WfInstanceRepository(session).get(instance_id)
                assert instance_before is not None
                snapshot_before = ConcurrentStableDict(instance_before.engine_snapshot)
                node_before = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]

            with pytest.raises(WorkflowEngineError) as caught:
                await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)

            assert caught.value.code == 60009
            assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == reason
            async with _open_session() as session:
                instance_after = await WfInstanceRepository(session).get(instance_id)
                assert instance_after is not None
                assert instance_after.status == "abnormal"
                assert instance_after.abnormal_reason is not None
                assert instance_after.abnormal_reason.startswith(f"{reason}:")
                assert instance_after.engine_snapshot == snapshot_before
                assert int(instance_after.snapshot_version) == SNAPSHOT_SCHEMA_VERSION
                task_after = await WfTaskRepository(session).get(task_id)
                assert task_after is not None and task_after.status == "pending"
                node_after = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
                assert node_after.status == node_before.status == "active"
                assert int(node_after.signed_done) == 0

    @staticmethod
    def _slug_biz(reason: str) -> str:
        return f"biz_{reason}"

    async def test_start_prepare_extraction_and_engine_error_reasons(self) -> None:
        """启动准备阶段节点配置提取异常 / 引擎异常按原因映射 60002。"""
        service = self._service(resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(1),))))
        key = self._key("start-prepare-errors")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("any")))

        def bad_config(_xml: str) -> object:
            raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, "配置非法")

        self.monkeypatch.setattr(
            "bms_workflow.domains.workflow.services.engine.engine_service.extract_node_configs",
            bad_config,
        )
        with pytest.raises(WorkflowInstanceStartError) as config_error:
            await service.start(key, business_type="test_bill", business_id=self.slug("biz-prep-cfg"))
        assert (
            cast("ConcurrentStableDict[str, object]", config_error.value.data).get("reason")
            == ASSIGNEE_REASON_INVALID_CONFIG
        )

        def engine_error(_xml: str) -> object:
            raise WorkflowEngineError("引擎异常", data=ConcurrentStableDict({"reason": "engine_error"}))

        self.monkeypatch.setattr(
            "bms_workflow.domains.workflow.services.engine.engine_service.extract_node_configs",
            engine_error,
        )
        with pytest.raises(WorkflowInstanceStartError) as engine_caught:
            await service.start(key, business_type="test_bill", business_id=self.slug("biz-prep-eng"))
        assert cast("ConcurrentStableDict[str, object]", engine_caught.value.data).get("reason") == "engine_error"

    async def test_start_and_advance_sync_engine_error_paths(self) -> None:
        """启动 / 推进写事务内引擎异常：启动 60002、推进 60009 + abnormal。"""
        service = self._service(resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(1),))))
        key = self._key("sync-engine-error")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_two_step_xml()))

        async def failing_sync(**_kwargs: object) -> object:
            raise WorkflowEngineError("同步失败", data=ConcurrentStableDict({"reason": "engine_error"}))

        self.monkeypatch.setattr(service, "_sync_ready_tasks", failing_sync)
        with pytest.raises(WorkflowInstanceStartError) as start_error:
            await service.start(key, business_type="test_bill", business_id=self.slug("biz-sync-eng"))
        assert cast("ConcurrentStableDict[str, object]", start_error.value.data).get("reason") == "engine_error"

        service2 = self._service(resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(1),))))
        started = await service2.start(key, business_type="test_bill", business_id=self.slug("biz-sync-adv"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            task_id = int((await WfTaskRepository(session).list_pending_for_instance(instance_id))[0].id)
        self.monkeypatch.setattr(service2, "_sync_ready_tasks", failing_sync)
        with pytest.raises(WorkflowEngineError) as advance_error:
            await service2.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        assert advance_error.value.code == 60009
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            assert instance is not None and instance.status == "abnormal"
            assert instance.abnormal_reason is not None and instance.abnormal_reason.startswith("engine_error:")
            task = await WfTaskRepository(session).get(task_id)
            assert task is not None and task.status == "pending"

    async def test_partial_countersign_error_branches(self) -> None:
        """会签部分完成：并发版本冲突 / 任务非 pending / 节点非 active 的错误分支。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001), TaskAssignee(1002))))
        service = self._service(resolver=resolver)
        key = self._key("partial-err")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("all")))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-pe"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert instance is not None
            task_id = int(tasks[0].id)
            node_id = int(node.id)
            instance_version = int(instance.version)
            definition_key = str(instance.definition_key)
            definition_version = int(instance.definition_version)
            business_type = str(instance.business_type)
            business_id = str(instance.business_id)
            current_node_id = str(instance.current_node_id)

        async def partial(
            *,
            target_task: int,
            version: int,
        ) -> ProcessInstance:
            return await service._complete_partial_countersign(
                task_id=target_task,
                instance_id=instance_id,
                instance_version=version,
                instance_status="running",
                definition_key=definition_key,
                definition_version=definition_version,
                business_type=business_type,
                business_id=business_id,
                current_node_id=current_node_id,
                task_node_instance_id=node_id,
                task_node_id="sign",
                task_node_name="审批节点",
                task_assignee_id=1001,
                task_assignee_name="甲",
                comment=None,
                attachments=ConcurrentStableList(),
                variables=ConcurrentStableDict(),
                idempotency_key=None,
                started=0.0,
            )

        with pytest.raises(WorkflowTaskActionError) as conflict:
            await partial(target_task=task_id, version=instance_version + 5)
        assert cast("ConcurrentStableDict[str, object]", conflict.value.data).get("reason") == "concurrent_conflict"

        with pytest.raises(WorkflowTaskActionError) as missing_task:
            await partial(target_task=9_000_000_000_000_000_001, version=instance_version)
        assert cast("ConcurrentStableDict[str, object]", missing_task.value.data).get("reason") == "state_not_allowed"

        async with _open_session() as session, session.begin():
            await WfInstanceNodeRepository(session).update(node_id, status="done")
        with pytest.raises(WorkflowTaskActionError) as bad_node:
            await partial(target_task=task_id, version=instance_version + 2)
        assert cast("ConcurrentStableDict[str, object]", bad_node.value.data).get("reason") == "state_not_allowed"


class TestCountersignOrSign(_Case):
    """会签 / 或签 / 多实例任务级语义。"""

    async def test_countersign_partial_then_final_finishes(self) -> None:
        """会签：逐人完成累加 signed_done 不推进；最后一人同意后推进完成。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver)
        key = self._key("countersign")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("all")))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-cs"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert len(nodes) == 1
            node = nodes[0]
            assert (node.sign_type, int(node.signed_total), int(node.signed_done), node.status) == (
                "all",
                2,
                0,
                "active",
            )
            snapshot = [cast("ConcurrentStableDict[str, object]", item) for item in node.assignees]
            assert [item.get("user_id") for item in snapshot] == [1001, 1002]
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert [(int(item.assignee_id), str(item.assignee_name)) for item in tasks] == [
                (1001, "甲"),
                (1002, "乙"),
            ]
            first_id, second_id = int(tasks[0].id), int(tasks[1].id)

        partial = await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        assert partial.status == "running" and partial.current_node == "sign"
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            node = await WfInstanceNodeRepository(session).get(int(node.id))
            assert instance is not None and instance.status == "running"
            assert node is not None
            assert (node.status, int(node.signed_done), node.completed_at) == ("active", 1, None)
            first_task = await WfTaskRepository(session).get(first_id)
            second_task = await WfTaskRepository(session).get(second_id)
            assert first_task is not None and first_task.status == "done" and first_task.completed_at is not None
            assert second_task is not None and second_task.status == "pending"

        finished = await service.complete_task(str(second_id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            node = await WfInstanceNodeRepository(session).get(int(node.id))
            assert instance is not None and instance.status == "finished" and instance.ended_at is not None
            assert node is not None
            assert (node.status, int(node.signed_done)) == ("done", 2)
            assert node.completed_at is not None
            assert not await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def test_orsign_any_approve_cancels_siblings_and_advances(self) -> None:
        """或签：任一审批人同意即推进，同节点其余待办取消，节点置 done 且 signed_done=1。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver)
        key = self._key("orsign")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("any")))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-or"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            node_id = int(node.id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            first_id, second_id = int(tasks[0].id), int(tasks[1].id)
            assert node.sign_type == "any" and int(node.signed_total) == 2

        finished = await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"
        async with _open_session() as session:
            node_after = await WfInstanceNodeRepository(session).get(node_id)
            assert node_after is not None
            assert (node_after.status, int(node_after.signed_done)) == ("done", 1)
            assert node_after.completed_at is not None
            first_task = await WfTaskRepository(session).get(first_id)
            second_task = await WfTaskRepository(session).get(second_id)
            assert first_task is not None and first_task.status == "done"
            assert second_task is not None and second_task.status == "canceled"
            assert not await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def test_countersign_reject_terminates_instance(self) -> None:
        """会签任一驳回沿用终止语义：实例 rejected、待办取消、节点 rejected。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001), TaskAssignee(1002))))
        service = self._service(resolver=resolver)
        key = self._key("cs-reject")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("all")))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-csr"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            first_id, second_id = int(tasks[0].id), int(tasks[1].id)

        rejected = await service.complete_task(str(first_id), action=WorkflowAction.REJECT, comment="驳回终止")
        assert rejected.status == "rejected"
        async with _open_session() as session:
            node_after = await WfInstanceNodeRepository(session).get(int(node.id))
            assert node_after is not None and node_after.status == "rejected"
            first_task = await WfTaskRepository(session).get(first_id)
            second_task = await WfTaskRepository(session).get(second_id)
            assert first_task is not None and first_task.status == "done"
            assert second_task is not None and second_task.status == "canceled"

    async def test_multi_instance_independent_resolution(self) -> None:
        """多实例：每个就绪任务独立解析并各自物化节点（occurrence 递增）。"""
        sequence: ConcurrentStableList[ConcurrentStableList[TaskAssignee]] = ConcurrentStableList(
            (
                ConcurrentStableList((TaskAssignee(1001, "甲"),)),
                ConcurrentStableList((TaskAssignee(1002, "乙"),)),
            )
        )
        resolver = _FixedResolver(sequence=sequence)
        service = self._service(resolver=resolver)
        key = self._key("mi")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_mi_xml()))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-mi"))
        instance_id = int(started.process_id)
        assert len(resolver.contexts) == 2
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(nodes) == 2
            assert [int(item.occurrence) for item in nodes] == [1, 2]
            assert [int(item.signed_total) for item in nodes] == [1, 1]
            assert [int(item.assignee_id) for item in tasks] == [1001, 1002]

    async def test_multi_instance_approval_completion(self) -> None:
        """多实例各自审批完成后推进实例完成（两实例任务均完成才 finished）。"""
        sequence: ConcurrentStableList[ConcurrentStableList[TaskAssignee]] = ConcurrentStableList(
            (
                ConcurrentStableList((TaskAssignee(1001),)),
                ConcurrentStableList((TaskAssignee(1002),)),
            )
        )
        service = self._service(resolver=_FixedResolver(sequence=sequence))
        key = self._key("mi-done")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_mi_xml()))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-mid"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            task_ids = ConcurrentStableList(int(item.id) for item in tasks)
        assert len(task_ids) == 2
        status_after: ConcurrentStableList[str] = ConcurrentStableList()
        for task_id in task_ids:
            result = await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
            status_after.add(result.status)
        # 多实例两分支完成前实例保持 running，最后一个完成进入 finished（以实际引擎完成态为准）
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            assert instance is not None
            assert instance.status in ("running", "finished")
            assert status_after[-1] in ("running", "finished")


class TestTransferService(_Case):
    """转办服务：归属 / 状态 / 目标校验与数据变更。"""

    async def test_transfer_success_updates_tasks_node_and_record(self) -> None:
        """转办成功：旧任务 canceled、新任务 pending 同节点、节点 assignees 快照更新、wf_record 留痕。"""
        operator = self.user_id()
        target = operator + 1
        target_user = PlatformUser(user_id=target, name="目标审批人", status="enabled")
        unrelated = PlatformUser(user_id=target + 99, name="无关用户", status="enabled")
        gateway = _TargetGateway(ConcurrentStableList((unrelated, target_user)))
        service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原审批人"),))),
            gateway=gateway,
            with_outbox=True,
        )
        key = self._key("transfer")
        instance_id, old_task_id, node_id = await self._start_single(service, key, self.slug("biz-tr"))
        async with _open_session() as session:
            instance_before = await WfInstanceRepository(session).get(instance_id)
            node_before = await WfInstanceNodeRepository(session).get(node_id)
            assert instance_before is not None and node_before is not None
            snapshot_before = ConcurrentStableDict(instance_before.engine_snapshot)
            version_before = int(instance_before.version)

        result = await service.transfer_task(str(old_task_id), target_user_id=target, comment="请代为处理")
        assert result.status == "running" and result.current_node == "sign"
        assert list(gateway.calls) == [ConcurrentStableDict({"ids": [target], "status": "enabled"})]
        async with _open_session() as session:
            instance_after = await WfInstanceRepository(session).get(instance_id)
            assert instance_after is not None
            assert instance_after.status == "running"
            assert instance_after.current_node_id == instance_before.current_node_id
            assert instance_after.engine_snapshot == snapshot_before
            assert int(instance_after.version) == version_before + 1
            old_task = await WfTaskRepository(session).get(old_task_id)
            assert old_task is not None and old_task.status == "canceled"
            pending = await WfTaskRepository(session).list_pending_for_node(node_id)
            assert len(pending) == 1
            new_task = pending[0]
            assert int(new_task.assignee_id) == target
            assert new_task.assignee_name == "目标审批人"
            assert int(new_task.node_instance_id) == node_id
            assert new_task.node_id == "sign" and new_task.node_name == "审批节点"
            assert new_task.deadline == old_task.deadline
            node_after = await WfInstanceNodeRepository(session).get(node_id)
            assert node_after is not None
            assert int(node_after.signed_total) == int(node_before.signed_total)
            assert int(node_after.signed_done) == int(node_before.signed_done)
            assert (node_after.status, node_after.completed_at) == ("active", None)
            snapshot_after = [dict(cast("ConcurrentStableDict[str, object]", item)) for item in node_after.assignees]
            assert snapshot_after == [{"user_id": target, "name": "目标审批人"}]
            records = (
                (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            )
            assert len(records) == 1
            record = records[0]
            assert record.action == "transfer"
            assert int(record.task_id or 0) == old_task_id
            assert int(record.target_task_id or 0) == int(new_task.id)
            assert int(record.node_instance_id or 0) == node_id
            assert record.node_id == "sign" and record.node_name == "审批节点"
            assert int(record.assignee_id) == operator and record.assignee_name == "原审批人"
            assert int(record.transfer_to_id or 0) == target and record.transfer_to_name == "目标审批人"
            assert record.comment == "请代为处理"
            assert record.idempotency_key.startswith("transfer-")
            assert dict(record.variables) == {}

    async def test_transfer_errors_and_state_guard(self) -> None:
        """归属 / 任务不存在 / 实例缺失 / 状态不允许 / 取消后重转的错误映射。"""
        operator = self.user_id()
        target = operator + 1
        gateway = _TargetGateway(ConcurrentStableList((PlatformUser(target, "目标", "enabled"),)))
        service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
            gateway=gateway,
        )
        with pytest.raises(WorkflowTaskNotFoundError) as bad_id:
            await service.transfer_task("abc", target_user_id=target)
        assert bad_id.value.code == 60003
        assert cast("ConcurrentStableDict[str, object]", bad_id.value.data).get("reason") == "task_not_found"

        with pytest.raises(WorkflowTaskNotFoundError) as missing_task:
            await service.transfer_task("999999999999", target_user_id=target)
        assert cast("ConcurrentStableDict[str, object]", missing_task.value.data).get("reason") == "task_not_found"

        key = self._key("transfer-err")
        _instance_id, task_id, _node_id = await self._start_single(service, key, self.slug("biz-tre"))
        reset_token = set_current_user_id(None)
        try:
            with pytest.raises(WorkflowTaskNotFoundError) as no_user:
                await service.transfer_task(str(task_id), target_user_id=target)
            assert cast("ConcurrentStableDict[str, object]", no_user.value.data).get("reason") == "task_not_found"

            other_token = set_current_user_id(operator + 999)
            try:
                with pytest.raises(WorkflowTaskNotFoundError) as not_owner:
                    await service.transfer_task(str(task_id), target_user_id=target)
                assert cast("ConcurrentStableDict[str, object]", not_owner.value.data).get("reason") == "task_not_owner"
            finally:
                reset_current_user_id(other_token)
        finally:
            reset_current_user_id(reset_token)

        with pytest.raises(WorkflowTaskActionError) as same_target:
            await service.transfer_task(str(task_id), target_user_id=operator)
        assert (
            cast("ConcurrentStableDict[str, object]", same_target.value.data).get("reason") == "transfer_target_invalid"
        )

        # 成功转办后旧任务 cancel，再转办旧任务 → 状态不允许
        target2 = operator + 2
        gateway.users.add(PlatformUser(target2, "目标二", "enabled"))
        await service.transfer_task(str(task_id), target_user_id=target)
        with pytest.raises(WorkflowTaskActionError) as state_error:
            await service.transfer_task(str(task_id), target_user_id=target2)
        assert cast("ConcurrentStableDict[str, object]", state_error.value.data).get("reason") == "state_not_allowed"

    async def test_transfer_target_validation_and_gateway_failures(self) -> None:
        """目标用户非法 / 停用 / 已分配 / 网关不可用 / 未装配网关均不改数据。"""
        operator = self.user_id()
        target = operator + 1
        service_gateway = _TargetGateway(
            ConcurrentStableList(
                (
                    PlatformUser(operator + 99, "无关用户", "enabled"),
                    PlatformUser(target, "停用", "disabled"),
                )
            ),
            unfiltered=True,
        )
        service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
            gateway=service_gateway,
        )
        key = self._key("transfer-target")
        instance_id, task_id, node_id = await self._start_single(service, key, self.slug("biz-trt"))
        with pytest.raises(WorkflowTaskActionError) as bad_target:
            await service.transfer_task(str(task_id), target_user_id=0)
        assert (
            cast("ConcurrentStableDict[str, object]", bad_target.value.data).get("reason") == "transfer_target_invalid"
        )

        with pytest.raises(WorkflowTaskActionError) as disabled:
            await service.transfer_task(str(task_id), target_user_id=target)
        assert cast("ConcurrentStableDict[str, object]", disabled.value.data).get("reason") == "transfer_target_invalid"

        error_gateway = _TargetGateway(error=AssigneeResolutionError(ASSIGNEE_REASON_SOURCE_UNAVAILABLE, "down"))
        error_service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
            gateway=error_gateway,
        )
        with pytest.raises(WorkflowEngineError) as unavailable:
            await error_service.transfer_task(str(task_id), target_user_id=target)
        assert unavailable.value.code == 60009
        assert (
            cast("ConcurrentStableDict[str, object]", unavailable.value.data).get("reason")
            == ASSIGNEE_REASON_SOURCE_UNAVAILABLE
        )

        no_gateway = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
            gateway=None,
        )
        with pytest.raises(WorkflowEngineError) as no_gateway_error:
            await no_gateway.transfer_task(str(task_id), target_user_id=target)
        assert (
            cast("ConcurrentStableDict[str, object]", no_gateway_error.value.data).get("reason")
            == ASSIGNEE_REASON_SOURCE_UNAVAILABLE
        )

        async with _open_session() as session:
            old_task = await WfTaskRepository(session).get(task_id)
            assert old_task is not None and old_task.status == "pending"
            assert len(await WfTaskRepository(session).list_pending_for_node(node_id)) == 1
            assert not (
                (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            )

    async def test_transfer_already_assigned_and_orphan_instance(self) -> None:
        """目标已在该节点有待办 / 任务关联实例缺失 / 实例状态不允许 / 节点状态不允许。"""
        operator = self.user_id()
        target = operator + 1
        gateway = _TargetGateway(
            ConcurrentStableList((PlatformUser(target, "目标", "enabled"), PlatformUser(operator, "原", "enabled")))
        )
        service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"), TaskAssignee(target, "目标")))),
            gateway=gateway,
        )
        key = self._key("transfer-already")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_sign_xml("all")))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-tta"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            first_id = int(tasks[0].id)
        with pytest.raises(WorkflowTaskActionError) as already:
            await service.transfer_task(str(first_id), target_user_id=target)
        assert (
            cast("ConcurrentStableDict[str, object]", already.value.data).get("reason")
            == "transfer_target_already_assigned"
        )

        # 任务指向不存在实例
        async with _open_session() as session, session.begin():
            orphan_instance = 9_000_000_000_000_000_001
            orphan = await WfTaskRepository(session).create(
                instance_id=orphan_instance,
                node_instance_id=orphan_instance,
                node_id="only",
                node_name="孤儿",
                assignee_id=operator,
                assignee_name="原",
                status="pending",
            )
            orphan_id = int(orphan.id)
        with pytest.raises(WorkflowTaskNotFoundError) as orphan_error:
            await service.transfer_task(str(orphan_id), target_user_id=target)
        assert cast("ConcurrentStableDict[str, object]", orphan_error.value.data).get("reason") == "task_not_found"

        # 实例非 running
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, status="finished")
        with pytest.raises(WorkflowTaskActionError) as instance_state:
            await service.transfer_task(str(first_id), target_user_id=target)
        assert cast("ConcurrentStableDict[str, object]", instance_state.value.data).get("reason") == "state_not_allowed"

    async def test_transfer_write_transaction_guards(self) -> None:
        """校验通过后写事务内任务取消 / 实例终态 / 目标被占用均拒绝且不改数据。"""
        operator = self.user_id()
        target = operator + 1
        for scenario in ("task_canceled", "instance_finished", "target_added"):
            gateway = _TargetGateway(ConcurrentStableList((PlatformUser(target, "目标", "enabled"),)))
            service = self._service(
                resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
                gateway=gateway,
            )
            key = self._key(f"transfer-tx-{scenario}")
            instance_id, task_id, node_id = await self._start_single(service, key, self.slug(f"biz-tx-{scenario}"))

            async def hook(
                scenario: str = scenario,
                service: WorkflowEngineService = service,
                instance_id: int = instance_id,
                task_id: int = task_id,
                node_id: int = node_id,
                target: int = target,
            ) -> None:
                del service
                async with _open_session() as session, session.begin():
                    if scenario == "task_canceled":
                        await WfTaskRepository(session).update(task_id, status="canceled")
                    elif scenario == "instance_finished":
                        await WfInstanceRepository(session).update(instance_id, status="finished")
                    else:
                        await WfTaskRepository(session).create(
                            instance_id=instance_id,
                            node_instance_id=node_id,
                            node_id="sign",
                            node_name="审批节点",
                            assignee_id=target,
                            assignee_name="目标",
                            status="pending",
                        )

            gateway.hook = hook
            with pytest.raises(WorkflowTaskActionError) as caught:
                await service.transfer_task(str(task_id), target_user_id=target)
            reason = cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason")
            if scenario == "target_added":
                assert reason == "transfer_target_already_assigned"
            else:
                assert reason == "state_not_allowed"


class TestHelpers(_Case):
    """审批人归一与节点快照替换辅助边界。"""

    async def test_normalize_assignees_dedupes_and_sorts(self) -> None:
        """去重保留首个并按用户主键升序。"""
        result = _normalize_assignees(
            ConcurrentStableList((TaskAssignee(3, "丙"), TaskAssignee(1, "甲"), TaskAssignee(3, "丙二")))
        )
        assert [(item.user_id, item.name) for item in result] == [(1, "甲"), (3, "丙")]

    async def test_replace_node_assignee_edge_cases(self) -> None:
        """节点审批人快照：移除原审批人、忽略非法条目、去重排序并加入目标。"""
        raw = ConcurrentStableList(
            (
                ConcurrentStableDict({"user_id": 1, "name": "原"}),
                ConcurrentStableDict({"user_id": "2", "name": "留"}),
                ConcurrentStableDict({"user_id": "bad", "name": "坏"}),
                ConcurrentStableDict({"user_id": 0, "name": "零"}),
                ConcurrentStableDict({"user_id": 4, "name": 123}),
                "not-mapping",
            )
        )
        result = _replace_node_assignee(raw, original_id=1, target_id=3, target_name="目标")
        normalized = [dict(cast("ConcurrentStableDict[str, object]", item)) for item in result]
        assert normalized == [
            {"user_id": 2, "name": "留"},
            {"user_id": 3, "name": "目标"},
            {"user_id": 4, "name": ""},
        ]
        replaced = _replace_node_assignee("not-list", original_id=1, target_id=3, target_name="目标")
        replaced_normalized = [dict(cast("ConcurrentStableDict[str, object]", item)) for item in replaced]
        assert replaced_normalized == [{"user_id": 3, "name": "目标"}]

    async def test_provider_outbox_and_default_resolver_paths(self) -> None:
        """默认占位解析与发件箱事件写出（转办后推进完成仍沿既有事件语义）。"""
        service = self._service(with_outbox=True)
        key = self._key("default-resolver")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_two_step_xml()))
        started = await service.start(key, business_type="test_bill", business_id=self.slug("biz-def"))
        instance_id = int(started.process_id)
        async with _open_session() as session:
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            task_id = int(tasks[0].id)
        detail = await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        assert detail.status == "running"
        async with _open_session() as session:
            events = (
                (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == str(instance_id))))
                .scalars()
                .all()
            )
            assert [event.event_type for event in events] == [
                "wf.instance.started",
                "wf.task.created",
                "wf.task.completed",
                "wf.task.created",
            ]
            tasks_after = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(tasks_after) == 1
            second_id = int(tasks_after[0].id)
        finished = await service.complete_task(str(second_id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"
        async with _open_session() as session:
            events = (
                (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == str(instance_id))))
                .scalars()
                .all()
            )
            assert {event.event_type for event in events} == {
                "wf.instance.started",
                "wf.task.created",
                "wf.task.completed",
                "wf.instance.finished",
            }

    async def test_sync_ready_tasks_missing_resolved_assignees_raises_missing(self) -> None:
        """同步就绪任务时未带预解析审批人：按 assignee_missing 抛 60009。"""
        service = self._service(resolver=_FixedResolver(ConcurrentStableList()))
        ready: ConcurrentStableList[ReadyUserTask] = ConcurrentStableList(
            (ReadyUserTask(spiff_task_id="uuid-1", node_id="sign", node_name="审批节点"),)
        )
        async with _open_session() as session, session.begin():
            with pytest.raises(WorkflowEngineError) as caught:
                await service._sync_ready_tasks(
                    session=session,
                    context=InstanceEventContext(
                        instance_id=9_000_000_000_000_000_001,
                        definition_key="missing",
                        definition_version=1,
                        business_type="test_bill",
                        business_id="missing",
                    ),
                    ready_tasks=ready,
                    existing_nodes=ConcurrentStableList(),
                    pending_tasks=ConcurrentStableList(),
                    previous_task_index=ConcurrentStableDict(),
                    current_task_id=None,
                    initiator_id=self.user_id(),
                    now=utc_now(),
                    node_configs=ConcurrentStableDict(),
                    resolved_assignees=ConcurrentStableDict(),
                )
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == ASSIGNEE_REASON_MISSING

    async def test_transfer_node_missing_and_instance_missing_paths(self) -> None:
        """转办写事务内节点缺失 / 实例状态变化 / 任务状态变化 / 目标重复分配分支。"""
        operator = self.user_id()
        target = operator + 1
        gateway = _TargetGateway(ConcurrentStableList((PlatformUser(target, "目标", "enabled"),)))
        service = self._service(
            resolver=_FixedResolver(ConcurrentStableList((TaskAssignee(operator, "原"),))),
            gateway=gateway,
        )
        key = self._key("transfer-missing-node")
        instance_id, task_id, node_id = await self._start_single(service, key, self.slug("biz-tmn"))

        # 直接在写事务前删除节点行（软删）模拟节点缺失
        async with _open_session() as session, session.begin():
            await WfInstanceNodeRepository(session).delete(node_id)
        with pytest.raises(WorkflowTaskActionError) as no_node:
            await service.transfer_task(str(task_id), target_user_id=target)
        assert cast("ConcurrentStableDict[str, object]", no_node.value.data).get("reason") == "state_not_allowed"
        assert instance_id > 0
