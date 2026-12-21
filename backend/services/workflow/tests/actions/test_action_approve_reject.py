"""审批动作同意驳回评论与记录事件语义测试（Kiwi 3581）。

覆盖：同意（会签部分 / 全员 / 或签）记录与 `wf.task.completed` 事件、动作变量与附件；
驳回三种去向（上一节点图回溯 / 指定已走过节点 / 终止 / 无上一节点回落终止）、引擎级回退与
重新物化后可继续推进；评论仅写记录；归属 / 状态 / 参数错误码（60003 / 60004 / 60005 / 10001）；
回退与同步异常置 `abnormal` 不脏写；乐观锁冲突回滚；可选幂等键重复与唯一约束冲突；转办可选
操作人与幂等键。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.assignee.errors import ASSIGNEE_REASON_MISSING, AssigneeResolutionError
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3581)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _seq_xml(name: str = "两步审批") -> str:
    """顺序两用户任务流程：first → second → end。"""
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


def _seq3_xml() -> str:
    """顺序三用户任务流程：n1 → n2 → n3 → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_seq3" name="三步审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="n1" name="第一步"/>'
        '<bpmn:userTask id="n2" name="第二步"/>'
        '<bpmn:userTask id="n3" name="第三步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="n1"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="n1" targetRef="n2"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="n2" targetRef="n3"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="n3" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _parallel3_xml() -> str:
    """并行网关三用户任务流程：fork → (a1, b1, c1) → join → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_par3" name="并行审批三路" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        '<bpmn:userTask id="a1" name="甲分支"/>'
        '<bpmn:userTask id="b1" name="乙分支"/>'
        '<bpmn:userTask id="c1" name="丙分支"/>'
        '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fork"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="fork" targetRef="a1"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="fork" targetRef="b1"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="fork" targetRef="c1"/>'
        '<bpmn:sequenceFlow id="f5" sourceRef="a1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f6" sourceRef="b1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f7" sourceRef="c1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f8" sourceRef="join" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _parallel_xml() -> str:
    """并行网关两用户任务流程：fork → (a1, b1) → join → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_par" name="并行审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        '<bpmn:userTask id="a1" name="甲分支"/>'
        '<bpmn:userTask id="b1" name="乙分支"/>'
        '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="fork"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="fork" targetRef="a1"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="fork" targetRef="b1"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="a1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f5" sourceRef="b1" targetRef="join"/>'
        '<bpmn:sequenceFlow id="f6" sourceRef="join" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _single_xml() -> str:
    """单用户任务流程：only → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_single" name="单节点审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="only" name="唯一审批"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _sign_xml(rule: str) -> str:
    """单用户任务会签 / 或签流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_sign" name="会签审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="sign" name="审批节点" bms:multiRule="{rule}"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="sign"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="sign" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器（可切换按节点失败）。"""

    def __init__(
        self,
        assignees: ConcurrentStableList[TaskAssignee] | None = None,
        *,
        fail_node: str | None = None,
    ) -> None:
        self.assignees = assignees if assignees is not None else ConcurrentStableList()
        self.fail_node = fail_node
        self.contexts: ConcurrentStableList[AssignmentContext] = ConcurrentStableList()

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        self.contexts.add(context)
        if self.fail_node is not None and context.node_id == self.fail_node:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, f"无法解析：{context.node_id}")
        return ConcurrentStableList(self.assignees)


class _UserGateway(BaseFrameworkObject):
    """平台用户查询替身（转办目标校验）。"""

    def __init__(self, users: ConcurrentStableList[PlatformUser]) -> None:
        self.users = users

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
        selected: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        for user in self.users:
            if ids is not None and user.user_id not in ids:
                continue
            if status is not None and user.status != status:
                continue
            selected.add(user)
        return PlatformUserPage(users=selected, total=len(selected))


class _Case(WorkflowDbCase):
    """审批动作服务用例基类：独立会话开启器、线程池清理与当前用户上下文。"""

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
        with_outbox: bool = True,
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

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self._key(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str) -> int:
        started = await service.start(key, business_type="test_bill", business_id=self.slug(suffix))
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _records(self, instance_id: int) -> ConcurrentStableList[WfRecord]:
        async with _open_session() as session:
            rows = (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            return ConcurrentStableList(rows)

    async def _events(self, instance_id: int) -> ConcurrentStableList[SysOutbox]:
        async with _open_session() as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.aggregate_key == str(instance_id))
                        .order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _instance(self, instance_id: int) -> Any:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)


class TestApproveAndComment(_Case):
    """同意（会签 / 或签）与评论动作语义。"""

    async def test_approve_countersign_partial_and_final_records_events(self) -> None:
        """会签部分同意不推进且写记录与 task.completed；最后一人推进完成并写 finished。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver)
        key = await self._deploy(service, "cs-ok", _sign_xml("all"))
        instance_id = await self._start(service, key, "biz-cs-ok")
        tasks = await self._pending(instance_id)
        first_id, second_id = int(tasks[0].id), int(tasks[1].id)
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict[str, object]({"file_id": "f1", "name": "说明附件"}),)
        )
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"ok": True})
        partial = await service.complete_task(
            str(first_id),
            action=WorkflowAction.APPROVE,
            operator_id=1001,
            comment="同意",
            attachments=attachments,
            variables=variables,
        )
        assert partial.status == "running" and partial.current_node == "sign"
        async with _open_session() as session:
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert (node.status, int(node.signed_done), int(node.signed_total)) == ("active", 1, 2)
            task_first = await WfTaskRepository(session).get(first_id)
            task_second = await WfTaskRepository(session).get(second_id)
            assert task_first is not None and task_first.status == "done"
            assert task_second is not None and task_second.status == "pending"
        records = await self._records(instance_id)
        assert len(records) == 1
        record = records[0]
        assert (record.action, record.comment, record.node_id, record.node_name) == (
            "approve",
            "同意",
            "sign",
            "审批节点",
        )
        assert (int(record.assignee_id), str(record.assignee_name)) == (1001, "甲")
        assert int(record.task_id or 0) == first_id
        assert [dict(item) for item in record.attachments] == [{"file_id": "f1", "name": "说明附件"}]
        assert dict(record.variables) == {"ok": True}
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.created",
            "wf.task.completed",
        ]
        completed_payload = dict(events[3].payload)
        assert completed_payload["instance_id"] == str(instance_id)
        assert completed_payload["task_id"] == str(first_id)
        assert completed_payload["approver"] == "1001"
        assert completed_payload["action"] == "approve"
        assert completed_payload["node_id"] == "sign" and completed_payload["node_name"] == "审批节点"
        assert completed_payload["comment"] == "同意"

        finished = await service.complete_task(str(second_id), action=WorkflowAction.APPROVE, operator_id=1002)
        assert finished.status == "finished"
        async with _open_session() as session:
            node_after = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert (node_after.status, int(node_after.signed_done)) == ("done", 2)
        records = await self._records(instance_id)
        assert len(records) == 2 and records[1].comment is None
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.created",
            "wf.task.completed",
            "wf.task.completed",
            "wf.instance.finished",
        ]

    async def test_approve_any_sign_preserves_comment_attachments(self) -> None:
        """或签任一同意推进并取消同节点其余待办；意见原文不裁剪、附件完整落记录。"""
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver)
        key = await self._deploy(service, "any-ok", _sign_xml("any"))
        instance_id = await self._start(service, key, "biz-any-ok")
        tasks = await self._pending(instance_id)
        first_id, second_id = int(tasks[0].id), int(tasks[1].id)
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict(
                    {"file_id": "f2", "name": "带地址附件", "url": "https://files.local/f2", "size": 12}
                ),
            )
        )
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 2})
        finished = await service.complete_task(
            str(first_id),
            action=WorkflowAction.APPROVE,
            comment="  保留 空格  ",
            attachments=attachments,
            variables=variables,
        )
        assert finished.status == "finished"
        async with _open_session() as session:
            peer = await WfTaskRepository(session).get(second_id)
            assert peer is not None and peer.status == "canceled"
        record = (await self._records(instance_id))[0]
        assert record.comment == "  保留 空格  "
        assert [dict(item) for item in record.attachments] == [
            {"file_id": "f2", "name": "带地址附件", "url": "https://files.local/f2", "size": 12}
        ]
        assert dict(record.variables) == {"amount": 2}

    async def test_comment_records_only_and_validates_parameters(self) -> None:
        """评论仅写记录不改状态；意见必填 / 超长 / 非驳回带驳回去向 / 归属 / 状态错误码。"""
        service = self._service()
        key = await self._deploy(service, "comment", _single_xml())
        instance_id = await self._start(service, key, "biz-comment")
        task_id = int((await self._pending(instance_id))[0].id)
        before = await self._instance(instance_id)
        assert before is not None
        before_version = int(before.version)

        commented = await service.complete_task(
            str(task_id),
            action=WorkflowAction.COMMENT,
            operator_id=self.user_id(),
            comment="  批注原文  ",
            variables=ConcurrentStableDict({"note": "v"}),
        )
        assert commented.status == "running" and commented.current_node == "only"
        after = await self._instance(instance_id)
        assert after is not None and int(after.version) == before_version + 1
        assert after.status == "running"
        tasks = await self._pending(instance_id)
        assert len(tasks) == 1 and tasks[0].status == "pending"
        records = await self._records(instance_id)
        assert len(records) == 1
        record = records[0]
        assert (record.action, record.comment, record.node_id, record.target_node_id) == (
            "comment",
            "  批注原文  ",
            "only",
            None,
        )
        assert dict(record.variables) == {"note": "v"}
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == ["wf.instance.started", "wf.task.created"]

        with pytest.raises(ParamError) as missing_comment:
            await service.complete_task(str(task_id), action=WorkflowAction.COMMENT)
        assert missing_comment.value.code == 10001
        assert cast("dict[str, object]", missing_comment.value.data).get("reason") == "comment_required"
        with pytest.raises(ParamError) as blank_comment:
            await service.complete_task(str(task_id), action=WorkflowAction.COMMENT, comment="   ")
        assert cast("dict[str, object]", blank_comment.value.data).get("reason") == "comment_required"
        with pytest.raises(ParamError) as long_comment:
            await service.complete_task(str(task_id), action=WorkflowAction.COMMENT, comment="字" * 4001)
        assert cast("dict[str, object]", long_comment.value.data).get("reason") == "comment_too_long"
        with pytest.raises(ParamError) as reject_extra:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, reject_mode="previous")
        assert cast("dict[str, object]", reject_extra.value.data).get("reason") == "reject_mode_invalid"
        with pytest.raises(ParamError) as target_extra:
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, target_node_id="x")
        assert cast("dict[str, object]", target_extra.value.data).get("reason") == "target_unexpected"
        with pytest.raises(WorkflowTaskNotFoundError) as not_owner:
            await service.complete_task(str(task_id), action=WorkflowAction.COMMENT, operator_id=999999, comment="越权")
        assert not_owner.value.code == 60003
        assert cast("dict[str, object]", not_owner.value.data).get("reason") == "task_not_owner"

        await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        with pytest.raises(WorkflowTaskActionError) as state_error:
            await service.complete_task(str(task_id), action=WorkflowAction.COMMENT, comment="已结束")
        assert state_error.value.code == 60004
        assert cast("dict[str, object]", state_error.value.data).get("reason") == "state_not_allowed"


