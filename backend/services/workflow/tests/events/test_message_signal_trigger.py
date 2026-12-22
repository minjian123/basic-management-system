"""流程消息信号触发与并发幂等测试（Kiwi 3588）。

覆盖：消息定向匹配（默认业务关联键 / 自定义流程变量关联键 / 业务绑定校验）、信号广播、
边界与接收任务及事件网关消息分支、未匹配与过期 / 失效等待行处置、幂等回执信封与首次结果回放 /
冲突 / 处理中 / 保存失败释放 / 不可用、与审批动作并发、引擎与审批人失败置异常、内部触发端点
纯服务身份鉴权与错误码契约。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Generator, Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from SpiffWorkflow.bpmn.specs.event_definitions.item_aware_event import SignalEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.message import MessageEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.multiple import MultipleEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.timer import CycleTimerEventDefinition
from SpiffWorkflow.util.task import TaskState
from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError, RedisUnavailableError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.idempotency.base import IdempotencyStore
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.models.base import utc_now
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import (
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
    WorkflowEventInstanceResultValue,
    WorkflowEventTriggerResultValue,
)
from bms_core.workflow.errors import (
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowTaskActionError,
)
from bms_core.workflow.null import NullWorkflowEngine
from bms_workflow.domains.workflow.api import event as event_api
from bms_workflow.domains.workflow.api.event import internal_router as event_internal_router
from bms_workflow.domains.workflow.models.instance import WfEventWait
from bms_workflow.domains.workflow.repositories.event import WfEventWaitRepository
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.event import EventTriggerRequest
from bms_workflow.domains.workflow.schemas.event import WorkflowEventTriggerResult as SchemaResult
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    SpiffRuntime,
    WaitingEvent,
    classify_expression_error,
)
from bms_workflow.domains.workflow.services.event import service as service_module
from bms_workflow.domains.workflow.services.event.envelope import (
    EVENT_TRIGGER_ENVELOPE_SCHEMA,
    EventTriggerEnvelope,
    build_event_trigger_envelope,
    compute_event_fingerprint,
    event_envelope_to_result,
    event_result_to_payload,
    parse_event_trigger_envelope,
    result_from_payload,
)
from bms_workflow.domains.workflow.services.event.service import WorkflowEventService
from bms_workflow.domains.workflow.services.event.waits import sync_event_waits
from tests_support.service_cases import ServiceUnitCase, WorkflowCase, WorkflowDbCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3588)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _defs(process: str, *, extra: str = "") -> str:
    return f'<bpmn:definitions {_NS} id="D_msg" targetNamespace="http://bms.local/bpmn">{extra}{process}</bpmn:definitions>'


def _flow(fid: str, source: str, target: str) -> str:
    return f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}"/>'


def _utask(tid: str, name: str) -> str:
    return f'<bpmn:userTask id="{tid}" name="{name}"{_TASK_ATTRS}/>'


def _parallel_message_xml(msg_name: str) -> str:
    """并行分支：两个人工任务与一个消息等待并行，汇合后结束。"""
    body = (
        '<bpmn:startEvent id="start"/><bpmn:parallelGateway id="fork"/>'
        + _utask("other1", "并行审批一")
        + _utask("other2", "并行审批二")
        + '<bpmn:intermediateCatchEvent id="wait_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_par"/></bpmn:intermediateCatchEvent>'
        '<bpmn:parallelGateway id="join"/><bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "fork")
        + _flow("f2", "fork", "other1")
        + _flow("f3", "fork", "other2")
        + _flow("f4", "fork", "wait_msg")
        + _flow("f5", "other1", "join")
        + _flow("f6", "other2", "join")
        + _flow("f7", "wait_msg", "join")
        + _flow("f8", "join", "end")
    )
    return _defs(
        f'<bpmn:process id="p_parallel_msg" name="并行消息" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_par" name="{msg_name}"/>',
    )


def _timer_runtime_xml() -> str:
    """运行时直达：单个定时捕获等待（用于定时投递分支）。"""
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:intermediateCatchEvent id="wait_timer" name="等定时">'
        '<bpmn:timerEventDefinition><bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate>'
        "</bpmn:timerEventDefinition></bpmn:intermediateCatchEvent>"
        + _utask("after", "定时后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "wait_timer")
        + _flow("f2", "wait_timer", "after")
        + _flow("f3", "after", "end")
    )
    return _defs(f'<bpmn:process id="p_runtime_timer" name="运行时定时" isExecutable="true">{body}</bpmn:process>')


def _message_branch_xml(msg_name: str) -> str:
    """申请 → 等待消息 → 按消息负载 approved 分支到 ok / end_bad。"""
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("apply", "申请")
        + '<bpmn:intermediateCatchEvent id="wait_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_main"/></bpmn:intermediateCatchEvent>'
        '<bpmn:exclusiveGateway id="gw" default="f_bad"/>'
        + _utask("ok", "消息通过审批")
        + '<bpmn:endEvent id="end_ok"/>'
        + '<bpmn:endEvent id="end_bad"/>'
        + _flow("f1", "start", "apply")
        + _flow("f2", "apply", "wait_msg")
        + _flow("f3", "wait_msg", "gw")
        + '<bpmn:sequenceFlow id="f_ok" sourceRef="gw" targetRef="ok">'
        '<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">approved == True</bpmn:conditionExpression>'
        "</bpmn:sequenceFlow>" + _flow("f_bad", "gw", "end_bad") + _flow("f4", "ok", "end_ok")
    )
    process = f'<bpmn:process id="p_msg_branch" name="消息分支" isExecutable="true">{body}</bpmn:process>'
    return _defs(process, extra=f'<bpmn:message id="Msg_main" name="{msg_name}"/>')


def _message_catch_xml(msg_name: str) -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("apply", "申请")
        + '<bpmn:intermediateCatchEvent id="wait_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_catch"/></bpmn:intermediateCatchEvent>'
        + _utask("after", "消息后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "apply")
        + _flow("f2", "apply", "wait_msg")
        + _flow("f3", "wait_msg", "after")
        + _flow("f4", "after", "end")
    )
    return _defs(
        f'<bpmn:process id="p_msg_catch" name="消息捕获" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_catch" name="{msg_name}"/>',
    )


def _signal_catch_xml(sig_name: str) -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:intermediateCatchEvent id="wait_sig" name="等信号">'
        '<bpmn:signalEventDefinition signalRef="Sig_catch"/></bpmn:intermediateCatchEvent>'
        + _utask("after_sig", "信号后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "wait_sig")
        + _flow("f2", "wait_sig", "after_sig")
        + _flow("f3", "after_sig", "end")
    )
    return _defs(
        f'<bpmn:process id="p_sig_catch" name="信号捕获" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:signal id="Sig_catch" name="{sig_name}"/>',
    )


def _boundary_message_xml(msg_name: str, *, interrupting: bool) -> str:
    flag = "true" if interrupting else "false"
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("review", "主审批")
        + f'<bpmn:boundaryEvent id="b_msg" name="边界消息" attachedToRef="review" cancelActivity="{flag}">'
        '<bpmn:messageEventDefinition messageRef="Msg_b"/></bpmn:boundaryEvent>'
        + _utask("after_msg", "边界处理")
        + _utask("main_next", "主流程后续")
        + '<bpmn:endEvent id="end_msg"/>'
        + '<bpmn:endEvent id="end_main"/>'
        + _flow("f1", "start", "review")
        + _flow("f2", "review", "main_next")
        + _flow("f3", "main_next", "end_main")
        + _flow("f4", "b_msg", "after_msg")
        + _flow("f5", "after_msg", "end_msg")
    )
    return _defs(
        f'<bpmn:process id="p_boundary_msg" name="边界消息" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_b" name="{msg_name}"/>',
    )


def _receive_task_xml(msg_name: str) -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:receiveTask id="recv" name="接收消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_recv"/></bpmn:receiveTask>'
        + _utask("after_recv", "接收后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "recv")
        + _flow("f2", "recv", "after_recv")
        + _flow("f3", "after_recv", "end")
    )
    return _defs(
        f'<bpmn:process id="p_recv_msg" name="接收任务" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_recv" name="{msg_name}"/>',
    )


def _start_message_xml(msg_name: str) -> str:
    body = (
        '<bpmn:startEvent id="start_msg"><bpmn:messageEventDefinition messageRef="Msg_start"/></bpmn:startEvent>'
        + _utask("after_start_msg", "消息开始后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start_msg", "after_start_msg")
        + _flow("f2", "after_start_msg", "end")
    )
    return _defs(
        f'<bpmn:process id="p_start_msg" name="消息开始" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_start" name="{msg_name}"/>',
    )


def _gateway_message_xml(msg_name: str, sig_name: str) -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:eventBasedGateway id="ebg"/>'
        '<bpmn:intermediateCatchEvent id="catch_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_gw"/></bpmn:intermediateCatchEvent>'
        '<bpmn:intermediateCatchEvent id="catch_sig" name="等信号">'
        '<bpmn:signalEventDefinition signalRef="Sig_gw"/></bpmn:intermediateCatchEvent>'
        + _utask("after_msg", "消息分支")
        + _utask("after_sig", "信号分支")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "ebg")
        + _flow("f2", "ebg", "catch_msg")
        + _flow("f3", "ebg", "catch_sig")
        + _flow("f4", "catch_msg", "after_msg")
        + _flow("f5", "catch_sig", "after_sig")
        + _flow("f6", "after_msg", "end")
        + _flow("f7", "after_sig", "end")
    )
    return _defs(
        f'<bpmn:process id="p_gw_msg" name="事件网关消息" isExecutable="true">{body}</bpmn:process>',
        extra=f'<bpmn:message id="Msg_gw" name="{msg_name}"/><bpmn:signal id="Sig_gw" name="{sig_name}"/>',
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


@contextlib.contextmanager
def _as_user(user_id: int | None) -> Generator[None]:
    token = set_current_user_id(user_id)
    try:
        yield
    finally:
        reset_current_user_id(token)


class _Clock(BaseFrameworkObject):
    """可推进 UTC 时钟替身。"""

    def __init__(self) -> None:
        self.now = utc_now()

    def __call__(self) -> datetime:
        return self.now


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器替身（空清单模拟解析缺失）。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee] | None = None) -> None:
        if assignees is None:
            self.assignees: ConcurrentStableList[TaskAssignee] = ConcurrentStableList(
                (TaskAssignee(user_id=1001, name="审批人"),)
            )
        else:
            self.assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self.assignees)


class _MemoryIdempotency(IdempotencyStore):
    """进程内幂等存储替身：前置占用 / 首次结果保存读取 / 释放 / 失败注入。"""

    auto_register = False

    def __init__(
        self,
        *,
        fail_save_once: bool = False,
        unavailable: bool = False,
        release_error: bool = False,
    ) -> None:
        self.processing: ConcurrentStableSet[str] = ConcurrentStableSet()
        self.values: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
        self.begun: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()
        self.fail_save_once = fail_save_once
        self.unavailable = unavailable
        self.release_error = release_error

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        del ttl
        if self.unavailable:
            raise RedisUnavailableError("Redis 不可用")
        self.begun.add(key)
        if key in self.processing or key in self.values:
            return False
        self.processing.add(key)
        return True

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow（实现基类幂等载荷契约）
        if key in self.processing:
            return None
        cached = self.values.get(key)
        return dict(cached) if cached is not None else None

    async def save(  # bare-collections:allow（实现基类幂等载荷契约）
        self, key: str, payload: dict[str, object], *, ttl: int = 0
    ) -> None:
        del ttl
        if self.fail_save_once:
            self.fail_save_once = False
            raise RedisUnavailableError("保存回执失败")
        self.processing.discard(key)
        self.values.set(key, ConcurrentStableDict(payload))

    async def release(self, key: str) -> None:
        if self.release_error:
            raise RuntimeError("release down")
        self.released.add(key)
        self.processing.discard(key)
        self.values.delete(key)


class _MessageCase(WorkflowDbCase):
    """消息 / 信号触发用例公共助手。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _engine(
        self,
        *,
        resolver: AssigneeResolver | None = None,
        lock: Any = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver if resolver is not None else _FixedResolver(),
            outbox=SqlOutboxStore(),
            lock=lock if lock is not None else NullDistributedLock(),
        )

    def _event_service(
        self,
        engine: WorkflowEngineService,
        *,
        idempotency: Any = None,
        max_matches: int = 200,
    ) -> WorkflowEventService:
        return WorkflowEventService(
            engine=engine,
            idempotency=idempotency,
            max_matches=max_matches,
            clock=_Clock(),
        )

    async def _deploy(self, engine: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await engine.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(
        self,
        engine: WorkflowEngineService,
        key: str,
        suffix: str,
        *,
        variables: ConcurrentStableDict[str, object] | None = None,
    ) -> ProcessInstance:
        return await engine.start(
            key,
            business_type="test_bill",
            business_id=self.slug(suffix),
            variables=variables,
        )

    async def _pending(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _approve(self, engine: WorkflowEngineService, task_id: int) -> ProcessInstance:
        return await engine.complete_task(str(task_id), action=WorkflowAction.APPROVE)

    async def _waits(self, instance_id: int) -> ConcurrentStableList[WfEventWait]:
        async with _open_session() as session:
            rows = (
                (
                    await session.execute(
                        select(WfEventWait).where(WfEventWait.instance_id == instance_id).order_by(WfEventWait.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _nodes(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfInstanceNodeRepository(session).list_for_instance(instance_id)

    async def _row(self, instance_id: int) -> Any:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)


class TestTriggerMatching(_MessageCase):
    """消息定向匹配、信号广播与各类捕获事件唤醒。"""

    async def test_message_lookup_business_binding_and_payload_branch(self) -> None:
        """消息按业务关联键 / 业务绑定匹配，payload 合并任务数据驱动分支，重复触发不重复推进。"""
        engine = self._engine()
        events = self._event_service(engine)
        msg_name = self.slug("evt_msg_branch")
        key = await self._deploy(engine, "msg_branch", _message_branch_xml(msg_name))
        biz = self.slug("biz_msg_branch")
        started = await engine.start(
            key,
            business_type="test_bill",
            business_id=biz,
        )
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        wait = (await self._waits(instance_id))[0]
        assert (wait.event_type, wait.event_name, wait.correlation_key, wait.status) == (
            "message",
            msg_name,
            biz,
            "waiting",
        )
        wrong = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("other_biz"),
            payload=ConcurrentStableDict({"approved": True}),
            idempotency_key=self.slug("idem_wrong"),
        )
        assert wrong.status == "unmatched" and wrong.matched == 0
        triggered = await events.trigger_event(
            "message",
            msg_name,
            business_type="test_bill",
            business_id=biz,
            payload=ConcurrentStableDict({"approved": True}),
            idempotency_key=self.slug("idem_ok"),
            trigger_ref=self.slug("ref_ok"),
        )
        assert triggered.status == "triggered"
        assert (triggered.matched, triggered.triggered, triggered.truncated) == (1, 1, False)
        assert triggered.instances[0].outcome == "triggered"
        assert triggered.instances[0].node_id == "wait_msg"
        wait_after = (await self._waits(instance_id))[0]
        assert wait_after.status == "triggered"
        assert wait_after.trigger_ref == self.slug("ref_ok")
        assert wait_after.payload.get("approved") is True
        pending = await self._pending(instance_id)
        assert [task.node_id for task in pending] == ["ok"]
        node = next(node for node in await self._nodes(instance_id) if node.node_type == "intermediateCatchEvent")
        assert node.status == "done"

        second = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=biz,
            payload=ConcurrentStableDict({"approved": True}),
            idempotency_key=self.slug("idem_second"),
        )
        assert second.status == "unmatched" and second.matched == 0

    async def test_message_custom_correlation_key_and_pair_validation(self) -> None:
        """流程变量 correlation_key 优先作自定义关联键；默认键实例仍可按 business 绑定匹配。"""
        engine = self._engine()
        events = self._event_service(engine)
        msg_name = self.slug("evt_msg_custom")
        key = await self._deploy(engine, "msg_custom", _message_catch_xml(msg_name))
        custom = await self._start(
            engine,
            key,
            "biz_custom_key",
            variables=ConcurrentStableDict({"correlation_key": self.slug("custom_key")}),
        )
        custom_id = int(custom.process_id)
        await self._approve(engine, int((await self._pending(custom_id))[0].id))
        custom_wait = (await self._waits(custom_id))[0]
        assert custom_wait.correlation_key == self.slug("custom_key")
        default_trigger = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_custom_key"),
            idempotency_key=self.slug("idem_default_miss"),
        )
        assert default_trigger.status == "unmatched"
        hit = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("custom_key"),
            idempotency_key=self.slug("idem_custom_hit"),
        )
        assert hit.status == "triggered"
        assert [task.node_id for task in await self._pending(custom_id)] == ["after"]

        default = await self._start(engine, key, "biz_pair_default")
        default_id = int(default.process_id)
        await self._approve(engine, int((await self._pending(default_id))[0].id))
        pair_hit = await events.trigger_event(
            "message",
            msg_name,
            business_type="test_bill",
            business_id=self.slug("biz_pair_default"),
            idempotency_key=self.slug("idem_pair_hit"),
        )
        assert pair_hit.status == "triggered"
        assert [task.node_id for task in await self._pending(default_id)] == ["after"]

    async def test_signal_broadcast_multiple_instances(self) -> None:
        """信号按事件名广播租户内全部等待实例（忽略关联键）。"""
        engine = self._engine()
        events = self._event_service(engine)
        sig_name = self.slug("evt_sig_broadcast")
        key = await self._deploy(engine, "sig_broadcast", _signal_catch_xml(sig_name))
        first = await self._start(engine, key, "biz_sig_one")
        second = await self._start(engine, key, "biz_sig_two")
        first_id = int(first.process_id)
        second_id = int(second.process_id)
        wait1 = (await self._waits(first_id))[0]
        assert (wait1.event_type, wait1.event_name, wait1.correlation_key) == (
            "signal",
            sig_name,
            self.slug("biz_sig_one"),
        )
        result = await events.trigger_event(
            "signal",
            sig_name,
            correlation_key="ignored",
            idempotency_key=self.slug("idem_signal"),
        )
        assert result.status == "triggered"
        assert result.matched == 2 and result.triggered == 2
        assert [item.instance_id for item in result.instances] == [str(second_id), str(first_id)] or {
            item.instance_id for item in result.instances
        } == {str(first_id), str(second_id)}
        assert [task.node_id for task in await self._pending(first_id)] == ["after_sig"]
        assert [task.node_id for task in await self._pending(second_id)] == ["after_sig"]
        assert all(row.status == "triggered" for row in await self._waits(first_id))
        assert (await events.trigger_event("signal", sig_name)).status == "unmatched"

    async def test_boundary_message_interrupting_and_non_interrupting(self) -> None:
        """边界消息中断取消主审批；非中断保留主审批并并行推进边界分支。"""
        engine = self._engine(lock=MemoryDistributedLock())
        events = self._event_service(engine)
        msg_int = self.slug("evt_boundary_int")
        key_int = await self._deploy(engine, "boundary_msg_int", _boundary_message_xml(msg_int, interrupting=True))
        int_inst = await self._start(engine, key_int, "biz_boundary_int")
        int_id = int(int_inst.process_id)
        review_task = next(task for task in await self._pending(int_id) if task.node_id == "review")
        int_result = await events.trigger_event(
            "message",
            msg_int,
            correlation_key=self.slug("biz_boundary_int"),
            idempotency_key=self.slug("idem_boundary_int"),
        )
        assert int_result.triggered == 1
        int_pending = await self._pending(int_id)
        assert [task.node_id for task in int_pending] == ["after_msg"]
        int_nodes = await self._nodes(int_id)
        assert next(node for node in int_nodes if node.node_type == "boundaryEvent").status == "done"
        assert next(node for node in int_nodes if node.node_id == "review").status == "skipped"
        with pytest.raises(WorkflowTaskActionError) as canceled:
            await self._approve(engine, int(review_task.id))
        assert cast("Any", canceled.value.data).get("reason") == "state_not_allowed"

        msg_ni = self.slug("evt_boundary_ni")
        key_ni = await self._deploy(engine, "boundary_msg_ni", _boundary_message_xml(msg_ni, interrupting=False))
        ni_inst = await self._start(engine, key_ni, "biz_boundary_ni")
        ni_id = int(ni_inst.process_id)
        ni_result = await events.trigger_event(
            "message",
            msg_ni,
            correlation_key=self.slug("biz_boundary_ni"),
            idempotency_key=self.slug("idem_boundary_ni"),
        )
        assert ni_result.triggered == 1
        ni_pending = await self._pending(ni_id)
        assert sorted(task.node_id for task in ni_pending) == ["after_msg", "review"]
        ni_nodes = await self._nodes(ni_id)
        assert next(node for node in ni_nodes if node.node_type == "boundaryEvent").status == "done"
        assert next(node for node in ni_nodes if node.node_id == "review").status == "active"
        review_ni = next(task for task in ni_pending if task.node_id == "review")
        after_ni = next(task for task in ni_pending if task.node_id == "after_msg")
        await self._approve(engine, int(after_ni.id))
        await self._approve(engine, int(review_ni.id))
        pending_main = await self._pending(ni_id)
        assert [task.node_id for task in pending_main] == ["main_next"]

    async def test_receive_task_and_start_message_and_gateway_message(self) -> None:
        """接收任务 / 消息开始事件 / 事件网关消息分支均可被消息触发唤醒。"""
        engine = self._engine()
        events = self._event_service(engine)
        recv_msg = self.slug("evt_recv")
        recv_key = await self._deploy(engine, "recv_msg", _receive_task_xml(recv_msg))
        recv_inst = await self._start(engine, recv_key, "biz_recv")
        recv_id = int(recv_inst.process_id)
        recv_wait = (await self._waits(recv_id))[0]
        assert (recv_wait.node_id, recv_wait.event_type) == ("recv", "message")
        recv_node = next(node for node in await self._nodes(recv_id) if node.node_id == "recv")
        assert recv_node.node_type == "receiveTask"
        recv_result = await events.trigger_event(
            "message",
            recv_msg,
            correlation_key=self.slug("biz_recv"),
            idempotency_key=self.slug("idem_recv"),
        )
        assert recv_result.triggered == 1
        assert [task.node_id for task in await self._pending(recv_id)] == ["after_recv"]

        start_msg = self.slug("evt_start_msg")
        start_key = await self._deploy(engine, "start_msg", _start_message_xml(start_msg))
        start_inst = await self._start(engine, start_key, "biz_start_msg")
        start_id = int(start_inst.process_id)
        start_wait = (await self._waits(start_id))[0]
        assert (start_wait.node_id, start_wait.event_type, start_wait.event_name) == (
            "start_msg",
            "message",
            start_msg,
        )
        start_result = await events.trigger_event(
            "message",
            start_msg,
            correlation_key=self.slug("biz_start_msg"),
            idempotency_key=self.slug("idem_start_msg"),
        )
        assert start_result.triggered == 1
        assert [task.node_id for task in await self._pending(start_id)] == ["after_start_msg"]

        gw_msg = self.slug("evt_gw_msg")
        gw_sig = self.slug("evt_gw_sig")
        gw_key = await self._deploy(engine, "gw_msg", _gateway_message_xml(gw_msg, gw_sig))
        gw_inst = await self._start(engine, gw_key, "biz_gw_msg")
        gw_id = int(gw_inst.process_id)
        gw_waits = await self._waits(gw_id)
        assert {(row.event_type, row.event_name) for row in gw_waits} == {
            ("message", gw_msg),
            ("signal", gw_sig),
        }
        gw_result = await events.trigger_event(
            "message",
            gw_msg,
            correlation_key=self.slug("biz_gw_msg"),
            idempotency_key=self.slug("idem_gw_msg"),
        )
        assert gw_result.triggered == 1
        assert [task.node_id for task in await self._pending(gw_id)] == ["after_msg"]
        assert sorted((row.event_type, row.status) for row in await self._waits(gw_id)) == [
            ("message", "triggered"),
            ("signal", "canceled"),
        ]


class TestTriggerErrorsAndIdempotency(_MessageCase):
    """参数校验、未匹配 / 过期 / 失效、引擎失败与幂等回执语义。"""

    async def test_parameter_validation_matrix(self) -> None:
        """触发入参非法统一 10001 与稳定 reason；无副作用。"""
        engine = self._engine()
        events = self._event_service(engine)
        cases: ConcurrentStableList[tuple[object, str]] = ConcurrentStableList(
            (
                ({"event_type": "timer", "event_name": "x"}, "event_type_invalid"),
                ({"event_type": "message", "event_name": "   ", "correlation_key": "k"}, "event_name_invalid"),
                ({"event_type": "message", "event_name": "x" * 129, "correlation_key": "k"}, "event_name_invalid"),
                ({"event_type": "message", "event_name": "x", "correlation_key": "  "}, "correlation_key_invalid"),
                (
                    {"event_type": "message", "event_name": "x", "correlation_key": "k" * 129},
                    "correlation_key_invalid",
                ),
                (
                    {"event_type": "message", "event_name": "x", "business_type": "t"},
                    "business_binding_invalid",
                ),
                (
                    {"event_type": "message", "event_name": "x", "business_type": "", "business_id": "b"},
                    "business_binding_invalid",
                ),
                ({"event_type": "message", "event_name": "x"}, "correlation_missing"),
                (
                    {
                        "event_type": "message",
                        "event_name": "x",
                        "correlation_key": "k",
                        "payload": cast("Any", ["bad"]),
                    },
                    "event_payload_invalid",
                ),
                (
                    {
                        "event_type": "message",
                        "event_name": "x",
                        "correlation_key": "k",
                        "payload": {"big": "a" * 66000},
                    },
                    "event_payload_invalid",
                ),
                (
                    {"event_type": "message", "event_name": "x", "correlation_key": "k", "trigger_ref": "  "},
                    "trigger_ref_invalid",
                ),
                (
                    {"event_type": "message", "event_name": "x", "correlation_key": "k", "trigger_ref": "r" * 129},
                    "trigger_ref_invalid",
                ),
                (
                    {"event_type": "message", "event_name": "x", "correlation_key": "k", "idempotency_key": " "},
                    "idempotency_key_invalid",
                ),
                (
                    {
                        "event_type": "message",
                        "event_name": "x",
                        "correlation_key": "k",
                        "idempotency_key": "k" * 129,
                    },
                    "idempotency_key_invalid",
                ),
            )
        )
        for fields, expected_reason in cases:
            call = dict(cast("Mapping[str, object]", fields))
            event_type = str(call.pop("event_type"))
            event_name = str(call.pop("event_name"))
            payload_raw = call.pop("payload", None)
            with pytest.raises(ParamError) as caught:
                await events.trigger_event(
                    event_type,
                    event_name,
                    correlation_key=cast("str | None", call.pop("correlation_key", None)),
                    business_type=cast("str | None", call.pop("business_type", None)),
                    business_id=cast("str | None", call.pop("business_id", None)),
                    payload=cast("Any", payload_raw),
                    trigger_ref=cast("str | None", call.pop("trigger_ref", None)),
                    idempotency_key=cast("str | None", call.pop("idempotency_key", None)),
                )
            assert caught.value.code == 10001
            assert cast("Any", caught.value.data).get("reason") == expected_reason

    async def test_expired_and_canceled_and_stale_wait_outcomes(self) -> None:
        """实例非运行置过期、等待已取消记 canceled、缺失等待行记 skipped、快照无匹配置过期。"""
        engine = self._engine()
        events = self._event_service(engine)
        msg_name = self.slug("evt_expired")
        key = await self._deploy(engine, "msg_expired", _message_catch_xml(msg_name))
        started = await self._start(engine, key, "biz_expired")
        instance_id = int(started.process_id)
        await self._approve(engine, int((await self._pending(instance_id))[0].id))
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                instance_id,
                status="abnormal",
                abnormal_reason="engine_error: 模拟",
                ended_at=utc_now(),
            )
        expired = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_expired"),
            idempotency_key=self.slug("idem_expired"),
        )
        assert expired.status == "expired"
        assert (expired.matched, expired.expired, expired.triggered) == (1, 1, 0)
        assert expired.instances[0].outcome == "expired"
        assert expired.instances[0].instance_status == "abnormal"
        wait_expired = (await self._waits(instance_id))[0]
        assert wait_expired.status == "expired"
        assert wait_expired.payload.get("reason") == "instance_not_running"
        after = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_expired"),
            idempotency_key=self.slug("idem_expired2"),
        )
        assert after.status == "unmatched"

        # 失效等待：快照无匹配等待任务 / 等待已取消 / 等待行不存在
        msg_other = self.slug("evt_other_wait")
        key2 = await self._deploy(engine, "msg_other", _message_catch_xml(msg_other))
        running = await self._start(engine, key2, "biz_other")
        other_id = int(running.process_id)
        await self._approve(engine, int((await self._pending(other_id))[0].id))
        node = next(node for node in await self._nodes(other_id) if node.node_type == "intermediateCatchEvent")
        stale_event = self.slug("evt_stale_manual")
        async with _open_session() as session, session.begin():
            repo = WfEventWaitRepository(session)
            stale_wait = await repo.create(
                instance_id=other_id,
                node_instance_id=int(node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=stale_event,
                correlation_key=self.slug("biz_other"),
                due_at=None,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            canceled_wait = await repo.create(
                instance_id=other_id,
                node_instance_id=int(node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=self.slug("evt_canceled_manual"),
                correlation_key=self.slug("biz_other"),
                due_at=None,
                status="canceled",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            triggered_wait = await repo.create(
                instance_id=other_id,
                node_instance_id=int(node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=self.slug("evt_triggered_manual"),
                correlation_key=self.slug("biz_other"),
                due_at=None,
                status="triggered",
                triggered_at=utc_now(),
                trigger_ref="done",
                payload=ConcurrentStableDict(),
            )
            missing_id = int(canceled_wait.id) + 999999999
            stale_ids = ConcurrentStableList(
                (int(stale_wait.id), int(canceled_wait.id), int(triggered_wait.id), missing_id)
            )

        async def fake_find(_request: object) -> tuple[ConcurrentStableList[WfEventWait], bool]:
            rows: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
            for row in await self._all_waits_by_ids(stale_ids):
                if row is not None:
                    rows.add(row)
            rows.add(
                cast(
                    "WfEventWait",
                    SimpleNamespace(
                        id=missing_id,
                        instance_id=other_id,
                        node_id="wait_msg",
                        event_type="message",
                        event_name=stale_event,
                    ),
                )
            )
            return rows, False

        events._find_candidates = fake_find  # type: ignore[method-assign]
        outcome = await events.trigger_event(
            "message",
            stale_event,
            correlation_key=self.slug("biz_other"),
            idempotency_key=self.slug("idem_stale"),
        )
        assert outcome.expired == 1 and outcome.canceled == 1 and outcome.skipped == 2
        assert outcome.status == "expired"
        outcomes = {item.wait_id: item.outcome for item in outcome.instances}
        assert outcomes[str(int(stale_wait.id))] == "expired"
        assert outcomes[str(int(canceled_wait.id))] == "canceled"
        assert outcomes[str(int(triggered_wait.id))] == "skipped"
        assert outcomes[str(missing_id)] == "skipped"

    async def _all_waits_by_ids(self, ids: ConcurrentStableList[int]) -> ConcurrentStableList[WfEventWait | None]:
        async with _open_session() as session:
            repo = WfEventWaitRepository(session)
            rows: ConcurrentStableList[WfEventWait | None] = ConcurrentStableList()
            for wait_id in ids:
                rows.add(await repo.get(int(wait_id)))
            return rows

    async def test_instance_missing_and_wait_consumed_and_delivered_zero(self) -> None:
        """实例不存在 / 写事务等待已被消费 / 引擎未命中快照等待均不脏写且结果明确。"""
        engine = self._engine()
        events = self._event_service(engine)
        # 1) 实例不存在
        msg_missing = self.slug("evt_missing_inst")
        other_key = await self._deploy(engine, "msg_missing", _message_catch_xml(self.slug("evt_base")))
        started = await self._start(engine, other_key, "biz_missing_base")
        base_id = int(started.process_id)
        await self._approve(engine, int((await self._pending(base_id))[0].id))
        node = next(node for node in await self._nodes(base_id) if node.node_type == "intermediateCatchEvent")
        async with _open_session() as session, session.begin():
            orphan = await WfEventWaitRepository(session).create(
                instance_id=base_id + 777777777,
                node_instance_id=int(node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=msg_missing,
                correlation_key="k",
                due_at=None,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            orphan_id = int(orphan.id)
        orphan_result = await events.trigger_event(
            "message",
            msg_missing,
            correlation_key="k",
            idempotency_key=self.slug("idem_orphan"),
        )
        assert orphan_result.status == "expired" and orphan_result.expired == 1
        assert (await self._all_waits_by_ids(ConcurrentStableList((orphan_id,))))[0].status == "expired"  # type: ignore[union-attr]

        # 2) 快照无匹配等待：手工造等待行（实例提交快照只等待 evt_base）
        ghost_msg = self.slug("evt_ghost")
        async with _open_session() as session, session.begin():
            ghost = await WfEventWaitRepository(session).create(
                instance_id=base_id,
                node_instance_id=int(node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=ghost_msg,
                correlation_key=self.slug("biz_missing_base"),
                due_at=None,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            ghost_id = int(ghost.id)
        ghost_result = await events.trigger_event(
            "message",
            ghost_msg,
            correlation_key=self.slug("biz_missing_base"),
            idempotency_key=self.slug("idem_ghost"),
        )
        assert ghost_result.expired == 1
        assert ghost_result.instances[0].outcome == "expired"
        ghost_rows = await self._all_waits_by_ids(ConcurrentStableList((ghost_id,)))
        ghost_row = ghost_rows[0]
        assert ghost_row is not None
        assert ghost_row.payload.get("reason") == "wait_not_in_snapshot"

        # 3) 写事务内等待已被消费（条件更新未命中）
        consume_msg = self.slug("evt_consume")
        consume_key = await self._deploy(engine, "msg_consume", _message_catch_xml(consume_msg))
        consume_inst = await self._start(engine, consume_key, "biz_consume")
        consume_id = int(consume_inst.process_id)
        await self._approve(engine, int((await self._pending(consume_id))[0].id))
        consume_wait = (await self._waits(consume_id))[0]

        async def deny_update(_repo: object, _wait_id: int, *, values: object) -> bool:
            del values
            return False

        self.monkeypatch.setattr(WfEventWaitRepository, "transition_if_waiting", deny_update)
        consumed = await events.trigger_event(
            "message",
            consume_msg,
            correlation_key=self.slug("biz_consume"),
            idempotency_key=self.slug("idem_consume"),
        )
        assert consumed.skipped == 1 and consumed.triggered == 0
        assert consumed.instances[0].outcome == "skipped"
        assert consume_wait.status == "waiting"

    def _monkeypatch_attr(self, obj: object, name: str, value: object) -> None:
        self.monkeypatch.setattr(obj, name, value)

    async def test_engine_failure_assignee_failure_and_generic_fallback(self) -> None:
        """快照损坏 / 审批人解析失败 / 通用异常均置 abnormal 并计 failed，等待行保留等待。"""
        engine = self._engine()
        events = self._event_service(engine)
        corrupt_msg = self.slug("evt_corrupt")
        key = await self._deploy(engine, "msg_corrupt", _message_catch_xml(corrupt_msg))
        started = await self._start(engine, key, "biz_corrupt_msg")
        corrupt_id = int(started.process_id)
        await self._approve(engine, int((await self._pending(corrupt_id))[0].id))
        async with _open_session() as session, session.begin():
            row = await WfInstanceRepository(session).get(corrupt_id)
            assert row is not None
            broken = ConcurrentStableDict(row.engine_snapshot)
            broken.set("workflow", "broken")
            await WfInstanceRepository(session).update(corrupt_id, engine_snapshot=broken)
        failed = await events.trigger_event(
            "message",
            corrupt_msg,
            correlation_key=self.slug("biz_corrupt_msg"),
            idempotency_key=self.slug("idem_corrupt_msg"),
        )
        assert failed.status == "failed" and failed.failed == 1
        assert failed.instances[0].outcome == "failed"
        assert (await self._row(corrupt_id)).status == "abnormal"

        # 审批人解析失败（信号捕获流程启动无人工任务，触发后到达人工任务时解析为空）
        empty_resolver = _FixedResolver(ConcurrentStableList())
        empty_engine = self._engine(resolver=empty_resolver)
        empty_events = self._event_service(empty_engine)
        assignee_msg = self.slug("evt_assignee_fail")
        assignee_key = await self._deploy(empty_engine, "msg_assignee", _signal_catch_xml(assignee_msg))
        assignee_inst = await self._start(empty_engine, assignee_key, "biz_assignee_fail")
        assignee_id = int(assignee_inst.process_id)
        assignee_failed = await empty_events.trigger_event(
            "signal",
            assignee_msg,
            idempotency_key=self.slug("idem_assignee_fail"),
        )
        assert assignee_failed.failed == 1 and assignee_failed.status == "failed"
        assert (await self._row(assignee_id)).status == "abnormal"

        # 通用异常（引擎运行器抛出普通异常 / 写事务辅助抛普通异常）
        generic_msg = self.slug("evt_generic_fail")
        generic_key = await self._deploy(engine, "msg_generic", _message_catch_xml(generic_msg))
        generic_inst = await self._start(engine, generic_key, "biz_generic_fail")
        generic_id = int(generic_inst.process_id)
        await self._approve(engine, int((await self._pending(generic_id))[0].id))

        async def explode(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("boom")

        self.monkeypatch.setattr(engine, "_run_wait_event", explode)
        generic_result = await events.trigger_event(
            "message",
            generic_msg,
            correlation_key=self.slug("biz_generic_fail"),
            idempotency_key=self.slug("idem_generic_fail"),
        )
        assert generic_result.failed == 1
        assert (await self._row(generic_id)).status == "abnormal"

        # 写事务内通用异常
        write_msg = self.slug("evt_write_fail")
        write_key = await self._deploy(engine, "msg_write", _message_catch_xml(write_msg))
        write_inst = await self._start(engine, write_key, "biz_write_fail")
        write_id = int(write_inst.process_id)
        await self._approve(engine, int((await self._pending(write_id))[0].id))

        async def write_explode(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("write boom")

        self.monkeypatch.setattr(engine, "_run_wait_event", WorkflowEngineService._run_wait_event.__get__(engine))
        self.monkeypatch.setattr(
            "bms_workflow.domains.workflow.services.event.service.sync_event_waits",
            write_explode,
        )
        write_result = await events.trigger_event(
            "message",
            write_msg,
            correlation_key=self.slug("biz_write_fail"),
            idempotency_key=self.slug("idem_write_fail"),
        )
        assert write_result.failed == 1
        assert (await self._row(write_id)).status == "abnormal"

    async def test_idempotency_envelope_pure_and_trigger_replay(self) -> None:
        """事件触发幂等信封纯函数与 Redis 回执回放 / 冲突 / 处理中 / 保存失败 / 不可用分支。"""
        # 纯函数
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict({"event_type": "message", "event_name": "x"})
        fingerprint = compute_event_fingerprint(fields)
        assert len(fingerprint) == 64
        result = WorkflowEventTriggerResultValue(
            event_type="message",
            event_name="x",
            status="triggered",
            matched=1,
            triggered=1,
            instances=ConcurrentStableList(
                (
                    WorkflowEventInstanceResultValue(
                        wait_id="1",
                        instance_id="2",
                        node_id="n",
                        outcome="triggered",
                        instance_status="running",
                        current_node_id="after",
                    ),
                )
            ),
        )
        payload = event_result_to_payload(result)
        assert payload.get("triggered") == 1
        assert result_from_payload(payload) == result
        envelope = build_event_trigger_envelope(fingerprint=fingerprint, result=payload)
        parsed = parse_event_trigger_envelope(envelope)
        assert parsed is not None and parsed.fingerprint == fingerprint
        assert event_envelope_to_result(parsed) == result
        # 非法信封 / 结果分支
        assert parse_event_trigger_envelope(None) is None
        assert parse_event_trigger_envelope(ConcurrentStableDict({"schema": "other"})) is None
        assert parse_event_trigger_envelope(ConcurrentStableDict({"schema": EVENT_TRIGGER_ENVELOPE_SCHEMA})) is None
        assert (
            parse_event_trigger_envelope(
                ConcurrentStableDict({"schema": EVENT_TRIGGER_ENVELOPE_SCHEMA, "fingerprint": "f", "result": []})
            )
            is None
        )
        assert (
            parse_event_trigger_envelope(
                ConcurrentStableDict(
                    {
                        "schema": EVENT_TRIGGER_ENVELOPE_SCHEMA,
                        "fingerprint": "f",
                        "result": ConcurrentStableDict({"event_type": "message"}),
                    }
                )
            )
            is None
        )
        assert result_from_payload(object()) is None
        bad = ConcurrentStableDict(payload)
        bad.set("matched", -1)
        assert result_from_payload(bad) is None
        bad2 = ConcurrentStableDict(payload)
        bad2.set("instances", "bad")
        assert result_from_payload(bad2) is None
        bad3 = ConcurrentStableDict(payload)
        bad3.set("instances", ConcurrentStableList((ConcurrentStableDict({"wait_id": "1"}),)))
        assert result_from_payload(bad3) is None
        bad4 = ConcurrentStableDict(payload)
        bad4.set("truncated", "yes")
        assert result_from_payload(bad4) is None
        assert EventTriggerEnvelope(fingerprint="f", result=payload).fingerprint == "f"

        # 服务幂等回放 / 冲突 / 处理中 / 保存失败 / 不可用
        engine = self._engine()
        store = _MemoryIdempotency()
        events = self._event_service(engine, idempotency=store)
        msg_name = self.slug("evt_idem")
        key = await self._deploy(engine, "msg_idem", _message_catch_xml(msg_name))
        started = await self._start(engine, key, "biz_idem")
        instance_id = int(started.process_id)
        await self._approve(engine, int((await self._pending(instance_id))[0].id))
        idem_key = self.slug("idem_replay")
        first = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_idem"),
            payload=ConcurrentStableDict({"v": 1}),
            idempotency_key=idem_key,
        )
        assert first.status == "triggered"
        replay = await events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_idem"),
            payload=ConcurrentStableDict({"v": 1}),
            idempotency_key=idem_key,
        )
        assert replay == first
        with pytest.raises(WorkflowDuplicateSubmissionError) as conflict:
            await events.trigger_event(
                "message",
                msg_name,
                correlation_key=self.slug("biz_idem"),
                payload=ConcurrentStableDict({"v": 2}),
                idempotency_key=idem_key,
            )
        assert cast("Any", conflict.value.data).get("reason") == "idempotency_conflict"

        processing_key = self.slug("idem_processing")
        from bms_core.core.context import get_current_tenant
        from bms_core.idempotency.base import build_idempotency_key

        redis_key = build_idempotency_key(key=processing_key, tenant=get_current_tenant())
        store.processing.add(redis_key)
        with pytest.raises(WorkflowDuplicateSubmissionError) as processing:
            await events.trigger_event(
                "message",
                msg_name,
                correlation_key="k",
                idempotency_key=processing_key,
            )
        assert cast("Any", processing.value.data).get("reason") == "duplicate_submission"
        store.processing.discard(redis_key)

        unavailable = _MemoryIdempotency(unavailable=True)
        unavailable_events = self._event_service(engine, idempotency=unavailable)
        with pytest.raises(RedisUnavailableError):
            await unavailable_events.trigger_event(
                "message",
                msg_name,
                correlation_key="k",
                idempotency_key=self.slug("idem_unavailable"),
            )

        save_fail = _MemoryIdempotency(fail_save_once=True, release_error=True)
        fail_events = self._event_service(engine, idempotency=save_fail)
        fail_msg = self.slug("evt_save_fail")
        fail_key = await self._deploy(engine, "msg_save_fail", _message_catch_xml(fail_msg))
        fail_inst = await self._start(engine, fail_key, "biz_save_fail")
        fail_id = int(fail_inst.process_id)
        await self._approve(engine, int((await self._pending(fail_id))[0].id))
        with pytest.raises(RedisUnavailableError):
            await fail_events.trigger_event(
                "message",
                fail_msg,
                correlation_key=self.slug("biz_save_fail"),
                idempotency_key=self.slug("idem_save_fail"),
            )
        # 释放失败只告警（不掩盖保存失败）；等待行已推进不重复推进
        assert (await self._waits(fail_id))[0].status == "triggered"

    async def test_envelope_invalid_item_and_execute_failure_release(self) -> None:
        """信封含非映射条目返回 None；执行体抛出时按占用状态释放或不释放幂等键。"""
        payload = event_result_to_payload(
            WorkflowEventTriggerResultValue(
                event_type="message",
                event_name="x",
                status="triggered",
                matched=1,
                triggered=1,
                instances=ConcurrentStableList(
                    (
                        WorkflowEventInstanceResultValue(
                            wait_id="1",
                            instance_id="2",
                            node_id="n",
                            outcome="triggered",
                            instance_status="running",
                            current_node_id="after",
                        ),
                    )
                ),
            )
        )
        bad_item = ConcurrentStableDict(payload)
        bad_item.set("instances", ConcurrentStableList(("not-a-mapping",)))
        assert result_from_payload(bad_item) is None

        engine = self._engine()
        store = _MemoryIdempotency()
        events = self._event_service(engine, idempotency=store)

        async def explode(_request: object) -> WorkflowEventTriggerResultValue:
            raise RuntimeError("execute boom")

        self.monkeypatch.setattr(events, "_execute_trigger", explode)
        key = self.slug("idem_execute_fail")
        with pytest.raises(RuntimeError):
            await events.trigger_event(
                "message",
                "evt_exec_fail",
                correlation_key="k",
                idempotency_key=key,
            )
        from bms_core.core.context import get_current_tenant
        from bms_core.idempotency.base import build_idempotency_key

        redis_key = build_idempotency_key(key=key, tenant=get_current_tenant())
        assert redis_key in store.released

        plain_events = self._event_service(engine)
        self.monkeypatch.setattr(plain_events, "_execute_trigger", explode)
        with pytest.raises(RuntimeError):
            await plain_events.trigger_event("message", "evt_exec_fail", correlation_key="k")

    async def test_cleanup_scan_skip_and_resolve_false_branch(self) -> None:
        """清理软删未命中计数 0；扫描非命中结果计 skipped；审批人反向索引无条件跳过。"""
        engine = self._engine()
        events = self._event_service(engine)
        now = utc_now()

        async def fake_terminal(_repo: object, _cutoff: datetime, *, limit: int) -> ConcurrentStableList[Any]:
            del limit
            return ConcurrentStableList((SimpleNamespace(id=1),))

        async def fake_soft_delete(_repo: object, _row_id: int) -> bool:
            return False

        self.monkeypatch.setattr(WfEventWaitRepository, "list_terminal_before", fake_terminal)
        self.monkeypatch.setattr(WfEventWaitRepository, "soft_delete", fake_soft_delete)
        assert await events.cleanup_terminal_waits(retention_days=1, limit=1) == 0

        async def fake_due(_repo: object, _now: datetime, *, limit: int) -> ConcurrentStableList[Any]:
            del limit
            return ConcurrentStableList((SimpleNamespace(id=2),))

        async def fake_process(_wait: object, *, job_ref: str) -> str:
            del job_ref
            return "skipped"

        async def fake_cleanup(*, retention_days: int = 30, limit: int = 500) -> int:
            del retention_days, limit
            return 0

        self.monkeypatch.setattr(WfEventWaitRepository, "list_due_timers", fake_due)
        self.monkeypatch.setattr(events, "_process_timer_wait", fake_process)
        self.monkeypatch.setattr(events, "cleanup_terminal_waits", fake_cleanup)
        summary = await events.scan_due_timers(job_ref="skip-branch", limit=1, retention_days=1)
        assert (summary.scanned, summary.skipped, summary.triggered) == (1, 1, 0)
        assert now is not None

        prepared = SimpleNamespace(
            previous_task_index=ConcurrentStableDict({"missing-task": "uuid"}),
            ready_tasks=ConcurrentStableList(),
            node_configs=ConcurrentStableDict(),
        )
        resolved = await events._resolve_for_event(instance_id=987654321, prepared=prepared, initiator_id=1)
        assert len(resolved) == 0

    async def test_helper_fallbacks_and_payload_serialization_error(self) -> None:
        """原因 / 状态辅助回落、负载序列化异常与异常置位失败兜底。"""
        assert service_module._outcome_of_status("expired") == "expired"
        assert service_module._outcome_of_status("canceled") == "canceled"
        assert service_module._outcome_of_status("triggered") == "skipped"
        assert service_module._reason_of(WorkflowEngineError("no-data")) == "engine_error"
        assert service_module._reason_of(WorkflowEngineError("bad-reason", data={"reason": 123})) == "engine_error"
        assert service_module._reason_of(WorkflowEngineError("list-data", data=["x"])) == "engine_error"
        assert service_module._reason_of(WorkflowEngineError("ok", data={"reason": "engine_error"})) == "engine_error"

        engine = self._engine()
        events = self._event_service(engine)

        def bad_dumps(*_args: object, **_kwargs: object) -> str:
            raise TypeError("not serializable")

        self.monkeypatch.setattr(service_module, "json", SimpleNamespace(dumps=bad_dumps))
        with pytest.raises(ParamError) as bad_payload:
            await events.trigger_event(
                "message",
                "evt_payload_fail",
                correlation_key="k",
                payload=ConcurrentStableDict({"a": 1}),
            )
        assert cast("Any", bad_payload.value.data).get("reason") == "event_payload_invalid"

        async def fail_mark(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("mark down")

        self.monkeypatch.setattr(engine, "_mark_abnormal", fail_mark)
        await events._mark_failed(
            instance_id=1,
            expected_version=1,
            reason="engine_error",
            error=WorkflowEngineError("boom"),
            event_type="message",
            event_name="evt_x",
        )

    async def test_orphan_missing_rows_and_non_running_outcomes(self) -> None:
        """缺实例 / 运行中无等待行 / 非运行多类结果映射与空过期集合分支。"""
        engine = self._engine()
        events = self._event_service(engine)
        helper_msg = self.slug("evt_helper_base")
        helper_key = await self._deploy(engine, "msg_helper_base", _message_catch_xml(helper_msg))
        helper_inst = await self._start(engine, helper_key, "biz_helper_base")
        helper_id = int(helper_inst.process_id)
        await self._approve(engine, int((await self._pending(helper_id))[0].id))
        base_node = next(node for node in await self._nodes(helper_id) if node.node_type == "intermediateCatchEvent")

        orphan_inst = 999999999999999901
        orphan_msg = self.slug("evt_orphan_mix")
        async with _open_session() as session, session.begin():
            canceled_row = await WfEventWaitRepository(session).create(
                instance_id=orphan_inst,
                node_instance_id=int(base_node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=orphan_msg,
                correlation_key="k",
                due_at=None,
                status="canceled",
                triggered_at=utc_now(),
                trigger_ref="done",
                payload=ConcurrentStableDict(),
            )
            canceled_row_id = int(canceled_row.id)
        missing_row_id = canceled_row_id + 8888888

        async def find_orphan(_request: object) -> tuple[ConcurrentStableList[WfEventWait], bool]:
            rows: ConcurrentStableList[WfEventWait] = ConcurrentStableList(
                (
                    cast(
                        "WfEventWait",
                        SimpleNamespace(id=missing_row_id, instance_id=orphan_inst, node_id="wait_msg"),
                    ),
                    canceled_row,
                )
            )
            return rows, False

        self.monkeypatch.setattr(events, "_find_candidates", find_orphan)
        orphan_result = await events.trigger_event("message", orphan_msg, correlation_key="k")
        assert orphan_result.status == "canceled"
        assert (orphan_result.matched, orphan_result.canceled, orphan_result.skipped) == (2, 1, 1)
        assert {item.outcome for item in orphan_result.instances} == {"canceled", "skipped"}

        run_msg = self.slug("evt_running_nonwaiting")
        run_key = await self._deploy(engine, "msg_running_nonwaiting", _message_catch_xml(run_msg))
        run_inst = await self._start(engine, run_key, "biz_running_nonwaiting")
        run_id = int(run_inst.process_id)
        await self._approve(engine, int((await self._pending(run_id))[0].id))
        wait_row = (await self._waits(run_id))[0]
        run_wait_id = int(wait_row.id)
        async with _open_session() as session, session.begin():
            repo = WfEventWaitRepository(session)
            assert await repo.transition_if_waiting(
                run_wait_id,
                values=service_module._values(status="canceled"),
            )
            canceled_running = await repo.get(run_wait_id)
        assert canceled_running is not None
        missing_run_id = run_wait_id + 7777777

        async def find_running(_request: object) -> tuple[ConcurrentStableList[WfEventWait], bool]:
            return (
                ConcurrentStableList(
                    (
                        canceled_running,
                        cast(
                            "WfEventWait",
                            SimpleNamespace(id=missing_run_id, instance_id=run_id, node_id="wait_msg"),
                        ),
                    )
                ),
                False,
            )

        self.monkeypatch.setattr(events, "_find_candidates", find_running)
        running_result = await events.trigger_event("message", run_msg, correlation_key="k")
        assert running_result.status == "canceled"
        assert (running_result.canceled, running_result.skipped, running_result.triggered) == (1, 1, 0)
        assert {item.outcome for item in running_result.instances} == {"canceled", "skipped"}

        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                run_id,
                status="abnormal",
                abnormal_reason="engine_error: 模拟",
                ended_at=utc_now(),
            )
        non_running_result = await events.trigger_event("message", run_msg, correlation_key="k")
        assert non_running_result.status == "canceled"
        assert (non_running_result.canceled, non_running_result.skipped) == (1, 1)
        assert {item.outcome for item in non_running_result.instances} == {"canceled", "skipped"}
        assert non_running_result.instances[0].instance_status == "abnormal"

    async def test_truncation_and_parallel_wait_reuse_with_finish_event(self) -> None:
        """上限截断保留其余等待行；并行分支复用等待节点 / 等待行并更新关联键后完成实例。"""
        engine = self._engine()
        sig_name = self.slug("evt_truncated_sig")
        sig_key = await self._deploy(engine, "sig_truncated", _signal_catch_xml(sig_name))
        first = await self._start(engine, sig_key, "biz_trunc_one")
        second = await self._start(engine, sig_key, "biz_trunc_two")
        first_id = int(first.process_id)
        second_id = int(second.process_id)
        limited_events = self._event_service(engine, max_matches=1)
        truncated = await limited_events.trigger_event(
            "signal",
            sig_name,
            idempotency_key=self.slug("idem_truncated_one"),
        )
        assert truncated.truncated is True
        assert truncated.matched == 1 and truncated.triggered == 1 and len(truncated.instances) == 1
        remaining_counts = [
            sum(1 for wait in await self._waits(instance_id) if wait.status == "waiting")
            for instance_id in (first_id, second_id)
        ]
        assert sum(remaining_counts) == 1
        second_trigger = await limited_events.trigger_event(
            "signal",
            sig_name,
            idempotency_key=self.slug("idem_truncated_two"),
        )
        assert second_trigger.triggered == 1 and second_trigger.truncated is False

        msg_name = self.slug("evt_parallel_finish")
        key = await self._deploy(engine, "parallel_finish", _parallel_message_xml(msg_name))
        biz = self.slug("biz_parallel_finish")
        started = await self._start(engine, key, "biz_parallel_finish")
        instance_id = int(started.process_id)
        wait_before = (await self._waits(instance_id))[0]
        assert (wait_before.node_id, wait_before.status, wait_before.correlation_key) == (
            "wait_msg",
            "waiting",
            biz,
        )
        other1 = next(task for task in await self._pending(instance_id) if task.node_id == "other1")
        await engine.complete_task(str(int(other1.id)), action=WorkflowAction.APPROVE, variables=None)
        wait_same = (await self._waits(instance_id))[0]
        assert int(wait_same.id) == int(wait_before.id)
        assert wait_same.correlation_key == biz and wait_same.status == "waiting"
        changed = self.slug("corr_parallel_changed")
        other2 = next(task for task in await self._pending(instance_id) if task.node_id == "other2")
        await engine.complete_task(
            str(int(other2.id)),
            action=WorkflowAction.APPROVE,
            variables=ConcurrentStableDict({"correlation_key": changed}),
        )
        wait_after = (await self._waits(instance_id))[0]
        assert int(wait_after.id) == int(wait_before.id)
        assert wait_after.correlation_key == changed and wait_after.status == "waiting"
        finished = await self._event_service(engine).trigger_event(
            "message",
            msg_name,
            correlation_key=changed,
            idempotency_key=self.slug("idem_parallel_finish"),
        )
        assert finished.status == "triggered" and finished.triggered == 1
        assert finished.instances[0].outcome == "triggered"
        assert finished.instances[0].instance_status == "finished"
        row = await self._row(instance_id)
        assert row is not None and row.status == "finished"

    async def test_duplicate_wait_rows_reuse_anchor_branches(self) -> None:
        """同步等待时遇到重复活跃事件节点 / 重复等待键走复用分支并收敛多余行。"""
        engine = self._engine()
        msg_name = self.slug("evt_duplicate_anchor")
        key = await self._deploy(engine, "msg_duplicate_anchor", _message_catch_xml(msg_name))
        biz = self.slug("biz_duplicate_anchor")
        started = await self._start(engine, key, "biz_duplicate_anchor")
        instance_id = int(started.process_id)
        await self._approve(engine, int((await self._pending(instance_id))[0].id))
        wait_row = (await self._waits(instance_id))[0]
        nodes = await self._nodes(instance_id)
        event_node = next(node for node in nodes if node.node_type == "intermediateCatchEvent")
        now = utc_now()
        async with _open_session() as session, session.begin():
            extra_node = await WfInstanceNodeRepository(session).create(
                instance_id=instance_id,
                node_id="wait_msg",
                node_name="等消息",
                node_type="intermediateCatchEvent",
                occurrence=2,
                sequence_no=max(int(node.sequence_no) for node in nodes) + 1,
                status="active",
                sign_type="any",
                signed_total=0,
                signed_done=0,
                assignees=ConcurrentStableList(),
                rejected_target_node_id=None,
                entered_at=now,
                completed_at=None,
            )
            extra_wait = await WfEventWaitRepository(session).create(
                instance_id=instance_id,
                node_instance_id=int(event_node.id),
                node_id="wait_msg",
                event_type="message",
                event_name=msg_name,
                correlation_key=biz,
                due_at=None,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            extra_node_id = int(extra_node.id)
            extra_wait_id = int(extra_wait.id)
        descriptor = WaitingEvent(
            node_id="wait_msg",
            node_name="等消息",
            node_type="intermediateCatchEvent",
            event_type="message",
            event_name=msg_name,
            due_at=None,
            correlation_value=None,
        )
        async with _open_session() as session, session.begin():
            await sync_event_waits(
                session,
                instance_id=instance_id,
                descriptors=ConcurrentStableList((descriptor,)),
                business_id=biz,
                now=now,
            )
        async with _open_session() as session:
            nodes_after = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            wait_after = await WfEventWaitRepository(session).get(extra_wait_id)
            node_after = next(node for node in nodes_after if int(node.id) == extra_node_id)
        assert node_after.status == "skipped"
        assert wait_after is not None and wait_after.status == "canceled"
        assert int(wait_row.id) > 0

    async def test_concurrent_changes_cas_false_and_write_engine_error(self) -> None:
        """写事务复判状态 / 版本变化置 skipped、CAS 失败回滚跳过、引擎写异常置 abnormal。"""
        # 1) 写事务前状态已变化
        engine_s = self._engine()
        events_s = self._event_service(engine_s)
        msg_s = self.slug("evt_state_change")
        key_s = await self._deploy(engine_s, "msg_state_change", _message_catch_xml(msg_s))
        biz_s = self.slug("biz_state_change")
        inst_s = await self._start(engine_s, key_s, "biz_state_change")
        id_s = int(inst_s.process_id)
        await self._approve(engine_s, int((await self._pending(id_s))[0].id))
        original_run_s = cast("Any", engine_s._run_wait_event)

        async def mutate_status(*args: object, **kwargs: object) -> Any:
            prepared = await original_run_s(*args, **kwargs)
            async with _open_session() as session, session.begin():
                await WfInstanceRepository(session).update(id_s, status="finished", ended_at=utc_now())
            return prepared

        self.monkeypatch.setattr(engine_s, "_run_wait_event", mutate_status)
        state_result = await events_s.trigger_event(
            "message",
            msg_s,
            correlation_key=biz_s,
            idempotency_key=self.slug("idem_state_change"),
        )
        assert state_result.status == "skipped" and state_result.skipped == 1
        assert (await self._waits(id_s))[0].status == "waiting"

        # 2) 写事务前版本已变化
        engine_v = self._engine()
        events_v = self._event_service(engine_v)
        msg_v = self.slug("evt_version_change")
        key_v = await self._deploy(engine_v, "msg_version_change", _message_catch_xml(msg_v))
        biz_v = self.slug("biz_version_change")
        inst_v = await self._start(engine_v, key_v, "biz_version_change")
        id_v = int(inst_v.process_id)
        await self._approve(engine_v, int((await self._pending(id_v))[0].id))
        original_run_v = cast("Any", engine_v._run_wait_event)

        async def mutate_version(*args: object, **kwargs: object) -> Any:
            prepared = await original_run_v(*args, **kwargs)
            async with _open_session() as session, session.begin():
                await WfInstanceRepository(session).update(id_v, current_node_name="concurrent-bump")
            return prepared

        self.monkeypatch.setattr(engine_v, "_run_wait_event", mutate_version)
        version_result = await events_v.trigger_event(
            "message",
            msg_v,
            correlation_key=biz_v,
            idempotency_key=self.slug("idem_version_change"),
        )
        assert version_result.status == "skipped" and version_result.skipped == 1

        # 3) 写事务内引擎异常置实例 abnormal
        engine_w = self._engine()
        events_w = self._event_service(engine_w)
        msg_w = self.slug("evt_write_engine_error")
        key_w = await self._deploy(engine_w, "msg_write_engine_error", _message_catch_xml(msg_w))
        biz_w = self.slug("biz_write_engine_error")
        inst_w = await self._start(engine_w, key_w, "biz_write_engine_error")
        id_w = int(inst_w.process_id)
        await self._approve(engine_w, int((await self._pending(id_w))[0].id))

        async def fail_sync(*_args: object, **_kwargs: object) -> Any:
            raise WorkflowEngineError("同步写异常", data={"reason": "engine_error"})

        self.monkeypatch.setattr(engine_w, "_sync_ready_tasks", fail_sync)
        write_result = await events_w.trigger_event(
            "message",
            msg_w,
            correlation_key=biz_w,
            idempotency_key=self.slug("idem_write_engine_error"),
        )
        assert write_result.status == "failed" and write_result.failed == 1
        assert write_result.instances[0].outcome == "failed"
        assert write_result.instances[0].instance_status == "abnormal"
        row_w = await self._row(id_w)
        assert row_w is not None and row_w.status == "abnormal"

        # 4) 条件迁移部分失败且 CAS 更新返回 False 时回滚并统一跳过
        engine_c = self._engine()
        events_c = self._event_service(engine_c)
        msg_c = self.slug("evt_cas_false")
        key_c = await self._deploy(engine_c, "msg_cas_false", _message_catch_xml(msg_c))
        biz_c = self.slug("biz_cas_false")
        inst_c = await self._start(engine_c, key_c, "biz_cas_false")
        id_c = int(inst_c.process_id)
        await self._approve(engine_c, int((await self._pending(id_c))[0].id))
        wait_c = (await self._waits(id_c))[0]
        async with _open_session() as session, session.begin():
            extra_wait = await WfEventWaitRepository(session).create(
                instance_id=id_c,
                node_instance_id=int(wait_c.node_instance_id),
                node_id="wait_msg",
                event_type="message",
                event_name=msg_c,
                correlation_key=biz_c,
                due_at=None,
                status="waiting",
                triggered_at=None,
                trigger_ref=None,
                payload=ConcurrentStableDict(),
            )
            extra_wait_id = int(extra_wait.id)
        original_transition = WfEventWaitRepository.transition_if_waiting

        async def selective_transition(
            repo_self: WfEventWaitRepository,
            wait_id: int,
            *,
            values: ConcurrentStableDict[str, object],
        ) -> bool:
            if int(wait_id) == extra_wait_id and values.get("status") == "triggered":
                return False
            return await original_transition(repo_self, wait_id, values=values)

        async def cas_false(_repo: object, *_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfEventWaitRepository, "transition_if_waiting", selective_transition)
        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        cas_result = await events_c.trigger_event(
            "message",
            msg_c,
            correlation_key=biz_c,
            idempotency_key=self.slug("idem_cas_false"),
        )
        assert cas_result.status == "skipped"
        assert (cas_result.matched, cas_result.skipped, cas_result.triggered) == (2, 2, 0)
        assert {item.outcome for item in cas_result.instances} == {"skipped"}
        assert all(wait.status == "waiting" for wait in await self._waits(id_c))

    async def test_repository_limit_none_and_schema_defaults(self) -> None:
        """仓储消息 / 信号列表在不限条数时分支；响应模型缺省结果列表由工厂生成。"""
        engine = self._engine()
        key = await self._deploy(engine, "msg_repo_limit", _message_catch_xml(self.slug("evt_repo_base")))
        biz = self.slug("biz_repo_limit")
        started = await self._start(engine, key, "biz_repo_limit")
        await self._approve(engine, int((await self._pending(int(started.process_id)))[0].id))
        async with _open_session() as session:
            repo = WfEventWaitRepository(session)
            message_rows = await repo.list_waiting_messages(
                self.slug("evt_repo_base"),
                correlation_key=biz,
                limit=None,
            )
            signal_rows = await repo.list_waiting_signals(self.slug("evt_repo_sig_none"), limit=None)
        assert len(message_rows) >= 1
        assert len(signal_rows) == 0
        schema = SchemaResult(event_type="signal", event_name="x", status="unmatched")
        assert list(schema.instances) == []


class TestTriggerConcurrencyAndApi(_MessageCase):
    """与审批动作并发、内部 HTTP 触发契约与鉴权。"""

    async def test_concurrent_trigger_with_approval_is_serialized(self) -> None:
        """边界消息触发与主任务同意并发经实例锁串行，状态一致且只推进一次。"""
        engine = self._engine(lock=MemoryDistributedLock())
        events = self._event_service(engine)
        msg_name = self.slug("evt_concurrent")
        key = await self._deploy(engine, "msg_concurrent", _boundary_message_xml(msg_name, interrupting=True))
        started = await self._start(engine, key, "biz_concurrent")
        instance_id = int(started.process_id)
        review_task = next(task for task in await self._pending(instance_id) if task.node_id == "review")
        approve_coro = engine.complete_task(str(int(review_task.id)), action=WorkflowAction.APPROVE)
        trigger_coro = events.trigger_event(
            "message",
            msg_name,
            correlation_key=self.slug("biz_concurrent"),
            idempotency_key=self.slug("idem_concurrent"),
        )
        results = await asyncio.gather(approve_coro, trigger_coro, return_exceptions=True)
        approve_result, trigger_result = results
        if isinstance(approve_result, Exception):
            assert isinstance(approve_result, WorkflowTaskActionError)
        else:
            assert isinstance(approve_result, ProcessInstance)
        assert isinstance(trigger_result, WorkflowEventTriggerResultValue)
        assert trigger_result.status in ("triggered", "canceled", "skipped")
        row = await self._row(instance_id)
        assert row is not None and row.status in ("running", "finished")
        pending = await self._pending(instance_id)
        assert any(task.node_id in ("after_msg", "main_next") for task in pending) or row.status == "finished"

        # 先同意后触发：等待已取消，触发为未匹配 / 已取消
        msg_seq = self.slug("evt_seq")
        seq_key = await self._deploy(engine, "msg_seq", _boundary_message_xml(msg_seq, interrupting=True))
        seq_inst = await self._start(engine, seq_key, "biz_seq")
        seq_id = int(seq_inst.process_id)
        review_seq = next(task for task in await self._pending(seq_id) if task.node_id == "review")
        await self._approve(engine, int(review_seq.id))
        seq_trigger = await events.trigger_event(
            "message",
            msg_seq,
            correlation_key=self.slug("biz_seq"),
            idempotency_key=self.slug("idem_seq"),
        )
        assert seq_trigger.status == "unmatched"

    async def test_internal_trigger_route_permissions_and_result_mapping(self) -> None:
        """内部事件触发路由仅挂共享服务身份依赖，路由聚合注册契约路径。"""
        routes = [route for route in event_internal_router.routes if isinstance(route, APIRoute)]
        assert [route.path for route in routes] == ["/wf/internal/events/trigger"]
        assert routes[0].methods == {"POST"}
        assert event_api.CAPABILITY_WORKFLOW_EVENT_TRIGGER == "workflow.workflow.event-trigger"
        default_schema = SchemaResult(event_type="message", event_name="x", status="unmatched")
        assert list(default_schema.instances) == []
        schema = SchemaResult(
            event_type="message",
            event_name="x",
            status="unmatched",
            matched=0,
            triggered=0,
            skipped=0,
            expired=0,
            canceled=0,
            failed=0,
            truncated=False,
            instances=ConcurrentStableList(),
        )
        assert schema.status == "unmatched"
        assert EventTriggerRequest(event_type="signal", event_name="x").event_type == "signal"


class TestTriggerApiHttp(WorkflowCase):
    """内部触发端点 HTTP 契约：服务身份鉴权、幂等头、响应结构与错误码。"""

    async def _pending(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self.http.post("/api/v1/wf/processes", json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self.http.post(f"/api/v1/wf/processes/{key}/deploy")
        self.assert_no_error(deployed)

    async def test_internal_trigger_auth_and_idempotency_contract(self) -> None:
        """无令牌 / 用户令牌 401；网关票据 / 空主体 403+30001；服务身份成功 / 幂等回放 / 冲突 / 参数校验。"""
        msg_name = self.slug("api_evt_msg")
        key = self.slug("api_evt_flow")
        await self._publish(key, _message_catch_xml(msg_name))
        biz = self.slug("api_evt_biz")
        started = await self.http.post(
            "/api/v1/wf/instances",
            json={"definition_key": key, "business_type": "test_bill", "business_id": biz},
            headers={"Idempotency-Key": self.slug("api_start_idem")},
        )
        self.assert_no_error(started)
        instance_id = int(started.json()["data"]["id"])
        async with _open_session() as session, session.begin():
            pass
        tasks = await self._pending(instance_id)
        apply_task = tasks[0]
        approved = await self.http.post(
            f"/api/v1/wf/tasks/{int(apply_task.id)}/approve",
            json={"action": "approve"},
            headers={"Idempotency-Key": self.slug("api_apply_idem")},
        )
        self.assert_no_error(approved)
        payload = {"event_type": "message", "event_name": msg_name, "correlation_key": biz, "payload": {"ok": True}}
        headers = {"Idempotency-Key": self.slug("api_trigger_idem")}
        path = "/api/v1/wf/internal/events/trigger"
        # 鉴权失败
        no_token = await self.http.post(path, json=payload, headers={"Authorization": "", **headers})
        assert no_token.status_code == 401
        user_token = await self.http.post(path, json=payload, headers=headers)
        assert user_token.status_code == 401
        async with service_http("workflow", "gateway") as gateway_client:
            gateway = await gateway_client.post(path, json=payload, headers=headers)
        assert gateway.status_code == 403
        assert gateway.json()["code"] == 30001
        async with service_http("workflow", "") as empty_client:
            empty = await empty_client.post(path, json=payload, headers=headers)
        assert empty.status_code == 401
        assert empty.json()["code"] == 20001
        # 请求头缺失 / 空 / 超长
        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            missing = await client.post(path, json=payload)
            assert missing.json()["code"] == 10001
            blank = await client.post(path, json=payload, headers={"Idempotency-Key": ""})
            assert blank.json()["code"] == 10001
            long_key = await client.post(path, json=payload, headers={"Idempotency-Key": "k" * 129})
            assert long_key.json()["code"] == 10001
            bad_type = await client.post(path, json={"event_type": "timer", "event_name": "x"}, headers=headers)
            assert bad_type.json()["code"] == 10001
            success = await client.post(path, json=payload, headers=headers)
            self.assert_no_error(success)
            data = success.json()["data"]
            assert data["status"] == "triggered" and data["matched"] == 1 and data["triggered"] == 1
            assert isinstance(data["instances"][0]["wait_id"], str)
            assert isinstance(data["instances"][0]["instance_id"], str)
            replay = await client.post(path, json=payload, headers=headers)
            self.assert_no_error(replay)
            assert replay.json()["data"] == data
            conflict = await client.post(
                path,
                json={**payload, "payload": {"ok": False}},
                headers=headers,
            )
            assert conflict.json()["code"] == 60005
            assert conflict.json()["data"].get("reason") == "idempotency_conflict"
            unmatched = await client.post(
                path,
                json={"event_type": "signal", "event_name": self.slug("api_unknown_sig")},
                headers={"Idempotency-Key": self.slug("api_unmatched_idem")},
            )
            self.assert_no_error(unmatched)
            assert unmatched.json()["data"]["status"] == "unmatched"
        # 触发后任务推进并写等待状态
        pending_after = await self._pending(instance_id)
        assert [task.node_id for task in pending_after] == ["after"]


class TestEventServiceUnitHelpers(ServiceUnitCase):
    """作业事件服务构造辅助 / 锁选择 / 客户端回落 / 空引擎占位。"""

    async def test_null_engine_trigger_event_placeholder(self) -> None:
        """NullWorkflowEngine 事件触发占位返回 unmatched 且无副作用。"""
        engine = NullWorkflowEngine()
        result = await engine.trigger_event(
            "signal",
            "sig",
            correlation_key="k",
            business_type="t",
            business_id="b",
            payload=ConcurrentStableDict({"a": 1}),
            trigger_ref="r",
            idempotency_key="i",
        )
        assert result.status == "unmatched"
        assert (result.event_type, result.event_name) == ("signal", "sig")
        assert result.matched == 0 and result.triggered == 0
        assert list(result.instances) == []

    async def test_event_job_lock_selection_and_client_fallback(self) -> None:
        """作业锁按配置选择 redis / memory / null；服务客户端不可用时回落空实现。"""
        from bms_core.core.config import Settings
        from bms_core.servicecall.null import NullServiceClient
        from bms_workflow.domains.workflow.services.event import jobs as job_module

        redis_settings = Settings.model_validate({"distributed_lock": {"provider": "redis"}})
        assert isinstance(job_module._lock_of(redis_settings), job_module.RedisDistributedLock)
        memory_settings = Settings.model_validate({"distributed_lock": {"provider": "memory"}})
        assert isinstance(job_module._lock_of(memory_settings), MemoryDistributedLock)
        null_settings = Settings.model_validate({"distributed_lock": {"provider": ""}})
        assert isinstance(job_module._lock_of(null_settings), NullDistributedLock)

        def fail_client() -> object:
            raise __import__("bms_core.core.exceptions", fromlist=["ServiceUnavailableError"]).ServiceUnavailableError(
                "no client"
            )

        self.monkeypatch.setattr(job_module, "build_service_client", fail_client)
        client = await job_module._service_client_or_null()
        assert isinstance(client, NullServiceClient)

    async def test_build_event_service_for_job_default_factory(self) -> None:
        """默认作业服务工厂构造完整事件服务并在退出时释放可关闭资源。"""
        from bms_core.core.config import get_settings
        from bms_workflow.domains.workflow.services.event import jobs as job_module

        closed: ConcurrentStableList[str] = ConcurrentStableList()

        class _Lock:
            async def aclose(self) -> None:
                closed.add("lock")

        class _Client:
            pass

        lock = _Lock()
        opened: ConcurrentStableList[str] = ConcurrentStableList()

        @contextlib.asynccontextmanager
        async def fake_session_scope(_registry: object, *, db_key: str, factory: object) -> AsyncGenerator[Any]:
            del factory
            opened.add(db_key)
            yield SimpleNamespace()

        def fake_plugins(_settings: object) -> None:
            return None

        def fake_lock(_settings: object) -> object:
            return lock

        def fake_client() -> object:
            return _Client()

        self.monkeypatch.setattr(job_module, "ensure_job_plugins", fake_plugins)
        self.monkeypatch.setattr(job_module, "_lock_of", fake_lock)
        self.monkeypatch.setattr(job_module, "build_service_client", fake_client)
        self.monkeypatch.setattr(job_module, "session_scope", fake_session_scope)
        ctx = SimpleNamespace(job_id=9, db_key="default")
        settings = get_settings()
        async with job_module.build_event_service_for_job(cast("Any", ctx), settings) as service:
            assert isinstance(service, WorkflowEventService)
            async with service._engine._sessions() as session:
                assert isinstance(session, SimpleNamespace)
        assert list(closed) == ["lock"]
        assert list(opened) == ["default"]


class TestSpiffRuntimeEventHelpers(ServiceUnitCase):
    """Spiff 适配事件辅助：定时解析、等待描述筛选、定时投递与周期定时回退分支。"""

    def test_parse_due_at_variants_and_timeout_classification(self) -> None:
        """定时到期接受 naive / aware 时间与带时区 ISO 字符串；表达式超时正确分类。"""
        from bms_workflow.domains.workflow.services.engine import spiff_runtime as runtime_module
        from bms_workflow.domains.workflow.services.expression.issues import ExpressionError
        from bms_workflow.domains.workflow.services.expression.limits import EXPRESSION_TIMEOUT

        naive = datetime(2026, 12, 21, 10, 0, 0)
        aware = datetime(2026, 12, 21, 10, 0, 0, tzinfo=UTC)
        assert runtime_module._parse_due_at(naive) == naive
        assert runtime_module._parse_due_at(aware) == naive
        assert runtime_module._parse_due_at("2026-12-21T10:00:00") == naive
        assert runtime_module._parse_due_at("2026-12-21T18:00:00+08:00") == naive
        with pytest.raises(WorkflowEngineError):
            runtime_module._parse_due_at("   ")
        assert classify_expression_error(ExpressionError(EXPRESSION_TIMEOUT, "timeout")) == "expression_timeout"

    def test_waiting_events_definition_branches(self) -> None:
        """等待描述过滤已触发 / 无定义 / 非等待任务，兼容多定义跳过与周期定时映射值。"""

        class _FakeTask:
            def __init__(
                self,
                name: str,
                definition: object,
                *,
                state: object = TaskState.WAITING,
                internal: ConcurrentStableDict[str, object] | None = None,
            ) -> None:
                self.id = f"id-{name}"
                self.state = state
                self.workflow = None
                self.internal_data = dict(internal or {})
                self.task_spec = SimpleNamespace(name=name, bpmn_name=name, event_definition=definition)

            def _get_internal_data(self, key: str, default: object = None) -> object:
                return self.internal_data.get(key, default)

            def _set_internal_data(self, **values: object) -> None:
                self.internal_data.update(values)

        msg_def = MessageEventDefinition("msg_branch")
        sig_def = SignalEventDefinition("sig_branch")
        cycle_def = CycleTimerEventDefinition("cycle", "R1/PT1S")
        tasks = [
            _FakeTask("ready", msg_def, state=TaskState.READY),
            _FakeTask("no_def", None),
            _FakeTask("unsupported", object()),
            _FakeTask("multi", MultipleEventDefinition([msg_def, object(), sig_def])),
            _FakeTask(
                "cycle",
                cycle_def,
                internal=ConcurrentStableDict(
                    {"event_value": {"cycles": 0, "next": "2026-12-21T10:00:00+00:00", "duration": 60.0}}
                ),
            ),
            _FakeTask("fired", msg_def, internal=ConcurrentStableDict({"event_fired": True})),
        ]
        workflow = SimpleNamespace(
            data={"correlation_key": "   "},
            event_manager=SimpleNamespace(tasks={task.id: task for task in tasks}),
        )
        waiting = SpiffRuntime().waiting_events(cast("Any", workflow))
        assert [(item.event_type, item.event_name, item.node_id) for item in waiting] == [
            ("message", "msg_branch", "multi"),
            ("signal", "sig_branch", "multi"),
            ("timer", "", "cycle"),
        ]
        assert waiting[2].due_at == datetime(2026, 12, 21, 10, 0, 0)
        assert all(item.correlation_value is None for item in waiting)

    def test_deliver_wait_event_and_timer_branches(self) -> None:
        """非法类型 / 空事件名 / 定时任务不匹配 / 无定时任务返回 0。"""
        runtime = SpiffRuntime()
        message_wf = runtime.create_workflow(_message_catch_xml("rt_message_only"))
        assert runtime.deliver_wait_event(cast("Any", message_wf), event_type="bogus") == 0
        assert runtime.deliver_wait_event(message_wf, event_type="message", event_name="") == 0
        signal_wf = runtime.create_workflow(_signal_catch_xml("rt_signal_only"))
        assert runtime.deliver_wait_event(signal_wf, event_type="timer") == 0
        timer_wf = runtime.create_workflow(_timer_runtime_xml())
        assert runtime.deliver_wait_event(timer_wf, event_type="timer", node_id="other_node") == 0
        gateway_wf = runtime.create_workflow(_gateway_message_xml("rt_gw_msg", "rt_gw_sig"))
        assert runtime.deliver_wait_event(gateway_wf, event_type="timer") == 0

    def test_cycle_timer_fire_fallback_branches(self) -> None:
        """周期定时缺事件值 / 非法计数直接推进；刷新后值消失时循环重试至上限。"""

        class _CycleTask:
            def __init__(self, data: ConcurrentStableDict[str, object]) -> None:
                self.id = "cycle-task"
                self.internal_data = dict(data)

            def _set_internal_data(self, **values: object) -> None:
                self.internal_data.update(values)

        class _CycleWorkflow:
            def __init__(self, task: _CycleTask, *, clear_on_refresh: bool = False) -> None:
                self.event_manager = SimpleNamespace(tasks={task.id: task})
                self.task = task
                self.clear_on_refresh = clear_on_refresh
                self.refresh_count = 0
                self.step_count = 0

            def refresh_timers(self) -> None:
                self.refresh_count += 1
                if self.clear_on_refresh:
                    self.task.internal_data.pop("event_value", None)

            def do_engine_steps(self) -> None:
                self.step_count += 1

        runtime = SpiffRuntime()
        missing_task = _CycleTask(ConcurrentStableDict({"event_value": "not-a-mapping"}))
        missing_wf = _CycleWorkflow(missing_task)
        runtime._fire_cycle_timer(cast("Any", missing_wf), missing_task)
        assert (missing_wf.refresh_count, missing_wf.step_count) == (1, 1)

        broken_task = _CycleTask(
            ConcurrentStableDict(
                {"event_value": {"cycles": "bad", "duration": "bad", "next": "2026-12-21T10:00:00+00:00"}}
            )
        )
        broken_wf = _CycleWorkflow(broken_task)
        runtime._fire_cycle_timer(cast("Any", broken_wf), broken_task)
        assert (broken_wf.refresh_count, broken_wf.step_count) == (1, 1)

        last_task = _CycleTask(
            ConcurrentStableDict({"event_value": {"cycles": 1, "duration": 60.0, "next": "2026-12-21T10:00:00+00:00"}})
        )
        last_wf = _CycleWorkflow(last_task, clear_on_refresh=True)
        runtime._fire_cycle_timer(cast("Any", last_wf), last_task)
        assert (last_wf.refresh_count, last_wf.step_count) == (4, 1)
