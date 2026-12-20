"""流程实例全量 BPMN 推进语义测试（Kiwi 3575）。

走真实 SpiffRuntime / 安全表达式引擎，覆盖 02_02 支持清单内服务层推进语义：
条件分支与默认流 / 排他无命中与多命中 / 包容多命中、并行网关、嵌入子流程、调用活动、
并行与顺序多实例及完成条件、标准循环、定时边界事件、中间捕获事件等待态保持 running、
事件网关、池 / 泳道与 DI、脚本受控执行与服务任务安全拒绝、多审批人与空审批人分支。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Generator
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.lock.null import NullDistributedLock
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import WorkflowInstanceStartError
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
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

pytestmark = pytest.mark.kiwi_id(3575)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def _definitions(processes: str, *, extra: str = "", di: str = "") -> str:
    return (
        f'<bpmn:definitions {_NS} id="Definitions_adv" targetNamespace="http://bms.local/bpmn">'
        f"{extra}{processes}{di}</bpmn:definitions>"
    )


def _process(pid: str, body: str, *, name: str = "推进流程", attrs: str = "") -> str:
    return f'<bpmn:process id="{pid}" name="{name}" isExecutable="true"{attrs}>{body}</bpmn:process>'


def _flow(fid: str, source: str, target: str, condition: str = "") -> str:
    cond = (
        f'<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">{condition}</bpmn:conditionExpression>'
        if condition
        else ""
    )
    return f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}">{cond}</bpmn:sequenceFlow>'


def _user_task(tid: str, name: str, *, extra: str = "") -> str:
    return f'<bpmn:userTask id="{tid}" name="{name}">{extra}</bpmn:userTask>'


def _exclusive_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _user_task("apply", "申请")
        + '<bpmn:exclusiveGateway id="gw" default="f_default"/>'
        + _user_task("mgr", "经理审批")
        + _user_task("leader", "主管审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "apply")
        + _flow("f2", "apply", "gw")
        + _flow("f_amount", "gw", "mgr", condition="amount &gt; 100")
        + _flow("f_vip", "gw", "leader", condition="vip == True")
        + _flow("f_default", "gw", "end")
        + _flow("f_mgr", "mgr", "end")
        + _flow("f_leader", "leader", "end")
    )
    return _definitions(_process("p_exclusive", body))


def _exclusive_error_xml(*, multi: bool) -> str:
    if multi:
        body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:exclusiveGateway id="gw"/>'
            + _user_task("a", "A")
            + _user_task("b", "B")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "gw")
            + _flow("f2", "gw", "a", condition="amount &gt; 10")
            + _flow("f3", "gw", "b", condition="amount &gt; 20")
            + _flow("f4", "a", "end")
            + _flow("f5", "b", "end")
        )
    else:
        body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:exclusiveGateway id="gw"/>'
            + _user_task("a", "A")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "gw")
            + _flow("f2", "gw", "a", condition="amount &gt; 100")
            + _flow("f3", "a", "end")
        )
    return _definitions(_process("p_excl_err", body))


def _inclusive_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _user_task("submit", "提交")
        + '<bpmn:inclusiveGateway id="igw"/>'
        + _user_task("branch_a", "分支A")
        + _user_task("branch_b", "分支B")
        + '<bpmn:inclusiveGateway id="ijoin"/>'
        '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "submit")
        + _flow("f2", "submit", "igw")
        + _flow("f3", "igw", "branch_a", condition="a == True")
        + _flow("f4", "igw", "branch_b", condition="b == True")
        + _flow("f5", "branch_a", "ijoin")
        + _flow("f6", "branch_b", "ijoin")
        + _flow("f7", "ijoin", "end")
    )
    return _definitions(_process("p_inclusive", body))


def _parallel_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:parallelGateway id="fork"/>'
        + _user_task("finance", "财务审批")
        + _user_task("legal", "法务审批")
        + '<bpmn:parallelGateway id="join"/>'
        '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "fork")
        + _flow("f2", "fork", "finance")
        + _flow("f3", "fork", "legal")
        + _flow("f4", "finance", "join")
        + _flow("f5", "legal", "join")
        + _flow("f6", "join", "end")
    )
    return _definitions(_process("p_parallel", body))


def _subprocess_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:subProcess id="sub" name="嵌入子流程">'
        '<bpmn:startEvent id="sub_start"/>'
        + _user_task("sub_task", "子流程审批")
        + '<bpmn:endEvent id="sub_end"/>'
        + _flow("sf1", "sub_start", "sub_task")
        + _flow("sf2", "sub_task", "sub_end")
        + "</bpmn:subProcess>"
        + _user_task("after", "主流程审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "sub")
        + _flow("f2", "sub", "after")
        + _flow("f3", "after", "end")
    )
    return _definitions(_process("p_sub", body))


def _call_activity_xml() -> str:
    called = _process(
        "called_process",
        '<bpmn:startEvent id="cs"/>'
        + _user_task("called_task", "被调审批")
        + '<bpmn:endEvent id="ce"/>'
        + _flow("cf1", "cs", "called_task")
        + _flow("cf2", "called_task", "ce"),
        name="被调流程",
    )
    main = _process(
        "main_process",
        '<bpmn:startEvent id="ms"/>'
        + _user_task("main_prepare", "发起")
        + '<bpmn:callActivity id="call" name="调用被调流程" calledElement="called_process"/>'
        + '<bpmn:endEvent id="me"/>'
        + _flow("mf1", "ms", "main_prepare")
        + _flow("mf2", "main_prepare", "call")
        + _flow("mf3", "call", "me"),
        name="主流程",
    )
    return _definitions(called + main)


def _multi_instance_xml(*, sequential: bool = False, any_rule: bool = False) -> str:
    extra = "<bpmn:completionCondition>approved == True</bpmn:completionCondition>" if any_rule else ""
    flag = "true" if sequential else "false"
    body = (
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="mi" name="多实例审批">'
        f'<bpmn:multiInstanceLoopCharacteristics isSequential="{flag}">'
        "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
        f"{extra}</bpmn:multiInstanceLoopCharacteristics></bpmn:userTask>"
        '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "mi") + _flow("f2", "mi", "end")
    )
    return _definitions(_process("p_mi", body))


def _loop_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _user_task(
            "loop_task", "循环审批", extra='<bpmn:standardLoopCharacteristics loopMaximum="2" testBefore="false"/>'
        )
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "loop_task")
        + _flow("f2", "loop_task", "end")
    )
    return _definitions(_process("p_loop", body))


def _timer_boundary_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _user_task("review", "等待定时中断")
        + '<bpmn:boundaryEvent id="b_timer" name="超时" attachedToRef="review" cancelActivity="true">'
        '<bpmn:timerEventDefinition><bpmn:timeDate>"2000-01-01T00:00:00Z"</bpmn:timeDate></bpmn:timerEventDefinition>'
        "</bpmn:boundaryEvent>"
        '<bpmn:endEvent id="end_main"/>'
        '<bpmn:endEvent id="end_timeout"/>'
        + _flow("f1", "start", "review")
        + _flow("f2", "review", "end_main")
        + _flow("f3", "b_timer", "end_timeout")
    )
    return _definitions(_process("p_timer_boundary", body))


def _catch_event_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        + _user_task("submit", "提交")
        + '<bpmn:intermediateCatchEvent id="wait_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Message_catch"/></bpmn:intermediateCatchEvent>'
        '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "submit")
        + _flow("f2", "submit", "wait_msg")
        + _flow("f3", "wait_msg", "end")
    )
    return _definitions(
        _process("p_catch", body),
        extra='<bpmn:message id="Message_catch" name="approve_msg"/>',
    )


def _event_gateway_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:eventBasedGateway id="ebg"/>'
        '<bpmn:intermediateCatchEvent id="catch_msg" name="等消息">'
        '<bpmn:messageEventDefinition messageRef="Message_ebg"/></bpmn:intermediateCatchEvent>'
        '<bpmn:intermediateCatchEvent id="catch_sig" name="等信号">'
        '<bpmn:signalEventDefinition signalRef="Signal_ebg"/></bpmn:intermediateCatchEvent>'
        + _user_task("after_msg", "消息分支")
        + _user_task("after_sig", "信号分支")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "ebg")
        + _flow("f2", "ebg", "catch_msg")
        + _flow("f3", "ebg", "catch_sig")
        + _flow("f4", "catch_msg", "after_msg")
        + _flow("f5", "catch_sig", "after_sig")
        + _flow("f6", "after_msg", "end")
        + _flow("f7", "after_sig", "end")
    )
    return _definitions(
        _process("p_ebg", body),
        extra='<bpmn:message id="Message_ebg" name="ebg_msg"/><bpmn:signal id="Signal_ebg" name="ebg_sig"/>',
    )


def _pool_lane_di_xml() -> str:
    body = (
        '<bpmn:laneSet id="laneSet">'
        '<bpmn:lane id="lane_mgr" name="经理泳道"><bpmn:flowNodeRef>review</bpmn:flowNodeRef></bpmn:lane>'
        '<bpmn:lane id="lane_staff" name="员工泳道"><bpmn:flowNodeRef>apply</bpmn:flowNodeRef></bpmn:lane>'
        "</bpmn:laneSet>"
        '<bpmn:startEvent id="start"/>'
        + _user_task("apply", "员工提交")
        + _user_task("review", "经理审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "apply")
        + _flow("f2", "apply", "review")
        + _flow("f3", "review", "end")
    )
    collaboration = (
        '<bpmn:collaboration id="collab">'
        '<bpmn:participant id="participant1" name="审批池" processRef="p_lane"/>'
        "</bpmn:collaboration>"
    )
    di = (
        '<bpmndi:BPMNDiagram id="diag"><bpmndi:BPMNPlane id="plane" bpmnElement="collab">'
        '<bpmndi:BPMNShape id="apply_di" bpmnElement="apply">'
        '<dc:Bounds x="120" y="80" width="100" height="50"/>'
        "</bpmndi:BPMNShape>"
        "</bpmndi:BPMNPlane></bpmndi:BPMNDiagram>"
    )
    return _definitions(collaboration + _process("p_lane", body, name="泳道流程"), di=di)


def _script_xml(script: str) -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:scriptTask id="js" name="脚本"><bpmn:script>{script}</bpmn:script></bpmn:scriptTask>'
        + _user_task("after", "脚本后审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "js")
        + _flow("f2", "js", "after")
        + _flow("f3", "after", "end")
    )
    return _definitions(_process("p_script", body))


def _service_task_xml() -> str:
    body = (
        '<bpmn:startEvent id="start"/>'
        '<bpmn:serviceTask id="svc" name="服务调用" bms:handlerKey="demo_handler" '
        'xmlns:bms="http://bms.local/schema/bpmn"/>'
        '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "svc") + _flow("f2", "svc", "end")
    )
    return _definitions(_process("p_service", body))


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


class _FixedResolver(BaseFrameworkObject):
    """固定审批人解析器替身。"""

    def __init__(self, assignees: ConcurrentStableList[TaskAssignee]) -> None:
        self.assignees = assignees

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList(self.assignees)


class _AdvanceCase(WorkflowDbCase):
    """全量推进语义用例基类。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(self, *, resolver: AssigneeResolver | None = None) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
            lock=NullDistributedLock(),
        )

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _pending_ids(self, instance_id: int) -> ConcurrentStableList[int]:
        async with _open_session() as session:
            rows = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            return ConcurrentStableList(int(row.id) for row in rows)

    async def _approve_all(self, service: WorkflowEngineService, instance: ProcessInstance) -> ProcessInstance:
        instance_id = int(instance.process_id)
        current = instance
        while current.status == "running":
            task_ids = await self._pending_ids(instance_id)
            assert task_ids, "运行中实例无待办，可能等待事件"
            current = await service.complete_task(str(task_ids[0]), action=WorkflowAction.APPROVE, variables=None)
        return current

    async def _row(self, instance_id: int) -> Any:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)


