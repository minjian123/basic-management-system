# ruff: noqa: E501
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownParameterType=false, reportUnknownLambdaType=false
"""流程定义 BPMN 全量元素、节点属性与引擎预解析校验（Kiwi 3571）。

覆盖：
- BPMN 2.0 支持清单正例（含决策 1 补充实测确认纳入的元素 / 事件）与反例（非法 XML、不支持元素、DMN、缺必填属性、危险脚本、未登记处理器）；
- 节点属性契约（用户任务、网关条件与默认流、事件、循环 / 多实例、服务任务、脚本任务、子流程）与 XML 往返；
- 错误码 60006 的元素级定位（`elementId` / 错误明细 / 截断标记）与 02_01 接口兼容；
- 为 06_02 前端建模器扩展提供契约样例。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from SpiffWorkflow.bpmn import BpmnWorkflow
from SpiffWorkflow.bpmn.parser.BpmnParser import BpmnParser
from SpiffWorkflow.bpmn.parser.ValidationException import ValidationException
from SpiffWorkflow.util.task import TaskState

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.roots import BaseFrameworkObject
from bms_core.workflow.errors import WorkflowDefinitionInvalidError
from bms_workflow.domains.workflow.services.definition.bpmn_validator import (
    BpmnDefinitionValidator,
    BpmnValidationIssue,
    BpmnValidationReport,
)
from bms_workflow.domains.workflow.services.definition.service_tasks import (
    ServiceTaskHandlerCatalog,
)
from bms_workflow.domains.workflow.services.definition.validator import (
    DefinitionValidator,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.expression import (
    ExpressionIssue,
    SafeExpressionEngine,
    VariableSchema,
    build_variable_schema,
    parse_variables_attribute,
)
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowCase

pytestmark = pytest.mark.kiwi_id(3571)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'xmlns:dmn="https://www.omg.org/spec/DMN/20191111/MODEL/" '
    'xmlns:camunda="http://camunda.org/schema/1.0/bpmn" '
    'xmlns:bms="http://bms.local/schema/bpmn"'
)
_BMS_TASK_ATTRS = ' bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="any"'
_DEFAULT_VARIABLES_JSON = (
    '{"amount":"number","vip":"boolean","a":"boolean","b":"boolean","x":"number",'
    '"count":"number","approved":"boolean","late":"boolean","expr":"number",'
    '"total":"number","items":{"type":"list","item":"number"}}'
)


def _defs(processes: str, *, extra: str = "", di: str = "", root_attrs: str = 'id="D1"') -> str:
    """包装 BPMN definitions（默认声明 bms 扩展命名空间）。"""
    return f'<bpmn:definitions {_NS} {root_attrs} targetNamespace="http://bms.local/bpmn">{extra}{processes}{di}</bpmn:definitions>'


def _process(
    pid: str,
    body: str,
    *,
    name: str = "测试流程",
    executable: str | None = "true",
    attrs: str = "",
    variables: str | None = _DEFAULT_VARIABLES_JSON,
) -> str:
    """包装 process（默认带 bms:variables 声明，供条件 / 脚本样例引用）。"""
    executable_attr = "" if executable is None else f' isExecutable="{executable}"'
    variables_attr = "" if variables is None else f" bms:variables='{variables}'"
    return f'<bpmn:process id="{pid}" name="{name}"{executable_attr}{variables_attr}{attrs}>{body}</bpmn:process>'


def _flow(
    fid: str,
    source: str,
    target: str,
    *,
    condition: str | None = None,
    extra: str = "",
) -> str:
    """构造顺序流（可选条件表达式）。"""
    condition_xml = (
        f'<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">{condition}</bpmn:conditionExpression>'
        if condition is not None
        else ""
    )
    return (
        f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}"{extra}>'
        f"{condition_xml}</bpmn:sequenceFlow>"
    )


def _user(tid: str, name: str = "审批", *, attrs: str = _BMS_TASK_ATTRS, body: str = "") -> str:
    """构造规范用户任务。"""
    return f'<bpmn:userTask id="{tid}" name="{name}"{attrs}>{body}</bpmn:userTask>'


def _simple_xml(process_id: str = "p_seq", *, name: str = "顺序审批", body: str | None = None) -> str:
    """最小合法流程（开始 → 用户任务 → 结束）。"""
    process_body = body or (
        '<bpmn:startEvent id="start"/>'
        + _user("task_1", "审批")
        + '<bpmn:endEvent id="end"/>'
        + _flow("f1", "start", "task_1")
        + _flow("f2", "task_1", "end")
    )
    return _defs(_process(process_id, process_body, name=name))


class _StaticCatalog(BaseFrameworkObject):
    """固定已登记处理器键的测试目录（处理器契约：可选入参 amount）。"""

    def __init__(self, keys: ConcurrentStableFrozenSet[str]) -> None:
        self._keys = keys
        self._descriptor = ServiceTaskHandlerDescriptor(
            handler_key="notify_approver",
            name="通知审批人",
            input_fields=ConcurrentStableFrozenList(
                (
                    ServiceTaskFieldSchema(
                        name="amount",
                        type="any",
                        required=False,
                        description="金额",
                    ),
                )
            ),
        )

    def registered_handler_keys(self) -> ConcurrentStableFrozenSet[str]:
        return self._keys

    def get_handler(self, handler_key: str) -> ServiceTaskHandlerDescriptor | None:
        if handler_key != "notify_approver":
            return None
        return self._descriptor


class _FailingExpressionEngine(SafeExpressionEngine):
    """固定返回注入违规的表达式引擎替身（验证校验器可注入扩展点）。"""

    def validate_script(self, script: str, schema: VariableSchema) -> Any:
        del script, schema
        return ConcurrentStableFrozenList((ExpressionIssue(code="EXPRESSION_UNSAFE", message="注入违规"),))


class _RaisingStructureValidator(BaseFrameworkObject):
    """结构校验抛出未预期异常的替身（覆盖外层异常映射）。"""

    def validate(self, bpmn_xml: str) -> BpmnValidationReport:
        del bpmn_xml
        raise RuntimeError("structure boom")


class _RaisingRuntime(BaseFrameworkObject):
    """解析时抛出指定异常的运行时替身。"""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def parse_definition(self, bpmn_xml: str) -> Any:
        del bpmn_xml
        raise self._error


def _validator(
    *,
    handlers: ConcurrentStableFrozenSet[str] | None = None,
    expression_engine: SafeExpressionEngine | None = None,
) -> BpmnDefinitionValidator:
    """构造校验器（可选固定处理器目录 / 表达式引擎替身）。"""
    if handlers is None:
        return BpmnDefinitionValidator(expression_engine=expression_engine)
    catalog = _StaticCatalog(handlers)
    return BpmnDefinitionValidator(
        expression_engine=expression_engine,
        handler_catalog=cast("ServiceTaskHandlerCatalog", catalog),
    )


def _report(xml: str, *, validator: BpmnDefinitionValidator | None = None) -> BpmnValidationReport:
    """执行结构校验并返回报告。"""
    return (validator or BpmnDefinitionValidator()).validate(xml)


def _assert_valid(xml: str, *, validator: BpmnDefinitionValidator | None = None) -> None:
    """断言结构校验通过。"""
    report = _report(xml, validator=validator)
    assert report.parse_error is False
    assert report.issues.to_list() == [], [(item.code, item.message) for item in report.issues]


def _find_issue(
    xml: str,
    code: str,
    *,
    element_id: str | None = None,
    validator: BpmnDefinitionValidator | None = None,
) -> BpmnValidationIssue:
    """断言存在指定错误码（可限定 elementId），返回首个命中。"""
    report = _report(xml, validator=validator)
    matches = [item for item in report.issues.to_list() if item.code == code]
    assert matches, [(item.code, item.message) for item in report.issues]
    if element_id is not None:
        hit = [item for item in matches if item.element_id == element_id]
        assert hit, [(item.code, item.element_id, item.message) for item in matches]
        return hit[0]
    return matches[0]


class TestBpmnSupportMatrix(ServiceUnitCase):
    """BPMN 2.0 支持清单正例（含补充实测确认元素）。"""

    async def test_support_matrix_positives(self) -> None:
        """覆盖支持清单各类元素 / 事件 / 子流程 / 循环 / 属性 / DI 的最小可执行或可解析样例。"""
        exclusive_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:exclusiveGateway id="gw" default="f_def"/>'
            + _user("a", "经理审批")
            + _user("b", "主管审批")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "gw")
            + _flow("f2", "gw", "a", condition="amount &gt; 100")
            + _flow("f3", "gw", "b", condition="vip == True")
            + _flow("f_def", "gw", "e")
            + _flow("f4", "a", "e")
            + _flow("f5", "b", "e")
        )
        inclusive_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:inclusiveGateway id="igw" default="f_def"/>'
            + _user("a", "财务审批")
            + _user("b", "法务审批")
            + '<bpmn:inclusiveGateway id="ijoin"/>'
            '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "igw")
            + _flow("f2", "igw", "a", condition="a == True")
            + _flow("f3", "igw", "b", condition="b == True")
            + _flow("f_def", "igw", "e")
            + _flow("f4", "a", "ijoin")
            + _flow("f5", "b", "ijoin")
            + _flow("f6", "ijoin", "e")
        )
        parallel_body = (
            '<bpmn:startEvent id="s"/><bpmn:parallelGateway id="fork"/>'
            + _user("a", "财务")
            + _user("b", "法务")
            + '<bpmn:parallelGateway id="join"/><bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "fork")
            + _flow("f2", "fork", "a")
            + _flow("f3", "fork", "b")
            + _flow("f4", "a", "join")
            + _flow("f5", "b", "join")
            + _flow("f6", "join", "e")
        )
        event_gateway_body = (
            '<bpmn:startEvent id="s"/><bpmn:eventBasedGateway id="ebg"/>'
            '<bpmn:intermediateCatchEvent id="cm"><bpmn:messageEventDefinition messageRef="Msg"/></bpmn:intermediateCatchEvent>'
            '<bpmn:intermediateCatchEvent id="cs"><bpmn:signalEventDefinition signalRef="Sig"/></bpmn:intermediateCatchEvent>'
            + _user("after_m", "消息分支")
            + _user("after_s", "信号分支")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "ebg")
            + _flow("f2", "ebg", "cm")
            + _flow("f3", "ebg", "cs")
            + _flow("f4", "cm", "after_m")
            + _flow("f5", "cs", "after_s")
            + _flow("f6", "after_m", "e")
            + _flow("f7", "after_s", "e")
        )
        events_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:intermediateCatchEvent id="tc"><bpmn:documentation>定时等待</bpmn:documentation><bpmn:timerEventDefinition><bpmn:timeDuration>PT0S</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:intermediateCatchEvent>'
            '<bpmn:intermediateCatchEvent id="cc"><bpmn:conditionalEventDefinition><bpmn:condition xsi:type="bpmn:tFormalExpression">amount &gt; 10</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>'
            '<bpmn:intermediateThrowEvent id="te"><bpmn:escalationEventDefinition escalationRef="Esc"/></bpmn:intermediateThrowEvent>'
            '<bpmn:sendTask id="st" messageRef="Msg"><bpmn:documentation>发送说明</bpmn:documentation></bpmn:sendTask>'
            '<bpmn:receiveTask id="rt"><bpmn:documentation>接收说明</bpmn:documentation><bpmn:messageEventDefinition messageRef="Msg"/></bpmn:receiveTask>'
            + _user("u", "审批")
            + '<bpmn:endEvent id="e"><bpmn:terminateEventDefinition/></bpmn:endEvent>'
            + _flow("f1", "s", "tc")
            + _flow("f2", "tc", "cc")
            + _flow("f3", "cc", "te")
            + _flow("f4", "te", "st")
            + _flow("f5", "st", "rt")
            + _flow("f6", "rt", "u")
            + _flow("f7", "u", "e")
        )
        boundary_body = (
            '<bpmn:startEvent id="s"/>'
            + _user("u", "待审")
            + '<bpmn:boundaryEvent id="bt" attachedToRef="u"><bpmn:timerEventDefinition><bpmn:timeDate>2000-01-01T00:00:00Z</bpmn:timeDate></bpmn:timerEventDefinition></bpmn:boundaryEvent>'
            '<bpmn:boundaryEvent id="bm" attachedToRef="u" cancelActivity="false"><bpmn:messageEventDefinition messageRef="Msg"/></bpmn:boundaryEvent>'
            '<bpmn:boundaryEvent id="bs" attachedToRef="u"><bpmn:signalEventDefinition signalRef="Sig"/></bpmn:boundaryEvent>'
            '<bpmn:boundaryEvent id="bc" attachedToRef="u"><bpmn:conditionalEventDefinition><bpmn:condition xsi:type="bpmn:tFormalExpression">late == True</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:boundaryEvent>'
            '<bpmn:boundaryEvent id="be" attachedToRef="u"><bpmn:escalationEventDefinition escalationRef="Esc"/></bpmn:boundaryEvent>'
            '<bpmn:endEvent id="main_end"/><bpmn:endEvent id="timeout_end"/><bpmn:endEvent id="msg_end"/>'
            '<bpmn:endEvent id="sig_end"/><bpmn:endEvent id="cond_end"/><bpmn:endEvent id="esc_end"/>'
            + _flow("f1", "s", "u")
            + _flow("f2", "u", "main_end")
            + _flow("f3", "bt", "timeout_end")
            + _flow("f4", "bm", "msg_end")
            + _flow("f5", "bs", "sig_end")
            + _flow("f6", "bc", "cond_end")
            + _flow("f7", "be", "esc_end")
        )
        tasks_body = (
            '<bpmn:startEvent id="s"/><bpmn:task id="none_task"/><bpmn:manualTask id="manual_task"/>'
            '<bpmn:scriptTask id="script_task" scriptFormat="bms_expression"><bpmn:script>total = amount + 1</bpmn:script></bpmn:scriptTask>'
            '<bpmn:serviceTask id="service_task" bms:handlerKey="notify_approver" bms:inputMapping=\'{"amount":"amount"}\'/>'
            '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "none_task")
            + _flow("f2", "none_task", "manual_task")
            + _flow("f3", "manual_task", "script_task")
            + _flow("f4", "script_task", "service_task")
            + _flow("f5", "service_task", "e")
        )
        subprocess_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:subProcess id="sub" name="嵌入子流程">'
            '<bpmn:startEvent id="ss"/>'
            + _user("su", "子流程审批")
            + '<bpmn:endEvent id="se"/>'
            + _flow("sf1", "ss", "su")
            + _flow("sf2", "su", "se")
            + "</bpmn:subProcess>"
            '<bpmn:serviceTask id="svc" bms:handlerKey="notify_approver"/>'
            '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "sub") + _flow("f2", "sub", "svc") + _flow("f3", "svc", "e")
        )
        event_subprocess_body = (
            '<bpmn:startEvent id="s"/>' + _user("u", "主审批") + '<bpmn:endEvent id="e"/>'
            '<bpmn:subProcess id="event_sub" triggeredByEvent="true">'
            '<bpmn:startEvent id="ess"><bpmn:messageEventDefinition messageRef="Msg"/></bpmn:startEvent>'
            + _user("eu", "事件审批")
            + '<bpmn:endEvent id="ese"/>'
            + _flow("ef1", "ess", "eu")
            + _flow("ef2", "eu", "ese")
            + "</bpmn:subProcess>"
            + _flow("f1", "s", "u")
            + _flow("f2", "u", "e")
        )
        transaction_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:transaction id="tx">'
            '<bpmn:startEvent id="ts"/>'
            + _user("tu", "事务审批")
            + '<bpmn:endEvent id="te"/>'
            + _flow("tf1", "ts", "tu")
            + _flow("tf2", "tu", "te")
            + "</bpmn:transaction>"
            '<bpmn:boundaryEvent id="cb" attachedToRef="tx"><bpmn:cancelEventDefinition/></bpmn:boundaryEvent>'
            '<bpmn:endEvent id="e"/><bpmn:endEvent id="ce"/>'
            + _flow("f1", "s", "tx")
            + _flow("f2", "tx", "e")
            + _flow("f3", "cb", "ce")
        )
        adhoc_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:adHocSubProcess id="ah" cancelRemainingInstances="true">'
            + _user("au", "特化任务")
            + "<bpmn:completionCondition>True</bpmn:completionCondition>"
            + "</bpmn:adHocSubProcess>"
            '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ah") + _flow("f2", "ah", "e")
        )
        called_xml = _process(
            "called",
            '<bpmn:startEvent id="cs"/>'
            + _user("cu", "被调审批")
            + '<bpmn:endEvent id="ce"/>'
            + _flow("cf1", "cs", "cu")
            + _flow("cf2", "cu", "ce"),
            name="被调流程",
        )
        call_body = (
            '<bpmn:startEvent id="s"/><bpmn:callActivity id="call" calledElement="called"/>'
            '<bpmn:callActivity id="call2" calledElement="called"/><bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "call")
            + _flow("f2", "call", "call2")
            + _flow("f3", "call2", "e")
        )
        loops_body = (
            '<bpmn:startEvent id="s"/>'
            + _user(
                "std_max",
                "标准循环",
                body='<bpmn:standardLoopCharacteristics loopMaximum="2" testBefore="false"/>',
            )
            + _user(
                "std_cond",
                "条件循环",
                body="<bpmn:standardLoopCharacteristics><bpmn:loopCondition>count &lt; 2</bpmn:loopCondition></bpmn:standardLoopCharacteristics>",
            )
            + _user(
                "mi_card",
                "并行会签",
                body='<bpmn:multiInstanceLoopCharacteristics isSequential="true"><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:completionCondition>approved == True</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>',
            )
            + _user(
                "mi_ref",
                "集合多实例",
                body='<bpmn:multiInstanceLoopCharacteristics><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef><bpmn:inputDataItem id="item" name="item"/></bpmn:multiInstanceLoopCharacteristics>',
            )
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "std_max")
            + _flow("f2", "std_max", "std_cond")
            + _flow("f3", "std_cond", "mi_card")
            + _flow("f4", "mi_card", "mi_ref")
            + _flow("f5", "mi_ref", "e")
        )
        all_props_attrs = (
            _BMS_TASK_ATTRS
            + ' bms:nameI18n=\'{"zh-CN":"主管审批","en-US":"Manager Review"}\''
            + ' bms:timeoutValue="2" bms:timeoutUnit="day" bms:notify="false"'
            + ' bms:formFields=\'{"amount":"readonly","remark":"editable"}\''
        )
        props_body = (
            '<bpmn:startEvent id="s"/>'
            + _user("props", "主管审批", attrs=all_props_attrs)
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "props")
            + _flow("f2", "props", "e")
        )
        multi_start_body = (
            '<bpmn:startEvent id="s1"/><bpmn:startEvent id="s2"/>'
            + _user("u", "合并审批")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s1", "u")
            + _flow("f2", "s2", "u")
            + _flow("f3", "u", "e")
        )
        multiple_defs_body = (
            '<bpmn:startEvent id="s"/>'
            '<bpmn:intermediateCatchEvent id="ce"><bpmn:messageEventDefinition messageRef="Msg"/><bpmn:signalEventDefinition signalRef="Sig"/></bpmn:intermediateCatchEvent>'
            '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ce") + _flow("f2", "ce", "e")
        )
        collab_body = (
            '<bpmn:laneSet id="ls">'
            '<bpmn:lane id="lane_a" name="经办泳道"><bpmn:flowNodeRef>u</bpmn:flowNodeRef></bpmn:lane>'
            "</bpmn:laneSet>"
            '<bpmn:startEvent id="s"/>'
            '<bpmn:dataObject id="do_amt" name="amount"/>'
            '<bpmn:dataObjectReference id="dor_amt" name="amount" dataObjectRef="do_amt"/>'
            + _user("u", "泳道审批")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "u")
            + _flow("f2", "u", "e")
        )
        collab = '<bpmn:collaboration id="collab"><bpmn:participant id="part1" name="审批池" processRef="p_lane"/></bpmn:collaboration>'
        correlation = (
            '<bpmn:message id="Msg" name="approve_msg"/>'
            '<bpmn:signal id="Sig" name="approve_sig"/>'
            '<bpmn:escalation id="Esc" name="esc" escalationCode="S1"/>'
            '<bpmn:correlationProperty id="cp1" name="order">'
            '<bpmn:correlationPropertyRetrievalExpression messageRef="Msg"><bpmn:messagePath>order_id</bpmn:messagePath></bpmn:correlationPropertyRetrievalExpression>'
            "</bpmn:correlationProperty>"
            '<bpmn:correlationKey id="ck1" name="order_key"><bpmn:correlationPropertyRef>cp1</bpmn:correlationPropertyRef></bpmn:correlationKey>'
        )
        di = (
            '<bpmndi:BPMNDiagram id="diag"><bpmndi:BPMNPlane id="plane" bpmnElement="collab">'
            '<bpmndi:BPMNShape id="shape_u" bpmnElement="u"><dc:Bounds x="10" y="20" width="100" height="50"/></bpmndi:BPMNShape>'
            '<bpmndi:BPMNEdge id="edge_f1" bpmnElement="f1"><di:waypoint x="0" y="0"/></bpmndi:BPMNEdge>'
            "</bpmndi:BPMNPlane></bpmndi:BPMNDiagram>"
        )
        registered = _validator(handlers=ConcurrentStableFrozenSet({"notify_approver"}))
        cases = [
            ("顺序审批", _simple_xml()),
            ("排他网关条件与默认流", _defs(_process("p_ex", exclusive_body))),
            ("包容网关条件与默认流", _defs(_process("p_in", inclusive_body))),
            ("并行网关", _defs(_process("p_par", parallel_body))),
            ("事件网关", _defs(_process("p_evg", event_gateway_body), extra=correlation)),
            ("全量事件与发送接收任务", _defs(_process("p_events", events_body), extra=correlation)),
            ("边界事件", _defs(_process("p_boundary", boundary_body), extra=correlation)),
            ("任务与脚本服务任务", _defs(_process("p_tasks", tasks_body))),
            ("嵌入子流程", _defs(_process("p_sub", subprocess_body))),
            ("事件子流程", _defs(_process("p_evsub", event_subprocess_body), extra=correlation)),
            ("事务与取消边界", _defs(_process("p_tx", transaction_body))),
            ("ad hoc 子流程", _defs(_process("p_adhoc", adhoc_body))),
            ("调用活动", _defs(called_xml + _process("main", call_body))),
            ("循环与多实例", _defs(_process("p_loops", loops_body))),
            ("用户任务全量属性", _defs(_process("p_props", props_body))),
            ("多个开始事件", _defs(_process("p_ms", multi_start_body))),
            ("多事件定义", _defs(_process("p_md", multiple_defs_body), extra=correlation)),
            ("池泳道数据对象相关性与 DI", _defs(_process("p_lane", collab_body), extra=collab + correlation, di=di)),
        ]
        for label, xml in cases:
            _assert_valid(
                xml,
                validator=registered if label in ("任务与脚本服务任务", "嵌入子流程") else None,
            )
        # 未传处理器目录时默认空目录（serviceTask 应被拒绝；上述含 serviceTask 的用例用注册目录验证）
        event_subprocess_false = _defs(
            _process(
                "p_evfalse",
                '<bpmn:startEvent id="s"/>' + _user("u", "主审批") + '<bpmn:endEvent id="e"/>'
                '<bpmn:subProcess id="es" triggeredByEvent="false">'
                '<bpmn:startEvent id="es_s"/>'
                + _user("es_u", "子审批")
                + '<bpmn:endEvent id="es_e"/>'
                + _flow("f1", "es_s", "es_u")
                + _flow("f2", "es_u", "es_e")
                + "</bpmn:subProcess>"
                + _flow("mf1", "s", "es")
                + _flow("mf2", "es", "u")
                + _flow("mf3", "u", "e"),
            )
        )
        _assert_valid(event_subprocess_false)
        no_exec_flag = _defs(
            _process(
                "p_default_exec",
                '<bpmn:startEvent id="s"/>'
                + _user("u", "默认可执行")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
                executable=None,
            )
        )
        _assert_valid(no_exec_flag)
        logger_proc = _process(
            "p_doc",
            '<bpmn:documentation xml:lang="zh">说明</bpmn:documentation>'
            '<bpmn:startEvent id="s"/>'
            + _user("u", "文档")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "u")
            + _flow("f2", "u", "e"),
        )
        _assert_valid(_defs(logger_proc, root_attrs=""))

    async def test_supplemental_spiff_workflow_matrix(self) -> None:
        """决策 1 补充实测：SpiffWorkflow 3.2.0 对未覆盖元素的真实解析 / 基础执行。"""

        def workflow(
            xml: str,
            pid: str = "p",
            initial: ConcurrentStableDict[str, object] | None = None,
        ) -> BpmnWorkflow:
            parser = BpmnParser()
            parser.add_bpmn_str(xml)
            spec = parser.get_spec(pid)
            subprocesses = parser.get_subprocess_specs(pid, require_call_activity_specs=False)
            wf = BpmnWorkflow(spec, subprocess_specs=subprocesses)
            if initial is not None:
                for key, value in initial.items():
                    wf.data[key] = value
                    wf.task_tree.data[key] = value
            wf.do_engine_steps()
            return wf

        def ready_names(wf: BpmnWorkflow) -> ConcurrentStableList[str]:
            return ConcurrentStableList(str(task.task_spec.name) for task in wf.get_tasks(state=TaskState.READY))

        task_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:task id="t"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "t")
                + _flow("f2", "t", "e"),
            )
        )
        task_wf = workflow(task_xml)
        assert ready_names(task_wf) == ["t"]
        assert task_wf.get_tasks(state=TaskState.READY)[0].task_spec.manual is True

        manual_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:manualTask id="m"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "m")
                + _flow("f2", "m", "e"),
            )
        )
        assert ready_names(workflow(manual_xml)) == ["m"]

        message_extra = '<bpmn:message id="Msg" name="msg"/>'
        send_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:sendTask id="st" messageRef="Msg"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "st")
                + _flow("f2", "st", "e"),
            ),
            extra=message_extra,
        )
        assert workflow(send_xml).is_completed() is True

        receive_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:receiveTask id="rt" messageRef="Msg"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "rt")
                + _flow("f2", "rt", "e"),
            ),
            extra=message_extra,
        )
        receive_wf = workflow(receive_xml)
        assert receive_wf.is_completed() is False
        assert ready_names(receive_wf) == []

        for definition in (
            '<bpmn:errorEventDefinition errorRef="Err"/>',
            '<bpmn:escalationEventDefinition escalationRef="Esc"/>',
        ):
            boundary_xml = _defs(
                _process(
                    "p",
                    '<bpmn:startEvent id="s"/>'
                    + _user("u")
                    + f'<bpmn:boundaryEvent id="b" attachedToRef="u">{definition}</bpmn:boundaryEvent>'
                    + '<bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "u")
                    + _flow("f2", "u", "e")
                    + _flow("f3", "b", "e"),
                ),
                extra='<bpmn:error id="Err" name="err"/><bpmn:escalation id="Esc" name="esc"/>',
            )
            assert ready_names(workflow(boundary_xml)) == ["u"]

        cancel_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:transaction id="tx"><bpmn:startEvent id="ts"/>'
                + _user("tu")
                + '<bpmn:endEvent id="te"/>'
                + _flow("tf1", "ts", "tu")
                + _flow("tf2", "tu", "te")
                + "</bpmn:transaction>"
                '<bpmn:boundaryEvent id="cb" attachedToRef="tx"><bpmn:cancelEventDefinition/></bpmn:boundaryEvent>'
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "tx") + _flow("f2", "tx", "e") + _flow("f3", "cb", "e"),
            )
        )
        assert ready_names(workflow(cancel_xml)) == ["tu"]

        terminate_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:endEvent id="e"><bpmn:terminateEventDefinition/></bpmn:endEvent>'
                + _flow("f1", "s", "e"),
            )
        )
        assert workflow(terminate_xml).is_completed() is True

        conditional_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:intermediateCatchEvent id="cc"><bpmn:conditionalEventDefinition>'
                '<bpmn:condition xsi:type="bpmn:tFormalExpression">amount &gt; 10</bpmn:condition>'
                "</bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "cc") + _flow("f2", "cc", "e"),
            )
        )
        assert workflow(conditional_xml, initial=ConcurrentStableDict({"amount": 20})).is_completed() is True

        multi_start_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s1"/><bpmn:startEvent id="s2"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s1", "u")
                + _flow("f2", "s2", "u")
                + _flow("f3", "u", "e"),
            )
        )
        assert ready_names(workflow(multi_start_xml)) == ["u"]

        data_object_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:dataObject id="do1" name="amount"/>'
                '<bpmn:dataObjectReference id="dor1" name="amount" dataObjectRef="do1"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            )
        )
        assert ready_names(workflow(data_object_xml)) == ["u"]

        multi_event_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:messageEventDefinition messageRef="Msg"/>'
                '<bpmn:signalEventDefinition signalRef="Sig"/></bpmn:intermediateCatchEvent>'
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ce") + _flow("f2", "ce", "e"),
            ),
            extra='<bpmn:message id="Msg" name="msg"/><bpmn:signal id="Sig" name="sig"/>',
        )
        multi_event_wf = workflow(multi_event_xml)
        assert multi_event_wf.is_completed() is False
        assert ready_names(multi_event_wf) == []

        correlation_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            ),
            extra=(
                '<bpmn:message id="Msg" name="msg"/>'
                '<bpmn:correlationProperty id="cp1" name="order">'
                '<bpmn:correlationPropertyRetrievalExpression messageRef="Msg"><bpmn:messagePath>order_id</bpmn:messagePath>'
                "</bpmn:correlationPropertyRetrievalExpression></bpmn:correlationProperty>"
                '<bpmn:correlationKey id="ck1" name="order_key"><bpmn:correlationPropertyRef>cp1</bpmn:correlationPropertyRef></bpmn:correlationKey>'
            ),
        )
        assert ready_names(workflow(correlation_xml)) == ["u"]

        mi_ref_xml = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user(
                    "mi",
                    body="<bpmn:multiInstanceLoopCharacteristics><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>",
                )
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "mi")
                + _flow("f2", "mi", "e"),
            )
        )
        mi_ready = ready_names(workflow(mi_ref_xml, initial=ConcurrentStableDict({"items": [1, 2]})))
        assert len(mi_ready) == 2 and all(name.startswith("mi") for name in mi_ready)

        for unsupported_xml in (
            _defs(_process("p", '<bpmn:complexGateway id="x"/>')),
            _defs(_process("p", '<bpmn:businessRuleTask id="x"/>')),
            _defs(
                _process("p", '<bpmn:dataStoreReference id="x" dataStoreRef="ds"/>'),
                extra='<bpmn:dataStore id="ds" name="store"/>',
            ),
        ):
            with pytest.raises(ValidationException):
                workflow(unsupported_xml)

    async def test_script_guard_direct_and_port_injection(self) -> None:
        """统一表达式引擎脚本正反例与可注入引擎替换。"""
        engine = SafeExpressionEngine()
        schema = build_variable_schema(
            parse_variables_attribute(_DEFAULT_VARIABLES_JSON),
            ConcurrentStableList(),
        )
        assert engine.validate_script("total = amount + 1", schema).to_list() == []
        assert engine.validate_condition("amount > 1", schema).to_list() == []
        assert engine.validate_script("import os", schema).to_list() != []
        assert engine.validate_script("amount.value = 1", schema).to_list() != []
        assert engine.validate_script("open('x')", schema).to_list() != []
        assert engine.validate_script("a = b = 1", schema).to_list() != []
        assert engine.validate_script("x =", schema).to_list() != []
        injected = _validator(expression_engine=_FailingExpressionEngine())
        xml = _defs(
            _process(
                "p_inj",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:scriptTask id="st"><bpmn:script>x = 1</bpmn:script></bpmn:scriptTask>'
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "st") + _flow("f2", "st", "e"),
            )
        )
        issue = _find_issue(xml, "SCRIPT_UNSAFE", element_id="st", validator=injected)
        assert "注入违规" in issue.message
        assert issue.property == "script"


class TestBpmnValidationErrors(ServiceUnitCase):
    """XML / 根元素 / 元素与属性白名单 / 结构图 / 事件与循环 / 子流程反例。"""

    async def test_xml_and_root_errors(self) -> None:
        """XML 语法 / DOCTYPE / ENTITY / DMN 根 / 错误根元素 / 无可执行流程。"""
        validator = BpmnDefinitionValidator()
        malformed = validator.validate("<not-bpmn")
        assert malformed.parse_error is True
        assert malformed.issues.to_list()[0].code == "XML_INVALID"
        assert malformed.issues.to_list()[0].message

        for unsafe in ("<!DOCTYPE foo><bpmn:definitions/>", "<!ENTITY x 'y'><bpmn:definitions/>"):
            report = validator.validate(unsafe)
            assert report.parse_error is True
            assert report.issues.to_list()[0].code == "XML_UNSAFE"

        dmn_root = validator.validate(
            '<dmn:definitions xmlns:dmn="https://www.omg.org/spec/DMN/20191111/MODEL/" id="d"/>'
        )
        assert dmn_root.parse_error is False
        assert dmn_root.issues.to_list()[0].code == "DMN_UNSUPPORTED"
        assert dmn_root.issues.to_list()[0].element_id == "d"

        wrong_root = validator.validate("<foo/>")
        assert wrong_root.issues.to_list()[0].code == "UNSUPPORTED_ELEMENT"

        empty_process = _defs(_process("p_empty", "", executable="false"))
        _find_issue(empty_process, "NO_EXECUTABLE_PROCESS")
        missing_process_id = _defs(_process("", "", executable="false"))
        _find_issue(missing_process_id, "MISSING_REQUIRED_ATTRIBUTE")
        missing_process_id_attr = _defs('<bpmn:process name="无标识" isExecutable="false"/>')
        _find_issue(missing_process_id_attr, "MISSING_REQUIRED_ATTRIBUTE")
        executable_missing_id = _defs('<bpmn:process name="可执行无标识" isExecutable="true"/>')
        _find_issue(executable_missing_id, "MISSING_REQUIRED_ATTRIBUTE")

    async def test_element_namespace_and_attribute_whitelist(self) -> None:
        """不支持元素 / DMN / 数据存储 / 未知命名空间 / bms 属性白名单 / 重复 id / 属性形态。"""
        dmn_task = _defs(
            _process("p", '<bpmn:startEvent id="s"/><bpmn:businessRuleTask id="br"/><bpmn:endEvent id="e"/>')
        )
        _find_issue(dmn_task, "DMN_UNSUPPORTED", element_id="br")

        dmn_element = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><dmn:decision xmlns:dmn="https://www.omg.org/spec/DMN/20191111/MODEL/" id="d1"/><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(dmn_element, "DMN_UNSUPPORTED", element_id="d1")

        dmn_attr = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="U" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" dmn:decisionRef="x"/><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(dmn_attr, "DMN_UNSUPPORTED", element_id="u")

        for local, code in (
            ("complexGateway", "UNSUPPORTED_ELEMENT"),
            ("dataStore", "DATASOURCE_UNSUPPORTED"),
            ("dataStoreReference", "DATASOURCE_UNSUPPORTED"),
        ):
            xml = _defs(_process("p", f'<bpmn:startEvent id="s"/><bpmn:{local} id="x"/><bpmn:endEvent id="e"/>'))
            _find_issue(xml, code, element_id="x")

        unsupported_event = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:intermediateCatchEvent id="ce"><bpmn:linkEventDefinition id="led" name="L"/></bpmn:intermediateCatchEvent><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(unsupported_event, "UNSUPPORTED_ELEMENT", element_id="led")

        unsupported_di = _defs(
            _process("p", '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/>'),
            di='<bpmndi:BPMNDiagram id="d"><bpmndi:Unknown id="x"/></bpmndi:BPMNDiagram>',
        )
        _find_issue(unsupported_di, "UNSUPPORTED_ELEMENT", element_id="x")

        unknown_ns_element = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><camunda:task xmlns:camunda="http://camunda.org/schema/1.0/bpmn" id="ct"/><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(unknown_ns_element, "UNSUPPORTED_NAMESPACE", element_id="ct")

        unknown_ns_attr = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="U" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" camunda:assignee="x"/><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(unknown_ns_attr, "UNSUPPORTED_NAMESPACE", element_id="u")

        unknown_bms_attr = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="U" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" bms:unknown="x"/><bpmn:endEvent id="e"/>',
            )
        )
        issue = _find_issue(unknown_bms_attr, "UNSUPPORTED_ATTRIBUTE", element_id="u")
        assert issue.property == "bms:unknown"

        bms_on_process = _defs(
            _process(
                "p", '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/>', attrs=' bms:notify="true"'
            )
        )
        _find_issue(bms_on_process, "UNSUPPORTED_ATTRIBUTE")

        implementation_attr = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:serviceTask id="svc" implementation="notify" bms:handlerKey="notify"/><bpmn:endEvent id="e"/>',
            )
        )
        issue = _find_issue(implementation_attr, "UNSUPPORTED_ATTRIBUTE", element_id="svc")
        assert issue.property == "implementation"

        default_on_task = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u", attrs=_BMS_TASK_ATTRS + ' default="f2"')
                + '<bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(default_on_task, "DEFAULT_FLOW_INVALID", element_id="u")

        duplicate = _defs(
            _process("p", '<bpmn:startEvent id="s"/>' + _user("dup") + _user("dup", "重复") + '<bpmn:endEvent id="e"/>')
        )
        _find_issue(duplicate, "DUPLICATE_ID", element_id="dup")

        missing_node_id = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:userTask name="无标识" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"/><bpmn:endEvent id="e"/>',
            )
        )
        _find_issue(missing_node_id, "MISSING_REQUIRED_ATTRIBUTE")

        missing_flow_id = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/>'
                '<bpmn:sequenceFlow sourceRef="s" targetRef="u"/>' + _flow("f2", "u", "e"),
            )
        )
        _find_issue(missing_flow_id, "MISSING_REQUIRED_ATTRIBUTE")

        bms_child = _defs(_process("p", '<bms:note xmlns:bms="http://bms.local/schema/bpmn">x</bms:note>'))
        _find_issue(bms_child, "UNSUPPORTED_NAMESPACE")

        # 101 条错误触发截断标记且只返回 100 条
        many = "".join(f'<bpmn:unknown_{index} id="x{index}"/>' for index in range(105))
        truncated = BpmnDefinitionValidator()
        report = truncated.validate(_defs(many))
        assert report.truncated is True
        assert len(report.issues.to_list()) == 100

    async def test_structure_graph_and_condition_errors(self) -> None:
        """起止事件 / 引用 / 连通性 / 出线约束 / 条件与默认流 / 事件网关。"""
        no_start = _defs(_process("p", _user("u") + '<bpmn:endEvent id="e"/>' + _flow("f1", "u", "e")))
        _find_issue(no_start, "MISSING_START_EVENT")

        no_end = _defs(_process("p", '<bpmn:startEvent id="s"/>' + _user("u") + _flow("f1", "s", "u")))
        _find_issue(no_end, "MISSING_END_EVENT")

        dangling_source = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "missing", "u")
                + _flow("f2", "u", "e"),
            )
        )
        _find_issue(dangling_source, "REFERENCE_NOT_FOUND", element_id="f1")

        dangling_target = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "missing"),
            )
        )
        _find_issue(dangling_target, "REFERENCE_NOT_FOUND", element_id="f2")

        missing_refs = _defs(
            _process(
                "p", '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/><bpmn:sequenceFlow id="f1"/>'
            )
        )
        issue = _find_issue(missing_refs, "MISSING_REQUIRED_ATTRIBUTE", element_id="f1")
        assert issue.property in ("sourceRef", "targetRef")

        isolated = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("ok")
                + _user("lonely")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "ok")
                + _flow("f2", "ok", "e"),
            )
        )
        _find_issue(isolated, "ISOLATED_NODE", element_id="lonely")

        start_incoming = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "u", "s")
                + _flow("f2", "s", "u")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(start_incoming, "INVALID_CONNECTION", element_id="s")

        end_outgoing = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e")
                + _flow("f3", "e", "u"),
            )
        )
        _find_issue(end_outgoing, "INVALID_CONNECTION", element_id="e")

        boundary_incoming = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:boundaryEvent id="b" attachedToRef="u"><bpmn:timerEventDefinition><bpmn:timeDuration>PT1S</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:boundaryEvent>'
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e")
                + _flow("f3", "u", "b"),
            )
        )
        _find_issue(boundary_incoming, "INVALID_CONNECTION", element_id="b")

        multiple_outgoing = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e1"/><bpmn:endEvent id="e2"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e1")
                + _flow("f3", "u", "e2"),
            )
        )
        _find_issue(multiple_outgoing, "UNSUPPORTED_MULTIPLE_OUTGOING", element_id="u")

        unreachable = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + _user("x")
                + _user("y")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e")
                + _flow("f3", "x", "y")
                + _flow("f4", "y", "x"),
            )
        )
        _find_issue(unreachable, "UNREACHABLE_NODE", element_id="x")

        no_end_path = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("a")
                + _user("b")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "a")
                + _flow("f2", "a", "b"),
            )
        )
        _find_issue(no_end_path, "ISOLATED_NODE", element_id="b")

        condition_on_task_flow = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u", condition="x == 1")
                + _flow("f2", "u", "e"),
            )
        )
        _find_issue(condition_on_task_flow, "CONDITION_NOT_ALLOWED", element_id="f1")

        multiple_conditions = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="f2"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + '<bpmn:sequenceFlow id="f2" sourceRef="g" targetRef="u"><bpmn:conditionExpression>a</bpmn:conditionExpression><bpmn:conditionExpression>b</bpmn:conditionExpression></bpmn:sequenceFlow>'
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(multiple_conditions, "CONDITION_NOT_ALLOWED", element_id="f2")

        blank_condition = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u", condition="   ")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(blank_condition, "CONDITION_REQUIRED", element_id="f2")

        missing_condition = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u")
                + _flow("f3", "g", "e")
                + _flow("f4", "u", "e"),
            )
        )
        _find_issue(missing_condition, "CONDITION_REQUIRED", element_id="f2")

        blank_default = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="  "/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u", condition="a")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(blank_default, "DEFAULT_FLOW_INVALID", element_id="g")

        bad_default_target = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="f3"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u", condition="a")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(bad_default_target, "DEFAULT_FLOW_INVALID", element_id="g")

        default_with_condition = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:exclusiveGateway id="g" default="f2"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u", condition="a")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(default_with_condition, "DEFAULT_FLOW_INVALID", element_id="g")

        parallel_condition = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:parallelGateway id="g"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "g")
                + _flow("f2", "g", "u", condition="a")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(parallel_condition, "CONDITION_NOT_ALLOWED", element_id="f2")

        event_gateway_wrong_target = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:eventBasedGateway id="ebg"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "ebg")
                + _flow("f2", "ebg", "u")
                + _flow("f3", "u", "e"),
            )
        )
        _find_issue(event_gateway_wrong_target, "EVENT_CONFIG_INVALID", element_id="ebg")

    async def test_subprocess_call_data_lane_errors(self) -> None:
        """子流程 / 事务 / 事件子流程 / ad hoc / 调用活动循环 / 数据对象 / 泳道反例。"""
        sub_missing = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:subProcess id="sub">' + _user("inside") + '<bpmn:endEvent id="se"/></bpmn:subProcess>'
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "sub") + _flow("f2", "sub", "e"),
            )
        )
        _find_issue(sub_missing, "SUBPROCESS_CONFIG_INVALID", element_id="sub")

        sub_two_starts = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:transaction id="tx"><bpmn:startEvent id="t1"/><bpmn:startEvent id="t2"/>'
                + _user("tu")
                + '<bpmn:endEvent id="te"/></bpmn:transaction>'
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "tx") + _flow("f2", "tx", "e"),
            )
        )
        _find_issue(sub_two_starts, "SUBPROCESS_CONFIG_INVALID", element_id="tx")

        sub_no_end = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:subProcess id="sub"><bpmn:startEvent id="ss"/>' + _user("su") + "</bpmn:subProcess>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "sub") + _flow("f2", "sub", "e"),
            )
        )
        _find_issue(sub_no_end, "SUBPROCESS_CONFIG_INVALID", element_id="sub")

        event_sub_bad_bool = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/>'
                '<bpmn:subProcess id="es" triggeredByEvent="maybe"><bpmn:startEvent id="ess"><bpmn:messageEventDefinition messageRef="Msg"/></bpmn:startEvent><bpmn:endEvent id="ese"/>'
                + _flow("ef1", "ess", "ese")
                + "</bpmn:subProcess>"
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            ),
            extra='<bpmn:message id="Msg" name="m"/>',
        )
        _find_issue(event_sub_bad_bool, "SUBPROCESS_CONFIG_INVALID", element_id="es")

        event_sub_bad_start = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>' + _user("u") + '<bpmn:endEvent id="e"/>'
                '<bpmn:subProcess id="es" triggeredByEvent="true"><bpmn:startEvent id="ess"><bpmn:errorEventDefinition errorRef="Err"/></bpmn:startEvent><bpmn:endEvent id="ese"/>'
                + _flow("ef1", "ess", "ese")
                + "</bpmn:subProcess>"
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            ),
            extra='<bpmn:error id="Err" name="err"/>',
        )
        _find_issue(event_sub_bad_start, "SUBPROCESS_CONFIG_INVALID", element_id="es")

        adhoc_has_start = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:adHocSubProcess id="ah" ordering="Sequential" cancelRemainingInstances="maybe">'
                '<bpmn:startEvent id="ahs"/>'
                + _user("au")
                + '<bpmn:endEvent id="ahe"/>'
                + "<bpmn:completionCondition>True</bpmn:completionCondition>"
                + "</bpmn:adHocSubProcess>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ah") + _flow("f2", "ah", "e"),
            )
        )
        _find_issue(adhoc_has_start, "SUBPROCESS_CONFIG_INVALID", element_id="ah")

        adhoc_missing_completion = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:adHocSubProcess id="ah">' + _user("au") + "</bpmn:adHocSubProcess>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ah") + _flow("f2", "ah", "e"),
            )
        )
        _find_issue(adhoc_missing_completion, "SUBPROCESS_CONFIG_INVALID", element_id="ah")

        adhoc_blank_completion = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:adHocSubProcess id="ah">'
                + _user("au")
                + "<bpmn:completionCondition> </bpmn:completionCondition></bpmn:adHocSubProcess>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "ah") + _flow("f2", "ah", "e"),
            )
        )
        _find_issue(adhoc_blank_completion, "SUBPROCESS_CONFIG_INVALID", element_id="ah")

        call_missing = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:callActivity id="c"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "c")
                + _flow("f2", "c", "e"),
            )
        )
        _find_issue(call_missing, "MISSING_REQUIRED_ATTRIBUTE", element_id="c")

        call_not_found = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:callActivity id="c" calledElement="missing"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "c")
                + _flow("f2", "c", "e"),
            )
        )
        _find_issue(call_not_found, "REFERENCE_NOT_FOUND", element_id="c")

        self_cycle = _defs(
            _process(
                "p_self",
                '<bpmn:startEvent id="s"/><bpmn:callActivity id="c" calledElement="p_self"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "c")
                + _flow("f2", "c", "e"),
            )
        )
        _find_issue(self_cycle, "SUBPROCESS_CONFIG_INVALID", element_id="c")

        indirect_a = _process(
            "a",
            '<bpmn:startEvent id="as"/><bpmn:callActivity id="call_b" calledElement="b"/><bpmn:endEvent id="ae"/>'
            + _flow("af1", "as", "call_b")
            + _flow("af2", "call_b", "ae"),
        )
        indirect_b = _process(
            "b",
            '<bpmn:startEvent id="bs"/><bpmn:callActivity id="call_a" calledElement="a"/><bpmn:endEvent id="be"/>'
            + _flow("bf1", "bs", "call_a")
            + _flow("bf2", "call_a", "be"),
        )
        indirect_cycle = _defs(indirect_a + indirect_b)
        _find_issue(indirect_cycle, "SUBPROCESS_CONFIG_INVALID", element_id="call_b")

        data_ref_missing = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:dataObjectReference id="dor" name="x"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "e"),
            )
        )
        _find_issue(data_ref_missing, "MISSING_REQUIRED_ATTRIBUTE", element_id="dor")

        data_ref_not_found = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:dataObjectReference id="dor" name="x" dataObjectRef="missing"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "e"),
            )
        )
        _find_issue(data_ref_not_found, "REFERENCE_NOT_FOUND", element_id="dor")

        data_object_missing_id = _defs(
            _process(
                "p",
                '<bpmn:startEvent id="s"/><bpmn:dataObject name="x"/><bpmn:endEvent id="e"/>' + _flow("f1", "s", "e"),
            )
        )
        _find_issue(data_object_missing_id, "MISSING_REQUIRED_ATTRIBUTE")

        lane_bad_refs = _defs(
            _process(
                "p",
                '<bpmn:laneSet id="ls">'
                "<bpmn:documentation>元数据</bpmn:documentation>"
                '<bpmn:lane id="lane_a" name="A"><bpmn:documentation>泳道说明</bpmn:documentation><bpmn:flowNodeRef>missing</bpmn:flowNodeRef><bpmn:flowNodeRef> </bpmn:flowNodeRef></bpmn:lane>'
                "</bpmn:laneSet>"
                '<bpmn:startEvent id="s"/>'
                + _user("u")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            )
        )
        _find_issue(lane_bad_refs, "REFERENCE_NOT_FOUND", element_id="lane_a")
        _find_issue(lane_bad_refs, "INVALID_ATTRIBUTE_VALUE", element_id="lane_a")

    async def test_user_task_property_errors(self) -> None:
        """用户任务必填 / 枚举 / 范围 / JSON 属性非法分支。"""

        def one(attrs: str, name: str = "审批") -> str:
            return _defs(
                _process(
                    "p_u",
                    '<bpmn:startEvent id="s"/>'
                    f'<bpmn:userTask id="u" name="{name}"{attrs}/>'
                    '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "u") + _flow("f2", "u", "e"),
                )
            )

        _find_issue(one(""), "MISSING_REQUIRED_ATTRIBUTE", element_id="u")
        missing_name_xml = _defs(
            _process(
                "p_name",
                '<bpmn:startEvent id="s"/>'
                '<bpmn:userTask id="u"' + _BMS_TASK_ATTRS + "/>"
                '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "u") + _flow("f2", "u", "e"),
            )
        )
        _find_issue(missing_name_xml, "MISSING_REQUIRED_ATTRIBUTE", element_id="u")
        _find_issue(one(_BMS_TASK_ATTRS, name="   "), "MISSING_REQUIRED_ATTRIBUTE", element_id="u")
        _find_issue(one(_BMS_TASK_ATTRS, name="x" * 129), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(' bms:assigneeValue="v" bms:multiRule="any"'), "MISSING_REQUIRED_ATTRIBUTE", element_id="u")
        _find_issue(
            one(' bms:assigneeSource=" " bms:assigneeValue="v" bms:multiRule="any"'),
            "MISSING_REQUIRED_ATTRIBUTE",
            element_id="u",
        )
        _find_issue(
            one(' bms:assigneeSource="bad" bms:assigneeValue="v" bms:multiRule="any"'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )
        _find_issue(one(' bms:assigneeSource="user" bms:multiRule="any"'), "MISSING_REQUIRED_ATTRIBUTE", element_id="u")
        _find_issue(
            one(' bms:assigneeSource="user" bms:assigneeValue=" " bms:multiRule="any"'),
            "MISSING_REQUIRED_ATTRIBUTE",
            element_id="u",
        )
        _find_issue(
            one(' bms:assigneeSource="user" bms:assigneeValue="' + "v" * 256 + '" bms:multiRule="any"'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )
        _find_issue(
            one(' bms:assigneeSource="user" bms:assigneeValue="a&#127;b" bms:multiRule="any"'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )
        _find_issue(
            one(' bms:assigneeSource="user" bms:assigneeValue="v"'), "MISSING_REQUIRED_ATTRIBUTE", element_id="u"
        )
        _find_issue(
            one(' bms:assigneeSource="user" bms:assigneeValue="v" bms:multiRule="both"'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )

        base = ' bms:assigneeSource="user" bms:assigneeValue="v" bms:multiRule="any"'
        _find_issue(one(base + ' bms:nameI18n="{bad"'), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + " bms:nameI18n='[]'"), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:nameI18n="' + "x" * 2001 + '"'), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:nameI18n=\'{"bad_locale":"名称"}\''), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + " bms:nameI18n='{\"zh-CN\":1}'"), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:nameI18n=\'{"zh-CN":" "}\''), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(
            one(base + ' bms:nameI18n=\'{"zh-CN":"' + "x" * 129 + "\"}'"), "INVALID_ATTRIBUTE_VALUE", element_id="u"
        )

        _find_issue(one(base + ' bms:timeoutValue="2"'), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:timeoutUnit="day"'), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(
            one(base + ' bms:timeoutValue="abc" bms:timeoutUnit="day"'), "INVALID_ATTRIBUTE_VALUE", element_id="u"
        )
        _find_issue(
            one(base + ' bms:timeoutValue="0" bms:timeoutUnit="day"'), "INVALID_ATTRIBUTE_VALUE", element_id="u"
        )
        _find_issue(
            one(base + ' bms:timeoutValue="100001" bms:timeoutUnit="day"'), "INVALID_ATTRIBUTE_VALUE", element_id="u"
        )
        _find_issue(
            one(base + ' bms:timeoutValue="2" bms:timeoutUnit="week"'), "INVALID_ATTRIBUTE_VALUE", element_id="u"
        )
        _find_issue(one(base + ' bms:notify="yes"'), "INVALID_ATTRIBUTE_VALUE", element_id="u")

        _find_issue(one(base + " bms:formFields='[]'"), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:formFields=\'{"bad key":"readonly"}\''), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + ' bms:formFields=\'{"amount":"unknown"}\''), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + " bms:formFields='{\"amount\":1}'"), "INVALID_ATTRIBUTE_VALUE", element_id="u")
        _find_issue(one(base + " bms:formFields='{bad'"), "INVALID_ATTRIBUTE_VALUE", element_id="u")

    async def test_service_and_script_security_errors(self) -> None:
        """服务任务处理器目录 / 入参映射与脚本安全表达式反例。"""

        def svc(attrs: str, handler_key: str | None = "notify_approver") -> str:
            key_attr = "" if handler_key is None else f' bms:handlerKey="{handler_key}"'
            return _defs(
                _process(
                    "p_svc",
                    '<bpmn:startEvent id="s"/><bpmn:serviceTask id="svc"' + key_attr + attrs + "/>"
                    '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "svc") + _flow("f2", "svc", "e"),
                )
            )

        _find_issue(svc("", handler_key=None), "MISSING_REQUIRED_ATTRIBUTE", element_id="svc")
        _find_issue(svc("", handler_key="  "), "MISSING_REQUIRED_ATTRIBUTE", element_id="svc")
        _find_issue(svc("", handler_key="x" * 129), "INVALID_ATTRIBUTE_VALUE", element_id="svc")
        _find_issue(svc(""), "SERVICE_HANDLER_UNREGISTERED", element_id="svc")
        _find_issue(svc("", handler_key="https://evil.example"), "SERVICE_HANDLER_UNREGISTERED", element_id="svc")
        _find_issue(svc(" bms:inputMapping='{bad'"), "SERVICE_HANDLER_INVALID", element_id="svc")
        _find_issue(svc(" bms:inputMapping='[]'"), "SERVICE_HANDLER_INVALID", element_id="svc")
        _find_issue(svc(" bms:inputMapping='{\"bad key\":1}'"), "SERVICE_HANDLER_INVALID", element_id="svc")
        registered = _validator(handlers=ConcurrentStableFrozenSet({"notify_approver"}))
        _assert_valid(svc(' bms:inputMapping=\'{"amount":"amount"}\''), validator=registered)

        def script(body: str, *, extra: str = "") -> str:
            return _defs(
                _process(
                    "p_script",
                    '<bpmn:startEvent id="s"/><bpmn:scriptTask id="st"' + extra + ">" + body + "</bpmn:scriptTask>"
                    '<bpmn:endEvent id="e"/>' + _flow("f1", "s", "st") + _flow("f2", "st", "e"),
                )
            )

        _find_issue(script(""), "MISSING_REQUIRED_ATTRIBUTE", element_id="st")
        _find_issue(
            script("<bpmn:script>x = 1</bpmn:script><bpmn:script>x = 2</bpmn:script>"),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="st",
        )
        _find_issue(script("<bpmn:script>   </bpmn:script>"), "INVALID_ATTRIBUTE_VALUE", element_id="st")
        _find_issue(
            script("<bpmn:script>x = 1</bpmn:script>", extra=' scriptFormat="python"'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="st",
        )
        for bad_script in (
            "import os",
            "amount.value = 1",
            "open('x')",
            "x =",
            "a = b = 1",
        ):
            _find_issue(script(f"<bpmn:script>{bad_script}</bpmn:script>"), "SCRIPT_UNSAFE", element_id="st")
        _assert_valid(script("<bpmn:script>x = 1</bpmn:script>", extra=' scriptFormat="bms_expression"'))

    async def test_loop_and_event_config_errors(self) -> None:
        """循环 / 多实例 / 事件配置完整性与引用完整性反例。"""

        def loop_task(loop_xml: str) -> str:
            return _defs(
                _process(
                    "p_loop",
                    '<bpmn:startEvent id="s"/>'
                    + _user("u", body=loop_xml)
                    + '<bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "u")
                    + _flow("f2", "u", "e"),
                )
            )

        _find_issue(
            loop_task('<bpmn:standardLoopCharacteristics loopMaximum=" "/>'), "LOOP_CONFIG_INVALID", element_id="u"
        )
        _find_issue(
            loop_task('<bpmn:standardLoopCharacteristics loopMaximum="0"/>'), "LOOP_CONFIG_INVALID", element_id="u"
        )
        _find_issue(
            loop_task('<bpmn:standardLoopCharacteristics testBefore="maybe"/>'),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )
        _find_issue(
            loop_task(
                '<bpmn:standardLoopCharacteristics loopMaximum="2"><bpmn:loopCondition>a</bpmn:loopCondition><bpmn:loopCondition>b</bpmn:loopCondition></bpmn:standardLoopCharacteristics>'
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                '<bpmn:standardLoopCharacteristics loopMaximum="2"><bpmn:loopCondition> </bpmn:loopCondition></bpmn:standardLoopCharacteristics>'
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(loop_task("<bpmn:standardLoopCharacteristics/>"), "LOOP_CONFIG_INVALID", element_id="u")
        _find_issue(
            loop_task(
                '<bpmn:standardLoopCharacteristics loopMaximum="2"/><bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>'
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _assert_valid(loop_task('<bpmn:standardLoopCharacteristics loopMaximum="expr"/>'))

        _find_issue(loop_task("<bpmn:multiInstanceLoopCharacteristics/>"), "LOOP_CONFIG_INVALID", element_id="u")
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality> </bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>0</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopDataInputRef> </bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                '<bpmn:multiInstanceLoopCharacteristics isSequential="maybe"><bpmn:loopCardinality>2</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>'
            ),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="u",
        )
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:completionCondition>a</bpmn:completionCondition><bpmn:completionCondition>b</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _find_issue(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:completionCondition> </bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>"
            ),
            "LOOP_CONFIG_INVALID",
            element_id="u",
        )
        _assert_valid(
            loop_task(
                "<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>expr</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>"
            )
        )

        def event_process(body: str, *, extra: str = "") -> str:
            return _defs(
                _process(
                    "p_evt",
                    '<bpmn:startEvent id="s"/>' + body + '<bpmn:endEvent id="e"/>',
                ),
                extra=extra,
            )

        _find_issue(
            event_process('<bpmn:intermediateCatchEvent id="ce"/>' + _flow("f1", "s", "ce") + _flow("f2", "ce", "e")),
            "EVENT_CONFIG_INVALID",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:boundaryEvent id="b"/><bpmn:intermediateCatchEvent id="ce"><bpmn:messageEventDefinition/></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "MISSING_REQUIRED_ATTRIBUTE",
            element_id="b",
        )
        _find_issue(
            _defs(
                _process(
                    "p_b",
                    '<bpmn:startEvent id="s"/>'
                    + _user("u")
                    + '<bpmn:boundaryEvent id="b" attachedToRef="missing"><bpmn:timerEventDefinition><bpmn:timeDuration>PT1S</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:boundaryEvent>'
                    + '<bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "u")
                    + _flow("f2", "u", "e")
                    + _flow("f3", "b", "e"),
                )
            ),
            "REFERENCE_NOT_FOUND",
            element_id="b",
        )
        _find_issue(
            _defs(
                _process(
                    "p_b2",
                    '<bpmn:startEvent id="bs"/>'
                    + '<bpmn:boundaryEvent id="b" attachedToRef="bs" cancelActivity="maybe"><bpmn:timerEventDefinition><bpmn:timeDuration>PT1S</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:boundaryEvent>'
                    + '<bpmn:endEvent id="e"/>'
                    + _flow("f1", "bs", "e")
                    + _flow("f2", "b", "e"),
                )
            ),
            "INVALID_ATTRIBUTE_VALUE",
            element_id="b",
        )
        _find_issue(
            _defs(
                _process(
                    "p_b3",
                    '<bpmn:startEvent id="s"/>'
                    + _user("u")
                    + '<bpmn:boundaryEvent id="b" attachedToRef="u"><bpmn:cancelEventDefinition/></bpmn:boundaryEvent>'
                    + '<bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "u")
                    + _flow("f2", "u", "e")
                    + _flow("f3", "b", "e"),
                )
            ),
            "EVENT_CONFIG_INVALID",
            element_id="b",
        )
        _find_issue(
            event_process(
                '<bpmn:boundaryEvent id="b" attachedToRef="s"/>'
                + '<bpmn:intermediateCatchEvent id="ce"/>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "EVENT_CONFIG_INVALID",
            element_id="b",
        )
        _find_issue(
            _defs(
                _process(
                    "p_e",
                    '<bpmn:startEvent id="s"><bpmn:errorEventDefinition errorRef="Err"/></bpmn:startEvent><bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "e"),
                ),
                extra='<bpmn:error id="Err" name="err"/>',
            ),
            "EVENT_CONFIG_INVALID",
            element_id="s",
        )
        _find_issue(
            _defs(
                _process(
                    "p_t",
                    '<bpmn:startEvent id="s"/><bpmn:endEvent id="e"><bpmn:conditionalEventDefinition><bpmn:condition>x</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:endEvent>'
                    + _flow("f1", "s", "e"),
                )
            ),
            "EVENT_CONFIG_INVALID",
            element_id="e",
        )
        _find_issue(
            event_process(
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:messageEventDefinition/></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "MISSING_REQUIRED_ATTRIBUTE",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:messageEventDefinition messageRef="Missing"/></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "REFERENCE_NOT_FOUND",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:timerEventDefinition/></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "EVENT_CONFIG_INVALID",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:timerEventDefinition><bpmn:timeDuration> </bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "EVENT_CONFIG_INVALID",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:intermediateCatchEvent id="ce"><bpmn:conditionalEventDefinition/></bpmn:intermediateCatchEvent>'
                + _flow("f1", "s", "ce")
                + _flow("f2", "ce", "e"),
            ),
            "EVENT_CONFIG_INVALID",
            element_id="ce",
        )
        _find_issue(
            event_process(
                '<bpmn:sendTask id="st" messageRef="Missing"/>' + _flow("f1", "s", "st") + _flow("f2", "st", "e"),
            ),
            "REFERENCE_NOT_FOUND",
            element_id="st",
        )
        _find_issue(
            event_process(
                '<bpmn:receiveTask id="rt"><bpmn:signalEventDefinition signalRef="Sig"/></bpmn:receiveTask>'
                + _flow("f1", "s", "rt")
                + _flow("f2", "rt", "e"),
            ),
            "EVENT_CONFIG_INVALID",
            element_id="rt",
        )
        declaration_process = _process(
            "p_dec",
            '<bpmn:startEvent id="s"/>'
            + _user("u")
            + '<bpmn:endEvent id="e"/>'
            + _flow("f1", "s", "u")
            + _flow("f2", "u", "e"),
        )
        _find_issue(
            _defs(declaration_process, extra='<bpmn:message id="" name="m"/><bpmn:signal id="Sig" name=" "/>'),
            "MISSING_REQUIRED_ATTRIBUTE",
        )


class TestBpmnDefinitionValidatorIntegration(ServiceUnitCase):
    """DefinitionValidator 错误契约 / Spiff 预解析扩展接缝。"""

    async def test_definition_validator_error_contract_and_spiff_mapping(self) -> None:
        """空 / 超长 / XML / 校验失败错误数据，Spiff 失败映射与真实预解析成功。"""
        runner = AsyncThreadRunner(max_workers=2)
        validator = DefinitionValidator(runtime=SpiffRuntime(), runner=runner, timeout_seconds=5.0)
        try:
            with pytest.raises(WorkflowDefinitionInvalidError) as empty_error:
                await validator.validate(" ", definition_key="k", definition_version=2)
            assert empty_error.value.code == 60006
            empty_data = cast("ConcurrentStableDict[str, object]", empty_error.value.data)
            assert empty_data.get("reason") == "empty"
            assert empty_data.get("errors_truncated") is False
            assert "elementId" not in empty_data
            empty_errors = cast("Any", empty_data.get("errors"))
            assert empty_errors[0]["code"] == "EMPTY_XML"

            with pytest.raises(WorkflowDefinitionInvalidError) as large_error:
                await validator.validate("x" * 60001, definition_key="k", definition_version=1)
            large_data = cast("ConcurrentStableDict[str, object]", large_error.value.data)
            assert large_data.get("reason") == "too_large"
            assert large_data.get("size") == 60001
            assert large_data.get("limit") == 60000

            with pytest.raises(WorkflowDefinitionInvalidError) as bad_xml:
                await validator.validate("<not-bpmn", definition_key="k2", definition_version=2)
            bad_data = cast("ConcurrentStableDict[str, object]", bad_xml.value.data)
            assert bad_data.get("reason") == "parse_error"
            assert bad_data.get("detail")
            bad_errors = cast("Any", bad_data.get("errors"))
            assert bad_errors[0]["code"] == "XML_INVALID"

            invalid_props = _defs(
                _process(
                    "p_bad",
                    '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="审批"/><bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "u")
                    + _flow("f2", "u", "e"),
                )
            )
            with pytest.raises(WorkflowDefinitionInvalidError) as props_error:
                await validator.validate(invalid_props, definition_key="k3", definition_version=1)
            props_data = cast("ConcurrentStableDict[str, object]", props_error.value.data)
            assert props_data.get("reason") == "validation_failed"
            assert props_data.get("elementId") == "u"
            assert props_data.get("errors_truncated") is False
            props_errors = cast("Any", props_data.get("errors"))
            first = props_errors[0]
            assert first["code"] == "MISSING_REQUIRED_ATTRIBUTE"
            assert first["elementId"] == "u"
            assert first["elementType"] == "userTask"
            assert first["property"] == "bms:assigneeSource"
            assert first["message"]

            parsed = await validator.validate(_simple_xml("p_ok", name="真实预解析"))
            assert (parsed.process_id, parsed.name) == ("p_ok", "真实预解析")
        finally:
            await runner.aclose()

    async def test_spiff_failure_and_unexpected_error_mapping(self) -> None:
        """Spiff 解析失败携带 id/tag / 无 id 两种映射；外层未预期异常映射 parse_error。"""
        runner = AsyncThreadRunner(max_workers=1)
        try:
            spiff_error = ValidationException("boom", id="node_x", tag="bpmn:userTask")
            validator = DefinitionValidator(
                runtime=cast("SpiffRuntime", _RaisingRuntime(spiff_error)),
                runner=runner,
                timeout_seconds=5.0,
            )
            with pytest.raises(WorkflowDefinitionInvalidError) as caught:
                await validator.validate(_simple_xml())
            data = cast("ConcurrentStableDict[str, object]", caught.value.data)
            assert data.get("reason") == "parse_error"
            assert data.get("elementId") == "node_x"
            errors = cast("Any", data.get("errors"))
            assert errors[0]["code"] == "SPIFF_PARSE_ERROR"
            assert errors[0]["elementType"] == "userTask"

            plain_error = DefinitionValidator(
                runtime=cast("SpiffRuntime", _RaisingRuntime(ValueError("plain boom"))),
                runner=runner,
                timeout_seconds=5.0,
            )
            with pytest.raises(WorkflowDefinitionInvalidError) as plain_caught:
                await plain_error.validate(_simple_xml())
            plain_data = cast("ConcurrentStableDict[str, object]", plain_caught.value.data)
            assert plain_data.get("reason") == "parse_error"
            assert "elementId" not in plain_data
            plain_errors = cast("Any", plain_data.get("errors"))
            assert plain_errors[0]["code"] == "SPIFF_PARSE_ERROR"

            broken = DefinitionValidator(
                runtime=SpiffRuntime(),
                runner=runner,
                timeout_seconds=5.0,
                structure_validator=cast("BpmnDefinitionValidator", _RaisingStructureValidator()),
            )
            with pytest.raises(WorkflowDefinitionInvalidError) as broken_caught:
                await broken.validate(_simple_xml())
            broken_data = cast("ConcurrentStableDict[str, object]", broken_caught.value.data)
            assert broken_data.get("reason") == "parse_error"
            assert "structure boom" in str(broken_data.get("detail"))

            registered_xml = _defs(
                _process(
                    "p_reg",
                    '<bpmn:startEvent id="s"/><bpmn:serviceTask id="svc" bms:handlerKey="notify_approver"/><bpmn:endEvent id="e"/>'
                    + _flow("f1", "s", "svc")
                    + _flow("f2", "svc", "e"),
                )
            )
            registered = DefinitionValidator(
                runtime=SpiffRuntime(),
                runner=runner,
                timeout_seconds=5.0,
                handler_catalog=cast(
                    "ServiceTaskHandlerCatalog",
                    _StaticCatalog(ConcurrentStableFrozenSet({"notify_approver"})),
                ),
            )
            parsed = await registered.validate(registered_xml)
            assert parsed.process_id == "p_reg"
        finally:
            await runner.aclose()


class TestBpmnDefinitionHttpContract(WorkflowCase):
    """保存 / 发布 HTTP 契约：属性往返、60006 元素定位与不写库。"""

    async def test_save_roundtrip_and_invalid_error_payload(self) -> None:
        """合法属性 XML 保存后原样往返；缺必填属性返回 60006 errors/elementId 且不落库。"""
        api = "/api/v1/wf/processes"
        key = self.slug("bpmn_contract")
        xml = _defs(
            _process(
                "p_http",
                '<bpmn:startEvent id="s"/>'
                + _user(
                    "u",
                    "HTTP 全量属性",
                    attrs=(
                        _BMS_TASK_ATTRS
                        + ' bms:nameI18n=\'{"zh-CN":"审批"}\''
                        + ' bms:timeoutValue="1" bms:timeoutUnit="hour" bms:notify="true"'
                        + ' bms:formFields=\'{"amount":"readonly"}\''
                    ),
                )
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            )
        )
        saved_response = await self.http.post(api, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved_response)
        saved = saved_response.json()["data"]
        assert saved["status"] == "draft"
        detail = await self.http.get(f"{api}/{key}")
        self.assert_no_error(detail)
        assert detail.json()["data"]["bpmn_xml"] == xml
        deployed = await self.http.post(f"{api}/{key}/deploy")
        self.assert_no_error(deployed)
        assert deployed.json()["data"]["status"] == "published"

        bad_key = self.slug("bpmn_bad")
        bad_xml = _defs(
            _process(
                "p_bad",
                '<bpmn:startEvent id="s"/><bpmn:userTask id="u" name="缺属性"/><bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "u")
                + _flow("f2", "u", "e"),
            )
        )
        bad_response = await self.http.post(api, json={"definition_key": bad_key, "bpmn_xml": bad_xml})
        body = bad_response.json()
        assert bad_response.status_code == 200
        assert body["code"] == 60006
        data = body["data"]
        assert data["reason"] == "validation_failed"
        assert data["elementId"] == "u"
        assert data["errors_truncated"] is False
        assert data["errors"][0]["code"] == "MISSING_REQUIRED_ATTRIBUTE"
        assert data["errors"][0]["elementId"] == "u"
        assert data["errors"][0]["elementType"] == "userTask"
        assert data["errors"][0]["property"] == "bms:assigneeSource"
        missing = await self.http.get(f"{api}/{bad_key}")
        assert missing.json()["code"] == 60001

        too_many = "".join(f'<bpmn:unknown_{index} id="x{index}"/>' for index in range(105))
        truncated_response = await self.http.post(
            api,
            json={"definition_key": self.slug("bpmn_many"), "bpmn_xml": _defs(too_many)},
        )
        truncated_data = truncated_response.json()["data"]
        assert truncated_response.json()["code"] == 60006
        assert truncated_data["errors_truncated"] is True
        assert len(truncated_data["errors"]) == 100
