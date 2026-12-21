"""流程定时等待与到期扫描作业测试（Kiwi 3587）。

覆盖：定时等待登记与事件节点行、timeDate / timeDuration / timeCycle 到期扫描、边界 / 事件网关 /
开始事件定时、重复扫描与重启恢复、终态动作取消等待、驳回退回重算等待、恢复重建等待、引擎失败
置异常与可重试、保留期清理、扫描作业与配置声明。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Generator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import WorkflowEngineError, WorkflowTaskActionError
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstanceNode
from bms_workflow.domains.workflow.repositories.event import WfEventWaitRepository
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssigneeResolver,
    AssignmentContext,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.engine_service import (
    WorkflowEngineService,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    WAIT_TYPE_MESSAGE,
    WAIT_TYPE_SIGNAL,
    WAIT_TYPE_TIMER,
    SpiffRuntime,
    WaitingEvent,
)
from bms_workflow.domains.workflow.services.event.jobs import WorkflowEventScanJob
from bms_workflow.domains.workflow.services.event.service import EventScanSummary, WorkflowEventService
from bms_workflow.domains.workflow.services.event.waits import (
    cancel_event_waits,
    sync_event_waits,
)
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3587)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _defs(processes: str, *, extra: str = "") -> str:
    return f'<bpmn:definitions {_NS} id="D_ev" targetNamespace="http://bms.local/bpmn">{extra}{processes}</bpmn:definitions>'


def _proc(pid: str, body: str, name: str = "定时流程") -> str:
    return f'<bpmn:process id="{pid}" name="{name}" isExecutable="true">{body}</bpmn:process>'


def _flow(fid: str, source: str, target: str) -> str:
    return f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}"/>'


def _utask(tid: str, name: str) -> str:
    return f'<bpmn:userTask id="{tid}" name="{name}"{_TASK_ATTRS}/>'


def _timer_catch_xml(*, kind: str = "date") -> str:
    if kind == "date":
        timer = (
            '<bpmn:timerEventDefinition><bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate>'
            "</bpmn:timerEventDefinition>"
        )
    elif kind == "duration":
        timer = '<bpmn:timerEventDefinition><bpmn:timeDuration>"PT1H"</bpmn:timeDuration></bpmn:timerEventDefinition>'
    else:
        timer = '<bpmn:timerEventDefinition><bpmn:timeCycle>"R2/PT60S"</bpmn:timeCycle></bpmn:timerEventDefinition>'
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("apply", "申请")
        + f'<bpmn:intermediateCatchEvent id="wait_timer" name="等待定时">{timer}</bpmn:intermediateCatchEvent>'
        + _utask("after", "定时后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "apply")
        + _flow("f2", "apply", "wait_timer")
        + _flow("f3", "wait_timer", "after")
        + _flow("f4", "after", "end")
    )
    return _defs(_proc("p_timer", body))


def _timer_boundary_xml(*, interrupting: bool = True) -> str:
    cancel = "true" if interrupting else "false"
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("review", "待审批")
        + '<bpmn:boundaryEvent id="b_timer" name="超时" attachedToRef="review" cancelActivity="'
        + cancel
        + '"><bpmn:timerEventDefinition><bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate>'
        "</bpmn:timerEventDefinition></bpmn:boundaryEvent>"
        + _utask("after_timeout", "超时后处理")
        + _utask("main_next", "主流程后续")
        + '<bpmn:endEvent id="end_main"/>'
        + '<bpmn:endEvent id="end_timeout"/>'
        + _flow("f1", "start", "review")
        + _flow("f2", "review", "main_next")
        + _flow("f3", "main_next", "end_main")
        + _flow("f4", "b_timer", "after_timeout")
        + _flow("f5", "after_timeout", "end_timeout")
    )
    return _defs(_proc("p_boundary", body, "边界定时"))


def _timer_gateway_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:eventBasedGateway id="ebg"/>'
        '<bpmn:intermediateCatchEvent id="catch_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_ev"/></bpmn:intermediateCatchEvent>'
        '<bpmn:intermediateCatchEvent id="catch_timer" name="等定时">'
        '<bpmn:timerEventDefinition><bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate></bpmn:timerEventDefinition>'
        "</bpmn:intermediateCatchEvent>"
        '<bpmn:intermediateCatchEvent id="catch_sig" name="等信号">'
        '<bpmn:signalEventDefinition signalRef="Sig_ev"/></bpmn:intermediateCatchEvent>'
        + _utask("after_msg", "消息分支")
        + _utask("after_timer", "定时分支")
        + _utask("after_sig", "信号分支")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "ebg")
        + _flow("f2", "ebg", "catch_msg")
        + _flow("f3", "ebg", "catch_timer")
        + _flow("f4", "ebg", "catch_sig")
        + _flow("f5", "catch_msg", "after_msg")
        + _flow("f6", "catch_timer", "after_timer")
        + _flow("f7", "catch_sig", "after_sig")
        + _flow("f8", "after_msg", "end")
        + _flow("f9", "after_timer", "end")
        + _flow("f10", "after_sig", "end")
    )
    return _defs(
        _proc("p_gateway", body, "事件网关"),
        extra='<bpmn:message id="Msg_ev" name="gw_msg"/><bpmn:signal id="Sig_ev" name="gw_sig"/>',
    )


def _timer_start_xml() -> str:
    body = (
        '<bpmn:startEvent id="start_timer"><bpmn:timerEventDefinition>'
        '<bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate>'
        "</bpmn:timerEventDefinition></bpmn:startEvent>"
        + _utask("after_start", "定时开始后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start_timer", "after_start")
        + _flow("f2", "after_start", "end")
    )
    return _defs(_proc("p_start_timer", body, "定时开始"))


def _reject_boundary_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _utask("u1", "首节点")
        + _utask("u2", "可退回审批")
        + '<bpmn:boundaryEvent id="b_sig" name="边界信号" attachedToRef="u2" cancelActivity="false">'
        '<bpmn:signalEventDefinition signalRef="Sig_rej"/></bpmn:boundaryEvent>'
        + _utask("after_sig", "信号分支")
        + '<bpmn:endEvent id="end"/>'
        + '<bpmn:endEvent id="end_sig"/>'
        + _flow("f1", "start", "u1")
        + _flow("f2", "u1", "u2")
        + _flow("f3", "u2", "end")
        + _flow("f4", "b_sig", "after_sig")
        + _flow("f5", "after_sig", "end_sig")
    )
    return _defs(
        _proc("p_rej", body, "边界驳回"),
        extra='<bpmn:signal id="Sig_rej" name="rej_sig"/>',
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

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start if start is not None else utc_now()

    def __call__(self) -> datetime:
        return self.now


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器替身（可配置空解析模拟失败）。"""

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


