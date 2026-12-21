"""SpiffWorkflow 同步适配内核：解析定义、启动与推进工作流、枚举就绪用户任务。

安全与扩展边界（01_02 详细设计 §7.1 / 决策 8）：
- 条件表达式求值走**受控 AST 子集**（仅常量 / 变量 / 算术 / 比较 / 逻辑与括号，无属性、调用、
  下标、导入与任意内建），避免 02_03 安全表达式引擎交付前开放任意 Python 求值；
- 脚本任务执行默认**安全拒绝**（`SafeWorkflowScriptEnvironment.execute` 抛错），服务任务解析为
  拒绝型任务规格（`DeniedServiceTask`）抛错，不静默跳过；02_03 / 03_06 分别接入真实能力；
- `SpiffRuntime` 接受可注入脚本引擎与解析器工厂，作为上述后续接入的扩展接缝；
- 本模块全部方法为**同步纯计算**，由执行器放入专用线程池运行，不触碰数据库会话。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from SpiffWorkflow.bpmn import BpmnWorkflow
from SpiffWorkflow.bpmn.parser.BpmnParser import BpmnParser
from SpiffWorkflow.bpmn.parser.task_parsers import ConditionalGatewayParser
from SpiffWorkflow.bpmn.parser.TaskParser import TaskParser
from SpiffWorkflow.bpmn.parser.util import full_tag
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine
from SpiffWorkflow.bpmn.specs.defaults import ServiceTask as SpiffServiceTask
from SpiffWorkflow.bpmn.specs.event_definitions.item_aware_event import SignalEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.message import MessageEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.multiple import MultipleEventDefinition
from SpiffWorkflow.bpmn.specs.event_definitions.timer import CycleTimerEventDefinition, TimerEventDefinition
from SpiffWorkflow.bpmn.util import BpmnEvent
from SpiffWorkflow.util.task import TaskState

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.workflow.errors import WorkflowEngineError, WorkflowTaskActionError
from bms_workflow.domains.workflow.services.engine.gateway_specs import (
    ExclusiveGateway,
    GatewayRoutingError,
    InclusiveGateway,
)
from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError
from bms_workflow.domains.workflow.services.expression.limits import EXPRESSION_TIMEOUT
from bms_workflow.domains.workflow.services.service_task.descriptors import REASON_FAILED
from bms_workflow.domains.workflow.services.service_task.executor import ServiceTaskCallRequest
from bms_workflow.domains.workflow.services.service_task.runtime import current_service_task_context

__all__ = [
    "WAIT_TYPE_MESSAGE",
    "WAIT_TYPE_SIGNAL",
    "WAIT_TYPE_TIMER",
    "ParsedDefinition",
    "ReadyUserTask",
    "ResumeOutcome",
    "SafeWorkflowScriptEnvironment",
    "ServiceTaskParser",
    "ServiceTaskSpec",
    "SpiffRuntime",
    "WaitingEvent",
    "classify_expression_error",
]

WAIT_TYPE_TIMER = "timer"
"""等待事件类型：定时。"""

WAIT_TYPE_MESSAGE = "message"
"""等待事件类型：消息。"""

WAIT_TYPE_SIGNAL = "signal"
"""等待事件类型：信号。"""

_BMS_NAMESPACE = "http://bms.local/schema/bpmn"
"""BPMN 扩展属性命名空间（与 02_02 `bpmn_schema.BMS_NAMESPACE` 同值；本模块独立常量避免导入环）。"""

_SERVICE_TASK_HANDLER_KEY_ATTR = f"{{{_BMS_NAMESPACE}}}handlerKey"
_SERVICE_TASK_INPUT_MAPPING_ATTR = f"{{{_BMS_NAMESPACE}}}inputMapping"
_SERVICE_TASK_OUTPUT_MAPPING_ATTR = f"{{{_BMS_NAMESPACE}}}outputMapping"

_NODE_TYPES_BY_SPEC_CLASS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "StartEvent": "startEvent",
        "IntermediateCatchEvent": "intermediateCatchEvent",
        "BoundaryEvent": "boundaryEvent",
        "ReceiveTask": "receiveTask",
        "EventBasedGateway": "eventBasedGateway",
    }
)
"""等待任务规格类名 → 事件节点本地类型（未命中回落 intermediateCatchEvent）。"""


def _timer_invalid_error(detail: str) -> WorkflowEngineError:
    """构造定时到期解析异常（60009，`reason="timer_invalid"`）。

    Args:
        detail: 失败描述。

    Returns:
        WorkflowEngineError: 60009 引擎异常。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", "timer_invalid")
    data.set("detail", detail[:256])
    return WorkflowEngineError("流程定时事件到期解析失败", data=data)


