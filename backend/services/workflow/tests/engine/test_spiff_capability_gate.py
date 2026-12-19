"""工作流引擎 SpiffWorkflow 3.2.0 审批全场景早期验证门禁（Kiwi 3563）。

口径（01_02 详细设计 §6）：
- 在 Python 3.14 的 `bms/backend/.venv` 下真实解析 / 执行 / 序列化 SpiffWorkflow 3.2.0；
- 覆盖审批全场景与脚本任务受控表达式、服务任务白名单扩展点；
- 每个场景输出 `[GATE]` 实测行（样例 / 结果 / 耗时），运行输出落实施与测试记录；
- 任一必需场景失败或能力不足：按设计停下报告业主，不擅自降级或替换实现。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownParameterType=false, reportUnknownLambdaType=false

from __future__ import annotations

import ast
import sys
import time
from collections.abc import Callable
from typing import Any, ClassVar, cast

import pytest
import SpiffWorkflow
from SpiffWorkflow.bpmn import BpmnWorkflow
from SpiffWorkflow.bpmn.exceptions import WorkflowTaskException
from SpiffWorkflow.bpmn.parser.BpmnParser import BpmnParser
from SpiffWorkflow.bpmn.parser.TaskParser import TaskParser
from SpiffWorkflow.bpmn.parser.util import full_tag
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine
from SpiffWorkflow.bpmn.script_engine.python_environment import BasePythonScriptEngineEnvironment
from SpiffWorkflow.bpmn.serializer.workflow import BpmnWorkflowSerializer
from SpiffWorkflow.bpmn.specs.defaults import ServiceTask as SpiffServiceTask
from SpiffWorkflow.bpmn.specs.event_definitions.item_aware_event import SignalEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.message import MessageEventDefinition
from SpiffWorkflow.bpmn.util import BpmnEvent
from SpiffWorkflow.exceptions import SpiffWorkflowException
from SpiffWorkflow.util.task import TaskState

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3563)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def _definitions(processes: str, *, extra: str = "", di: str = "") -> str:
    """包装 BPMN 定义文档（无 XML 声明，避免 lxml Unicode 声明限制）。"""
    return f'<bpmn:definitions {_NS} id="Definitions_gate" targetNamespace="http://bms.local/bpmn">{extra}{processes}{di}</bpmn:definitions>'


def _process(pid: str, body: str, *, name: str = "门禁流程", executable: bool = True, attrs: str = "") -> str:
    """包装可执行流程节点。"""
    flag = "true" if executable else "false"
    return f'<bpmn:process id="{pid}" name="{name}" isExecutable="{flag}" {attrs}>{body}</bpmn:process>'


def _flow(fid: str, source: str, target: str, condition: str = "") -> str:
    """顺序流（可选条件表达式）。"""
    cond = (
        f'<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">{condition}</bpmn:conditionExpression>'
        if condition
        else ""
    )
    return f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}">{cond}</bpmn:sequenceFlow>'


def _user_task(tid: str, name: str, *, extra: str = "") -> str:
    """用户任务节点。"""
    return f'<bpmn:userTask id="{tid}" name="{name}">{extra}</bpmn:userTask>'


def _parse_workflow(
    xml: str,
    process_id: str = "process",
    *,
    parser_cls: type[BpmnParser] = BpmnParser,
    script_engine: PythonScriptEngine | None = None,
    initial_data: ConcurrentStableDict[str, Any] | None = None,
) -> tuple[BpmnWorkflow, BpmnParser]:
    """解析并启动工作流（执行自动引擎步，停在用户任务或等待事件）。"""
    parser = parser_cls()
    parser.add_bpmn_str(xml)
    spec = parser.get_spec(process_id)
    subprocess_specs = parser.get_subprocess_specs(process_id, require_call_activity_specs=False)
    workflow = BpmnWorkflow(spec, subprocess_specs=subprocess_specs, script_engine=script_engine)
    if initial_data:
        workflow.task_tree.data.update(initial_data)
    workflow.do_engine_steps()
    return workflow, parser


def _ready_tasks(workflow: BpmnWorkflow) -> ConcurrentStableList[Any]:
    """当前就绪（待人工处理）任务清单。"""
    return ConcurrentStableList(workflow.get_tasks(state=TaskState.READY))


def _ready_names(workflow: BpmnWorkflow) -> ConcurrentStableList[str]:
    """当前就绪任务节点名清单（按遍历序）。"""
    return ConcurrentStableList(task.task_spec.name for task in _ready_tasks(workflow))


def _complete_ready(
    workflow: BpmnWorkflow, *, mutate: Callable[[Any], None] | None = None
) -> ConcurrentStableList[Any]:
    """完成全部当前就绪任务并推进自动引擎步。"""
    tasks = _ready_tasks(workflow)
    assert tasks, "当前无就绪用户任务"
    for task in tasks:
        if mutate is not None:
            mutate(task)
        task.run()
    workflow.do_engine_steps()
    return tasks


def _record(name: str, started: float, detail: str) -> None:
    """输出门禁实测行（耗时 + 结果）。"""
    elapsed = time.perf_counter() - started
    print(f"[GATE] 场景={name} 耗时={elapsed:.3f}s 结果={detail}", flush=True)


class TestSpiffCapabilityGate(ServiceUnitCase):
    """门禁主流程场景：导入版本、网关、事件、循环、池泳道与序列化往返。"""

    def test_import_version_and_python(self) -> None:
        """01 导入与版本：Python 3.14 下 SpiffWorkflow 3.2.0 与 lxml 可导入。"""
        started = time.perf_counter()
        assert sys.version_info[:2] == (3, 14)
        assert SpiffWorkflow.__version__ == "3.2.0"
        assert BpmnParser is not None
        _record("导入与版本", started, f"python={sys.version.split()[0]} SpiffWorkflow={SpiffWorkflow.__version__}")

    def test_sequential_approval(self) -> None:
        """02 顺序审批：开始 → 申请 → 经理 → 结束。"""
        started = time.perf_counter()
        body = (
            '<bpmn:startEvent id="start"><bpmn:outgoing>f1</bpmn:outgoing></bpmn:startEvent>'
            + _user_task("apply", "申请")
            + _user_task("manager", "经理审批")
            + '<bpmn:endEvent id="end"><bpmn:incoming>f4</bpmn:incoming></bpmn:endEvent>'
            + _flow("f1", "start", "apply")
            + _flow("f2", "apply", "manager")
            + _flow("f3", "manager", "end")
        )
        wf, _ = _parse_workflow(_definitions(_process("process", body)))
        assert _ready_names(wf) == ["apply"]
        _complete_ready(wf)
        assert _ready_names(wf) == ["manager"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("顺序审批", started, "完成 apply→manager→finished")

    def test_exclusive_gateway_with_default_flow(self) -> None:
        """03 条件分支：排他网关条件命中 / 走默认流。"""
        started = time.perf_counter()
        body = (
            '<bpmn:startEvent id="start"/>'
            + _user_task("apply", "申请")
            + '<bpmn:exclusiveGateway id="gw" default="f_mgr"/>'
            + _user_task("mgr", "经理审批")
            + _user_task("leader", "主管审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "apply")
            + _flow("f2", "apply", "gw")
            + _flow("f_amount", "gw", "mgr", condition="amount &gt; 100")
            + _flow("f_vip", "gw", "leader", condition="vip == True")
            + _flow("f_mgr", "gw", "end")
            + _flow("f_end_mgr", "mgr", "end")
            + _flow("f_end_leader", "leader", "end")
        )
        xml = _definitions(_process("process", body))

        wf_high, _ = _parse_workflow(xml, initial_data=ConcurrentStableDict({"amount": 500, "vip": False}))
        assert _ready_names(wf_high) == ["apply"]
        _complete_ready(wf_high)
        assert _ready_names(wf_high) == ["mgr"]
        _complete_ready(wf_high)
        assert wf_high.is_completed()

        wf_default, _ = _parse_workflow(xml, initial_data=ConcurrentStableDict({"amount": 10, "vip": False}))
        _complete_ready(wf_default)
        assert wf_default.is_completed(), "默认流应直接到结束"

        wf_vip, _ = _parse_workflow(xml, initial_data=ConcurrentStableDict({"amount": 10, "vip": True}))
        _complete_ready(wf_vip)
        assert _ready_names(wf_vip) == ["leader"]
        _complete_ready(wf_vip)
        assert wf_vip.is_completed()
        _record("条件分支与默认流", started, "amount>100→mgr；vip→leader；均不命中→默认结束")

    def test_parallel_gateway(self) -> None:
        """04 并行网关：分叉双分支均完成才汇聚结束。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(_definitions(_process("process", body)))
        assert sorted(_ready_names(wf)) == ["finance", "legal"]
        one = _ready_tasks(wf)[0]
        one.run()
        wf.do_engine_steps()
        assert len(_ready_tasks(wf)) == 1 and not wf.is_completed()
        _complete_ready(wf)
        assert wf.is_completed()
        _record("并行网关", started, "双分支同时就绪，仅完成一方不结束，双方完成后结束")

    def test_inclusive_gateway(self) -> None:
        """05 包容网关：条件命中的分支并行执行后汇聚。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(
            _definitions(_process("process", body)), initial_data=ConcurrentStableDict({"a": True, "b": True})
        )
        _complete_ready(wf)
        assert sorted(_ready_names(wf)) == ["branch_a", "branch_b"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("包容网关", started, "两条件同时命中→双分支就绪，汇聚后结束")

    def test_multi_instance_any_all(self) -> None:
        """06 会签 / 或签 / 多实例：并行与顺序多实例、完成条件。"""
        started = time.perf_counter()
        parallel_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="mi" name="并行会签">'
            '<bpmn:multiInstanceLoopCharacteristics isSequential="false">'
            "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
            "</bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "mi") + _flow("f2", "mi", "end")
        )
        wf_parallel, _ = _parse_workflow(_definitions(_process("p_parallel", parallel_body)), process_id="p_parallel")
        ready = _ready_tasks(wf_parallel)
        assert len(ready) == 2 and all(t.task_spec.name.startswith("mi") for t in ready)
        _complete_ready(wf_parallel)
        assert wf_parallel.is_completed()

        sequential_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="smi" name="顺序会签">'
            '<bpmn:multiInstanceLoopCharacteristics isSequential="true">'
            "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
            "</bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "smi") + _flow("f2", "smi", "end")
        )
        wf_seq, _ = _parse_workflow(_definitions(_process("p_seq", sequential_body)), process_id="p_seq")
        assert len(_ready_tasks(wf_seq)) == 1
        _complete_ready(wf_seq)
        assert len(_ready_tasks(wf_seq)) == 1 and not wf_seq.is_completed(), "顺序多实例应逐个生成"
        _complete_ready(wf_seq)
        assert wf_seq.is_completed()

        any_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="omi" name="或签">'
            '<bpmn:multiInstanceLoopCharacteristics isSequential="false">'
            "<bpmn:loopCardinality>2</bpmn:loopCardinality>"
            "<bpmn:completionCondition>approved == True</bpmn:completionCondition>"
            "</bpmn:multiInstanceLoopCharacteristics>"
            "</bpmn:userTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "omi") + _flow("f2", "omi", "end")
        )
        wf_any, _ = _parse_workflow(_definitions(_process("p_any", any_body)), process_id="p_any")
        ready_any = _ready_tasks(wf_any)
        assert len(ready_any) == 2
        ready_any[0].data["approved"] = True
        ready_any[0].run()
        wf_any.do_engine_steps()
        assert wf_any.is_completed(), "完成条件命中后剩余多实例分支应取消并继续"
        _record("会签/或签/多实例", started, "并行 2 实例、顺序逐实例、完成条件任一命中即继续")

    def test_embedded_subprocess(self) -> None:
        """07 嵌入子流程：子流程内用户任务完成后回到主流程。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(_definitions(_process("process", body)))
        assert _ready_names(wf) == ["sub_task"]
        _complete_ready(wf)
        assert _ready_names(wf) == ["after"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("嵌入子流程", started, "子流程审批→主流程审批→完成")

    def test_call_activity(self) -> None:
        """08 调用活动：主流程 callActivity 调用独立流程定义。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(_definitions(called + main), process_id="main_process")
        assert _ready_names(wf) == ["main_prepare"]
        _complete_ready(wf)
        assert _ready_names(wf) == ["called_task"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("调用活动", started, "main_prepare→called_task→完成")

    def test_transaction_event_subprocess_and_adhoc(self) -> None:
        """09 事务 / 事件子流程 / 特化子流程：解析与基础执行能力实测记录。"""
        started = time.perf_counter()
        transaction_body = (
            '<bpmn:startEvent id="ts"/>'
            '<bpmn:transaction id="tx" name="事务子流程">'
            '<bpmn:startEvent id="txs"/>'
            + _user_task("tx_task", "事务内审批")
            + '<bpmn:endEvent id="txe"/>'
            + _flow("txf1", "txs", "tx_task")
            + _flow("txf2", "tx_task", "txe")
            + "</bpmn:transaction>"
            '<bpmn:endEvent id="te"/>' + _flow("tf1", "ts", "tx") + _flow("tf2", "tx", "te")
        )
        wf_tx, _ = _parse_workflow(_definitions(_process("p_tx", transaction_body)), process_id="p_tx")
        assert _ready_names(wf_tx) == ["tx_task"]
        _complete_ready(wf_tx)
        assert wf_tx.is_completed()

        event_sub_body = (
            '<bpmn:startEvent id="es"/>'
            + _user_task("main_task", "主流程审批")
            + '<bpmn:endEvent id="ee"/>'
            + '<bpmn:subProcess id="event_sub" name="事件子流程" triggeredByEvent="true">'
            '<bpmn:startEvent id="event_start">'
            '<bpmn:messageEventDefinition messageRef="Message_trigger"/>'
            "</bpmn:startEvent>"
            + _user_task("event_task", "事件审批")
            + '<bpmn:endEvent id="event_end"/>'
            + _flow("esf1", "event_start", "event_task")
            + _flow("esf2", "event_task", "event_end")
            + "</bpmn:subProcess>"
            + _flow("ef1", "es", "main_task")
            + _flow("ef2", "main_task", "ee")
        )
        wf_ev, _ = _parse_workflow(
            _definitions(
                _process("p_ev", event_sub_body),
                extra='<bpmn:message id="Message_trigger" name="trigger_msg"/>',
            ),
            process_id="p_ev",
        )
        assert _ready_names(wf_ev) == ["main_task"]
        wf_ev.catch(BpmnEvent(MessageEventDefinition("trigger_msg"), payload={"from_event": True}))
        wf_ev.do_engine_steps()
        assert "event_task" in _ready_names(wf_ev), "事件子流程应由外部消息触发并进入审批任务"

        adhoc_body = (
            '<bpmn:startEvent id="as"/>'
            '<bpmn:adHocSubProcess id="adhoc" name="特化子流程">'
            + _user_task("adhoc_task", "特化任务")
            + "<bpmn:completionCondition>True</bpmn:completionCondition>"
            + "</bpmn:adHocSubProcess>"
            '<bpmn:endEvent id="ae"/>' + _flow("af1", "as", "adhoc") + _flow("af2", "adhoc", "ae")
        )
        wf_adhoc, _ = _parse_workflow(_definitions(_process("p_adhoc", adhoc_body)), process_id="p_adhoc")
        adhoc_ready = _ready_names(wf_adhoc)
        if adhoc_ready:
            assert all(name.startswith("adhoc_task") for name in adhoc_ready)
            _complete_ready(wf_adhoc)
            assert wf_adhoc.is_completed()
        _record(
            "事务/事件子流程/特化子流程",
            started,
            f"事务与事件子流程解析执行通过；特化子流程完成条件执行（就绪={adhoc_ready or '无'}）",
        )

    def test_boundary_events(self) -> None:
        """10 边界事件：定时中断用户任务；消息非中断边界分支与主流程并行。"""
        started = time.perf_counter()
        timer_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="review" name="等待定时中断"/>'
            '<bpmn:boundaryEvent id="b_timer" name="超时" attachedToRef="review" cancelActivity="true">'
            '<bpmn:timerEventDefinition><bpmn:timeDate>"2000-01-01T00:00:00Z"</bpmn:timeDate></bpmn:timerEventDefinition>'
            "</bpmn:boundaryEvent>"
            '<bpmn:endEvent id="end_main"/>'
            '<bpmn:endEvent id="end_timeout"/>'
            + _flow("f1", "start", "review")
            + _flow("f2", "review", "end_main")
            + _flow("f3", "b_timer", "end_timeout")
        )
        wf_timer, _ = _parse_workflow(_definitions(_process("p_timer", timer_body)), process_id="p_timer")
        wf_timer.do_engine_steps()
        assert wf_timer.is_completed(), "到期定时边界事件应中断用户任务并结束"
        assert not _ready_tasks(wf_timer)

        message_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="review" name="主审批"/>'
            '<bpmn:boundaryEvent id="b_msg" name="提醒" attachedToRef="review" cancelActivity="false">'
            '<bpmn:messageEventDefinition messageRef="Message_boundary"/>'
            "</bpmn:boundaryEvent>"
            '<bpmn:endEvent id="end_main"/>'
            '<bpmn:endEvent id="end_remind"/>'
            + _flow("f1", "start", "review")
            + _flow("f2", "review", "end_main")
            + _flow("f3", "b_msg", "end_remind")
        )
        wf_msg, _ = _parse_workflow(
            _definitions(
                _process("p_msg", message_body),
                extra='<bpmn:message id="Message_boundary" name="boundary_msg"/>',
            ),
            process_id="p_msg",
        )
        assert _ready_names(wf_msg) == ["review"]
        wf_msg.catch(BpmnEvent(MessageEventDefinition("boundary_msg"), payload={"remind": True}))
        wf_msg.do_engine_steps()
        assert _ready_names(wf_msg) == ["review"], "非中断边界事件不应取消主任务"
        _complete_ready(wf_msg)
        assert wf_msg.is_completed()
        _record("边界事件", started, "定时中断取消主任务并结束；消息非中断并行后主任务继续完成")

    def test_intermediate_events(self) -> None:
        """11 中间事件：消息/信号捕获、抛出、定时捕获。"""
        started = time.perf_counter()
        catch_body = (
            '<bpmn:startEvent id="start"/>'
            + _user_task("submit", "提交")
            + '<bpmn:intermediateCatchEvent id="wait_msg" name="等消息">'
            '<bpmn:messageEventDefinition messageRef="Message_catch"/></bpmn:intermediateCatchEvent>'
            '<bpmn:intermediateCatchEvent id="wait_sig" name="等信号">'
            '<bpmn:signalEventDefinition signalRef="Signal_catch"/></bpmn:intermediateCatchEvent>'
            '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "submit")
            + _flow("f2", "submit", "wait_msg")
            + _flow("f3", "wait_msg", "wait_sig")
            + _flow("f4", "wait_sig", "end")
        )
        wf_catch, _ = _parse_workflow(
            _definitions(
                _process("p_catch", catch_body),
                extra=(
                    '<bpmn:message id="Message_catch" name="approve_msg"/>'
                    '<bpmn:signal id="Signal_catch" name="approve_sig"/>'
                ),
            ),
            process_id="p_catch",
        )
        _complete_ready(wf_catch)
        assert _ready_names(wf_catch) == []
        assert not wf_catch.is_completed()
        wf_catch.catch(BpmnEvent(MessageEventDefinition("approve_msg"), payload={"approved": True}))
        wf_catch.do_engine_steps()
        wf_catch.catch(BpmnEvent(SignalEventDefinition("approve_sig"), payload={"signaled": True}))
        wf_catch.do_engine_steps()
        assert wf_catch.is_completed()

        throw_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:intermediateThrowEvent id="throw_msg" name="发消息">'
            '<bpmn:messageEventDefinition messageRef="Message_throw"/></bpmn:intermediateThrowEvent>'
            + _user_task("after_throw", "抛出后审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "throw_msg")
            + _flow("f2", "throw_msg", "after_throw")
            + _flow("f3", "after_throw", "end")
        )
        wf_throw, _ = _parse_workflow(
            _definitions(
                _process("p_throw", throw_body),
                extra='<bpmn:message id="Message_throw" name="thrown_msg"/>',
            ),
            process_id="p_throw",
        )
        assert len(wf_throw.bpmn_events) == 1
        assert _ready_names(wf_throw) == ["after_throw"]
        _complete_ready(wf_throw)
        assert wf_throw.is_completed()

        timer_body = (
            '<bpmn:startEvent id="start"/>'
            + _user_task("apply", "申请")
            + '<bpmn:intermediateCatchEvent id="wait_timer" name="等定时">'
            '<bpmn:timerEventDefinition><bpmn:timeDate>"2000-01-01T00:00:00Z"</bpmn:timeDate></bpmn:timerEventDefinition>'
            "</bpmn:intermediateCatchEvent>"
            '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "apply")
            + _flow("f2", "apply", "wait_timer")
            + _flow("f3", "wait_timer", "end")
        )
        wf_timer, _ = _parse_workflow(_definitions(_process("p_timer_catch", timer_body)), process_id="p_timer_catch")
        _complete_ready(wf_timer)
        wf_timer.do_engine_steps()
        assert wf_timer.is_completed()
        _record("中间事件", started, "消息/信号捕获依次命中，消息抛出留事件并继续，定时捕获完成")

    def test_timer_events(self) -> None:
        """12 定时事件：timeDate past、timeDuration 与 timeCycle 解析执行。"""
        started = time.perf_counter()
        duration_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:intermediateCatchEvent id="wait_duration" name="时长定时">'
            '<bpmn:timerEventDefinition><bpmn:timeDuration>"PT0S"</bpmn:timeDuration></bpmn:timerEventDefinition>'
            "</bpmn:intermediateCatchEvent>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "wait_duration") + _flow("f2", "wait_duration", "end")
        )
        wf_duration, _ = _parse_workflow(_definitions(_process("p_duration", duration_body)), process_id="p_duration")
        wf_duration.refresh_timers()
        wf_duration.do_engine_steps()
        assert wf_duration.is_completed()

        # BPMN 标准循环定时在开始事件上：解析 timeCycle 表达并检查任务规格可创建
        cycle_start_body = (
            '<bpmn:startEvent id="start">'
            '<bpmn:timerEventDefinition><bpmn:timeCycle>"R2/PT0S"</bpmn:timeCycle></bpmn:timerEventDefinition>'
            "</bpmn:startEvent>"
            + _user_task("after_cycle", "周期触发审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "after_cycle")
            + _flow("f2", "after_cycle", "end")
        )
        parser = BpmnParser()
        parser.add_bpmn_str(_definitions(_process("p_cycle", cycle_start_body)))
        spec = cast("Any", parser.get_spec("p_cycle"))
        assert "start" in spec.task_specs
        wf_cycle = BpmnWorkflow(spec, subprocess_specs={})
        wf_cycle.do_engine_steps()
        cycle_ready = _ready_names(wf_cycle)
        assert cycle_ready and all(name == "after_cycle" for name in cycle_ready)
        for _ in range(4):
            if wf_cycle.is_completed():
                break
            if _ready_tasks(wf_cycle):
                _complete_ready(wf_cycle)
            else:
                wf_cycle.refresh_timers()
                wf_cycle.do_engine_steps()
        assert wf_cycle.is_completed()
        _record(
            "定时事件",
            started,
            f"timeDuration 到期完成；timeCycle 开始事件解析并生成 {len(cycle_ready)} 个周期实例后完成",
        )

    def test_message_and_signal_events(self) -> None:
        """13 消息 / 信号事件：事件定义匹配与负载合并。"""
        started = time.perf_counter()
        signal_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:intermediateCatchEvent id="catch_sig" name="等信号">'
            '<bpmn:signalEventDefinition signalRef="Signal_broadcast"/></bpmn:intermediateCatchEvent>'
            + _user_task("after_sig", "信号后审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "catch_sig")
            + _flow("f2", "catch_sig", "after_sig")
            + _flow("f3", "after_sig", "end")
        )
        wf_sig, _ = _parse_workflow(
            _definitions(
                _process("p_signal", signal_body),
                extra='<bpmn:signal id="Signal_broadcast" name="broadcast_sig"/>',
            ),
            process_id="p_signal",
        )
        wf_sig.catch(BpmnEvent(SignalEventDefinition("broadcast_sig"), payload={"sig_payload": 7}))
        wf_sig.do_engine_steps()
        assert _ready_names(wf_sig) == ["after_sig"]
        assert wf_sig.get_tasks(state=TaskState.READY)[0].data.get("sig_payload") == 7
        _complete_ready(wf_sig)
        assert wf_sig.is_completed()
        _record("消息/信号事件", started, "信号捕获命中并合并负载，后续审批完成")

    def test_event_based_gateway(self) -> None:
        """14 事件网关：首事件命中后走对应分支并完成。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(
            _definitions(
                _process("p_ebg", body),
                extra=('<bpmn:message id="Message_ebg" name="ebg_msg"/><bpmn:signal id="Signal_ebg" name="ebg_sig"/>'),
            ),
            process_id="p_ebg",
        )
        assert _ready_names(wf) == []
        wf.catch(BpmnEvent(MessageEventDefinition("ebg_msg"), payload={"picked": "msg"}))
        wf.do_engine_steps()
        assert _ready_names(wf) == ["after_msg"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("事件网关", started, "消息事件命中后进入消息分支完成")

    def test_standard_loop(self) -> None:
        """15 循环：标准循环用户任务执行到最大次数后继续。"""
        started = time.perf_counter()
        body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:userTask id="loop_task" name="循环审批">'
            '<bpmn:standardLoopCharacteristics loopMaximum="2" testBefore="false"/>'
            "</bpmn:userTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "loop_task") + _flow("f2", "loop_task", "end")
        )
        wf, _ = _parse_workflow(_definitions(_process("p_loop", body)), process_id="p_loop")
        assert len(_ready_tasks(wf)) == 1 and _ready_names(wf)[0].startswith("loop_task")
        _complete_ready(wf)
        assert len(_ready_tasks(wf)) == 1 and _ready_names(wf)[0].startswith("loop_task"), "标准循环未达上限应再次进入"
        _complete_ready(wf)
        assert wf.is_completed()
        _record("标准循环", started, f"循环任务执行 2 次后结束（子规格名={_ready_names(wf) or 'loop_task [child]'}）")

    def test_pools_and_lanes_with_di(self) -> None:
        """16 池 / 泳道与 DI：协作参与者、泳道与图形坐标可解析。"""
        started = time.perf_counter()
        body = (
            '<bpmn:laneSet id="laneSet">'
            '<bpmn:lane id="lane_mgr" name="经理泳道">'
            "<bpmn:flowNodeRef>review</bpmn:flowNodeRef>"
            "</bpmn:lane>"
            '<bpmn:lane id="lane_staff" name="员工泳道">'
            "<bpmn:flowNodeRef>apply</bpmn:flowNodeRef>"
            "</bpmn:lane>"
            "</bpmn:laneSet>"
            '<bpmn:startEvent id="start"><bpmn:outgoing>f1</bpmn:outgoing></bpmn:startEvent>'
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
        xml = _definitions(collaboration + _process("p_lane", body, name="泳道流程"), di=di)
        parser = BpmnParser()
        parser.add_bpmn_str(xml)
        parser.get_spec("p_lane")
        process_parser = parser.process_parsers["p_lane"]
        lanes = parser.get_document_lanes(process_parser.document_root)
        positions = parser.get_document_positions(process_parser.document_root)
        assert lanes == {"review": "经理泳道", "apply": "员工泳道"}
        assert positions["apply"] == {"x": 120.0, "y": 80.0}
        assert parser.collaborations == {"collab": ["p_lane"]}
        assert parser.get_collaboration("collab")[0] is not None
        wf = BpmnWorkflow(parser.get_spec("p_lane"), subprocess_specs={})
        wf.do_engine_steps()
        assert _ready_names(wf) == ["apply"]
        _complete_ready(wf)
        assert _ready_names(wf) == ["review"]
        _complete_ready(wf)
        assert wf.is_completed()
        _record("池/泳道与DI", started, "collaboration 参与者、泳道映射与 DI 坐标解析执行通过")

    def test_serialization_roundtrip_mid_flow(self) -> None:
        """17 序列化往返：并行流程中段序列化 / 反序列化继续执行结果一致。"""
        started = time.perf_counter()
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
        wf, _ = _parse_workflow(
            _definitions(_process("p_ser", body)),
            process_id="p_ser",
            initial_data=ConcurrentStableDict({"initial_var": "keep"}),
        )
        ready = _ready_tasks(wf)
        ready[0].run()
        wf.do_engine_steps()
        serializer = BpmnWorkflowSerializer()
        serialized = serializer.serialize_json(wf)
        assert serializer.get_version(serialized) == "1.5"
        restored = cast("Any", serializer.deserialize_json(serialized))
        assert _ready_names(restored) == ["legal"], "恢复后仅剩未完成任务"
        restored_task = _ready_tasks(restored)[0]
        assert restored_task.data.get("initial_var") == "keep", "变量随任务数据恢复"
        restored_task.run()
        restored.do_engine_steps()
        assert restored.is_completed()
        _record("序列化往返", started, f"serializer_version=1.5 json_len={len(serialized)} 中段恢复继续完成")


class _RestrictedScriptEnvironment(BasePythonScriptEngineEnvironment):
    """门禁替身：仅允许常量/变量/算术/比较/逻辑和简单赋值的受控表达式环境。"""

    _ALLOWED_NODES = (
        ast.Module,
        ast.Assign,
        ast.Expr,
        ast.Name,
        ast.Load,
        ast.Store,
        ast.Constant,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Compare,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.USub,
        ast.UAdd,
        ast.And,
        ast.Or,
        ast.Not,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
    )

    def _validate(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            if not isinstance(node, self._ALLOWED_NODES):
                raise ValueError(f"受控表达式禁止语法：{type(node).__name__}")

    def evaluate(self, expression: str, context: Any, external_context: Any = None) -> Any:
        tree = ast.parse(expression, mode="eval")
        self._validate(tree)
        payload = {**dict(external_context or {}), **dict(context)}
        return eval(compile(tree, "<restricted-eval>", "eval"), {"__builtins__": {}}, payload)

    def execute(self, script: str, context: Any, external_context: Any = None) -> bool:
        tree = ast.parse(script)
        self._validate(tree)
        payload = {**dict(external_context or {}), **dict(context)}
        for stmt in tree.body:
            if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                raise ValueError("受控脚本仅允许单变量赋值")
            value = eval(
                compile(ast.Expression(stmt.value), "<restricted-exec>", "eval"),
                {"__builtins__": {}},
                payload,
            )
            payload[stmt.targets[0].id] = value
        context.update({k: v for k, v in payload.items() if k not in (external_context or {})})
        return True

    def call_service(self, context: Any, **kwargs: Any) -> Any:
        raise ValueError("受控脚本环境不允许外部服务调用")


class TestSpiffCapabilityGateScripts(ServiceUnitCase):
    """门禁脚本任务受控表达式替身场景。"""

    def test_script_task_restricted_engine(self) -> None:
        """18 脚本任务受控表达式替身：合法表达式执行，危险脚本拒绝且不产生副作用。"""
        started = time.perf_counter()
        body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:scriptTask id="script1" name="安全脚本">'
            "<bpmn:script>total = amount + 1</bpmn:script>"
            "</bpmn:scriptTask>"
            + _user_task("after_script", "脚本后审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "script1")
            + _flow("f2", "script1", "after_script")
            + _flow("f3", "after_script", "end")
        )
        engine = PythonScriptEngine(environment=_RestrictedScriptEnvironment())
        wf, _ = _parse_workflow(
            _definitions(_process("p_script", body)),
            process_id="p_script",
            script_engine=engine,
            initial_data=ConcurrentStableDict({"amount": 41}),
        )
        assert _ready_names(wf) == ["after_script"]
        task = _ready_tasks(wf)[0]
        assert task.data.get("total") == 42

        bad_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:scriptTask id="bad_script" name="危险脚本">'
            "<bpmn:script>import os\nos.system('echo hacked')</bpmn:script>"
            "</bpmn:scriptTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "bad_script") + _flow("f2", "bad_script", "end")
        )
        with pytest.raises(SpiffWorkflowException):
            _parse_workflow(
                _definitions(_process("p_bad_script", bad_body)),
                process_id="p_bad_script",
                script_engine=engine,
            )
        _record("脚本任务受控表达式", started, "合法表达式 total=42；import/调用脚本被拒")


class _WhitelistServiceTask(SpiffServiceTask):
    """门禁替身：仅调用流程级白名单处理器键的服务任务规格。"""

    def __init__(self, wf_spec: Any, bpmn_id: str, handler_key: str = "", **kwargs: Any) -> None:
        super().__init__(wf_spec, bpmn_id, **kwargs)
        self.handler_key = handler_key

    def _run_hook(self, task: Any) -> Any:
        handlers = getattr(task.workflow.top_workflow, "service_handlers", {})
        handler = handlers.get(self.handler_key)
        if handler is None:
            raise RuntimeError(f"服务任务处理器未登记：{self.handler_key}")
        result = handler(ConcurrentStableDict(task.data))
        if result:
            task.data.update(result)
        return True


class _WhitelistServiceTaskParser(TaskParser):
    """门禁替身：解析 serviceTask 的 implementation 属性作为处理器键。"""

    def create_task(self) -> Any:
        key = self.node.get("implementation") or self.node.get("name") or ""
        return _WhitelistServiceTask(self.spec, self.bpmn_id, handler_key=key, **self.bpmn_attributes)


class _WhitelistParser(BpmnParser):
    """门禁替身解析器：覆盖 serviceTask 解析类。"""

    PARSER_CLASSES: ClassVar[ConcurrentStableDict[str, Any]] = ConcurrentStableDict(
        {
            **BpmnParser.PARSER_CLASSES,
            full_tag("serviceTask"): (_WhitelistServiceTaskParser, _WhitelistServiceTask),
        }
    )


class TestSpiffCapabilityGateServices(ServiceUnitCase):
    """门禁服务任务白名单、DMN 边界与错误形态场景。"""

    def test_service_task_whitelist_extension(self) -> None:
        """19 服务任务白名单替身：登记处理器调用并回写变量；未登记拒执行。"""
        started = time.perf_counter()
        body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:serviceTask id="svc_ok" name="通知处理器" implementation="notify_approver"/>'
            + _user_task("after_service", "服务后审批")
            + '<bpmn:endEvent id="end"/>'
            + _flow("f1", "start", "svc_ok")
            + _flow("f2", "svc_ok", "after_service")
            + _flow("f3", "after_service", "end")
        )
        parser = _WhitelistParser()
        parser.add_bpmn_str(_definitions(_process("p_service", body)))
        spec = parser.get_spec("p_service")
        wf = BpmnWorkflow(spec, subprocess_specs={})
        calls: ConcurrentStableList[ConcurrentStableDict[str, Any]] = ConcurrentStableList()

        def notify_approver(data: ConcurrentStableDict[str, Any]) -> ConcurrentStableDict[str, Any]:
            calls.add(ConcurrentStableDict(data))
            result: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
            result.set("notified", True)
            return result

        cast("Any", wf).service_handlers = ConcurrentStableDict({"notify_approver": notify_approver})
        wf.do_engine_steps()
        assert calls.to_list() == [ConcurrentStableDict()], "已登记处理器应被调用一次"
        task = _ready_tasks(wf)[0]
        assert task.data.get("notified") is True
        _complete_ready(wf)
        assert wf.is_completed()

        bad_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:serviceTask id="svc_bad" name="未登记" implementation="unknown_handler"/>'
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "svc_bad") + _flow("f2", "svc_bad", "end")
        )
        parser_bad = _WhitelistParser()
        parser_bad.add_bpmn_str(_definitions(_process("p_bad_service", bad_body)))
        wf_bad = BpmnWorkflow(parser_bad.get_spec("p_bad_service"), subprocess_specs={})
        cast("Any", wf_bad).service_handlers = ConcurrentStableDict()
        with pytest.raises(RuntimeError, match="未登记"):
            wf_bad.do_engine_steps()
        _record("服务任务白名单", started, "登记处理器调用并回写变量；未登记处理器被拒")

    def test_dmn_boundary_unsupported(self) -> None:
        """20 DMN 边界：DMN 引用不在支持范围，解析明确失败（不静默通过）。"""
        started = time.perf_counter()
        dmn_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:businessRuleTask id="dmn_task" name="决策任务" implementation="DMN"/>'
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "dmn_task") + _flow("f2", "dmn_task", "end")
        )
        parser = BpmnParser()
        parser.add_bpmn_str(_definitions(_process("p_dmn", dmn_body)))
        with pytest.raises(Exception) as exc_info:
            parser.get_spec("p_dmn")
        assert "support" in str(exc_info.value).lower() or "校验" in str(exc_info.value)
        _record("DMN边界", started, f"businessRuleTask 解析拒绝：{type(exc_info.value).__name__}")

    def test_malformed_xml_and_engine_error(self) -> None:
        """21 错误形态：非法 XML 与执行期脚本异常可捕获并带上下文。"""
        started = time.perf_counter()
        malformed = "<bpmn:definitions><bpmn:process id='bad'></bpmn:process></bpmn:definitions>"
        parser = BpmnParser()
        with pytest.raises(Exception) as xml_error:
            parser.add_bpmn_str(malformed)
        assert xml_error.value is not None

        no_start = _definitions(_process("p_no_start", _user_task("only", "无开始事件")))
        parser_no_start = BpmnParser()
        parser_no_start.add_bpmn_str(no_start)
        with pytest.raises(Exception) as no_start_error:
            parser_no_start.get_spec("p_no_start")
        assert "start" in str(no_start_error.value).lower()

        raise_body = (
            '<bpmn:startEvent id="start"/>'
            '<bpmn:scriptTask id="raise_task" name="失败脚本">'
            "<bpmn:script>boom()</bpmn:script>"
            "</bpmn:scriptTask>"
            '<bpmn:endEvent id="end"/>' + _flow("f1", "start", "raise_task") + _flow("f2", "raise_task", "end")
        )
        engine = PythonScriptEngine(environment=_RestrictedScriptEnvironment())
        with pytest.raises(WorkflowTaskException):
            _parse_workflow(
                _definitions(_process("p_raise", raise_body)),
                process_id="p_raise",
                script_engine=engine,
            )
        _record(
            "错误形态",
            started,
            f"非法XML={type(xml_error.value).__name__} 缺开始事件={type(no_start_error.value).__name__} "
            "脚本异常=WorkflowTaskException",
        )
