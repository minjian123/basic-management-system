"""严格排他 / 包容网关规格与快照序列化配置（02_03）。

- 排他网关：求值全部非默认条件，恰 1 条命中走该出线；0 条命中走默认流；无默认流抛
  `gateway_no_match`；多于 1 条命中抛 `gateway_multi_match`（不依赖图布局顺序）；
- 包容网关：命中多条走全部命中出线（多命中合法）；0 条命中走默认流；无默认流抛
  `gateway_no_match`；默认流仅在无其他命中时兜底；
- 条件求值结果必须为 boolean，否则抛表达式类型错误（由引擎异常分类映射）；
- 自定义规格类沿用 Spiff 默认网关类名与既有转换器，快照 JSON 结构、序列化版本保持不变，
  既有快照可反序列化为严格网关规格。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any, Literal, cast

from SpiffWorkflow.bpmn.serializer.config import DEFAULT_CONFIG
from SpiffWorkflow.bpmn.serializer.default.task_spec import (
    BpmnTaskSpecConverter,
    ConditionalGatewayConverter,
    ExclusiveGatewayConverter,
)
from SpiffWorkflow.bpmn.serializer.workflow import BpmnWorkflowSerializer
from SpiffWorkflow.bpmn.specs.defaults import ExclusiveGateway as _SpiffExclusiveGateway
from SpiffWorkflow.bpmn.specs.defaults import InclusiveGateway as _SpiffInclusiveGateway
from SpiffWorkflow.bpmn.specs.mixins.unstructured_join import UnstructuredJoin
from SpiffWorkflow.util.task import TaskState

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError
from bms_workflow.domains.workflow.services.expression.limits import EXPRESSION_TYPE_MISMATCH

__all__ = [
    "ExclusiveGateway",
    "GatewayRoutingError",
    "InclusiveGateway",
    "build_workflow_serializer",
]


class GatewayRoutingError(ValueError, BaseFrameworkObject):
    """网关路由失败（无命中 / 排他多命中）。"""

    def __init__(self, reason: str, gateway_id: str, message: str) -> None:
        """初始化网关路由异常。

        Args:
            reason: 原因（`gateway_no_match` / `gateway_multi_match`）。
            gateway_id: 网关节点标识。
            message: 中文可读消息。
        """
        super().__init__(message)
        self.reason = reason
        self.gateway_id = gateway_id
        self.message = message


def _condition_matches(condition: Any, my_task: Any, gateway_id: str) -> bool:
    """求值单条网关条件并校验结果类型为 boolean。

    Args:
        condition: Spiff 条件对象（`_BpmnCondition`）。
        my_task: 当前网关任务。
        gateway_id: 网关节点标识（错误消息用）。

    Returns:
        bool: 条件命中结果。

    Raises:
        ExpressionError: 条件结果不是 boolean（`EXPRESSION_TYPE_MISMATCH`）。
    """
    value: object = condition._matches(my_task)
    if not isinstance(value, bool):
        raise ExpressionError(
            EXPRESSION_TYPE_MISMATCH,
            f"表达式求值失败：网关 {gateway_id} 条件结果必须为 boolean",
        )
    return value


class ExclusiveGateway(_SpiffExclusiveGateway):
    """严格排他网关规格（多命中报错、默认流仅无命中兜底）。"""

    def _run_hook(self, my_task: Any) -> Literal[True]:
        """选择唯一命中出线或默认流。

        Args:
            my_task: 当前网关任务。

        Returns:
            bool: 固定 True（与 Spiff 任务钩子约定一致）。

        Raises:
            GatewayRoutingError: 无命中且无默认流，或多条命中。
            ExpressionError: 条件结果非 boolean 或求值失败。
        """
        matches: ConcurrentStableList[str] = ConcurrentStableList()
        for condition, output in self.cond_task_specs:
            if condition is None:
                continue
            if _condition_matches(condition, my_task, str(self.name)):
                matches.add(str(output))
        if len(matches) > 1:
            raise GatewayRoutingError(
                "gateway_multi_match",
                str(self.name),
                f"排他网关条件多命中：{self.name}",
            )
        output_name: str | None = None
        if len(matches) == 1:
            output_name = matches.to_list()[0]
        elif self.default_task_spec is not None:
            output_name = str(self.default_task_spec)
        if output_name is None:
            raise GatewayRoutingError(
                "gateway_no_match",
                str(self.name),
                f"排他网关无命中且无默认流：{self.name}",
            )
        target = my_task.workflow.spec.get_task_spec_from_name(output_name)
        my_task._sync_children([target], TaskState.FUTURE)
        for child in my_task.children:
            child.task_spec._predict(child, mask=TaskState.FUTURE | TaskState.PREDICTED_MASK)
        return True


class InclusiveGateway(_SpiffInclusiveGateway):
    """严格包容网关规格（多命中走全部命中出线、默认流仅无命中兜底）。"""

    def _run_hook(self, my_task: Any) -> Literal[True]:
        """选择全部命中出线或默认流。

        Args:
            my_task: 当前网关任务。

        Returns:
            bool: 固定 True（与 Spiff 任务钩子约定一致）。

        Raises:
            GatewayRoutingError: 无命中且无默认流。
            ExpressionError: 条件结果非 boolean 或求值失败。
        """
        cast("Any", UnstructuredJoin)._run_hook(self, my_task)
        matches: ConcurrentStableList[Any] = ConcurrentStableList()
        defaults: ConcurrentStableList[Any] = ConcurrentStableList()
        for condition, output in self.cond_task_specs:
            spec = my_task.workflow.spec.get_task_spec_from_name(output)
            if condition is None:
                defaults.add(spec)
            elif _condition_matches(condition, my_task, str(self.name)):
                matches.add(spec)
        selected = matches if len(matches) > 0 else defaults
        if len(selected) == 0:
            raise GatewayRoutingError(
                "gateway_no_match",
                str(self.name),
                f"包容网关无命中且无默认流：{self.name}",
            )
        my_task._sync_children(selected, TaskState.FUTURE)
        for child in my_task.children:
            child.task_spec._predict(child, mask=TaskState.FUTURE | TaskState.PREDICTED_MASK)
        return True


class ServiceTaskConverter(BpmnTaskSpecConverter):
    """服务任务规格转换器（03_06）：附加处理器键与入参 / 出参映射原始文本。"""

    def to_dict(self, spec: Any) -> Any:
        """序列化服务任务规格（默认 BPMN 属性 + 三个扩展属性）。

        Args:
            spec: `ServiceTaskSpec` 实例。

        Returns:
            Any: 可 JSON 序列化字典。
        """
        data = self.get_default_attributes(spec)
        data["handler_key"] = spec.handler_key
        data["input_mapping"] = spec.input_mapping
        data["output_mapping"] = spec.output_mapping
        return data


def build_workflow_serializer() -> BpmnWorkflowSerializer:
    """构造登记了严格网关与服务任务规格的快照序列化器（注册表每次新建，不跨线程共享）。

    Returns:
        BpmnWorkflowSerializer: Spiff 快照序列化器。
    """
    from bms_workflow.domains.workflow.services.engine.spiff_runtime import ServiceTaskSpec

    config = dict(DEFAULT_CONFIG)
    config[ExclusiveGateway] = ExclusiveGatewayConverter
    config[InclusiveGateway] = ConditionalGatewayConverter
    config[cast("Any", ServiceTaskSpec)] = ServiceTaskConverter
    registry = BpmnWorkflowSerializer.configure(config)
    return BpmnWorkflowSerializer(registry=registry)