def _parse_due_at(value: object) -> datetime:
    """把 Spiff 定时值解析为 UTC naive 到期时刻。

    Args:
        value: 定时到期值（datetime / ISO8601 字符串）。

    Returns:
        datetime: UTC naive 到期时刻。

    Raises:
        WorkflowEngineError: 值缺失 / 类型非法 / 格式非法（60009 `timer_invalid`）。
    """
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).replace(tzinfo=None)
    if not isinstance(value, str) or not value.strip():
        raise _timer_invalid_error("定时到期值为空或类型非法")
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise _timer_invalid_error(f"定时到期值格式非法：{raw[:64]}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class WaitingEvent(BaseValueObject):
    """等待中的事件描述（定时 / 消息 / 信号；运行态同步到 `wf_event_wait`）。"""

    node_id: str
    """等待 BPMN 节点标识（事件网关为网关 ID）。"""

    node_name: str
    """等待节点展示名（BPMN 名称，缺失回落节点 ID，≤128）。"""

    node_type: str
    """事件节点类型（startEvent / intermediateCatchEvent / boundaryEvent / receiveTask / eventBasedGateway）。"""

    event_type: str
    """事件类型（timer / message / signal）。"""

    event_name: str = ""
    """消息 / 信号名（定时为空串）。"""

    due_at: datetime | None = None
    """定时到期时刻（UTC naive；非定时为空）。"""

    correlation_value: str | None = None
    """流程变量自定义关联键（`correlation_key` 非空字符串 ≤128；缺省 None）。"""


class SafeWorkflowScriptEnvironment(BaseFrameworkObject):
    """SpiffWorkflow 脚本环境：条件表达式与脚本任务统一走安全表达式引擎，服务调用保持拒绝。"""

    def __init__(self, engine: SafeExpressionEngine | None = None) -> None:
        """初始化脚本环境。

        Args:
            engine: 统一安全表达式引擎（缺省新建）。
        """
        self._engine = engine if engine is not None else SafeExpressionEngine()

    def evaluate(self, expression: str, context: object, external_context: object = None) -> object:
        """受控求值条件表达式。

        Args:
            expression: BPMN 条件表达式文本。
            context: 任务数据映射（SpiffWorkflow 传入的内置 dict）。
            external_context: 外部上下文映射（数据对象等，可选）。

        Returns:
            object: 求值结果。

        Raises:
            ValueError: 表达式语法不在允许子集、类型不符或求值失败。
        """
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for source in (external_context, context):
            if isinstance(source, Mapping):
                for key, value in cast("Mapping[str, object]", source).items():
                    payload.set(str(key), value)
        return self._engine.evaluate(expression, payload)

    def execute(self, script: str, context: object, external_context: object = None) -> bool:
        """受控执行脚本任务正文（统一引擎，不允许绕过为任意 Python）。

        Args:
            script: 脚本正文。
            context: 任务数据（可写映射）。
            external_context: 外部上下文（只读参考）。

        Returns:
            bool: 固定返回 True。
        """
        return self._engine.execute_script(script, context, external_context)

    def call_service(self, context: object, **kwargs: object) -> object:
        """拒绝脚本环境直接调用服务（服务任务只经平台登记处理器白名单执行）。

        Args:
            context: 任务数据。
            **kwargs: 服务调用参数。

        Raises:
            ValueError: 脚本环境不允许直接调用服务任务处理器。
        """
        del context, kwargs
        raise ValueError("服务任务处理器白名单经平台登记处理器执行，不允许脚本环境直接调用")


def _service_task_engine_error(
    *,
    reason: str,
    detail: str,
    handler_key: str,
    node_id: str,
    instance_id: str,
) -> WorkflowEngineError:
    """构造服务任务执行期引擎异常（60009 + reason + 标识）。

    Args:
        reason: 失败原因分类。
        detail: 中文失败描述。
        handler_key: 处理器键。
        node_id: 节点标识。
        instance_id: 实例主键字符串。

    Returns:
        WorkflowEngineError: 60009 引擎异常。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", reason)
    data.set("handler_key", handler_key)
    data.set("node_id", node_id)
    data.set("instance_id", instance_id)
    data.set("detail", detail[:256])
    return WorkflowEngineError("服务任务执行失败", data=normalize_collections(data))


class ServiceTaskParser(TaskParser):
    """服务任务解析器：读取 `bms:handlerKey` / `inputMapping` / `outputMapping` 原始文本。"""

    def create_task(self) -> Any:
        """按解析出的扩展属性构造服务任务规格。

        Returns:
            Any: `ServiceTaskSpec` 实例。
        """
        raw_key = self.node.get(_SERVICE_TASK_HANDLER_KEY_ATTR)
        handler_key = raw_key.strip() if isinstance(raw_key, str) else ""
        raw_input = self.node.get(_SERVICE_TASK_INPUT_MAPPING_ATTR)
        raw_output = self.node.get(_SERVICE_TASK_OUTPUT_MAPPING_ATTR)
        return cast("Any", self.spec_class)(
            self.spec,
            self.bpmn_id,
            handler_key=handler_key,
            input_mapping=raw_input if isinstance(raw_input, str) else "",
            output_mapping=raw_output if isinstance(raw_output, str) else "",
            **self.bpmn_attributes,
        )


class ServiceTaskSpec(SpiffServiceTask):
    """平台白名单服务任务规格（03_06）：执行期委托登记处理器执行器并写回输出变量。"""

    def __init__(
        self,
        wf_spec: Any,
        bpmn_id: str,
        *,
        handler_key: str = "",
        input_mapping: str = "",
        output_mapping: str = "",
        **kwargs: Any,
    ) -> None:
        """初始化服务任务规格。

        Args:
            wf_spec: 所属流程规格。
            bpmn_id: BPMN 节点标识。
            handler_key: 处理器键（`bms:handlerKey` 去空白）。
            input_mapping: 入参映射原始 JSON 文本。
            output_mapping: 出参映射原始 JSON 文本。
            **kwargs: 透传 Spiff 任务规格属性。
        """
        super().__init__(wf_spec, bpmn_id, **kwargs)
        self.handler_key = handler_key
        self.input_mapping = input_mapping
        self.output_mapping = output_mapping

    def _run_hook(self, task: Any) -> Any:
        """执行服务任务（描述符复检 → 入参解析 → 处理器 / 能力调用 → 输出映射写回）。

        Args:
            task: SpiffWorkflow 当前任务。

        Returns:
            bool: 固定 True（任务完成并继续引擎步）。

        Raises:
            WorkflowEngineError: 执行上下文缺失 / 未登记 / 入参 / 调用 / 输出失败（60009）。
        """
        context = current_service_task_context()
        workflow = task.workflow
        merged: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for source in (
            cast("Mapping[str, object]", workflow.data),
            cast("Mapping[str, object]", task.data),
        ):
            for key, value in source.items():
                merged.set(str(key), value)
        raw_instance_id = merged.get("instance_id")
        instance_id = (
            raw_instance_id
            if isinstance(raw_instance_id, str) and raw_instance_id
            else (context.instance_id if context is not None else "")
        )
        if context is None:
            raise _service_task_engine_error(
                reason=REASON_FAILED,
                detail="服务任务执行上下文未装配",
                handler_key=self.handler_key,
                node_id=str(self.name),
                instance_id=instance_id,
            )
        occurrence = 0
        for item in workflow.get_tasks():
            if str(getattr(item.task_spec, "name", "")) == str(self.name):
                occurrence += 1
        if occurrence <= 0:  # pragma: no cover - 当前任务必然命中同名任务
            occurrence = 1
        request = ServiceTaskCallRequest(
            handler_key=self.handler_key,
            node_id=str(self.name),
            instance_id=instance_id,
            occurrence=occurrence,
            input_mapping=self.input_mapping,
            output_mapping=self.output_mapping,
            variables=ConcurrentStableFrozenDict(merged),
            tenant_id=context.tenant_id,
        )
        mapped = context.executor.invoke_from_engine(request)
        for key, value in mapped.items():
            task.data[key] = value
            workflow.data[key] = value
        return True


def _provider_parser_classes() -> ConcurrentStableDict[str, Any]:
    """构造带白名单服务任务与严格网关规格的解析器类表。

    Returns:
        ConcurrentStableDict[str, Any]: BPMN 标签 → (节点解析类, 规格类) 映射。
    """
    classes: ConcurrentStableDict[str, Any] = ConcurrentStableDict(BpmnParser.PARSER_CLASSES)
    classes.set(full_tag("serviceTask"), (ServiceTaskParser, ServiceTaskSpec))
    classes.set(full_tag("exclusiveGateway"), (ConditionalGatewayParser, ExclusiveGateway))
    classes.set(full_tag("inclusiveGateway"), (ConditionalGatewayParser, InclusiveGateway))
    return classes


def _default_parser() -> BpmnParser:
    """创建默认安全解析器（serviceTask 替换为拒绝型规格）。

    Returns:
        BpmnParser: 解析器实例。
    """
    parser = BpmnParser()
    cast("Any", parser).PARSER_CLASSES = _provider_parser_classes()
    return parser


@dataclass(frozen=True)
class ParsedDefinition(BaseValueObject):
    """解析后的流程定义元信息。"""

    process_id: str
    """入口流程标识（BPMN `process/@id`）。"""

    name: str
    """流程名称（BPMN `process/@name`，缺失回落 `process_id`）。"""


def _empty_ready_variables() -> ConcurrentStableDict[str, object]:
    """构造就绪任务变量上下文默认值。"""
    return ConcurrentStableDict[str, object]()


@dataclass(frozen=True)
class ResumeOutcome(BaseValueObject):
    """异常实例恢复重放结果（就绪任务 / 完成标志 / 当前节点）。"""

    ready_tasks: ConcurrentStableList[ReadyUserTask]
    """重跑确定性引擎步后的就绪人工任务（遍历序）。"""

    completed: bool
    """工作流是否已完成。"""

    current_node_id: str
    """当前节点标识（完成或无就绪为空串）。"""

    current_node_name: str
    """当前节点名称（完成或无就绪为空串）。"""


@dataclass(frozen=True)
class ReadyUserTask(BaseValueObject):
    """就绪用户任务（引擎任务标识 / 节点快照 / 任务变量上下文）。"""

    spiff_task_id: str
    """SpiffWorkflow 任务 UUID 字符串（快照任务索引的值）。"""

    node_id: str
    """BPMN 节点标识（`task_spec.name`）。"""

    node_name: str
    """BPMN 节点名称（缺失回落节点标识）。"""

    variables: ConcurrentStableDict[str, object] = field(default_factory=_empty_ready_variables)
    """任务变量上下文（流程数据与任务自身数据合并副本；供表单字段人员取值）。"""


def _select_entry_process_id(parser: BpmnParser) -> str:
    """选择入口流程：优先第一个未被 callActivity 引用的可执行流程。

    Args:
        parser: 已加载 BPMN 的解析器。

    Returns:
        str: 入口流程标识。

    Raises:
        ValueError: 定义中无可执行流程。
    """
    executable = parser.get_process_ids()
    if not executable:
        raise ValueError("BPMN 定义中缺少可执行流程")
    called: ConcurrentStableSet[str] = ConcurrentStableSet()
    for process_parser in parser.process_parsers.values():
        for called_id in process_parser.called_element_ids():
            called.add(str(called_id))
    for process_id in executable:
        if process_id not in called:
            return str(process_id)
    return str(executable[0])


def _definition_name(spec: Any, process_id: str) -> str:
    """取流程名称（BPMN 流程 `name`，缺失回落流程标识）。

    Args:
        spec: BpmnProcessSpec 对象。
        process_id: 入口流程标识。

    Returns:
        str: 非空流程名称。
    """
    description = getattr(spec, "description", None)
    if isinstance(description, str) and description.strip():
        return description.strip()
    return process_id


def _node_name(task_spec: Any) -> str:
    """取用户任务节点展示名（优先 BPMN `name`，再任务描述，最后节点标识）。

    Args:
        task_spec: SpiffWorkflow 任务规格。

    Returns:
        str: 非空节点名称。
    """
    for attribute in ("bpmn_name", "description"):
        value = getattr(task_spec, attribute, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return str(task_spec.name)


class SpiffRuntime(BaseFrameworkObject):
    """SpiffWorkflow 同步适配内核（解析 / 创建 / 推进 / 就绪任务枚举）。"""

    def __init__(
        self,
        *,
        script_engine: PythonScriptEngine | None = None,
        parser_factory: Callable[[], BpmnParser] | None = None,
    ) -> None:
        """初始化运行时。

        Args:
            script_engine: 受控脚本引擎（缺省使用拒绝型环境 + 条件 AST 子集）。
            parser_factory: 解析器工厂（缺省使用安全服务任务拒绝的 BpmnParser）。
        """
        self._script_engine: PythonScriptEngine = (
            script_engine
            if script_engine is not None
            else PythonScriptEngine(environment=SafeWorkflowScriptEnvironment())
        )
        self._parser_factory: Callable[[], BpmnParser] = (
            parser_factory if parser_factory is not None else _default_parser
        )

    def parse_definition(self, bpmn_xml: str) -> ParsedDefinition:
        """解析 BPMN 定义并提取入口流程与名称。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。

        Returns:
            ParsedDefinition: 入口流程标识与名称。
        """
        parser = self._parser_factory()
        parser.add_bpmn_str(bpmn_xml)
        process_id = _select_entry_process_id(parser)
        spec = parser.get_spec(process_id)
        return ParsedDefinition(process_id=process_id, name=_definition_name(spec, process_id))

    def create_workflow(
        self, bpmn_xml: str, *, context: ConcurrentStableDict[str, object] | None = None
    ) -> BpmnWorkflow:
        """按 BPMN 定义创建工作流并执行到首个等待点。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。
            context: 初始上下文（内置上下文 / 启动变量等；在执行引擎步前写入流程数据）。

        Returns:
            BpmnWorkflow: 已运行自动引擎步的工作流。
        """
        parser = self._parser_factory()
        parser.add_bpmn_str(bpmn_xml)
        process_id = _select_entry_process_id(parser)
        spec = parser.get_spec(process_id)
        subprocess_specs = parser.get_subprocess_specs(process_id, require_call_activity_specs=False)
        workflow = BpmnWorkflow(spec, subprocess_specs=subprocess_specs, script_engine=self._script_engine)
        self.apply_context(workflow, context)
        workflow.do_engine_steps()
        return workflow

    def apply_context(self, workflow: BpmnWorkflow, context: ConcurrentStableDict[str, object] | None) -> None:
        """把上下文键值同步写入流程根数据、任务树根与全部任务数据。

        任务数据在创建时深拷贝父任务数据；仅改根数据不会传播到已存在任务，
        因此在推进后补充内置上下文（实例标识 / 当前节点）时必须同时更新全部任务。

        Args:
            workflow: 工作流对象。
            context: 上下文键值映射（None 不处理）。
        """
        if context is None:
            return
        root = cast("Any", workflow)
        for key, value in context.items():
            root.data[str(key)] = value
            root.task_tree.data[str(key)] = value
            for task in root.get_tasks():
                task.data[str(key)] = value

    def ready_user_tasks(self, workflow: BpmnWorkflow) -> ConcurrentStableList[ReadyUserTask]:
        """枚举当前就绪人工任务。

        Args:
            workflow: 已推进的工作流。

        Returns:
            ConcurrentStableList[ReadyUserTask]: 就绪用户任务清单（遍历序）。
        """
        ready: ConcurrentStableList[ReadyUserTask] = ConcurrentStableList()
        root = cast("Any", workflow)
        for task in workflow.get_tasks(state=TaskState.READY):
            if not getattr(task.task_spec, "manual", False):
                continue
            variables: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            for source in (getattr(root, "data", None), getattr(task, "data", None)):
                if isinstance(source, Mapping):
                    for key, value in cast("Mapping[str, object]", source).items():
                        variables.set(str(key), value)
            ready.add(
                ReadyUserTask(
                    spiff_task_id=str(task.id),
                    node_id=str(task.task_spec.name),
                    node_name=_node_name(task.task_spec),
                    variables=variables,
                )
            )
        return ready

    def waiting_events(self, workflow: BpmnWorkflow) -> ConcurrentStableList[WaitingEvent]:
        """枚举当前等待中的定时 / 消息 / 信号事件描述。

        Args:
            workflow: 已推进的工作流（任意引擎步完成后调用）。

        Returns:
            ConcurrentStableList[WaitingEvent]: 等待事件描述（等待任务遍历序）。

        Raises:
            WorkflowEngineError: 定时到期值无法解析（60009 `timer_invalid`）。
        """
        correlation_value: str | None = None
        root_data = getattr(workflow, "data", None)
        raw_correlation = root_data.get("correlation_key") if isinstance(root_data, Mapping) else None
        if isinstance(raw_correlation, str):
            stripped = raw_correlation.strip()
            if stripped and len(stripped) <= 128:
                correlation_value = stripped
        waiting: ConcurrentStableList[WaitingEvent] = ConcurrentStableList()
        for task in self._active_waiting_tasks(workflow):
            if bool(task.internal_data.get("event_fired", False)):
                continue
            task_spec = task.task_spec
            event_definition = getattr(task_spec, "event_definition", None)
            if event_definition is None:
                continue
            node_id = str(task_spec.name)
            node_name = _node_name(task_spec)[:128]
            node_type = _NODE_TYPES_BY_SPEC_CLASS.get(type(task_spec).__name__, "intermediateCatchEvent")
            if isinstance(event_definition, MultipleEventDefinition):
                for inner in event_definition.event_definitions:
                    descriptor = self._waiting_event_of_definition(
                        inner,
                        task=task,
                        node_id=node_id,
                        node_name=node_name,
                        node_type=node_type,
                        correlation_value=correlation_value,
                    )
                    if descriptor is not None:
                        waiting.add(descriptor)
                continue
            descriptor = self._waiting_event_of_definition(
                event_definition,
                task=task,
                node_id=node_id,
                node_name=node_name,
                node_type=node_type,
                correlation_value=correlation_value,
            )
            if descriptor is not None:
                waiting.add(descriptor)
        return waiting

    def _active_waiting_tasks(self, workflow: BpmnWorkflow) -> ConcurrentStableList[Any]:
        """取当前有效等待任务（过滤重置后残留在事件管理器中的失效任务）。

        Args:
            workflow: 工作流对象。

        Returns:
            ConcurrentStableList[Any]: 有效等待任务清单。
        """
        active: ConcurrentStableList[Any] = ConcurrentStableList()
        for task in list(workflow.event_manager.tasks.values()):
            if task.state != TaskState.WAITING:
                continue
            owner_tasks = getattr(getattr(task, "workflow", None), "tasks", None)
            if isinstance(owner_tasks, Mapping) and task.id not in owner_tasks:
                continue
            active.add(task)
        return active

    def _waiting_event_of_definition(
        self,
        definition: object,
        *,
        task: object,
        node_id: str,
        node_name: str,
        node_type: str,
        correlation_value: str | None,
    ) -> WaitingEvent | None:
        """单个事件定义 → 等待描述（非定时 / 消息 / 信号返回 None）。

        Args:
            definition: Spiff 事件定义对象。
            task: 等待任务对象。
            node_id: 等待 BPMN 节点标识。
            node_name: 等待节点名称快照。
            node_type: 事件节点类型。
            correlation_value: 流程变量自定义关联键（可空）。

        Returns:
            WaitingEvent | None: 等待描述；非支持事件返回 None。
        """
        if isinstance(definition, TimerEventDefinition):
            details = definition.details(cast("Any", task))
            raw_value = getattr(details, "value", None)
            if isinstance(raw_value, Mapping):
                raw_value = cast("Mapping[str, object]", raw_value).get("next")
            due_at = _parse_due_at(raw_value)
            return WaitingEvent(
                node_id=node_id,
                node_name=node_name,
                node_type=node_type,
                event_type=WAIT_TYPE_TIMER,
                event_name="",
                due_at=due_at,
                correlation_value=None,
            )
        if isinstance(definition, MessageEventDefinition):
            return WaitingEvent(
                node_id=node_id,
                node_name=node_name,
                node_type=node_type,
                event_type=WAIT_TYPE_MESSAGE,
                event_name=str(definition.name or ""),
                due_at=None,
                correlation_value=correlation_value,
            )
        if isinstance(definition, SignalEventDefinition):
            return WaitingEvent(
                node_id=node_id,
                node_name=node_name,
                node_type=node_type,
                event_type=WAIT_TYPE_SIGNAL,
                event_name=str(definition.name or ""),
                due_at=None,
                correlation_value=correlation_value,
            )
        return None

    def deliver_wait_event(
        self,
        workflow: BpmnWorkflow,
        *,
        event_type: str,
        event_name: str = "",
        node_id: str | None = None,
        payload: ConcurrentStableDict[str, object] | None = None,
    ) -> int:
        """向等待中的工作流投递一个事件（定时 / 消息 / 信号）并推进引擎步。

        Args:
            workflow: 解码后的工作流对象。
            event_type: 事件类型（`timer` / `message` / `signal`）。
            event_name: 消息 / 信号名（定时忽略）。
            node_id: 定时等待节点标识（定位等待任务；消息 / 信号忽略）。
            payload: 触发负载（消息 / 信号合并到任务数据；可空）。

        Returns:
            int: 实际命中的等待任务数（0 表示快照内无匹配等待）。
        """
        if event_type == WAIT_TYPE_TIMER:
            return self._deliver_timer(workflow, node_id=node_id)
        if event_type not in (WAIT_TYPE_MESSAGE, WAIT_TYPE_SIGNAL):
            return 0
        if not event_name:
            return 0
        definition: object = (
            MessageEventDefinition(event_name) if event_type == WAIT_TYPE_MESSAGE else SignalEventDefinition(event_name)
        )
        event_payload: object = normalize_collections(payload) if payload is not None else None
        event = BpmnEvent(cast("Any", definition), payload=event_payload)
        event_manager = cast("Any", workflow.event_manager)
        matched = int(event_manager.catch(event))
        if matched > 0:
            workflow.do_engine_steps()
        return matched

    def _deliver_timer(self, workflow: BpmnWorkflow, *, node_id: str | None) -> int:
        """向等待中的定时任务投递一次到期事件（周期定时按周期语义推进一次）。

        Args:
            workflow: 解码后的工作流对象。
            node_id: 等待节点标识（None 取首个等待定时任务）。

        Returns:
            int: 命中返回 1；未找到等待定时任务返回 0。
        """
        target_task: Any = None
        target_definition: object = None
        for task in self._active_waiting_tasks(workflow):
            if node_id is not None and str(task.task_spec.name) != node_id:
                continue
            event_definition = getattr(task.task_spec, "event_definition", None)
            if isinstance(event_definition, MultipleEventDefinition):
                for inner in event_definition.event_definitions:
                    if isinstance(inner, TimerEventDefinition):
                        target_task = task
                        target_definition = inner
                        break
            elif isinstance(event_definition, TimerEventDefinition):
                target_task = task
                target_definition = event_definition
            if target_definition is not None:
                break
        if target_task is None or target_definition is None:
            return 0
        if isinstance(target_definition, CycleTimerEventDefinition) and not isinstance(
            target_task.task_spec.event_definition, MultipleEventDefinition
        ):
            self._fire_cycle_timer(workflow, target_task)
            return 1
        workflow.catch(BpmnEvent(cast("Any", target_definition)))
        workflow.do_engine_steps()
        return 1

    def _fire_cycle_timer(self, workflow: BpmnWorkflow, task: Any) -> None:
        """按周期定时语义推进一次（从快照记录的下一到期推进，不依赖系统实时钟）。

        Args:
            workflow: 解码后的工作流对象。
            task: 周期定时等待任务对象。
        """
        raw_value = task.internal_data.get("event_value")
        if not isinstance(raw_value, Mapping):
            workflow.refresh_timers()
            workflow.do_engine_steps()
            return
        raw_mapping = cast("Mapping[str, object]", raw_value)
        try:
            cycles = int(str(raw_mapping.get("cycles", 0)))
            duration = float(str(raw_mapping.get("duration", 0.0)))
        except ValueError:
            cycles = 0
            duration = 0.0
        if cycles <= 0:
            workflow.refresh_timers()
            workflow.do_engine_steps()
            return
        old_next = _parse_due_at(raw_mapping.get("next"))
        forced: Any = normalize_collections(raw_mapping)
        forced_map = cast("dict[str, object]", forced)
        forced_map["next"] = (datetime.now(UTC) - timedelta(microseconds=1)).isoformat()
        task._set_internal_data(event_value=forced_map)
        workflow.refresh_timers()
        new_raw = task.internal_data.get("event_value")
        if isinstance(new_raw, Mapping):
            fixed: Any = normalize_collections(new_raw)
            fixed_map = cast("dict[str, object]", fixed)
            fixed_map["cycles"] = cycles - 1
            fixed_map["next"] = (old_next + timedelta(seconds=duration)).isoformat() + "+00:00"
            task._set_internal_data(event_value=fixed_map)
        if cycles - 1 == 0:
            for _attempt in range(3):
                workflow.refresh_timers()
                if task.id not in workflow.event_manager.tasks:
                    break
        workflow.do_engine_steps()

    def complete_user_task(
        self,
        workflow: BpmnWorkflow,
        spiff_task_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
    ) -> None:
        """完成指定用户任务并推进引擎步。

        Args:
            workflow: 工作流对象。
            spiff_task_id: SpiffWorkflow 任务 UUID 字符串。
            variables: 动作携带变量（可选；合并到任务数据与流程数据）。

        Raises:
            WorkflowTaskActionError: 引擎任务非就绪状态（60004 语义）。
        """
        task = workflow.get_task_from_id(UUID(spiff_task_id))
        if task.state != TaskState.READY:
            raise WorkflowTaskActionError("审批任务在当前引擎状态不可推进", data=_task_error_data(spiff_task_id))
        if variables is not None:
            task.data.update(variables)
            workflow.data.update(variables)
        task.run()
        workflow.do_engine_steps()

    def reset_to_user_task(
        self,
        workflow: BpmnWorkflow,
        target_node_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
    ) -> None:
        """把工作流回退到目标人工节点（重置其已完成引擎任务树并重新就绪）。

        Args:
            workflow: 工作流对象。
            target_node_id: 退回到的目标 BPMN 节点标识。
            variables: 动作携带变量（可选；合并入流程数据副本以保留已累计变量）。

        Raises:
            WorkflowTaskActionError: 目标节点在本实例引擎状态中无可复位任务（60004）。
        """
        completed: ConcurrentStableList[Any] = ConcurrentStableList()
        for task in workflow.get_tasks():
            if task.task_spec.name == target_node_id and task.state == TaskState.COMPLETED:
                completed.add(task)
        if not completed:
            data = ConcurrentStableDict[str, object]()
            data.set("reason", "reject_target_invalid")
            data.set("target_node_id", target_node_id)
            raise WorkflowTaskActionError("驳回目标节点在引擎状态中无可复位任务", data=normalize_collections(data))
        target_task = completed[-1]
        data = deepcopy(dict(cast("Mapping[str, object]", workflow.data)))
        if variables is not None:
            data.update(variables)
        workflow.reset_from_task_id(target_task.id, data=data)
        if variables is not None:
            workflow.data.update(variables)
        workflow.do_engine_steps()

    def resume_workflow(self, workflow: BpmnWorkflow, *, instance_id: str) -> ResumeOutcome:
        """异常实例恢复：重跑确定性引擎步、同步当前节点上下文并返回就绪任务结果。

        不修改任务完成状态、不追加变量、不重新解析定义；快照编解码与待办对齐由服务层负责。

        Args:
            workflow: 从固定版本快照解码出的工作流对象。
            instance_id: 流程实例主键字符串。

        Returns:
            ResumeOutcome: 重跑后的就绪人工任务、完成标志与当前节点。
        """
        workflow.do_engine_steps()
        ready = self.ready_user_tasks(workflow)
        completed = self.is_completed(workflow)
        current_node_id = "" if completed or not ready else ready[0].node_id
        current_node_name = "" if completed or not ready else ready[0].node_name[:128]
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        context.set("instance_id", instance_id)
        context.set("current_node_id", current_node_id)
        context.set("current_node_name", current_node_name)
        self.apply_context(workflow, context)
        return ResumeOutcome(
            ready_tasks=ready,
            completed=completed,
            current_node_id=current_node_id,
            current_node_name=current_node_name,
        )

    @staticmethod
    def is_completed(workflow: BpmnWorkflow) -> bool:
        """判断工作流是否已完成。

        Args:
            workflow: 工作流对象。

        Returns:
            bool: 已完成 True。
        """
        return workflow.is_completed()


def classify_expression_error(exc: BaseException) -> str | None:
    """沿异常链识别表达式 / 网关路由错误并返回引擎原因分类。

    Args:
        exc: 捕获到的异常。

    Returns:
        str | None: `expression_timeout` / `expression_error` / `gateway_no_match` /
        `gateway_multi_match`；非表达式类异常返回 None。
    """
    seen: ConcurrentStableSet[int] = ConcurrentStableSet()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ExpressionError):
            if current.code == EXPRESSION_TIMEOUT:
                return "expression_timeout"
            return "expression_error"
        if isinstance(current, GatewayRoutingError):
            return current.reason
        cause = current.__cause__
        current = cause if cause is not None else current.__context__
    return None


def _task_error_data(spiff_task_id: str) -> Any:
    """构造任务异常随附数据（规整为 JSON 内置容器）。

    Args:
        spiff_task_id: SpiffWorkflow 任务标识。

    Returns:
        Any: 标识映射。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("spiff_task_id", spiff_task_id)
    return normalize_collections(data)