class TestReject(_Case):
    """驳回三种去向、引擎回退、记录与事件。"""

    async def test_reject_previous_returns_and_reapproves(self) -> None:
        """默认 previous 退回第一节点：引擎重置、节点驳回与目标、新 occurrence、可继续同意推进。"""
        service = self._service()
        key = await self._deploy(service, "rej-prev", _seq_xml())
        instance_id = await self._start(service, key, "biz-rej-prev")
        first_id = int((await self._pending(instance_id))[0].id)
        await service.complete_task(str(first_id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        second_id = int((await self._pending(instance_id))[0].id)
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"need": "材料"})
        rejected = await service.complete_task(
            str(second_id),
            action=WorkflowAction.REJECT,
            comment="请补充材料",
            variables=variables,
            operator_id=self.user_id(),
        )
        assert rejected.status == "running" and rejected.current_node == "first"
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            assert instance is not None
            assert (instance.status, str(instance.current_node_id), str(instance.current_node_name)) == (
                "running",
                "first",
                "第一步",
            )
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            first_rows = [node for node in nodes if node.node_id == "first"]
            second_rows = [node for node in nodes if node.node_id == "second"]
            assert [(int(node.occurrence), node.status) for node in first_rows] == [(1, "done"), (2, "active")]
            assert len(second_rows) == 1
            assert (second_rows[0].status, second_rows[0].rejected_target_node_id) == ("rejected", "first")
            second_task = await WfTaskRepository(session).get(second_id)
            assert second_task is not None and second_task.status == "done"
            new_pending = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            assert len(new_pending) == 1 and new_pending[0].node_id == "first"
            new_pending_id = int(new_pending[0].id)
        records = await self._records(instance_id)
        reject_record = records[-1]
        assert (reject_record.action, reject_record.target_node_id, reject_record.comment) == (
            "reject",
            "first",
            "请补充材料",
        )
        assert dict(reject_record.variables) == {"need": "材料"}
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.completed",
            "wf.task.created",
            "wf.task.completed",
            "wf.task.created",
        ]

        progressed = await service.complete_task(str(new_pending_id), action=WorkflowAction.APPROVE)
        assert progressed.status == "running" and progressed.current_node == "second"
        next_pending = await self._pending(instance_id)
        assert len(next_pending) == 1 and next_pending[0].node_id == "second"
        finished = await service.complete_task(str(int(next_pending[0].id)), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"

    async def test_reject_specified_node_and_parameter_validation(self) -> None:
        """reject_mode=node 退回指定已走过节点；目标非法 / 参数组合错误映射 60004 / 10001。"""
        service = self._service()
        key = await self._deploy(service, "rej-node", _seq3_xml())
        instance_id = await self._start(service, key, "biz-rej-node")
        for _step in range(2):
            task_id = int((await self._pending(instance_id))[0].id)
            await service.complete_task(str(task_id), action=WorkflowAction.APPROVE)
        third_id = int((await self._pending(instance_id))[0].id)
        returned = await service.complete_task(
            str(third_id),
            action=WorkflowAction.REJECT,
            reject_mode="node",
            target_node_id="n1",
            comment="退回第一步",
        )
        assert returned.status == "running" and returned.current_node == "n1"
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            latest: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
            for node in nodes:
                latest.set(str(node.node_id), node)
            assert str(cast("Any", latest.get("n1")).status) == "active"
            assert str(cast("Any", latest.get("n3")).status) == "rejected"
            assert str(cast("Any", latest.get("n3")).rejected_target_node_id) == "n1"
        events = await self._events(instance_id)
        assert "wf.instance.rejected" not in [event.event_type for event in events]

        instance2 = await self._start(service, key, "biz-rej-node-2")
        await service.complete_task(str(int((await self._pending(instance2))[0].id)), action=WorkflowAction.APPROVE)
        second_task = int((await self._pending(instance2))[0].id)
        for bad_target in ("n2", "missing", "n3"):
            with pytest.raises(WorkflowTaskActionError) as bad:
                await service.complete_task(
                    str(second_task),
                    action=WorkflowAction.REJECT,
                    reject_mode="node",
                    target_node_id=bad_target,
                    comment="非法目标",
                )
            assert bad.value.code == 60004
            assert cast("dict[str, object]", bad.value.data).get("reason") == "reject_target_invalid"
        with pytest.raises(ParamError) as target_required:
            await service.complete_task(
                str(second_task), action=WorkflowAction.REJECT, reject_mode="node", comment="缺目标"
            )
        assert cast("dict[str, object]", target_required.value.data).get("reason") == "target_required"
        with pytest.raises(ParamError) as target_unexpected:
            await service.complete_task(
                str(second_task),
                action=WorkflowAction.REJECT,
                reject_mode="previous",
                target_node_id="n1",
                comment="多余目标",
            )
        assert cast("dict[str, object]", target_unexpected.value.data).get("reason") == "target_unexpected"
        with pytest.raises(ParamError) as terminate_target:
            await service.complete_task(
                str(second_task),
                action=WorkflowAction.REJECT,
                reject_mode="terminate",
                target_node_id="n1",
                comment="终止带目标",
            )
        assert cast("dict[str, object]", terminate_target.value.data).get("reason") == "target_unexpected"
        with pytest.raises(ParamError) as mode_invalid:
            await service.complete_task(
                str(second_task), action=WorkflowAction.REJECT, reject_mode="bad", comment="非法模式"
            )
        assert cast("dict[str, object]", mode_invalid.value.data).get("reason") == "reject_mode_invalid"
        with pytest.raises(ParamError) as comment_required:
            await service.complete_task(str(second_task), action=WorkflowAction.REJECT)
        assert cast("dict[str, object]", comment_required.value.data).get("reason") == "comment_required"
        with pytest.raises(ParamError) as blank_comment:
            await service.complete_task(str(second_task), action=WorkflowAction.REJECT, comment="  ")
        assert cast("dict[str, object]", blank_comment.value.data).get("reason") == "comment_required"
        with pytest.raises(ParamError) as long_comment:
            await service.complete_task(str(second_task), action=WorkflowAction.REJECT, comment="驳回" * 2001)
        assert cast("dict[str, object]", long_comment.value.data).get("reason") == "comment_too_long"

    async def test_reject_terminate_no_previous_explicit_and_parallel_skip(self) -> None:
        """无上一节点回落终止；显式 terminate；并行 active 节点其余置 skipped。"""
        service = self._service()
        single_key = await self._deploy(service, "rej-single", _single_xml())
        single_id = await self._start(service, single_key, "biz-rej-single")
        single_task = int((await self._pending(single_id))[0].id)
        single_rejected = await service.complete_task(str(single_task), action=WorkflowAction.REJECT, comment="终止")
        assert single_rejected.status == "rejected" and single_rejected.current_node == "only"
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(single_id)
            node = (await WfInstanceNodeRepository(session).list_for_instance(single_id))[0]
            task = await WfTaskRepository(session).get(single_task)
            assert instance is not None and instance.status == "rejected" and instance.ended_at is not None
            assert (node.status, node.rejected_target_node_id) == ("rejected", None)
            assert task is not None and task.status == "done"
        record = (await self._records(single_id))[-1]
        assert (record.action, record.target_node_id) == ("reject", None)
        events = await self._events(single_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.task.completed",
            "wf.instance.rejected",
        ]
        rejected_payload = dict(events[3].payload)
        assert rejected_payload["instance_id"] == str(single_id)
        assert rejected_payload["node_id"] == "only"
        assert rejected_payload["comment"] == "终止"
        assert rejected_payload["task_id"] == str(single_task)
        assert rejected_payload["action"] == "reject" and rejected_payload["approver"] == str(self.user_id())

        seq_key = await self._deploy(service, "rej-term", _seq_xml())
        seq_id = await self._start(service, seq_key, "biz-rej-term")
        first_id = int((await self._pending(seq_id))[0].id)
        await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        second_id = int((await self._pending(seq_id))[0].id)
        terminated = await service.complete_task(
            str(second_id),
            action=WorkflowAction.REJECT,
            reject_mode="terminate",
            comment="不同意终止",
        )
        assert terminated.status == "rejected"
        async with _open_session() as session:
            rows = await WfInstanceNodeRepository(session).list_for_instance(seq_id)
            assert [(row.node_id, row.status) for row in rows] == [("first", "done"), ("second", "rejected")]

        par_key = await self._deploy(service, "rej-par", _parallel_xml())
        par_id = await self._start(service, par_key, "biz-rej-par")
        par_tasks = await self._pending(par_id)
        assert len(par_tasks) == 2
        chosen_id = int(par_tasks[0].id)
        other_id = int(par_tasks[1].id)
        chosen_node = str(par_tasks[0].node_id)
        other_node = str(par_tasks[1].node_id)
        par_rejected = await service.complete_task(str(chosen_id), action=WorkflowAction.REJECT, comment="终止")
        assert par_rejected.status == "rejected"
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(par_id)
            by_node = {str(node.node_id): node for node in nodes}
            assert by_node[chosen_node].status == "rejected"
            assert by_node[other_node].status == "skipped"
            other_task = await WfTaskRepository(session).get(other_id)
            assert other_task is not None and other_task.status == "canceled"

    async def test_reject_parallel_falls_back_to_sequence(self) -> None:
        """并行分支图回溯无命中时回落实例序列最近已完成节点；其余 active 节点置 skipped。"""
        service = self._service()
        key = await self._deploy(service, "rej-fallback", _parallel3_xml())
        instance_id = await self._start(service, key, "biz-rej-fallback")
        tasks = await self._pending(instance_id)
        assert len(tasks) == 3
        by_node = {str(task.node_id): int(task.id) for task in tasks}
        await service.complete_task(str(by_node["a1"]), action=WorkflowAction.APPROVE)
        remaining = await self._pending(instance_id)
        b1_task = next(int(task.id) for task in remaining if str(task.node_id) == "b1")
        returned = await service.complete_task(str(b1_task), action=WorkflowAction.REJECT, comment="退回甲分支")
        assert returned.status == "running" and returned.current_node == "a1"
        record = (await self._records(instance_id))[-1]
        assert (record.action, record.target_node_id) == ("reject", "a1")
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            latest: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
            for node in nodes:
                latest.set(str(node.node_id), node)
            assert str(cast("Any", latest.get("a1")).status) == "active"
            assert str(cast("Any", latest.get("b1")).status) == "rejected"
            assert str(cast("Any", latest.get("b1")).rejected_target_node_id) == "a1"
            assert str(cast("Any", latest.get("c1")).status) == "skipped"
        pending = await self._pending(instance_id)
        assert [str(task.node_id) for task in pending] == ["a1"]

    async def test_reject_errors_owner_state_missing_definition(self) -> None:
        """归属 60003、状态 60004、固定版本定义缺失 60001。"""
        service = self._service()
        key = await self._deploy(service, "rej-err", _seq_xml())
        instance_id = await self._start(service, key, "biz-rej-err")
        first_id = int((await self._pending(instance_id))[0].id)
        with pytest.raises(WorkflowTaskNotFoundError) as not_owner:
            await service.complete_task(str(first_id), action=WorkflowAction.REJECT, comment="越权", operator_id=999999)
        assert not_owner.value.code == 60003
        assert cast("dict[str, object]", not_owner.value.data).get("reason") == "task_not_owner"

        await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        second_id = int((await self._pending(instance_id))[0].id)

        async def no_process(_repo: object, _process_id: int) -> object:
            return None

        self.monkeypatch.setattr(WfProcessRepository, "get", no_process)
        with pytest.raises(WorkflowDefinitionNotFoundError) as missing_definition:
            await service.complete_task(str(second_id), action=WorkflowAction.REJECT, comment="退回")
        assert missing_definition.value.code == 60001
        assert cast("dict[str, object]", missing_definition.value.data).get("reason") == "definition_not_found"
        self.monkeypatch.undo()

        second_node_id = int((await self._pending(instance_id))[0].node_instance_id)
        async with _open_session() as session, session.begin():
            await WfInstanceNodeRepository(session).update(second_node_id, status="done")
        with pytest.raises(WorkflowTaskActionError) as bad_node:
            await service.complete_task(str(second_id), action=WorkflowAction.REJECT, comment="节点异常")
        assert bad_node.value.code == 60004
        assert cast("dict[str, object]", bad_node.value.data).get("reason") == "state_not_allowed"

        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, status="abnormal")
        with pytest.raises(WorkflowTaskActionError) as bad_instance:
            await service.complete_task(str(second_id), action=WorkflowAction.REJECT, comment="实例异常")
        assert bad_instance.value.code == 60004

    async def test_reject_reset_failures_and_conflict(self) -> None:
        """引擎重置超时 / 通用异常 / 审批人解析失败 / 同步失败置 abnormal；非法目标不置异常；CAS 冲突回滚。"""
        service = self._service()
        key = await self._deploy(service, "rej-rst", _seq_xml())

        async def setup_second(suffix: str) -> tuple[int, int]:
            instance_id = await self._start(service, key, suffix)
            first_id = int((await self._pending(instance_id))[0].id)
            await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
            return instance_id, int((await self._pending(instance_id))[0].id)

        timeout_id, timeout_task = await setup_second("biz-rst-timeout")

        def raise_timeout(_self: object, _wf: object, _target: str, _vars: object = None) -> None:
            raise WorkflowEngineError("超时", data=ConcurrentStableDict({"reason": "timeout"}))

        self.monkeypatch.setattr(SpiffRuntime, "reset_to_user_task", raise_timeout)
        with pytest.raises(WorkflowEngineError) as timeout_error:
            await service.complete_task(str(timeout_task), action=WorkflowAction.REJECT, comment="退回")
        assert timeout_error.value.code == 60009
        row = await self._instance(timeout_id)
        assert row is not None and row.status == "abnormal" and str(row.abnormal_reason).startswith("timeout")
        self.monkeypatch.undo()

        error_id, error_task = await setup_second("biz-rst-error")

        def raise_runtime(_self: object, _wf: object, _target: str, _vars: object = None) -> None:
            raise RuntimeError("boom")

        self.monkeypatch.setattr(SpiffRuntime, "reset_to_user_task", raise_runtime)
        with pytest.raises(WorkflowEngineError) as runtime_error:
            await service.complete_task(str(error_task), action=WorkflowAction.REJECT, comment="退回")
        assert runtime_error.value.code == 60009
        row = await self._instance(error_id)
        assert row is not None and row.status == "abnormal" and str(row.abnormal_reason).startswith("engine_error")
        self.monkeypatch.undo()

        def raise_invalid(_self: object, _wf: object, _target: str, _vars: object = None) -> None:
            raise WorkflowTaskActionError("目标无效", data=ConcurrentStableDict({"reason": "reject_target_invalid"}))

        invalid_id = await self._start(service, key, "biz-rst-invalid")
        first_id = int((await self._pending(invalid_id))[0].id)
        await service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        second_id = int((await self._pending(invalid_id))[0].id)
        self.monkeypatch.setattr(SpiffRuntime, "reset_to_user_task", raise_invalid)
        with pytest.raises(WorkflowTaskActionError) as invalid_error:
            await service.complete_task(str(second_id), action=WorkflowAction.REJECT, comment="退回")
        assert invalid_error.value.code == 60004
        row = await self._instance(invalid_id)
        assert row is not None and row.status == "running"
        self.monkeypatch.undo()

        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"),)))
        failing_service = self._service(resolver=resolver)
        resolve_key = await self._deploy(failing_service, "rej-rst-res", _seq_xml())
        resolve_id = await self._start(failing_service, resolve_key, "biz-rst-res")
        first_id = int((await self._pending(resolve_id))[0].id)
        await failing_service.complete_task(str(first_id), action=WorkflowAction.APPROVE)
        second_id = int((await self._pending(resolve_id))[0].id)
        resolver.fail_node = "first"
        with pytest.raises(WorkflowEngineError) as resolve_error:
            await failing_service.complete_task(str(second_id), action=WorkflowAction.REJECT, comment="退回")
        assert resolve_error.value.code == 60009
        row = await self._instance(resolve_id)
        assert row is not None and row.status == "abnormal"
        assert str(row.abnormal_reason).startswith(ASSIGNEE_REASON_MISSING)

        sync_id, sync_task = await setup_second("biz-rst-sync")

        async def fail_sync(_self: object, **_kwargs: object) -> object:
            raise WorkflowEngineError("同步失败", data=ConcurrentStableDict({"reason": "assignee_missing"}))

        self.monkeypatch.setattr(WorkflowEngineService, "_sync_ready_tasks", fail_sync)
        with pytest.raises(WorkflowEngineError) as sync_error:
            await service.complete_task(str(sync_task), action=WorkflowAction.REJECT, comment="退回")
        assert sync_error.value.code == 60009
        row = await self._instance(sync_id)
        assert row is not None and row.status == "abnormal"
        self.monkeypatch.undo()

        conflict_id, conflict_task = await setup_second("biz-rst-conflict")

        async def cas_false(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        with pytest.raises(WorkflowTaskActionError) as conflict:
            await service.complete_task(str(conflict_task), action=WorkflowAction.REJECT, comment="退回")
        assert conflict.value.code == 60004
        assert cast("dict[str, object]", conflict.value.data).get("reason") == "concurrent_conflict"
        self.monkeypatch.undo()
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(conflict_task)
            assert task_after is not None and task_after.status == "pending"
        assert [record.action for record in await self._records(conflict_id)] == ["approve"]


class TestIdempotencyAndTransfer(_Case):
    """可选幂等键、唯一约束回滚与转办补充参数。"""

    async def test_idempotency_duplicate_and_integrity_rollback(self) -> None:
        """同键重试 60005；唯一约束冲突回滚任务 / 节点 / 实例与事件。"""
        service = self._service()
        key = await self._deploy(service, "idem-app", _single_xml())
        instance_id = await self._start(service, key, "biz-idem-app")
        task_id = int((await self._pending(instance_id))[0].id)
        idem_key = self.slug("idem_approve_1")
        first = await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, idempotency_key=idem_key)
        replayed = await service.complete_task(str(task_id), action=WorkflowAction.APPROVE, idempotency_key=idem_key)
        assert replayed.process_id == first.process_id and replayed.status == first.status
        with pytest.raises(WorkflowTaskActionError) as different_key:
            await service.complete_task(
                str(task_id), action=WorkflowAction.APPROVE, idempotency_key=self.slug("idem_approve_2")
            )
        assert different_key.value.code == 60004

        rollback_id = await self._start(service, key, "biz-idem-rollback")
        rollback_task = int((await self._pending(rollback_id))[0].id)

        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(WfRecordRepository, "record_action", raise_integrity)
        with pytest.raises(WorkflowDuplicateSubmissionError) as integrity:
            await service.complete_task(
                str(rollback_task), action=WorkflowAction.APPROVE, idempotency_key=self.slug("idem_rollback_1")
            )
        assert integrity.value.code == 60005
        self.monkeypatch.undo()
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(rollback_id)
            task = await WfTaskRepository(session).get(rollback_task)
            node = (await WfInstanceNodeRepository(session).list_for_instance(rollback_id))[0]
            assert instance is not None and instance.status == "running"
            assert task is not None and task.status == "pending"
            assert node.status == "active"
        assert await self._records(rollback_id) == []
        events = await self._events(rollback_id)
        assert [event.event_type for event in events] == ["wf.instance.started", "wf.task.created"]

    async def test_transfer_operator_and_idempotency_parameters(self) -> None:
        """转办支持显式操作人、可选幂等键重复 60005 与唯一约束冲突回滚。"""
        gateway = _UserGateway(ConcurrentStableList((PlatformUser(3001, "目标人", "enabled"),)))
        service = self._service(gateway=gateway)
        key = await self._deploy(service, "tr-param", _single_xml())
        instance_id = await self._start(service, key, "biz-tr-param")
        task_id = int((await self._pending(instance_id))[0].id)
        with pytest.raises(WorkflowTaskNotFoundError) as wrong_operator:
            await service.transfer_task(
                str(task_id), target_user_id=3001, operator_id=999999, idempotency_key=self.slug("tr_key_x")
            )
        assert wrong_operator.value.code == 60003
        transferred = await service.transfer_task(
            str(task_id),
            target_user_id=3001,
            comment="转办给您",
            operator_id=self.user_id(),
            idempotency_key=self.slug("tr_key_1"),
        )
        assert transferred.status == "running"
        records = await self._records(instance_id)
        assert len(records) == 1
        assert records[0].action == "transfer"
        assert records[0].idempotency_key == self.slug("tr_key_1")
        replayed = await service.transfer_task(
            str(task_id),
            target_user_id=3001,
            comment="转办给您",
            operator_id=self.user_id(),
            idempotency_key=self.slug("tr_key_1"),
        )
        assert replayed.status == "running"
        assert len(await self._records(instance_id)) == 1

        rollback_id = await self._start(service, key, "biz-tr-rollback")
        rollback_task = int((await self._pending(rollback_id))[0].id)

        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(WfRecordRepository, "record_transfer", raise_integrity)
        with pytest.raises(WorkflowDuplicateSubmissionError) as integrity:
            await service.transfer_task(
                str(rollback_task),
                target_user_id=3001,
                operator_id=self.user_id(),
                idempotency_key=self.slug("tr_key_rollback"),
            )
        assert integrity.value.code == 60005
        self.monkeypatch.undo()
        async with _open_session() as session:
            task_after = await WfTaskRepository(session).get(rollback_task)
            assert task_after is not None and task_after.status == "pending"
            node_after = (await WfInstanceNodeRepository(session).list_for_instance(rollback_id))[0]
            assert node_after.status == "active"
        assert await self._records(rollback_id) == []