class _TimerCase(WorkflowDbCase):
    """定时事件用例公共造数与查询助手。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._tracked_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
        self._token = set_current_user_id(self.user_id())
        self._scope_scan_repositories()

    def _scope_scan_repositories(self) -> None:
        """把扫描 / 清理仓储查询限定到本用例创建的实例，避免并行用例共享库互相干扰。"""
        case = self
        original_due = WfEventWaitRepository.list_due_timers
        original_terminal = WfEventWaitRepository.list_terminal_before

        async def scoped_due(
            repo: WfEventWaitRepository,
            now: datetime,
            *,
            limit: int,
        ) -> ConcurrentStableList[WfEventWait]:
            if not case._tracked_ids:
                return ConcurrentStableList()
            rows = await original_due(repo, now, limit=max(100_000, limit))
            scoped: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
            for row in rows:
                if int(row.instance_id) in case._tracked_ids:
                    scoped.add(row)
                    if len(scoped) >= limit:
                        break
            return scoped

        async def scoped_terminal(
            repo: WfEventWaitRepository,
            cutoff: datetime,
            *,
            limit: int,
        ) -> ConcurrentStableList[WfEventWait]:
            if not case._tracked_ids:
                return ConcurrentStableList()
            rows = await original_terminal(repo, cutoff, limit=max(100_000, limit))
            scoped: ConcurrentStableList[WfEventWait] = ConcurrentStableList()
            for row in rows:
                if int(row.instance_id) in case._tracked_ids:
                    scoped.add(row)
                    if len(scoped) >= limit:
                        break
            return scoped

        self.monkeypatch.setattr(WfEventWaitRepository, "list_due_timers", scoped_due)
        self.monkeypatch.setattr(WfEventWaitRepository, "list_terminal_before", scoped_terminal)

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
        timeout_seconds: float = 10.0,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=timeout_seconds,
            assignee_resolver=resolver if resolver is not None else _FixedResolver(),
            outbox=SqlOutboxStore(),
            lock=lock if lock is not None else NullDistributedLock(),
        )

    def _event_service(
        self,
        engine: WorkflowEngineService,
        *,
        clock: _Clock | None = None,
        max_matches: int = 200,
        idempotency: Any = None,
    ) -> WorkflowEventService:
        return WorkflowEventService(
            engine=engine,
            idempotency=idempotency,
            max_matches=max_matches,
            clock=clock if clock is not None else _Clock(),
        )

    async def _deploy(self, engine: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await engine.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, engine: WorkflowEngineService, key: str, suffix: str, **kwargs: Any) -> ProcessInstance:
        started = await engine.start(
            key,
            business_type="test_bill",
            business_id=self.slug(suffix),
            **kwargs,
        )
        self._tracked_ids.add(int(started.process_id))
        return started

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

    async def _nodes(self, instance_id: int) -> ConcurrentStableList[WfInstanceNode]:
        async with _open_session() as session:
            return await WfInstanceNodeRepository(session).list_for_instance(instance_id)

    async def _row(self, instance_id: int) -> Any:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)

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


class TestTimerScan(_TimerCase):
    """定时等待登记、到期扫描与状态维护。"""

    async def test_timer_wait_registration_and_date_scan(self) -> None:
        """timeDate 等待登记 → 未到期不触发 → 到期推进后续任务 → 重复扫描幂等。"""
        engine = self._engine()
        clock = _Clock(datetime(2026, 12, 21, 8, 0, 0))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_date", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_date")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        progressed = await self._approve(engine, int(apply_task.id))
        assert progressed.status == "running" and progressed.current_node == ""
        waits = await self._waits(instance_id)
        assert len(waits) == 1
        wait = waits[0]
        assert (wait.event_type, wait.event_name, wait.status, wait.correlation_key) == (
            "timer",
            "",
            "waiting",
            "",
        )
        assert wait.due_at is not None and wait.due_at.year == 2099
        nodes = await self._nodes(instance_id)
        event_nodes = [node for node in nodes if node.node_type == "intermediateCatchEvent"]
        assert len(event_nodes) == 1
        assert (event_nodes[0].node_id, event_nodes[0].status) == ("wait_timer", "active")
        assert int(wait.node_instance_id) == int(event_nodes[0].id)

        early = await events.scan_due_timers(job_ref="early")
        assert early == EventScanSummary()

        clock.now = datetime(2100, 1, 1, 0, 0, 1)
        summary = await events.scan_due_timers(job_ref="scan-1")
        assert summary.triggered >= 1 and summary.failed == 0 and summary.expired == 0
        await_wait = (await self._waits(instance_id))[0]
        assert await_wait.status == "triggered"
        assert await_wait.trigger_ref == "timer_scan:scan-1"
        assert await_wait.payload == {}
        nodes_after = await self._nodes(instance_id)
        event_node_after = next(node for node in nodes_after if node.node_type == "intermediateCatchEvent")
        assert event_node_after.status == "done"
        after_task = (await self._pending(instance_id))[0]
        assert after_task.node_id == "after"

        again = await events.scan_due_timers(job_ref="scan-2")
        assert again.triggered == 0 and again.failed == 0 and again.expired == 0
        finished = await self._approve(engine, int(after_task.id))
        assert finished.status == "finished"
        outbox_events = await self._events(instance_id)
        assert any(str(row.event_type) == "wf.instance.finished" for row in outbox_events)

    async def test_duration_and_restart_scan(self) -> None:
        """timeDuration 到期时刻来自登记值；重建服务后仍可持续扫描并推进。"""
        engine = self._engine()
        clock = _Clock(utc_now())
        key = await self._deploy(engine, "timer_dur", _timer_catch_xml(kind="duration"))
        started = await self._start(engine, key, "biz_timer_dur")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        wait = (await self._waits(instance_id))[0]
        assert wait.due_at is not None
        clock.now = wait.due_at + timedelta(seconds=1)
        restarted_engine = self._engine()
        restarted_events = self._event_service(restarted_engine, clock=clock)
        summary = await restarted_events.scan_due_timers(job_ref="restart")
        assert summary.triggered >= 1 and summary.failed == 0
        after_task = (await self._pending(instance_id))[0]
        assert after_task.node_id == "after"
        assert (await self._waits(instance_id))[0].status == "triggered"
        assert (await restarted_events.scan_due_timers(job_ref="restart-2")).triggered == 0

    async def test_cycle_timer_rearms_until_exhausted(self) -> None:
        """timeCycle 每次到期推进一次并续登下一到期，周期耗尽后完成等待任务。"""
        engine = self._engine()
        clock = _Clock(utc_now())
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_cycle", _timer_catch_xml(kind="cycle"))
        started = await self._start(engine, key, "biz_timer_cycle")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        first_wait = (await self._waits(instance_id))[0]
        assert first_wait.due_at is not None
        clock.now = first_wait.due_at + timedelta(seconds=1)
        first_summary = await events.scan_due_timers(job_ref="cycle-1")
        assert first_summary.triggered >= 1 and first_summary.failed == 0
        rows = await self._waits(instance_id)
        triggered_rows = [row for row in rows if row.status == "triggered"]
        waiting_rows = [row for row in rows if row.status == "waiting"]
        assert len(triggered_rows) == 1 and len(waiting_rows) == 1
        assert waiting_rows[0].due_at is not None and waiting_rows[0].due_at > first_wait.due_at
        pending_after_first = await self._pending(instance_id)
        assert any(task.node_id == "after" for task in pending_after_first)
        # 第一周期产生的 after 任务与第二周期并行就绪；完成业务任务不阻塞周期等待
        clock.now = waiting_rows[0].due_at + timedelta(seconds=1)
        second_summary = await events.scan_due_timers(job_ref="cycle-2")
        assert second_summary.triggered >= 1 and second_summary.failed == 0
        rows_after = [row for row in await self._waits(instance_id) if row.event_type == "timer"]
        assert [row.status for row in rows_after] == ["triggered", "triggered"]
        # 周期耗尽后等待节点完成
        nodes = await self._nodes(instance_id)
        cycle_nodes = [node for node in nodes if node.node_type == "intermediateCatchEvent"]
        assert len(cycle_nodes) == 1 and cycle_nodes[0].status == "done"

    async def test_boundary_and_event_gateway_and_start_timer(self) -> None:
        """定时边界中断 / 事件网关定时分支 / 开始事件定时均到期推进并维护等待与节点。"""
        engine = self._engine()
        clock = _Clock(datetime(2026, 12, 21, 8, 0, 0))
        events = self._event_service(engine, clock=clock)
        boundary_key = await self._deploy(engine, "timer_boundary", _timer_boundary_xml(interrupting=True))
        boundary_started = await self._start(engine, boundary_key, "biz_timer_boundary")
        boundary_id = int(boundary_started.process_id)
        boundary_waits = await self._waits(boundary_id)
        assert [(row.event_type, row.node_id, row.status) for row in boundary_waits] == [
            ("timer", "b_timer", "waiting")
        ]
        gateway_key = await self._deploy(engine, "timer_gateway", _timer_gateway_xml())
        gateway_started = await self._start(engine, gateway_key, "biz_timer_gateway")
        gateway_id = int(gateway_started.process_id)
        gateway_waits = await self._waits(gateway_id)
        assert {(row.event_type, row.event_name) for row in gateway_waits} == {
            ("message", "gw_msg"),
            ("timer", ""),
            ("signal", "gw_sig"),
        }
        assert all(row.node_id == "ebg" for row in gateway_waits)
        gateway_nodes = [node for node in await self._nodes(gateway_id) if node.node_type == "eventBasedGateway"]
        assert len(gateway_nodes) == 1 and gateway_nodes[0].status == "active"

        start_key = await self._deploy(engine, "timer_start", _timer_start_xml())
        start_started = await self._start(engine, start_key, "biz_timer_start")
        start_id = int(start_started.process_id)
        start_waits = await self._waits(start_id)
        assert len(start_waits) == 1 and start_waits[0].node_id == "start_timer"
        start_nodes = [node for node in await self._nodes(start_id) if node.node_type == "startEvent"]
        assert len(start_nodes) == 1 and start_nodes[0].status == "active"

        clock.now = datetime(2100, 1, 1, 0, 0, 1)
        summary = await events.scan_due_timers(job_ref="multi")
        assert summary.triggered >= 3 and summary.failed == 0

        boundary_after = await self._waits(boundary_id)
        assert boundary_after[0].status == "triggered"
        boundary_pending = await self._pending(boundary_id)
        assert [task.node_id for task in boundary_pending] == ["after_timeout"]
        boundary_nodes = await self._nodes(boundary_id)
        assert next(node for node in boundary_nodes if node.node_type == "boundaryEvent").status == "done"
        assert next(node for node in boundary_nodes if node.node_id == "review").status == "skipped"

        gateway_after = await self._waits(gateway_id)
        assert sorted((row.event_type, row.status) for row in gateway_after) == [
            ("message", "canceled"),
            ("signal", "canceled"),
            ("timer", "triggered"),
        ]
        gateway_pending = await self._pending(gateway_id)
        assert [task.node_id for task in gateway_pending] == ["after_timer"]

        start_after = await self._waits(start_id)
        assert start_after[0].status == "triggered"
        start_pending = await self._pending(start_id)
        assert [task.node_id for task in start_pending] == ["after_start"]

    async def test_non_interrupting_boundary_keeps_task(self) -> None:
        """非中断定时边界事件触发后主任务保持待办。"""
        engine = self._engine()
        clock = _Clock(datetime(2100, 1, 1, 0, 0, 1))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_boundary_ni", _timer_boundary_xml(interrupting=False))
        started = await self._start(engine, key, "biz_timer_boundary_ni")
        instance_id = int(started.process_id)
        summary = await events.scan_due_timers(job_ref="ni")
        assert summary.triggered == 1
        pending = await self._pending(instance_id)
        assert sorted(task.node_id for task in pending) == ["after_timeout", "review"]

    async def test_scan_failure_marks_abnormal_and_later_expires(self) -> None:
        """快照损坏导致推进失败置 abnormal 保留诊断与等待行；后续扫描将等待行置过期。"""
        engine = self._engine()
        clock = _Clock(datetime(2100, 1, 1, 0, 0, 1))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_corrupt", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_corrupt")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        async with _open_session() as session, session.begin():
            row = await WfInstanceRepository(session).get(instance_id)
            assert row is not None
            broken = ConcurrentStableDict(row.engine_snapshot)
            broken.set("workflow", "broken")
            await WfInstanceRepository(session).update(instance_id, engine_snapshot=broken)

        failed = await events.scan_due_timers(job_ref="corrupt")
        assert failed.failed == 1 and failed.triggered == 0
        row_after = await self._row(instance_id)
        assert row_after is not None and row_after.status == "abnormal"
        assert row_after.abnormal_reason and row_after.abnormal_reason.startswith("corrupt")
        wait_after = (await self._waits(instance_id))[0]
        assert wait_after.status == "waiting"

        expired = await events.scan_due_timers(job_ref="corrupt-2")
        assert expired.expired == 1
        wait_expired = (await self._waits(instance_id))[0]
        assert wait_expired.status == "expired"
        assert wait_expired.payload.get("reason") == "instance_not_running"

    async def test_terminal_actions_cancel_and_resume_rebuilds_wait(self) -> None:
        """撤回取消等待并跳过事件节点；异常恢复重放重建缺失等待记录。"""
        engine = self._engine()
        key = await self._deploy(engine, "timer_cancel", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_cancel")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        withdrawn = await engine.withdraw_instance(str(instance_id), operator_id=self.user_id())
        assert withdrawn.status == "rejected"
        wait_canceled = (await self._waits(instance_id))[0]
        assert wait_canceled.status == "canceled"
        nodes_canceled = await self._nodes(instance_id)
        assert next(node for node in nodes_canceled if node.node_type == "intermediateCatchEvent").status == "skipped"

        # 恢复重放重建等待：等待行过期 + 实例手动置异常后恢复
        resumed_start = await self._start(engine, key, "biz_timer_resume")
        resume_id = int(resumed_start.process_id)
        resume_task = (await self._pending(resume_id))[0]
        await self._approve(engine, int(resume_task.id))
        resume_wait = (await self._waits(resume_id))[0]
        async with _open_session() as session, session.begin():
            await WfEventWaitRepository(session).transition_if_waiting(
                int(resume_wait.id), values=ConcurrentStableDict({"status": "expired"})
            )
            await WfInstanceRepository(session).update(
                resume_id,
                status="abnormal",
                abnormal_reason="engine_error: 模拟",
                ended_at=utc_now(),
            )
        resumed = await engine.resume_instance(str(resume_id), operator_id=self.user_id())
        assert resumed.status == "running"
        rebuilt = await self._waits(resume_id)
        assert any(row.status == "waiting" and row.event_type == "timer" for row in rebuilt)
        rebuilt_nodes = [node for node in await self._nodes(resume_id) if node.node_type == "intermediateCatchEvent"]
        assert any(node.status == "active" for node in rebuilt_nodes)

    async def test_reject_to_previous_cancels_parallel_wait(self) -> None:
        """驳回退回先前节点时被重置节点上的边界等待记录同步取消、等待节点跳过。"""
        engine = self._engine()
        clock = _Clock(datetime(2026, 12, 21, 8, 0, 0))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_reject", _reject_boundary_xml())
        started = await self._start(engine, key, "biz_timer_reject")
        instance_id = int(started.process_id)
        first_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(first_task.id))
        waits_before = await self._waits(instance_id)
        assert any(row.status == "waiting" and row.event_type == "signal" for row in waits_before)
        pending = await self._pending(instance_id)
        u2_task = next(task for task in pending if task.node_id == "u2")
        rejected = await engine.complete_task(
            str(int(u2_task.id)),
            action=WorkflowAction.REJECT,
            comment="退回首节点",
            reject_mode="node",
            target_node_id="u1",
        )
        assert rejected.status == "running" and rejected.current_node == "u1"
        waits_after = await self._waits(instance_id)
        assert any(row.status == "canceled" for row in waits_after)
        nodes = await self._nodes(instance_id)
        wait_node = next(node for node in nodes if node.node_type == "boundaryEvent")
        assert wait_node.status == "skipped"
        assert events is not None

    async def test_reject_terminate_task_withdraw_and_abort_cancel_waits(self) -> None:
        """驳回终止 / 任务级撤回 / 异常实例人工中止均取消等待并跳过事件节点。"""
        engine = self._engine()
        key = await self._deploy(engine, "timer_reject_term", _reject_boundary_xml())
        started = await self._start(engine, key, "biz_timer_reject_term")
        instance_id = int(started.process_id)
        first_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(first_task.id))
        u2_task = next(task for task in await self._pending(instance_id) if task.node_id == "u2")
        rejected = await engine.complete_task(
            str(int(u2_task.id)),
            action=WorkflowAction.REJECT,
            comment="终止",
            reject_mode="terminate",
        )
        assert rejected.status == "rejected"
        assert (await self._waits(instance_id))[0].status == "canceled"
        nodes = await self._nodes(instance_id)
        assert next(node for node in nodes if node.node_type == "boundaryEvent").status == "skipped"

        hold_key = await self._deploy(engine, "timer_task_withdraw", _reject_boundary_xml())
        hold_started = await self._start(engine, hold_key, "biz_timer_task_withdraw")
        hold_id = int(hold_started.process_id)
        hold_first = (await self._pending(hold_id))[0]
        await self._approve(engine, int(hold_first.id))
        hold_task = next(task for task in await self._pending(hold_id) if task.node_id == "u2")
        withdrawn = await engine.complete_task(
            str(int(hold_task.id)),
            action=WorkflowAction.WITHDRAW,
            comment="撤回",
        )
        assert withdrawn.status == "rejected"
        assert (await self._waits(hold_id))[0].status == "canceled"
        hold_nodes = await self._nodes(hold_id)
        assert next(node for node in hold_nodes if node.node_type == "boundaryEvent").status == "skipped"

        abort_key = await self._deploy(engine, "timer_abort", _timer_catch_xml(kind="date"))
        abort_started = await self._start(engine, abort_key, "biz_timer_abort")
        abort_id = int(abort_started.process_id)
        apply_task = (await self._pending(abort_id))[0]
        await self._approve(engine, int(apply_task.id))
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                abort_id,
                status="abnormal",
                abnormal_reason="engine_error: 模拟",
                ended_at=utc_now(),
            )
        aborted = await engine.abort_instance(str(abort_id), operator_id=self.user_id(), comment="中止")
        assert aborted.status == "rejected"
        assert (await self._waits(abort_id))[0].status == "canceled"
        abort_nodes = await self._nodes(abort_id)
        assert next(node for node in abort_nodes if node.node_type == "intermediateCatchEvent").status == "skipped"

    async def test_keepalive_cleanup_and_scan_job(self) -> None:
        """终态等待行按保留期软删除；扫描作业成功 / 失败结果映射与输出。"""
        engine = self._engine()
        clock = _Clock(datetime(2026, 12, 21, 8, 0, 0))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_cleanup", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_cleanup")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        await engine.withdraw_instance(str(instance_id), operator_id=self.user_id())
        wait_canceled = (await self._waits(instance_id))[0]
        assert wait_canceled.status == "canceled"
        # 未到保留期不清理
        clock.now = utc_now()
        assert await events.cleanup_terminal_waits(retention_days=30) == 0
        clock.now = utc_now() + timedelta(days=2)
        cleaned = await events.cleanup_terminal_waits(retention_days=1, limit=500)
        assert cleaned >= 1
        remaining = await self._waits(instance_id)
        assert all(row.deleted_at is not None for row in remaining)

        class _FakeEventService:
            def __init__(self, summary: EventScanSummary) -> None:
                self.summary = summary
                self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

            async def scan_due_timers(
                self, *, job_ref: str = "", limit: int = 200, retention_days: int = 30
            ) -> EventScanSummary:
                call: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                    {"job_ref": job_ref, "limit": limit, "retention_days": retention_days}
                )
                self.calls.add(call)
                return self.summary

        ok_service = _FakeEventService(EventScanSummary(scanned=2, triggered=1, skipped=1, cleaned=3))
        ctx = SimpleNamespace(job_id=88)

        @contextlib.asynccontextmanager
        async def ok_factory(_ctx: Any, _settings: Any) -> AsyncGenerator[Any]:
            yield ok_service

        job = WorkflowEventScanJob(service_factory=cast("Any", ok_factory))
        result = await job.run(cast("Any", ctx))
        assert result.status == "succeeded"
        assert ok_service.calls[0]["job_ref"] == "88"
        assert result.output is not None and result.output.get("cleaned") == 3

        fail_service = _FakeEventService(EventScanSummary(scanned=1, failed=1))
        fail_factory = ok_factory

        @contextlib.asynccontextmanager
        async def fail_factory_cm(_ctx: Any, _settings: Any) -> AsyncGenerator[Any]:
            yield fail_service

        fail_job = WorkflowEventScanJob(service_factory=cast("Any", fail_factory_cm))
        failed = await fail_job.run(cast("Any", ctx))
        assert failed.status == "failed" and failed.retryable is True
        assert failed.output is not None and failed.output.get("failed") == 1
        assert fail_factory is not None

    async def test_sync_waits_helpers_direct_branches(self) -> None:
        """等待同步辅助：空描述取消等待、事件节点跳过与条件更新幂等。"""
        engine = self._engine()
        key = await self._deploy(engine, "timer_sync", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_sync")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        now = utc_now()
        async with _open_session() as session, session.begin():
            await sync_event_waits(
                session,
                instance_id=instance_id,
                descriptors=ConcurrentStableList(),
                business_id="biz",
                now=now,
                completed_node_instance_ids=None,
            )
            # 已取消的等待行再次取消条件更新幂等（不抛错）
            await sync_event_waits(
                session,
                instance_id=instance_id,
                descriptors=ConcurrentStableList(),
                business_id="biz",
                now=now,
            )
            await cancel_event_waits(session, instance_id=instance_id, now=now)
        waits = await self._waits(instance_id)
        assert all(row.status == "canceled" for row in waits)

    async def test_waiting_event_descriptor_direct(self) -> None:
        """运行时等待描述覆盖定时 / 消息 / 信号分类与定时无效值报错分支。"""
        runtime = SpiffRuntime()
        # 直接覆盖无效定时值解析分支
        with pytest.raises(WorkflowEngineError) as bad:
            from bms_workflow.domains.workflow.services.engine import spiff_runtime as runtime_module

            runtime_module._parse_due_at(object())
        assert cast("Any", bad.value.data).get("reason") == "timer_invalid"
        with pytest.raises(WorkflowEngineError):
            from bms_workflow.domains.workflow.services.engine import spiff_runtime as runtime_module

            runtime_module._parse_due_at("not-a-date")
        event = WaitingEvent(
            node_id="n",
            node_name="节点",
            node_type="intermediateCatchEvent",
            event_type=WAIT_TYPE_TIMER,
            event_name="",
            due_at=None,
            correlation_value=None,
        )
        assert event.node_id == "n"
        assert (WAIT_TYPE_MESSAGE, WAIT_TYPE_SIGNAL) == ("message", "signal")
        assert runtime is not None

    async def test_timer_scan_lock_contention_propagates(self) -> None:
        """实例锁获取失败时扫描异常上抛（并发保护不静默丢触发）。"""
        from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT, BaseDistributedLock

        class _Deny(BaseDistributedLock):
            auto_register = False

            async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
                del key, ttl, wait
                return None

            async def release(self, key: str, token: str) -> bool:
                del key, token
                return False

            async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
                del key, token, ttl
                return False

        engine = self._engine()
        clock = _Clock(datetime(2100, 1, 1, 0, 0, 1))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_denylock", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_denylock")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        engine._lock = _Deny()  # type: ignore[assignment]
        with pytest.raises(WorkflowTaskActionError) as denied:
            await events.scan_due_timers(job_ref="denied")
        assert cast("Any", denied.value.data).get("reason") == "concurrent_conflict"

    async def test_memory_lock_serializes_timer_scan(self) -> None:
        """内存分布式锁路径下扫描正常获取释放并推进。"""
        engine = self._engine(lock=MemoryDistributedLock())
        clock = _Clock(datetime(2100, 1, 1, 0, 0, 1))
        events = self._event_service(engine, clock=clock)
        key = await self._deploy(engine, "timer_memlock", _timer_catch_xml(kind="date"))
        started = await self._start(engine, key, "biz_timer_memlock")
        instance_id = int(started.process_id)
        apply_task = (await self._pending(instance_id))[0]
        await self._approve(engine, int(apply_task.id))
        summary = await events.scan_due_timers(job_ref="memlock")
        assert summary.triggered >= 1 and summary.failed == 0
        assert any(task.node_id == "after" for task in await self._pending(instance_id))
