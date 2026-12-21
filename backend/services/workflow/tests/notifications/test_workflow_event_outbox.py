"""审批事件契约与七事件发件箱测试（Kiwi 3591，05_01）。

覆盖：
- 七事件载荷构造器字段口径与契约校验（`validate_event_payload` 通过、必填齐全、可选省略）；
- `comment` 截断 ≤512 与敏感串脱敏；`node_notify_enabled` 快照节点开关读取分支；
- 通知标题 / 正文 / 业务标识模板；统一发布入口（契约缺失 / 载荷不合规 / 无 outbox / 合法写信封）；
- 启动、同意推进、会签部分同意、驳回终止、驳回退回、实例撤回、任务级兼容撤回、恢复重放、
  启动即完成的发件箱事件与因果顺序、载荷字段、幂等重放不重复写与事务回滚。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import (
    reset_current_tenant_id,
    reset_current_user_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.core.exceptions import EventContractError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.lock.null import NullDistributedLock
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.base import BaseOutboxStore
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.publishing import (
    EVENT_COMMENT_MAX_CHARS,
    INSTANCE_FINISHED_EVENT,
    INSTANCE_REJECTED_EVENT,
    INSTANCE_STARTED_EVENT,
    INSTANCE_WITHDRAWN_EVENT,
    NOTIFICATION_BIZ_TYPE,
    PROCESS_DEPLOYED_EVENT,
    TASK_COMPLETED_EVENT,
    TASK_CREATED_EVENT,
    InstanceEventContext,
    build_instance_finished_payload,
    build_instance_rejected_payload,
    build_instance_started_payload,
    build_instance_withdrawn_payload,
    build_process_deployed_payload,
    build_task_completed_payload,
    build_task_created_payload,
    build_task_notification,
    build_task_notification_content,
    build_task_notification_title,
    enqueue_task_notification,
    enqueue_workflow_event,
    node_notify_enabled,
    sanitize_event_comment,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3591)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _single_xml(*, notify: str | None = None) -> str:
    """单用户任务流程：only → end（可选节点通知开关）。"""
    attr = f' bms:notify="{notify}"' if notify is not None else ""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_single" name="单节点审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{attr}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _seq_xml() -> str:
    """顺序两用户任务流程：first → second → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_seq" name="两步审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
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
    """固定审批人解析器。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee]) -> None:
        self.assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self.assignees)


class _MemoryIdempotency:
    """轻量内存幂等存储（启动 / 动作幂等回放断言）。"""

    auto_register = False

    def __init__(self) -> None:
        self.processing: ConcurrentStableSet[str] = ConcurrentStableSet()
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        if key in self.processing or key in self.values:
            return False
        self.processing.add(key)
        return True

    async def load(self, key: str) -> object | None:
        if key in self.processing:
            return None
        return self.values.get(key)

    async def save(self, key: str, payload: object, *, ttl: int = 0) -> None:
        del ttl
        self.processing.discard(key)
        self.values.set(key, payload)

    async def release(self, key: str) -> None:
        self.processing.discard(key)
        self.values.delete(key)


class _SwitchOutbox(SqlOutboxStore):
    """可控发件箱替身：开关打开后入队抛错（验证事务回滚）。"""

    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        if self.fail:
            raise RuntimeError("outbox down")
        return await super().enqueue(session, event)


class _CaptureOutbox:
    """捕获型发件箱（单元测试不落库）。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        del session
        self.events.add(event)
        return f"cap-{len(self.events)}"


def _context() -> InstanceEventContext:
    return InstanceEventContext(
        instance_id=101,
        definition_key="leave",
        definition_version=3,
        business_type="apply",
        business_id="B-1",
        initiator_id=7,
    )


def _assert_contract(event_type: str, payload: ConcurrentStableDict[str, object]) -> None:
    contract = resolve_event_contract(event_type)
    assert contract is not None
    assert validate_event_payload(contract, payload) == []