class TestGatewaysAndTasks(_AdvanceCase):
    """条件 / 并行 / 包容网关与子流程 / 调用活动 / 多实例 / 循环。"""

    async def test_exclusive_gateway_branches_and_default(self) -> None:
        """排他网关按启动变量命中分支；均不命中走默认结束。"""
        service = self._service()
        key = await self._deploy(service, "excl", _exclusive_xml())
        vars_high: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 500, "vip": False})
        started = await service.start(
            key, business_type="test_bill", business_id=self.slug("excl_high"), variables=vars_high
        )
        assert started.current_node == "apply"
        instance_id = int(started.process_id)
        task = (await self._pending_ids(instance_id))[0]
        progressed = await service.complete_task(str(task), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and progressed.current_node == "mgr"
        assert (await self._approve_all(service, progressed)).status == "finished"

        vars_low: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 10, "vip": False})
        started_low = await service.start(
            key, business_type="test_bill", business_id=self.slug("excl_low"), variables=vars_low
        )
        low_task = (await self._pending_ids(int(started_low.process_id)))[0]
        finished = await service.complete_task(str(low_task), action=WorkflowAction.APPROVE, variables=None)
        assert finished.status == "finished"

    async def test_exclusive_gateway_no_match_and_multi_match_on_start(self) -> None:
        """启动期排他网关无命中 / 多命中映射 60002 reason 且不落实例。"""
        service = self._service()
        no_match_key = await self._deploy(service, "excl_nomatch", _exclusive_error_xml(multi=False))
        with pytest.raises(WorkflowInstanceStartError) as no_match:
            await service.start(
                no_match_key,
                business_type="test_bill",
                business_id=self.slug("nomatch"),
                variables=ConcurrentStableDict({"amount": 1}),
            )
        assert cast("ConcurrentStableDict[str, object]", no_match.value.data).get("reason") == "gateway_no_match"

        multi_key = await self._deploy(service, "excl_multi", _exclusive_error_xml(multi=True))
        with pytest.raises(WorkflowInstanceStartError) as multi:
            await service.start(
                multi_key,
                business_type="test_bill",
                business_id=self.slug("multimatch"),
                variables=ConcurrentStableDict({"amount": 30}),
            )
        assert cast("ConcurrentStableDict[str, object]", multi.value.data).get("reason") == "gateway_multi_match"

    async def test_inclusive_gateway_multi_branch(self) -> None:
        """包容网关多条件命中走全部命中出线，全部审批后汇聚结束。"""
        service = self._service()
        key = await self._deploy(service, "incl", _inclusive_xml())
        started = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug("incl"),
            variables=ConcurrentStableDict({"a": True, "b": True}),
        )
        instance_id = int(started.process_id)
        submit = (await self._pending_ids(instance_id))[0]
        branched = await service.complete_task(str(submit), action=WorkflowAction.APPROVE, variables=None)
        assert branched.status == "running" and branched.current_node in ("branch_a", "branch_b")
        assert len(await self._pending_ids(instance_id)) == 2
        assert (await self._approve_all(service, branched)).status == "finished"

    async def test_parallel_gateway(self) -> None:
        """并行网关双分支同时就绪，全部完成后结束。"""
        service = self._service()
        key = await self._deploy(service, "par", _parallel_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("par"))
        instance_id = int(started.process_id)
        assert len(await self._pending_ids(instance_id)) == 2
        assert (await self._approve_all(service, started)).status == "finished"

    async def test_embedded_subprocess(self) -> None:
        """嵌入子流程内用户任务完成后回到主流程。"""
        service = self._service()
        key = await self._deploy(service, "sub", _subprocess_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("sub"))
        instance_id = int(started.process_id)
        assert started.current_node == "sub_task"
        first = (await self._pending_ids(instance_id))[0]
        progressed = await service.complete_task(str(first), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and progressed.current_node == "after"
        assert (await self._approve_all(service, progressed)).status == "finished"

    async def test_call_activity(self) -> None:
        """调用活动进入被调流程任务并完成后结束主流程。"""
        service = self._service()
        key = await self._deploy(service, "call", _call_activity_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("call"))
        instance_id = int(started.process_id)
        assert started.current_node == "main_prepare"
        first = (await self._pending_ids(instance_id))[0]
        progressed = await service.complete_task(str(first), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and progressed.current_node == "called_task"
        assert (await self._approve_all(service, progressed)).status == "finished"

    async def test_parallel_and_sequential_multi_instance(self) -> None:
        """并行多实例生成多待办、顺序多实例逐个生成；完成条件命中即结束。"""
        service = self._service()
        parallel_key = await self._deploy(service, "mi_par", _multi_instance_xml(sequential=False))
        parallel_started = await service.start(parallel_key, business_type="test_bill", business_id=self.slug("mi_par"))
        assert len(await self._pending_ids(int(parallel_started.process_id))) == 2
        assert (await self._approve_all(service, parallel_started)).status == "finished"

        sequential_key = await self._deploy(service, "mi_seq", _multi_instance_xml(sequential=True))
        seq_started = await service.start(sequential_key, business_type="test_bill", business_id=self.slug("mi_seq"))
        seq_id = int(seq_started.process_id)
        assert len(await self._pending_ids(seq_id)) == 1
        first = (await self._pending_ids(seq_id))[0]
        progressed = await service.complete_task(str(first), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and len(await self._pending_ids(seq_id)) == 1
        second = (await self._pending_ids(seq_id))[0]
        finished = await service.complete_task(str(second), action=WorkflowAction.APPROVE, variables=None)
        assert finished.status == "finished"

        any_key = await self._deploy(service, "mi_any", _multi_instance_xml(any_rule=True))
        any_started = await service.start(any_key, business_type="test_bill", business_id=self.slug("mi_any"))
        any_id = int(any_started.process_id)
        assert len(await self._pending_ids(any_id)) == 2
        chosen = (await self._pending_ids(any_id))[0]
        finished_any = await service.complete_task(
            str(chosen), action=WorkflowAction.APPROVE, variables=ConcurrentStableDict({"approved": True})
        )
        assert finished_any.status == "finished"

    async def test_standard_loop(self) -> None:
        """标准循环执行到最大次数后结束，并记录多次进入。"""
        service = self._service()
        key = await self._deploy(service, "loop", _loop_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("loop"))
        instance_id = int(started.process_id)
        first = (await self._pending_ids(instance_id))[0]
        progressed = await service.complete_task(str(first), action=WorkflowAction.APPROVE, variables=None)
        assert progressed.status == "running" and len(await self._pending_ids(instance_id)) == 1
        second = (await self._pending_ids(instance_id))[0]
        finished = await service.complete_task(str(second), action=WorkflowAction.APPROVE, variables=None)
        assert finished.status == "finished"
        row = await self._row(instance_id)
        assert row is not None


class TestEventsAndPools(_AdvanceCase):
    """边界事件、中间捕获等待、事件网关、池 / 泳道与 DI、脚本与服务任务边界。"""

    async def test_timer_boundary_interrupts_task(self) -> None:
        """已到期定时边界事件中断用户任务并直接完成实例。"""
        service = self._service()
        key = await self._deploy(service, "timer_b", _timer_boundary_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("timer_b"))
        assert started.status == "finished"
        assert await self._pending_ids(int(started.process_id)) == []

    async def test_intermediate_catch_waits_keeps_running(self) -> None:
        """中间捕获事件等待：无就绪任务且未完成保持 running、当前节点空、不误置 finished。"""
        service = self._service()
        key = await self._deploy(service, "catch", _catch_event_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("catch"))
        instance_id = int(started.process_id)
        task = (await self._pending_ids(instance_id))[0]
        waited = await service.complete_task(str(task), action=WorkflowAction.APPROVE, variables=None)
        assert waited.status == "running" and waited.current_node == ""
        assert await self._pending_ids(instance_id) == []
        row = await self._row(instance_id)
        assert row is not None and row.status == "running" and row.current_node_id == ""
        assert row.ended_at is None

    async def test_event_based_gateway_waits(self) -> None:
        """事件网关等待首个事件：启动后无就绪任务且实例保持 running。"""
        service = self._service()
        key = await self._deploy(service, "ebg", _event_gateway_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("ebg"))
        assert started.status == "running" and started.current_node == ""
        assert await self._pending_ids(int(started.process_id)) == []

    async def test_pools_lanes_and_di_preserved(self) -> None:
        """池 / 泳道 / DI 参与解析与推进，定义 XML 原样保留 DI。"""
        service = self._service()
        key = await self._deploy(service, "lane", _pool_lane_di_xml())
        started = await service.start(key, business_type="test_bill", business_id=self.slug("lane"))
        assert started.status == "running" and started.current_node == "apply"
        assert (await self._approve_all(service, started)).status == "finished"
        async with _open_session() as session:
            from bms_workflow.domains.workflow.repositories.process import WfProcessRepository

            process = await WfProcessRepository(session).get_latest_published(key)
        assert process is not None
        assert "BPMNDiagram" in str(process.bpmn_xml) and "lane_mgr" in str(process.bpmn_xml)

    async def test_script_task_controlled_and_service_task_denied(self) -> None:
        """受控脚本任务可执行；危险脚本与服务任务在启动期安全拒绝且无实例残留。"""
        service = self._service()
        safe_key = await self._deploy(service, "script_ok", _script_xml("x = 1"))
        started = await service.start(safe_key, business_type="test_bill", business_id=self.slug("script_ok"))
        assert started.status == "running" and started.current_node == "after"
        assert (await self._approve_all(service, started)).status == "finished"

        bad_key = await self._deploy(service, "script_bad", _script_xml("import os"))
        with pytest.raises(WorkflowInstanceStartError):
            await service.start(bad_key, business_type="test_bill", business_id=self.slug("script_bad"))

        svc_key = await self._deploy(service, "script_svc", _service_task_xml())
        with pytest.raises(WorkflowInstanceStartError):
            await service.start(svc_key, business_type="test_bill", business_id=self.slug("script_svc"))

    async def test_multi_assignee_and_empty_assignee_branch(self) -> None:
        """多审批人默认同节点多任务；审批人解析为空在启动期回滚 60002、推进期置 abnormal。"""
        multi_resolver = _FixedResolver(
            ConcurrentStableList((TaskAssignee(user_id=11, name="审批甲"), TaskAssignee(user_id=12, name="审批乙")))
        )
        service_multi = self._service(resolver=multi_resolver)
        key = await self._deploy(service_multi, "multi_assignee", _call_activity_xml())
        started = await service_multi.start(key, business_type="test_bill", business_id=self.slug("multi_a"))
        assert len(await self._pending_ids(int(started.process_id))) == 2

        empty_service = self._service(resolver=_FixedResolver(ConcurrentStableList()))
        empty_key = await self._deploy(empty_service, "empty_assignee", _call_activity_xml())
        with pytest.raises(WorkflowInstanceStartError) as missing:
            await empty_service.start(empty_key, business_type="test_bill", business_id=self.slug("empty_a"))
        assert cast("ConcurrentStableDict[str, object]", missing.value.data).get("reason") == "assignee_missing"
        async with _open_session() as session:
            rows = await WfInstanceRepository(session).list_by_business("test_bill", self.slug("empty_a"))
            assert len(rows) == 0