class TestPublishingCatalog(ServiceUnitCase):
    """载荷构造器 / 脱敏 / 节点开关 / 通知模板纯函数。"""

    def test_event_payload_builders_fields_and_contracts(self) -> None:
        ctx = _context()
        deployed = build_process_deployed_payload("leave", 3)
        started = build_instance_started_payload(ctx, node_id="first", node_name="第一步")
        started_min = build_instance_started_payload(InstanceEventContext(101, "leave", 3, "apply", "B-1", None))
        created = build_task_created_payload(ctx, task_id=11, node_id="first", node_name="第一步", approver_id=21)
        completed = build_task_completed_payload(
            ctx,
            task_id=11,
            node_id="first",
            node_name="第一步",
            approver_id=21,
            action="approve",
            comment="同意",
        )
        completed_plain = build_task_completed_payload(
            ctx, task_id=11, node_id="", node_name="", approver_id=21, action="approve", comment=None
        )
        rejected = build_instance_rejected_payload(ctx, task_id=11, node_id="first", comment="驳回原因", approver_id=21)
        finished = build_instance_finished_payload(ctx, result="finished")
        withdrawn = build_instance_withdrawn_payload(
            ctx, operator_id=7, node_id="first", node_name="第一步", comment="撤回意见"
        )
        withdrawn_plain = build_instance_withdrawn_payload(ctx, operator_id=7, node_id="", node_name="", comment=None)

        for event_type, payload in (
            (PROCESS_DEPLOYED_EVENT, deployed),
            (INSTANCE_STARTED_EVENT, started),
            (INSTANCE_STARTED_EVENT, started_min),
            (TASK_CREATED_EVENT, created),
            (TASK_COMPLETED_EVENT, completed),
            (TASK_COMPLETED_EVENT, completed_plain),
            (INSTANCE_REJECTED_EVENT, rejected),
            (INSTANCE_FINISHED_EVENT, finished),
            (INSTANCE_WITHDRAWN_EVENT, withdrawn),
            (INSTANCE_WITHDRAWN_EVENT, withdrawn_plain),
        ):
            _assert_contract(event_type, payload)

        assert deployed == {"definition_key": "leave", "version": "3"}
        assert started["instance_id"] == "101" and started["version"] == "3" and started["initiator"] == "7"
        assert (started["node_id"], started["node_name"]) == ("first", "第一步")
        assert "node_id" not in started_min and "initiator" not in started_min
        assert created["task_id"] == "11" and created["approver"] == "21" and created["business_id"] == "B-1"
        assert created["node_name"] == "第一步"
        assert completed["node_id"] == "first" and completed["comment"] == "同意" and completed["action"] == "approve"
        assert (
            "node_id" not in completed_plain and "node_name" not in completed_plain and "comment" not in completed_plain
        )
        assert rejected["action"] == "reject" and rejected["task_id"] == "11" and rejected["comment"] == "驳回原因"
        assert finished["result"] == "finished" and finished["definition_key"] == "leave"
        assert withdrawn["operator"] == "7" and withdrawn["comment"] == "撤回意见"
        assert "node_id" not in withdrawn_plain and "node_name" not in withdrawn_plain
        assert "comment" not in withdrawn_plain

    def test_sanitize_event_comment_truncates_and_masks(self) -> None:
        assert sanitize_event_comment(None) is None
        assert sanitize_event_comment("") is None
        assert sanitize_event_comment("同意") == "同意"
        raw = "postgresql://user:secret@host/db " + "长" * 700
        sanitized = sanitize_event_comment(raw)
        assert sanitized is not None
        assert len(sanitized) <= EVENT_COMMENT_MAX_CHARS
        assert "secret" not in sanitized and "***" in sanitized

    def test_node_notify_enabled_branches(self) -> None:
        assert node_notify_enabled(None, "only") is True
        assert node_notify_enabled("not-a-map", "only") is True
        assert node_notify_enabled(ConcurrentStableDict({"node_configs": None}), "only") is True
        assert node_notify_enabled(ConcurrentStableDict({"node_configs": ConcurrentStableDict()}), "only") is True
        assert (
            node_notify_enabled(ConcurrentStableDict({"node_configs": ConcurrentStableDict({"only": "bad"})}), "only")
            is True
        )
        assert (
            node_notify_enabled(
                ConcurrentStableDict({"node_configs": ConcurrentStableDict({"only": ConcurrentStableDict({})})}), "only"
            )
            is True
        )
        assert (
            node_notify_enabled(
                ConcurrentStableDict(
                    {"node_configs": ConcurrentStableDict({"only": ConcurrentStableDict({"notify": "no"})})}
                ),
                "only",
            )
            is True
        )
        assert (
            node_notify_enabled(
                ConcurrentStableDict(
                    {"node_configs": ConcurrentStableDict({"only": ConcurrentStableDict({"notify": False})})}
                ),
                "only",
            )
            is False
        )
        assert (
            node_notify_enabled(
                ConcurrentStableDict(
                    {"node_configs": ConcurrentStableDict({"only": ConcurrentStableDict({"notify": True})})}
                ),
                "only",
            )
            is True
        )

    def test_task_notification_template(self) -> None:
        ctx = _context()
        request = build_task_notification(ctx, task_id=55, node_name="审批" * 80, assignee_id=21)
        assert request.type == "approval" and NOTIFICATION_BIZ_TYPE == "wf_task"
        assert request.biz_type == "wf_task" and request.biz_id == "55" and request.user_id == 21
        assert request.title == build_task_notification_title("审批" * 80)
        assert len(request.title) <= 256
        assert request.content == build_task_notification_content(ctx, node_name="审批" * 80)
        assert "leave" in request.content and "apply/B-1" in request.content

    async def test_enqueue_workflow_event_validation_and_envelope(self) -> None:
        outbox = _CaptureOutbox()
        session = cast("DbSession", object())
        ctx = _context()
        valid = build_process_deployed_payload("leave", 1)

        await enqueue_workflow_event(
            session, None, event_type=PROCESS_DEPLOYED_EVENT, aggregate_key="leave", payload=valid
        )
        assert outbox.events == []

        with pytest.raises(EventContractError, match="未登记契约"):
            await enqueue_workflow_event(
                session,
                cast("BaseOutboxStore", outbox),
                event_type="wf.unknown.event",
                aggregate_key="leave",
                payload=valid,
            )

        broken: ConcurrentStableDict[str, object] = ConcurrentStableDict({"definition_key": "leave"})
        with pytest.raises(EventContractError, match="不符合契约"):
            await enqueue_workflow_event(
                session,
                cast("BaseOutboxStore", outbox),
                event_type=PROCESS_DEPLOYED_EVENT,
                aggregate_key="leave",
                payload=broken,
            )

        await enqueue_workflow_event(
            session,
            cast("BaseOutboxStore", outbox),
            event_type=TASK_CREATED_EVENT,
            aggregate_key="101",
            payload=build_task_created_payload(ctx, task_id=11, node_id="first", node_name="第一步", approver_id=21),
        )
        assert len(outbox.events) == 1
        envelope = outbox.events[0]
        assert envelope.event_type == TASK_CREATED_EVENT and envelope.aggregate_key == "101"
        assert envelope.payload["task_id"] == "11" and envelope.payload["definition_key"] == "leave"

    async def test_enqueue_task_notification_tenant_missing_and_present(self) -> None:
        outbox = _CaptureOutbox()
        session = cast("DbSession", object())
        ctx = _context()

        await enqueue_task_notification(
            session, None, context=ctx, task_id=11, node_id="first", node_name="第一步", assignee_id=21
        )
        await enqueue_task_notification(
            session,
            cast("BaseOutboxStore", outbox),
            context=ctx,
            task_id=11,
            node_id="first",
            node_name="第一步",
            assignee_id=21,
        )
        assert outbox.events == []

        token = set_current_tenant_id("1001")
        try:
            await enqueue_task_notification(
                session,
                cast("BaseOutboxStore", outbox),
                context=ctx,
                task_id=11,
                node_id="first",
                node_name="第一步",
                assignee_id=21,
            )
        finally:
            reset_current_tenant_id(token)
        assert len(outbox.events) == 1
        envelope = outbox.events[0]
        assert envelope.event_type == "notification.requested" and envelope.event_version == "1.1.0"
        assert envelope.aggregate_key == "notification:21"
        assert envelope.payload["user_id"] == "21" and envelope.payload["type"] == "approval"
        assert envelope.payload["biz_type"] == "wf_task" and envelope.payload["biz_id"] == "11"
        assert envelope.payload["title"] == "待办审批：第一步"


class _Case(WorkflowDbCase):
    """事件发件箱库级用例基类。"""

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
        outbox: BaseOutboxStore | None = None,
        with_outbox: bool = True,
        idempotency: Any = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        resolved_outbox: BaseOutboxStore | None = (
            None if not with_outbox else outbox if outbox is not None else SqlOutboxStore()
        )
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
            capability_gateway=gateway,
            outbox=resolved_outbox,
            idempotency=idempotency,
            lock=NullDistributedLock(),
        )

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str, **kwargs: Any) -> int:
        started = await service.start(key, business_type="apply", business_id=self.slug(suffix), **kwargs)
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        async with _open_session() as session:
            return ConcurrentStableList(await WfTaskRepository(session).list_pending_for_instance(instance_id))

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

    async def _force_abnormal(self, instance_id: int) -> None:
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                instance_id, status="abnormal", abnormal_reason="engine_error: test"
            )


class TestWorkflowEventOutbox(_Case):
    """七事件发件箱写入、顺序、字段、脱敏与幂等。"""

    async def test_start_and_finish_event_order_and_contract(self) -> None:
        service = self._service()
        key = await self._deploy(service, "start_events", _single_xml())
        instance_id = await self._start(service, key, "biz_start_events")
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [INSTANCE_STARTED_EVENT, TASK_CREATED_EVENT]
        for row in events:
            _assert_contract(str(row.event_type), ConcurrentStableDict(row.payload))
        started_payload = events[0].payload
        assert started_payload["definition_key"] == key and started_payload["version"] == "1"
        assert started_payload["initiator"] == str(self.user_id())
        assert (started_payload["node_id"], started_payload["node_name"]) == ("only", "唯一审批")
        created_payload = events[1].payload
        assert created_payload["instance_id"] == str(instance_id)
        assert created_payload["task_id"] == str((await self._pending(instance_id))[0].id)
        assert created_payload["node_id"] == "only" and created_payload["approver"] == str(self.user_id())
        assert created_payload["definition_key"] == key and created_payload["business_type"] == "apply"
        assert created_payload["node_name"] == "唯一审批"

        empty_key = await self._deploy(service, "start_empty", _empty_xml())
        empty_id = await self._start(service, empty_key, "biz_start_empty")
        empty_events = await self._events(empty_id)
        assert [row.event_type for row in empty_events] == [INSTANCE_STARTED_EVENT, INSTANCE_FINISHED_EVENT]
        for row in empty_events:
            _assert_contract(str(row.event_type), ConcurrentStableDict(row.payload))
        assert "node_id" not in empty_events[0].payload and "node_name" not in empty_events[0].payload
        assert empty_events[1].payload["result"] == "finished"
        assert empty_events[1].payload["definition_key"] == empty_key

    async def test_approve_events_order_fields_and_finished(self) -> None:
        service = self._service()
        key = await self._deploy(service, "approve_events", _seq_xml())
        instance_id = await self._start(service, key, "biz_approve_events")
        first = await self._pending(instance_id)
        approved = await service.complete_task(
            str(first[0].id), action=WorkflowAction.APPROVE, operator_id=self.user_id(), comment="同意通过"
        )
        assert approved.status == "running"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            TASK_CREATED_EVENT,
        ]
        for row in events:
            _assert_contract(str(row.event_type), ConcurrentStableDict(row.payload))
        completed_payload = events[2].payload
        assert completed_payload["task_id"] == str(first[0].id)
        assert completed_payload["node_id"] == "first" and completed_payload["node_name"] == "第一步"
        assert completed_payload["action"] == "approve" and completed_payload["comment"] == "同意通过"
        assert completed_payload["definition_key"] == key and completed_payload["version"] == "1"
        second_payload = events[3].payload
        assert second_payload["node_id"] == "second" and second_payload["task_id"] != str(first[0].id)

        second = await self._pending(instance_id)
        finished = await service.complete_task(
            str(second[0].id), action=WorkflowAction.APPROVE, operator_id=self.user_id()
        )
        assert finished.status == "finished"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            INSTANCE_FINISHED_EVENT,
        ]
        for row in events:
            _assert_contract(str(row.event_type), ConcurrentStableDict(row.payload))
        finished_payload = events[-1].payload
        assert finished_payload["result"] == "finished"
        assert finished_payload["definition_key"] == key and finished_payload["business_type"] == "apply"

    async def test_countersign_partial_task_completed_event_fields(self) -> None:
        resolver = _FixedResolver(ConcurrentStableList((TaskAssignee(1001, "甲"), TaskAssignee(1002, "乙"))))
        service = self._service(resolver=resolver)
        key = await self._deploy(service, "partial_events", _sign_xml("all"))
        instance_id = await self._start(service, key, "biz_partial_events")
        tasks = await self._pending(instance_id)
        assert [row.event_type for row in await self._events(instance_id)].count(TASK_CREATED_EVENT) == 2
        await service.complete_task(str(tasks[0].id), action=WorkflowAction.APPROVE, operator_id=1001, comment="先同意")
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
        ]
        payload = events[-1].payload
        _assert_contract(TASK_COMPLETED_EVENT, ConcurrentStableDict(payload))
        assert payload["approver"] == "1001" and payload["node_id"] == "sign"
        assert payload["node_name"] == "审批节点" and payload["comment"] == "先同意"

    async def test_reject_terminate_events_and_comment_sanitized(self) -> None:
        service = self._service()
        key = await self._deploy(service, "reject_events", _single_xml())
        instance_id = await self._start(service, key, "biz_reject_events")
        task = (await self._pending(instance_id))[0]
        long_comment = "驳回：postgresql://user:secret@host/db " + "长" * 600
        rejected = await service.complete_task(
            str(task.id),
            action=WorkflowAction.REJECT,
            operator_id=self.user_id(),
            comment=long_comment,
            reject_mode="terminate",
        )
        assert rejected.status == "rejected"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            INSTANCE_REJECTED_EVENT,
        ]
        for row in events:
            _assert_contract(str(row.event_type), ConcurrentStableDict(row.payload))
        completed_comment = str(events[2].payload["comment"])
        rejected_comment = str(events[3].payload["comment"])
        assert len(completed_comment) <= EVENT_COMMENT_MAX_CHARS and len(rejected_comment) <= EVENT_COMMENT_MAX_CHARS
        assert "secret" not in completed_comment and "secret" not in rejected_comment
        rejected_payload = events[3].payload
        assert rejected_payload["task_id"] == str(task.id) and rejected_payload["node_id"] == "only"
        assert rejected_payload["action"] == "reject" and rejected_payload["approver"] == str(self.user_id())
        assert rejected_payload["definition_key"] == key and rejected_payload["version"] == "1"

    async def test_reject_to_node_creates_task_events_before_finish(self) -> None:
        service = self._service()
        key = await self._deploy(service, "reject_node_events", _seq_xml())
        instance_id = await self._start(service, key, "biz_reject_node_events")
        first_task = (await self._pending(instance_id))[0]
        old_first_id = int(first_task.id)
        await service.complete_task(str(first_task.id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        second = (await self._pending(instance_id))[0]
        returned = await service.complete_task(
            str(second.id),
            action=WorkflowAction.REJECT,
            operator_id=self.user_id(),
            comment="退回修改",
            reject_mode="node",
            target_node_id="first",
        )
        assert returned.status == "running" and returned.current_node == "first"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            TASK_CREATED_EVENT,
            TASK_COMPLETED_EVENT,
            TASK_CREATED_EVENT,
        ]
        new_created = events[-1].payload
        _assert_contract(TASK_CREATED_EVENT, ConcurrentStableDict(new_created))
        assert new_created["node_id"] == "first" and new_created["task_id"] != str(old_first_id)
        assert "wf.instance.rejected" not in [row.event_type for row in events]

    async def test_withdraw_and_compat_withdraw_emit_withdrawn(self) -> None:
        service = self._service()
        key = await self._deploy(service, "withdraw_events", _single_xml())
        instance_id = await self._start(service, key, "biz_withdraw_events")
        withdrawn = await service.withdraw_instance(str(instance_id), operator_id=self.user_id(), comment="撤回申请")
        assert withdrawn.status == "rejected"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            INSTANCE_WITHDRAWN_EVENT,
        ]
        payload = events[-1].payload
        _assert_contract(INSTANCE_WITHDRAWN_EVENT, ConcurrentStableDict(payload))
        assert payload["operator"] == str(self.user_id()) and payload["node_id"] == "only"
        assert payload["node_name"] == "唯一审批" and payload["comment"] == "撤回申请"
        assert payload["definition_key"] == key and payload["version"] == "1"

        compat_key = await self._deploy(service, "withdraw_compat", _single_xml())
        compat_id = await self._start(service, compat_key, "biz_withdraw_compat")
        task = (await self._pending(compat_id))[0]
        result = await service.complete_task(
            str(task.id),
            action=WorkflowAction.WITHDRAW,
            operator_id=self.user_id(),
            comment="任务撤回",
        )
        assert result.status == "rejected"
        compat_events = await self._events(compat_id)
        assert [row.event_type for row in compat_events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            INSTANCE_WITHDRAWN_EVENT,
        ]
        compat_payload = compat_events[-1].payload
        _assert_contract(INSTANCE_WITHDRAWN_EVENT, ConcurrentStableDict(compat_payload))
        assert compat_payload["operator"] == str(self.user_id())
        assert compat_payload["node_id"] == "only" and compat_payload["comment"] == "任务撤回"

    async def test_resume_rematerialized_task_and_finish_events(self) -> None:
        service = self._service()
        key = await self._deploy(service, "resume_events", _single_xml())
        instance_id = await self._start(service, key, "biz_resume_events")
        old_task = (await self._pending(instance_id))[0]
        async with _open_session() as session:
            old_node_id = int((await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0].id)
        await self._force_abnormal(instance_id)
        async with _open_session() as session, session.begin():
            await WfTaskRepository(session).update(int(old_task.id), status="canceled")
            await WfInstanceNodeRepository(session).update(old_node_id, status="skipped")
        resumed = await service.resume_instance(str(instance_id), operator_id=self.user_id())
        assert resumed.status == "running"
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [
            INSTANCE_STARTED_EVENT,
            TASK_CREATED_EVENT,
            TASK_CREATED_EVENT,
        ]
        new_payload = events[-1].payload
        _assert_contract(TASK_CREATED_EVENT, ConcurrentStableDict(new_payload))
        assert new_payload["node_id"] == "only" and new_payload["task_id"] != str(old_task.id)

        done_key = await self._deploy(service, "resume_done_events", _single_xml())
        done_id = await self._start(service, done_key, "biz_resume_done_events")
        done_task = (await self._pending(done_id))[0]
        await service.complete_task(str(done_task.id), action=WorkflowAction.APPROVE, operator_id=self.user_id())
        await self._force_abnormal(done_id)
        resumed_done = await service.resume_instance(str(done_id), operator_id=self.user_id())
        assert resumed_done.status == "finished"
        done_events = await self._events(done_id)
        assert done_events[-1].event_type == INSTANCE_FINISHED_EVENT
        _assert_contract(INSTANCE_FINISHED_EVENT, ConcurrentStableDict(done_events[-1].payload))
        assert done_events[-1].payload["definition_key"] == done_key

    async def test_notify_off_still_writes_task_created_and_transfer_does_not(self) -> None:
        service = self._service()
        key = await self._deploy(service, "notify_off_events", _single_xml(notify="false"))
        instance_id = await self._start(service, key, "biz_notify_off_events")
        events = await self._events(instance_id)
        assert [row.event_type for row in events] == [INSTANCE_STARTED_EVENT, TASK_CREATED_EVENT]

        count_events = len([row for row in events if row.event_type == TASK_CREATED_EVENT])
        assert count_events == 1

    async def test_idempotent_start_replay_does_not_duplicate_events(self) -> None:
        store = _MemoryIdempotency()
        service = self._service(idempotency=store)
        key = await self._deploy(service, "replay_events", _single_xml())
        biz = self.slug("biz_replay_events")
        idem_key = self.slug("idem_start_events")
        first = await service.start(key, business_type="apply", business_id=biz, idempotency_key=idem_key)
        events_before = await self._events(int(first.process_id))
        assert len(events_before) == 2
        second = await service.start(key, business_type="apply", business_id=biz, idempotency_key=idem_key)
        assert second.process_id == first.process_id
        assert len(await self._events(int(first.process_id))) == 2

    async def test_outbox_failure_rolls_back_business_and_events(self) -> None:
        outbox = _SwitchOutbox()
        service = self._service(outbox=outbox)
        key = await self._deploy(service, "outbox_fail_events", _single_xml())
        outbox.fail = True
        biz = self.slug("biz_outbox_fail_events")
        with pytest.raises(RuntimeError, match="outbox down"):
            await service.start(key, business_type="apply", business_id=biz)
        outbox.fail = False
        async with _open_session() as session:
            rows = await WfInstanceRepository(session).list_by_business("apply", biz)
            assert len(rows) == 0
        service_no_outbox = self._service(with_outbox=False)
        key2 = await self._deploy(service_no_outbox, "no_outbox_events", _single_xml())
        started = await service_no_outbox.start(key2, business_type="apply", business_id=self.slug("biz_no_outbox"))
        assert started.status == "running"

    async def test_transfer_does_not_write_task_created(self) -> None:
        class _Gateway(BaseFrameworkObject):
            async def query_users(
                self,
                *,
                ids: Any = None,
                status: Any = None,
                role_id: Any = None,
                page: int = 1,
                size: int = 200,
            ) -> PlatformUserPage:
                del ids, status, role_id, page, size
                users = ConcurrentStableList((PlatformUser(user_id=1009, name="目标", status="enabled"),))
                return PlatformUserPage(users=users, total=len(users))

        service = self._service(gateway=_Gateway())
        key = await self._deploy(service, "transfer_events", _single_xml())
        instance_id = await self._start(service, key, "biz_transfer_events")
        task = (await self._pending(instance_id))[0]
        before = await self._events(instance_id)
        await service.transfer_task(str(task.id), target_user_id=1009, operator_id=self.user_id(), comment="转办")
        after = await self._events(instance_id)
        assert [row.event_type for row in after] == [row.event_type for row in before]
        assert [row.event_type for row in after].count(TASK_CREATED_EVENT) == 1
        # 目标用户待办创建成功（转办不写 task.created 但任务已改派）。
        new_tasks = await self._pending(instance_id)
        assert any(int(item.assignee_id) == 1009 for item in new_tasks)
