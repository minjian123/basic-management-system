"""BPMN 2.0 XML 结构、属性、安全与处理器校验器（02_02）。

- 仅使用标准库 `xml.etree.ElementTree` 解析 XML，不执行脚本、不触网、不访问数据库；
- 覆盖元素 / 属性白名单、重复 id、起止事件与连通性、引用完整性、用户任务属性、
  事件 / 子流程 / 循环 / 多实例配置、脚本受控表达式与服务任务处理器目录；
- 错误按阶段 + 文档顺序稳定收集，最多 100 条（超出截断并标记），供 `DefinitionValidator`
  在保存草稿 / 发布前调用；DMN 明确拒绝。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, cast
from xml.etree import ElementTree as ET

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.definition.bpmn_schema import (
    ACTIVITY_ELEMENTS,
    BMS_ATTRIBUTES_BY_ELEMENT,
    BMS_NAMESPACE,
    BPMN_NAMESPACE,
    CONDITION_SOURCE_ELEMENTS,
    DATASTORE_ELEMENTS,
    EVENT_DEFINITION_BY_ELEMENT,
    EVENT_DEFINITION_REF_ATTRS,
    FLOW_NODE_ELEMENTS,
    GATEWAY_ELEMENTS,
    MAX_NAME_LENGTH,
    MAX_VALIDATION_ERRORS,
    SCRIPT_FORMAT_CONTROLLED,
    START_EVENT_DEFINITIONS,
    SUPPORTED_BPMN_ELEMENTS,
    SUPPORTED_DI_ELEMENTS,
    SUPPORTED_EVENT_DEFINITIONS,
    XML_NAMESPACE,
    XSI_NAMESPACE,
    is_dmn_namespace,
)
from bms_workflow.domains.workflow.services.definition.service_tasks import (
    EmptyServiceTaskHandlerCatalog,
    ServiceTaskHandlerCatalog,
)
from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine
from bms_workflow.domains.workflow.services.expression.schema import TYPE_ANY, TYPE_LIST, VariableSchema
from bms_workflow.domains.workflow.services.expression.xml_schema import extract_process_schema
from bms_workflow.domains.workflow.services.service_task.contracts import (
    validate_input_mapping_object,
    validate_output_mapping_object,
)
from bms_workflow.domains.workflow.services.service_task.descriptors import ServiceTaskHandlerDescriptor

__all__ = [
    "BpmnDefinitionValidator",
    "BpmnValidationIssue",
    "BpmnValidationReport",
]

_INTEGER_RE = re.compile(r"^[0-9]+$")
_LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:-[A-Z]{2})?$")
_FIELD_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
_INPUT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
_ASSIGNEE_SOURCES: ConcurrentStableSet[str] = ConcurrentStableSet(
    {"subject-chain", "user", "dept", "initiator-manager", "form-field"}
)
_MULTI_RULES: ConcurrentStableSet[str] = ConcurrentStableSet({"any", "all"})
_FORM_FIELD_ACCESS: ConcurrentStableSet[str] = ConcurrentStableSet({"visible", "readonly", "editable"})
_EVENT_CANCELLABLE_LOCALS: ConcurrentStableSet[str] = ConcurrentStableSet({"boundaryEvent", "intermediateCatchEvent"})
_SUB_SCOPE_RULE_ELEMENTS: ConcurrentStableSet[str] = ConcurrentStableSet({"subProcess", "transaction"})
_ADHOC_ELEMENT = "adHocSubProcess"
_CALL_ACTIVITY_ELEMENT = "callActivity"


def _split_tag(tag: str) -> tuple[str, str]:
    """拆分 ElementTree 的 `{namespace}local` 标签（无命名空间返回空串）。

    Args:
        tag: 元素 / 属性扩展标签。

    Returns:
        tuple[str, str]: （命名空间 URI，本地名）。
    """
    if tag.startswith("{"):
        namespace, local = tag[1:].split("}", 1)
        return namespace, local
    return "", tag


def _optional_id(element: ET.Element) -> str | None:
    """取元素 `id` 属性（去空白；缺失或空白返回 None）。

    Args:
        element: XML 元素。

    Returns:
        str | None: 去空白后的标识或 None。
    """
    raw = element.attrib.get("id")
    if raw is None:
        return None
    cleaned = raw.strip()
    return cleaned or None


def _optional_attr(element: ET.Element, name: str) -> str | None:
    """取元素属性（去空白；缺失或空白返回 None）。

    Args:
        element: XML 元素。
        name: 属性名。

    Returns:
        str | None: 去空白后的属性值或 None。
    """
    raw = element.attrib.get(name)
    if raw is None:
        return None
    cleaned = raw.strip()
    return cleaned or None


def _is_bpmn_element(element: ET.Element, local: str | None = None) -> bool:
    """判定元素是否属于 BPMN 命名空间（可限定本地名）。

    Args:
        element: XML 元素。
        local: 可选本地名。

    Returns:
        bool: 命中返回 True。
    """
    namespace, element_local = _split_tag(element.tag)
    if namespace != BPMN_NAMESPACE:
        return False
    return local is None or element_local == local


@dataclass(frozen=True)
class BpmnValidationIssue(BaseValueObject):
    """单条 BPMN 校验错误明细（转 JSON data 时映射为小驼峰契约字段）。"""

    code: str
    """稳定大写蛇形机器码。"""

    message: str
    """中文可读错误文案。"""

    element_id: str | None = None
    """出错元素标识（可定位时）。"""

    element_type: str | None = None
    """元素本地名（可定位时）。"""

    property: str | None = None
    """出错属性名（适用时）。"""

    def to_data(self) -> ConcurrentStableDict[str, object]:
        """转换为统一异常随附数据中的单条明细映射。

        Returns:
            ConcurrentStableDict[str, object]: 明细数据（未规整为内置容器）。
        """
        data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        data.set("code", self.code)
        data.set("message", self.message)
        if self.element_id is not None:
            data.set("elementId", self.element_id)
        if self.element_type is not None:
            data.set("elementType", self.element_type)
        if self.property is not None:
            data.set("property", self.property)
        return data


@dataclass(frozen=True)
class BpmnValidationReport(BaseValueObject):
    """结构校验结果（错误明细列表 + 截断标记 + XML 解析失败标记）。"""

    issues: ConcurrentStableFrozenList[BpmnValidationIssue]
    """错误明细（最多 100 条，按稳定顺序）。"""

    truncated: bool = False
    """是否因超过上限发生截断。"""

    parse_error: bool = False
    """是否为 XML 语法 / DOCTYPE 等解析阶段失败（映射 reason=parse_error）。"""


class _IssueCollector(BaseFrameworkObject):
    """单次校验错误收集器（上限 100 条，记录是否截断）。"""

    def __init__(self) -> None:
        self._issues: ConcurrentStableList[BpmnValidationIssue] = ConcurrentStableList()
        self._total = 0

    def add(
        self,
        code: str,
        message: str,
        *,
        element_id: str | None = None,
        element_type: str | None = None,
        property: str | None = None,
    ) -> None:
        """追加错误明细（超过上限只计数不追加）。

        Args:
            code: 错误码。
            message: 中文可读文案。
            element_id: 元素标识（可空）。
            element_type: 元素类型（可空）。
            property: 属性名（可空）。
        """
        self._total += 1
        if len(self._issues) < MAX_VALIDATION_ERRORS:
            self._issues.add(
                BpmnValidationIssue(
                    code=code,
                    message=message,
                    element_id=element_id,
                    element_type=element_type,
                    property=property,
                )
            )

    def report(self, *, parse_error: bool = False) -> BpmnValidationReport:
        """生成不可变校验报告。

        Args:
            parse_error: 是否 XML 解析阶段失败。

        Returns:
            BpmnValidationReport: 校验报告。
        """
        return BpmnValidationReport(
            issues=ConcurrentStableFrozenList(self._issues.to_list()),
            truncated=self._total > MAX_VALIDATION_ERRORS,
            parse_error=parse_error,
        )


class _ValidationPass(BaseFrameworkObject):
    """单次校验遍历状态（不跨调用共享，避免并发串状态）。"""

    def __init__(
        self,
        *,
        root: ET.Element,
        collector: _IssueCollector,
        expression_engine: SafeExpressionEngine,
        handler_catalog: ServiceTaskHandlerCatalog,
    ) -> None:
        self._root = root
        self._collector = collector
        self._expression_engine = expression_engine
        self._handler_catalog = handler_catalog
        self._seen_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
        self._declarations: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] = ConcurrentStableDict()
        for kind in ("message", "signal", "error", "escalation"):
            self._declarations.set(kind, ConcurrentStableDict())
        self._executable_process_ids: ConcurrentStableSet[str] = ConcurrentStableSet()

    def run(self) -> None:
        """执行全量校验（白名单树遍历 → 声明收集 → 流程 / 子流程作用域校验）。"""
        self._check_tree(self._root)
        self._collect_declarations()
        self._validate_processes()

    def _add(
        self,
        code: str,
        message: str,
        *,
        element: ET.Element | None = None,
        element_id: str | None = None,
        element_type: str | None = None,
        property: str | None = None,
    ) -> None:
        """追加错误（自动从元素提取标识 / 类型）。

        Args:
            code: 错误码。
            message: 中文文案。
            element: 关联元素（可空）。
            element_id: 显式元素标识（优先于 element）。
            element_type: 显式元素类型（优先于 element）。
            property: 出错属性名（可空）。
        """
        resolved_id = element_id if element_id is not None else (_optional_id(element) if element is not None else None)
        resolved_type = (
            element_type if element_type is not None else (_split_tag(element.tag)[1] if element is not None else None)
        )
        self._collector.add(
            code,
            message,
            element_id=resolved_id,
            element_type=resolved_type,
            property=property,
        )

    def _add_expression_issue(
        self,
        issues: Any,
        *,
        element_id: str | None,
        element_type: str,
        property_name: str,
    ) -> None:
        """把首个表达式问题映射为一条 BPMN 校验错误明细。

        Args:
            issues: 引擎返回的问题列表。
            element_id: 元素标识。
            element_type: 元素类型。
            property_name: 表达式所在属性名。
        """
        issue_list = issues.to_list()
        if len(issue_list) == 0:
            return
        first = issue_list[0]
        self._add(
            first.code,
            first.message,
            element_id=element_id,
            element_type=element_type,
            property=property_name,
        )

    def _check_tree(self, element: ET.Element) -> None:
        """递归检查元素 / 命名空间白名单、重复 id 与属性白名单。

        Args:
            element: 当前 XML 元素。
        """
        namespace, local = _split_tag(element.tag)
        if not self._check_element_allowed(element, namespace, local):
            return
        element_id = _optional_id(element)
        if element_id is not None:
            if element_id in self._seen_ids:
                self._add(
                    "DUPLICATE_ID",
                    f"元素标识重复：{element_id}",
                    element_id=element_id,
                    element_type=local,
                    property="id",
                )
            else:
                self._seen_ids.add(element_id)
        self._check_attributes(element, namespace, local)
        for child in element:
            self._check_tree(child)

    def _check_element_allowed(self, element: ET.Element, namespace: str, local: str) -> bool:
        """判定元素是否在支持清单内（不支持的子树不再继续校验）。

        Args:
            element: XML 元素。
            namespace: 元素命名空间。
            local: 元素本地名。

        Returns:
            bool: 允许（继续校验子节点）返回 True。
        """
        element_id = _optional_id(element)
        if namespace == BPMN_NAMESPACE:
            if local == "businessRuleTask":
                self._add(
                    "DMN_UNSUPPORTED",
                    "不支持 DMN 决策任务：businessRuleTask",
                    element_id=element_id,
                    element_type=local,
                )
                return False
            if local in DATASTORE_ELEMENTS:
                self._add(
                    "DATASOURCE_UNSUPPORTED",
                    f"不支持数据存储元素：{local}",
                    element_id=element_id,
                    element_type=local,
                )
                return False
            if local in SUPPORTED_BPMN_ELEMENTS:
                return True
            self._add(
                "UNSUPPORTED_ELEMENT",
                f"不支持的元素类型：{local}",
                element_id=element_id,
                element_type=local,
            )
            return False
        if is_dmn_namespace(namespace):
            self._add(
                "DMN_UNSUPPORTED",
                f"不支持 DMN 命名空间元素：{local}",
                element_id=element_id,
                element_type=local,
            )
            return False
        supported_di = SUPPORTED_DI_ELEMENTS.get(namespace)
        if supported_di is not None:
            if local in supported_di:
                return True
            self._add(
                "UNSUPPORTED_ELEMENT",
                f"不支持的 DI 元素：{local}",
                element_id=element_id,
                element_type=local,
            )
            return False
        self._add(
            "UNSUPPORTED_NAMESPACE",
            f"不支持的元素命名空间：{namespace}",
            element_id=element_id,
            element_type=local,
            property=local,
        )
        return False

    def _check_attributes(self, element: ET.Element, namespace: str, local: str) -> None:
        """校验元素属性：bms 扩展属性白名单、未知命名空间与隐式忽略项。

        Args:
            element: XML 元素。
            namespace: 元素命名空间。
            local: 元素本地名。
        """
        del namespace
        element_id = _optional_id(element)
        for attr_name in element.attrib:
            attr_ns, attr_local = _split_tag(attr_name)
            if attr_ns == BMS_NAMESPACE:
                allowed = BMS_ATTRIBUTES_BY_ELEMENT.get(local)
                if allowed is None or attr_local not in allowed:
                    self._add(
                        "UNSUPPORTED_ATTRIBUTE",
                        f"元素 {local} 不支持扩展属性 bms:{attr_local}",
                        element_id=element_id,
                        element_type=local,
                        property=f"bms:{attr_local}",
                    )
            elif attr_ns in (XSI_NAMESPACE, XML_NAMESPACE):
                continue
            elif attr_ns == "":
                if local == "serviceTask" and attr_local == "implementation":
                    self._add(
                        "UNSUPPORTED_ATTRIBUTE",
                        "服务任务不允许使用标准 implementation 属性，请使用 bms:handlerKey",
                        element_id=element_id,
                        element_type=local,
                        property="implementation",
                    )
                if attr_local == "default" and local not in CONDITION_SOURCE_ELEMENTS:
                    self._add(
                        "DEFAULT_FLOW_INVALID",
                        "默认流仅允许配置在排他网关或包容网关",
                        element_id=element_id,
                        element_type=local,
                        property="default",
                    )
            elif is_dmn_namespace(attr_ns):
                self._add(
                    "DMN_UNSUPPORTED",
                    f"不支持 DMN 命名空间属性：{attr_local}",
                    element_id=element_id,
                    element_type=local,
                    property=attr_local,
                )
            else:
                self._add(
                    "UNSUPPORTED_NAMESPACE",
                    f"属性使用不支持的命名空间：{attr_ns}",
                    element_id=element_id,
                    element_type=local,
                    property=attr_local,
                )

    def _collect_declarations(self) -> None:
        """收集顶层 message / signal / error / escalation 声明并校验必填属性。"""
        for element in self._root.iter():
            namespace, local = _split_tag(element.tag)
            if namespace != BPMN_NAMESPACE:
                continue
            if local in ("message", "signal", "error", "escalation"):
                self._register_declaration(local, element)

    def _register_declaration(self, kind: str, element: ET.Element) -> None:
        """登记单个顶层声明（id 必填、name 非空）。

        Args:
            kind: 声明类型（message / signal / error / escalation）。
            element: 声明元素。
        """
        declaration_id = _optional_id(element)
        name = _optional_attr(element, "name")
        if declaration_id is None:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                f"{kind} 声明缺少必填属性：id",
                element=element,
                property="id",
            )
            return
        if name is None:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                f"{kind} 声明缺少必填属性：name",
                element_id=declaration_id,
                element_type=kind,
                property="name",
            )
        self._declarations[kind].set(declaration_id, name or "")

    def _validate_processes(self) -> None:
        """校验流程列表、可执行入口与调用活动循环调用。"""
        processes: ConcurrentStableList[ET.Element] = ConcurrentStableList()
        executable_count = 0
        for child in self._root:
            namespace, local = _split_tag(child.tag)
            if namespace != BPMN_NAMESPACE or local != "process":
                continue
            processes.add(child)
            if self._is_executable_process(child):
                executable_count += 1
                process_id = _optional_id(child)
                if process_id is not None:
                    self._executable_process_ids.add(process_id)
        if executable_count == 0:
            self._add(
                "NO_EXECUTABLE_PROCESS",
                "流程定义缺少可执行流程（process/@isExecutable）",
                element=self._root,
            )
        for process in processes:
            schema_result = extract_process_schema(process)
            if schema_result.declaration_error is not None:
                self._add(
                    "INVALID_ATTRIBUTE_VALUE",
                    schema_result.declaration_error,
                    element=process,
                    property="bms:variables",
                )
            self._validate_scope(
                process,
                executable=self._is_executable_process(process),
                schema=schema_result.schema,
            )
        self._validate_call_cycles(processes)

    @staticmethod
    def _is_executable_process(element: ET.Element) -> bool:
        """判定流程是否可执行（isExecutable 缺省 true，与 Spiff 一致）。

        Args:
            element: process 元素。

        Returns:
            bool: 可执行返回 True。
        """
        raw = element.attrib.get("isExecutable")
        if raw is None:
            return True
        return raw.strip().lower() == "true"

    def _validate_scope(
        self,
        scope_element: ET.Element,
        *,
        executable: bool,
        schema: VariableSchema,
    ) -> None:
        """校验单个流程 / 子流程作用域（节点属性、事件、循环、图连通与嵌套作用域）。

        Args:
            scope_element: process / subProcess / transaction / adHocSubProcess 元素。
            executable: 是否按可执行流程校验起止事件与连通性。
            schema: 所属流程的变量 schema（子流程继承）。
        """
        scope_local = _split_tag(scope_element.tag)[1]
        scope_id = _optional_id(scope_element)
        if scope_id is None:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                f"{scope_local} 缺少必填属性：id",
                element_id=None,
                element_type=scope_local,
                property="id",
            )
        node_types: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        node_elements: ConcurrentStableDict[str, ET.Element] = ConcurrentStableDict()
        flows: ConcurrentStableList[ET.Element] = ConcurrentStableList()
        data_object_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
        data_object_references: ConcurrentStableList[ET.Element] = ConcurrentStableList()
        event_subprocesses: ConcurrentStableList[ET.Element] = ConcurrentStableList()
        start_count = 0
        end_count = 0
        first_start: ET.Element | None = None
        for child in scope_element:
            namespace, local = _split_tag(child.tag)
            if namespace != BPMN_NAMESPACE:
                continue
            if local in FLOW_NODE_ELEMENTS:
                if local == "subProcess" and self._is_event_subprocess(child):
                    event_subprocesses.add(child)
                    continue
                child_id = _optional_id(child)
                if child_id is None:
                    self._add(
                        "MISSING_REQUIRED_ATTRIBUTE",
                        f"{local} 缺少必填属性：id",
                        element_id=None,
                        element_type=local,
                        property="id",
                    )
                    continue
                node_types.set(child_id, local)
                node_elements.set(child_id, child)
                if local == "startEvent":
                    start_count += 1
                    if first_start is None:
                        first_start = child
                elif local == "endEvent":
                    end_count += 1
            elif local == "sequenceFlow":
                flows.add(child)
            elif local == "dataObject":
                data_object_id = _optional_id(child)
                if data_object_id is None:
                    self._add(
                        "MISSING_REQUIRED_ATTRIBUTE",
                        "dataObject 缺少必填属性：id",
                        element_id=None,
                        element_type="dataObject",
                        property="id",
                    )
                else:
                    data_object_ids.add(data_object_id)
            elif local == "dataObjectReference":
                data_object_references.add(child)

        self._validate_scope_specific_rules(
            scope_element,
            scope_local=scope_local,
            scope_id=scope_id,
            start_count=start_count,
            end_count=end_count,
            first_start=first_start,
            schema=schema,
        )
        self._validate_data_object_references(data_object_references, data_object_ids)
        self._validate_lanes(scope_element, node_types)
        for node_id, node_element in node_elements.items():
            node_local = node_types[node_id]
            self._validate_node(node_element, node_local, node_id, node_types, schema)
            if node_local in ("subProcess", "transaction", _ADHOC_ELEMENT):
                self._validate_scope(node_element, executable=True, schema=schema)
        for event_subprocess in event_subprocesses:
            self._validate_scope(event_subprocess, executable=True, schema=schema)
        self._validate_flows(
            scope_element,
            scope_local=scope_local,
            scope_id=scope_id,
            executable=executable,
            node_types=node_types,
            node_elements=node_elements,
            flows=flows,
            schema=schema,
        )

    def _validate_scope_specific_rules(
        self,
        scope_element: ET.Element,
        *,
        scope_local: str,
        scope_id: str | None,
        start_count: int,
        end_count: int,
        first_start: ET.Element | None,
        schema: VariableSchema,
    ) -> None:
        """校验子流程 / 事务 / ad hoc 子流程的结构约束。

        Args:
            scope_element: 作用域元素。
            scope_local: 作用域元素类型。
            scope_id: 作用域标识。
            start_count: 直接开始事件数。
            end_count: 直接结束事件数。
            first_start: 首个开始事件（可空）。
            schema: 所属流程变量 schema。
        """
        if scope_local in _SUB_SCOPE_RULE_ELEMENTS:
            if start_count != 1:
                self._add(
                    "SUBPROCESS_CONFIG_INVALID",
                    f"{scope_local} 必须恰有一个开始事件",
                    element_id=scope_id,
                    element_type=scope_local,
                )
            if end_count < 1:
                self._add(
                    "SUBPROCESS_CONFIG_INVALID",
                    f"{scope_local} 至少需要一个结束事件",
                    element_id=scope_id,
                    element_type=scope_local,
                )
            if scope_local == "subProcess":
                triggered_raw = scope_element.attrib.get("triggeredByEvent")
                if triggered_raw is not None:
                    self._validate_bool_attr(
                        triggered_raw,
                        "triggeredByEvent",
                        scope_id,
                        scope_local,
                        code="SUBPROCESS_CONFIG_INVALID",
                    )
                    if (
                        triggered_raw.strip().lower() == "true"
                        and first_start is not None
                        and not self._has_start_event_definition(first_start)
                    ):
                        self._add(
                            "SUBPROCESS_CONFIG_INVALID",
                            "事件子流程开始事件必须使用受支持的事件定义（消息 / 信号 / 定时 / 条件）",
                            element_id=scope_id,
                            element_type=scope_local,
                            property="triggeredByEvent",
                        )
        elif scope_local == _ADHOC_ELEMENT:
            if start_count > 0 or end_count > 0:
                self._add(
                    "SUBPROCESS_CONFIG_INVALID",
                    "ad hoc 子流程不允许包含开始 / 结束事件",
                    element_id=scope_id,
                    element_type=scope_local,
                )
            ordering = scope_element.attrib.get("ordering")
            if ordering is not None and ordering.strip().lower() == "sequential":
                self._add(
                    "SUBPROCESS_CONFIG_INVALID",
                    "ad hoc 子流程不支持 sequential 顺序化",
                    element_id=scope_id,
                    element_type=scope_local,
                    property="ordering",
                )
            completion_conditions = [child for child in scope_element if _is_bpmn_element(child, "completionCondition")]
            if len(completion_conditions) != 1:
                self._add(
                    "SUBPROCESS_CONFIG_INVALID",
                    "ad hoc 子流程必须包含一个非空 completionCondition",
                    element_id=scope_id,
                    element_type=scope_local,
                    property="completionCondition",
                )
            else:
                completion_text = completion_conditions[0].text
                if completion_text is None or not completion_text.strip():
                    self._add(
                        "SUBPROCESS_CONFIG_INVALID",
                        "ad hoc 子流程 completionCondition 不得为空",
                        element_id=scope_id,
                        element_type=scope_local,
                        property="completionCondition",
                    )
                else:
                    self._add_expression_issue(
                        self._expression_engine.validate_condition(completion_text, schema),
                        element_id=scope_id,
                        element_type=scope_local,
                        property_name="completionCondition",
                    )
            cancel_raw = scope_element.attrib.get("cancelRemainingInstances")
            if cancel_raw is not None:
                self._validate_bool_attr(
                    cancel_raw,
                    "cancelRemainingInstances",
                    scope_id,
                    scope_local,
                    code="SUBPROCESS_CONFIG_INVALID",
                )

    @staticmethod
    def _is_event_subprocess(element: ET.Element) -> bool:
        """判定 subProcess 是否为事件子流程（triggeredByEvent=true）。

        Args:
            element: subProcess 元素。

        Returns:
            bool: 事件子流程返回 True。
        """
        raw = element.attrib.get("triggeredByEvent")
        return raw is not None and raw.strip().lower() == "true"

    @staticmethod
    def _has_start_event_definition(start_element: ET.Element) -> bool:
        """判定开始事件是否存在受支持事件定义。

        Args:
            start_element: startEvent 元素。

        Returns:
            bool: 存在消息 / 信号 / 定时 / 条件事件定义返回 True。
        """
        for child in start_element:
            namespace, local = _split_tag(child.tag)
            if namespace == BPMN_NAMESPACE and local in START_EVENT_DEFINITIONS:
                return True
        return False

    def _validate_data_object_references(
        self,
        references: ConcurrentStableList[ET.Element],
        data_object_ids: ConcurrentStableSet[str],
    ) -> None:
        """校验 dataObjectReference 指向同作用域 dataObject。

        Args:
            references: dataObjectReference 元素列表。
            data_object_ids: 当前作用域 dataObject 标识集合。
        """
        for reference in references:
            ref_id = _optional_attr(reference, "dataObjectRef")
            if ref_id is None:
                self._add(
                    "MISSING_REQUIRED_ATTRIBUTE",
                    "dataObjectReference 缺少必填属性：dataObjectRef",
                    element=reference,
                    property="dataObjectRef",
                )
            elif ref_id not in data_object_ids:
                self._add(
                    "REFERENCE_NOT_FOUND",
                    f"引用的 dataObject 不存在：{ref_id}",
                    element=reference,
                    property="dataObjectRef",
                )

    def _validate_lanes(
        self,
        scope_element: ET.Element,
        node_types: ConcurrentStableDict[str, str],
    ) -> None:
        """校验泳道 flowNodeRef 指向当前作用域节点。

        Args:
            scope_element: 作用域元素。
            node_types: 节点标识 → 元素类型映射。
        """
        for lane_set in scope_element:
            if not _is_bpmn_element(lane_set, "laneSet"):
                continue
            for lane in lane_set:
                if not _is_bpmn_element(lane, "lane"):
                    continue
                lane_id = _optional_id(lane)
                for flow_node_ref in lane:
                    if not _is_bpmn_element(flow_node_ref, "flowNodeRef"):
                        continue
                    node_ref = (flow_node_ref.text or "").strip()
                    if not node_ref:
                        self._add(
                            "INVALID_ATTRIBUTE_VALUE",
                            "泳道 flowNodeRef 不得为空",
                            element_id=lane_id,
                            element_type="lane",
                            property="flowNodeRef",
                        )
                    elif node_ref not in node_types:
                        self._add(
                            "REFERENCE_NOT_FOUND",
                            f"泳道引用的节点不存在：{node_ref}",
                            element_id=lane_id,
                            element_type="lane",
                            property="flowNodeRef",
                        )

    def _validate_node(
        self,
        element: ET.Element,
        local: str,
        node_id: str,
        node_types: ConcurrentStableDict[str, str],
        schema: VariableSchema,
    ) -> None:
        """校验单个流节点（属性、事件、服务 / 脚本、调用活动、边界与循环）。

        Args:
            element: 节点元素。
            local: 节点类型。
            node_id: 节点标识。
            node_types: 当前作用域节点类型映射。
            schema: 所属流程变量 schema。
        """
        if local == "userTask":
            self._validate_user_task(element, node_id, local)
        elif local == "serviceTask":
            self._validate_service_task(element, node_id, local)
        elif local == "scriptTask":
            self._validate_script_task(element, node_id, local, schema)
        elif local == "boundaryEvent":
            attached_type = self._validate_boundary(element, node_id, local, node_types)
            self._validate_events(element, local, node_id, attached_type=attached_type, schema=schema)
        elif local in EVENT_DEFINITION_BY_ELEMENT or local in ("sendTask", "receiveTask"):
            self._validate_events(element, local, node_id, attached_type=None, schema=schema)
        elif local == _CALL_ACTIVITY_ELEMENT:
            self._validate_call_activity_ref(element, node_id, local)
        self._validate_loops(element, local, node_id, schema)

    def _validate_user_task(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验用户任务必填与可选平台属性（决策 4）。

        Args:
            element: userTask 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw_name = element.attrib.get("name")
        name = raw_name.strip() if raw_name is not None else ""
        if not name:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "用户任务缺少必填属性：name",
                element_id=node_id,
                element_type=local,
                property="name",
            )
        elif len(name) > MAX_NAME_LENGTH:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                f"用户任务 name 超过 {MAX_NAME_LENGTH} 字符",
                element_id=node_id,
                element_type=local,
                property="name",
            )
        self._validate_required_bms_enum(element, "assigneeSource", _ASSIGNEE_SOURCES, node_id, local)
        self._validate_assignee_value(element, node_id, local)
        self._validate_required_bms_enum(element, "multiRule", _MULTI_RULES, node_id, local)
        self._validate_i18n_name(element, node_id, local)
        self._validate_timeout(element, node_id, local)
        self._validate_notify(element, node_id, local)
        self._validate_form_fields(element, node_id, local)

    @staticmethod
    def _bms_attr(element: ET.Element, name: str) -> str | None:
        """取 bms 命名空间扩展属性原文。

        Args:
            element: XML 元素。
            name: 属性本地名。

        Returns:
            str | None: 属性原文或 None。
        """
        return element.attrib.get(f"{{{BMS_NAMESPACE}}}{name}")

    def _validate_required_bms_enum(
        self,
        element: ET.Element,
        attr_name: str,
        allowed: ConcurrentStableSet[str],
        node_id: str,
        local: str,
    ) -> None:
        """校验必填 bms 枚举属性。

        Args:
            element: 元素。
            attr_name: bms 属性本地名。
            allowed: 允许值集合。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw = self._bms_attr(element, attr_name)
        if raw is None or not raw.strip():
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                f"用户任务缺少必填属性：{attr_name}",
                element_id=node_id,
                element_type=local,
                property=f"bms:{attr_name}",
            )
            return
        if raw.strip() not in allowed:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                f"用户任务属性 {attr_name} 取值非法：{raw.strip()}",
                element_id=node_id,
                element_type=local,
                property=f"bms:{attr_name}",
            )

    def _validate_assignee_value(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验审批人取值必填、长度与控制字符。

        Args:
            element: 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw = self._bms_attr(element, "assigneeValue")
        if raw is None or not raw.strip():
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "用户任务缺少必填属性：assigneeValue",
                element_id=node_id,
                element_type=local,
                property="bms:assigneeValue",
            )
            return
        value = raw.strip()
        if len(value) > 255:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "审批人取值超过 255 字符",
                element_id=node_id,
                element_type=local,
                property="bms:assigneeValue",
            )
            return
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "审批人取值包含控制字符",
                element_id=node_id,
                element_type=local,
                property="bms:assigneeValue",
            )

    def _parse_json_object(
        self,
        raw: str,
        *,
        element: ET.Element,
        element_id: str,
        element_type: str,
        property_name: str,
        code: str = "INVALID_ATTRIBUTE_VALUE",
    ) -> ConcurrentStableDict[str, object] | None:
        """解析并校验结构化 JSON 对象属性。

        Args:
            raw: 属性原文。
            element: 元素（默认定位）。
            element_id: 元素标识。
            element_type: 元素类型。
            property_name: 出错属性名。
            code: 解析 / 非对象错误码。

        Returns:
            ConcurrentStableDict[str, object] | None: 解析成功返回映射，否则记录错误并返回 None。
        """
        del element
        if len(raw) > 2000:
            self._add(
                code,
                f"属性 {property_name} 超过 2000 字符",
                element_id=element_id,
                element_type=element_type,
                property=property_name,
            )
            return None
        try:
            parsed = json.loads(raw)
        except ValueError:
            self._add(
                code,
                f"属性 {property_name} 不是合法 JSON",
                element_id=element_id,
                element_type=element_type,
                property=property_name,
            )
            return None
        if not isinstance(parsed, dict):
            self._add(
                code,
                f"属性 {property_name} 必须为 JSON 对象",
                element_id=element_id,
                element_type=element_type,
                property=property_name,
            )
            return None
        result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, value in cast("dict[Any, Any]", parsed).items():
            result.set(str(key), value)
        return result

    def _validate_i18n_name(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验节点多语言名称 JSON 对象。

        Args:
            element: 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw = self._bms_attr(element, "nameI18n")
        if raw is None:
            return
        parsed = self._parse_json_object(
            raw,
            element=element,
            element_id=node_id,
            element_type=local,
            property_name="bms:nameI18n",
        )
        if parsed is None:
            return
        invalid = False
        for locale_key, value in parsed.items():
            if _LOCALE_RE.fullmatch(locale_key) is None:
                invalid = True
                break
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_NAME_LENGTH:
                invalid = True
                break
        if invalid:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "节点名称多语言须为 locale → 非空文本（≤128）对象",
                element_id=node_id,
                element_type=local,
                property="bms:nameI18n",
            )

    def _validate_timeout(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验超时数值与单位成对配置。

        Args:
            element: 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        value_raw = self._bms_attr(element, "timeoutValue")
        unit_raw = self._bms_attr(element, "timeoutUnit")
        if value_raw is None and unit_raw is None:
            return
        if value_raw is None or unit_raw is None:
            missing_property = "bms:timeoutValue" if value_raw is None else "bms:timeoutUnit"
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "超时数值与超时单位须成对配置",
                element_id=node_id,
                element_type=local,
                property=missing_property,
            )
            return
        value_text = value_raw.strip()
        if _INTEGER_RE.fullmatch(value_text) is None:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "超时数值须为正整数",
                element_id=node_id,
                element_type=local,
                property="bms:timeoutValue",
            )
            return
        timeout_value = int(value_text)
        if timeout_value < 1 or timeout_value > 100000:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "超时数值须在 1~100000 范围内",
                element_id=node_id,
                element_type=local,
                property="bms:timeoutValue",
            )
            return
        if unit_raw.strip() not in ("day", "hour"):
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "超时单位仅支持 day / hour",
                element_id=node_id,
                element_type=local,
                property="bms:timeoutUnit",
            )

    def _validate_notify(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验通知开关布尔字面量。

        Args:
            element: 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw = self._bms_attr(element, "notify")
        if raw is not None and raw.strip() not in ("true", "false"):
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "通知开关仅支持 true / false",
                element_id=node_id,
                element_type=local,
                property="bms:notify",
            )

    def _validate_form_fields(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验表单字段范围 JSON 对象。

        Args:
            element: 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw = self._bms_attr(element, "formFields")
        if raw is None:
            return
        parsed = self._parse_json_object(
            raw,
            element=element,
            element_id=node_id,
            element_type=local,
            property_name="bms:formFields",
        )
        if parsed is None:
            return
        invalid = False
        for field_key, access in parsed.items():
            if _FIELD_KEY_RE.fullmatch(field_key) is None:
                invalid = True
                break
            if not isinstance(access, str) or access not in _FORM_FIELD_ACCESS:
                invalid = True
                break
        if invalid:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "表单字段范围须为字段键 → visible / readonly / editable 对象",
                element_id=node_id,
                element_type=local,
                property="bms:formFields",
            )

    def _validate_service_task(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验服务任务处理器键登记、入参映射与出参映射契约。

        Args:
            element: serviceTask 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        raw_key = self._bms_attr(element, "handlerKey")
        descriptor: ServiceTaskHandlerDescriptor | None = None
        registered = False
        if raw_key is None or not raw_key.strip():
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "服务任务缺少必填属性：handlerKey",
                element_id=node_id,
                element_type=local,
                property="bms:handlerKey",
            )
        else:
            handler_key = raw_key.strip()
            if len(handler_key) > MAX_NAME_LENGTH:
                self._add(
                    "INVALID_ATTRIBUTE_VALUE",
                    f"服务任务 handlerKey 超过 {MAX_NAME_LENGTH} 字符",
                    element_id=node_id,
                    element_type=local,
                    property="bms:handlerKey",
                )
            elif handler_key not in self._handler_catalog.registered_handler_keys():
                self._add(
                    "SERVICE_HANDLER_UNREGISTERED",
                    f"服务任务处理器未登记：{handler_key}",
                    element_id=node_id,
                    element_type=local,
                    property="bms:handlerKey",
                )
            else:
                registered = True
                descriptor = self._handler_catalog.get_handler(handler_key)
        raw_mapping = self._bms_attr(element, "inputMapping")
        if raw_mapping is not None:
            parsed = self._parse_json_object(
                raw_mapping,
                element=element,
                element_id=node_id,
                element_type=local,
                property_name="bms:inputMapping",
                code="SERVICE_HANDLER_INVALID",
            )
            if parsed is not None:
                if descriptor is not None:
                    for message in validate_input_mapping_object(descriptor, parsed):
                        self._add(
                            "SERVICE_HANDLER_INVALID",
                            message,
                            element_id=node_id,
                            element_type=local,
                            property="bms:inputMapping",
                        )
                elif any(_INPUT_KEY_RE.fullmatch(key) is None for key in parsed):
                    self._add(
                        "SERVICE_HANDLER_INVALID",
                        "服务任务入参映射键名不合法",
                        element_id=node_id,
                        element_type=local,
                        property="bms:inputMapping",
                    )
        elif registered and descriptor is not None:
            for message in validate_input_mapping_object(descriptor, ConcurrentStableDict()):
                self._add(
                    "SERVICE_HANDLER_INVALID",
                    message,
                    element_id=node_id,
                    element_type=local,
                    property="bms:inputMapping",
                )
        raw_output_mapping = self._bms_attr(element, "outputMapping")
        if raw_output_mapping is not None:
            parsed_output = self._parse_json_object(
                raw_output_mapping,
                element=element,
                element_id=node_id,
                element_type=local,
                property_name="bms:outputMapping",
                code="SERVICE_HANDLER_INVALID",
            )
            if parsed_output is not None:
                for message in validate_output_mapping_object(descriptor, parsed_output):
                    self._add(
                        "SERVICE_HANDLER_INVALID",
                        message,
                        element_id=node_id,
                        element_type=local,
                        property="bms:outputMapping",
                    )

    def _validate_script_task(
        self,
        element: ET.Element,
        node_id: str,
        local: str,
        schema: VariableSchema,
    ) -> None:
        """校验脚本任务受控安全表达式（统一表达式引擎）。

        Args:
            element: scriptTask 元素。
            node_id: 节点标识。
            local: 元素类型。
            schema: 所属流程变量 schema。
        """
        script_format = element.attrib.get("scriptFormat")
        if script_format is not None and script_format.strip() != SCRIPT_FORMAT_CONTROLLED:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                f"脚本格式仅支持 {SCRIPT_FORMAT_CONTROLLED}",
                element_id=node_id,
                element_type=local,
                property="scriptFormat",
            )
        scripts = [child for child in element if _is_bpmn_element(child, "script")]
        if len(scripts) == 0:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "脚本任务缺少必填 script 正文",
                element_id=node_id,
                element_type=local,
                property="script",
            )
            return
        if len(scripts) > 1:
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "脚本任务只允许一个 script 正文",
                element_id=node_id,
                element_type=local,
                property="script",
            )
            return
        text = scripts[0].text
        if text is None or not text.strip():
            self._add(
                "INVALID_ATTRIBUTE_VALUE",
                "脚本任务 script 正文不得为空",
                element_id=node_id,
                element_type=local,
                property="script",
            )
            return
        violations = self._expression_engine.validate_script(text, schema)
        if len(violations) > 0:
            first = violations.to_list()[0]
            self._add(
                "SCRIPT_UNSAFE",
                f"脚本任务受控安全表达式校验失败：{first.message}",
                element_id=node_id,
                element_type=local,
                property="script",
            )

    def _validate_boundary(
        self,
        element: ET.Element,
        node_id: str,
        local: str,
        node_types: ConcurrentStableDict[str, str],
    ) -> str | None:
        """校验边界事件挂载引用与 cancelActivity，返回被挂载节点类型。

        Args:
            element: boundaryEvent 元素。
            node_id: 节点标识。
            local: 元素类型。
            node_types: 当前作用域节点类型映射。

        Returns:
            str | None: 被挂载节点类型（可空）。
        """
        attached = _optional_attr(element, "attachedToRef")
        attached_type: str | None = None
        if attached is None:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "边界事件缺少必填属性：attachedToRef",
                element_id=node_id,
                element_type=local,
                property="attachedToRef",
            )
        else:
            attached_type = node_types.get(attached)
            if attached_type is None:
                self._add(
                    "REFERENCE_NOT_FOUND",
                    f"边界事件挂载的节点不存在：{attached}",
                    element_id=node_id,
                    element_type=local,
                    property="attachedToRef",
                )
            elif attached_type not in ACTIVITY_ELEMENTS:
                self._add(
                    "INVALID_ATTRIBUTE_VALUE",
                    "边界事件必须挂载在活动节点上",
                    element_id=node_id,
                    element_type=local,
                    property="attachedToRef",
                )
        cancel_activity = element.attrib.get("cancelActivity")
        if cancel_activity is not None:
            self._validate_bool_attr(cancel_activity, "cancelActivity", node_id, local)
        return attached_type

    def _validate_events(
        self,
        element: ET.Element,
        local: str,
        node_id: str,
        *,
        attached_type: str | None,
        schema: VariableSchema,
    ) -> None:
        """校验事件定义白名单、配置完整性与引用完整性。

        Args:
            element: 事件 / 发送 / 接收任务元素。
            local: 元素类型。
            node_id: 节点标识。
            attached_type: 边界事件挂载节点类型（仅边界事件使用）。
            schema: 所属流程变量 schema。
        """
        if local in ("sendTask", "receiveTask"):
            self._validate_message_task(element, local, node_id, schema)
            return
        allowed_definitions = EVENT_DEFINITION_BY_ELEMENT[local]
        definition_children = 0
        for child in element:
            namespace, definition_local = _split_tag(child.tag)
            if namespace != BPMN_NAMESPACE or not definition_local.endswith("EventDefinition"):
                continue
            definition_children += 1
            if definition_local not in SUPPORTED_EVENT_DEFINITIONS:
                continue
            if definition_local not in allowed_definitions:
                self._add(
                    "EVENT_CONFIG_INVALID",
                    f"事件类型 {local} 不支持事件定义：{definition_local}",
                    element_id=node_id,
                    element_type=local,
                )
            else:
                if (
                    definition_local == "cancelEventDefinition"
                    and local == "boundaryEvent"
                    and attached_type != "transaction"
                ):
                    self._add(
                        "EVENT_CONFIG_INVALID",
                        "取消边界事件仅允许挂在事务子流程",
                        element_id=node_id,
                        element_type=local,
                        property="cancelEventDefinition",
                    )
                self._validate_event_definition(child, definition_local, node_id, local, schema)
        if local in _EVENT_CANCELLABLE_LOCALS and definition_children == 0:
            self._add(
                "EVENT_CONFIG_INVALID",
                f"{local} 缺少受支持的事件定义",
                element_id=node_id,
                element_type=local,
            )

    def _validate_message_task(
        self,
        element: ET.Element,
        local: str,
        node_id: str,
        schema: VariableSchema,
    ) -> None:
        """校验 sendTask / receiveTask 的消息引用或事件定义。

        Args:
            element: sendTask / receiveTask 元素。
            local: 元素类型。
            node_id: 节点标识。
            schema: 所属流程变量 schema。
        """
        message_ref = _optional_attr(element, "messageRef")
        if message_ref is not None:
            self._validate_declaration_ref("message", message_ref, node_id, local, "messageRef")
        for child in element:
            namespace, definition_local = _split_tag(child.tag)
            if namespace != BPMN_NAMESPACE or not definition_local.endswith("EventDefinition"):
                continue
            if definition_local != "messageEventDefinition":
                self._add(
                    "EVENT_CONFIG_INVALID",
                    f"{local} 仅支持 messageEventDefinition",
                    element_id=node_id,
                    element_type=local,
                )
            else:
                self._validate_event_definition(child, definition_local, node_id, local, schema)

    def _validate_declaration_ref(
        self,
        kind: str,
        ref_id: str,
        element_id: str,
        element_type: str,
        property_name: str,
    ) -> None:
        """校验顶层声明引用存在。

        Args:
            kind: 声明类型。
            ref_id: 引用标识。
            element_id: 引用方元素标识。
            element_type: 引用方元素类型。
            property_name: 引用属性名。
        """
        if ref_id not in self._declarations[kind]:
            self._add(
                "REFERENCE_NOT_FOUND",
                f"引用的 {kind} 声明不存在：{ref_id}",
                element_id=element_id,
                element_type=element_type,
                property=property_name,
            )

    def _validate_event_definition(
        self,
        definition: ET.Element,
        definition_local: str,
        event_id: str,
        event_local: str,
        schema: VariableSchema,
    ) -> None:
        """校验单个受支持事件定义的引用 / 定时 / 条件配置。

        Args:
            definition: 事件定义元素。
            definition_local: 事件定义元素类型。
            event_id: 所属事件节点标识。
            event_local: 所属事件节点类型。
            schema: 所属流程变量 schema。
        """
        if definition_local in EVENT_DEFINITION_REF_ATTRS:
            ref_attr = EVENT_DEFINITION_REF_ATTRS[definition_local]
            ref_id = _optional_attr(definition, ref_attr)
            if ref_id is None:
                self._add(
                    "MISSING_REQUIRED_ATTRIBUTE",
                    f"事件定义缺少必填属性：{ref_attr}",
                    element_id=event_id,
                    element_type=event_local,
                    property=ref_attr,
                )
            else:
                kind = definition_local.removesuffix("EventDefinition").lower()
                self._validate_declaration_ref(kind, ref_id, event_id, event_local, ref_attr)
        elif definition_local == "timerEventDefinition":
            timer_children = [
                child
                for child in definition
                if any(
                    _is_bpmn_element(child, timer_local) for timer_local in ("timeDate", "timeDuration", "timeCycle")
                )
            ]
            if len(timer_children) != 1:
                self._add(
                    "EVENT_CONFIG_INVALID",
                    "定时事件定义须恰选 timeDate / timeDuration / timeCycle 之一",
                    element_id=event_id,
                    element_type=event_local,
                    property="timerEventDefinition",
                )
            else:
                timer_text = timer_children[0].text
                if timer_text is None or not timer_text.strip():
                    self._add(
                        "EVENT_CONFIG_INVALID",
                        "定时表达式不得为空",
                        element_id=event_id,
                        element_type=event_local,
                        property="timerEventDefinition",
                    )
        elif definition_local == "conditionalEventDefinition":
            condition_children = [child for child in definition if _is_bpmn_element(child, "condition")]
            if (
                len(condition_children) != 1
                or condition_children[0].text is None
                or not condition_children[0].text.strip()
            ):
                self._add(
                    "EVENT_CONFIG_INVALID",
                    "条件事件定义须包含一个非空 condition",
                    element_id=event_id,
                    element_type=event_local,
                    property="condition",
                )
            else:
                self._add_expression_issue(
                    self._expression_engine.validate_condition(condition_children[0].text, schema),
                    element_id=event_id,
                    element_type=event_local,
                    property_name="condition",
                )

    def _validate_call_activity_ref(self, element: ET.Element, node_id: str, local: str) -> None:
        """校验调用活动 calledElement 必须指向同文档可执行流程。

        Args:
            element: callActivity 元素。
            node_id: 节点标识。
            local: 元素类型。
        """
        called = _optional_attr(element, "calledElement")
        if called is None:
            self._add(
                "MISSING_REQUIRED_ATTRIBUTE",
                "调用活动缺少必填属性：calledElement",
                element_id=node_id,
                element_type=local,
                property="calledElement",
            )
        elif called not in self._executable_process_ids:
            self._add(
                "REFERENCE_NOT_FOUND",
                f"调用的流程不存在或不可执行：{called}",
                element_id=node_id,
                element_type=local,
                property="calledElement",
            )

    def _validate_call_cycles(self, processes: ConcurrentStableList[ET.Element]) -> None:
        """校验同一文档内调用活动不存在自调用或间接循环调用。

        Args:
            processes: process 元素列表。
        """
        call_targets: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
        for process in processes:
            process_id = _optional_id(process)
            if process_id is None:
                continue
            for node in process.iter():
                if not _is_bpmn_element(node, _CALL_ACTIVITY_ELEMENT):
                    continue
                called = _optional_attr(node, "calledElement")
                if called is None:
                    continue
                targets = call_targets.get(process_id)
                if targets is None:
                    created: ConcurrentStableList[str] = ConcurrentStableList()
                    call_targets.set(process_id, created)
                    targets = created
                targets.add(called)
        for process in processes:
            process_id = _optional_id(process)
            if process_id is None:
                continue
            for node in process.iter():
                if not _is_bpmn_element(node, _CALL_ACTIVITY_ELEMENT):
                    continue
                called = _optional_attr(node, "calledElement")
                if called is None or called not in self._executable_process_ids:
                    continue
                reachable = self._reachable(ConcurrentStableList((called,)), call_targets)
                if process_id in reachable:
                    self._add(
                        "SUBPROCESS_CONFIG_INVALID",
                        f"调用活动不可形成循环调用：{process_id} → {called}",
                        element=node,
                        property="calledElement",
                    )

    def _validate_loops(self, element: ET.Element, local: str, node_id: str, schema: VariableSchema) -> None:
        """校验标准循环 / 多实例特征配置完整性。

        Args:
            element: 流节点元素。
            local: 节点类型。
            node_id: 节点标识。
            schema: 所属流程变量 schema。
        """
        loop_children = [
            child
            for child in element
            if _is_bpmn_element(child, "standardLoopCharacteristics")
            or _is_bpmn_element(child, "multiInstanceLoopCharacteristics")
        ]
        if len(loop_children) == 0:
            return
        if len(loop_children) > 1:
            self._add(
                "LOOP_CONFIG_INVALID",
                "同一节点不支持同时配置多个循环 / 多实例特征",
                element_id=node_id,
                element_type=local,
                property="standardLoopCharacteristics",
            )
            return
        loop_element = loop_children[0]
        loop_local = _split_tag(loop_element.tag)[1]
        if loop_local == "standardLoopCharacteristics":
            self._validate_standard_loop(loop_element, node_id, local, schema)
        else:
            self._validate_multi_instance_loop(loop_element, node_id, local, schema)

    def _validate_standard_loop(self, loop: ET.Element, node_id: str, local: str, schema: VariableSchema) -> None:
        """校验标准循环 loopMaximum / loopCondition / testBefore。

        Args:
            loop: standardLoopCharacteristics 元素。
            node_id: 节点标识。
            local: 节点类型。
            schema: 所属流程变量 schema。
        """
        has_maximum = False
        loop_max_raw = loop.attrib.get("loopMaximum")
        if loop_max_raw is not None:
            max_text = loop_max_raw.strip()
            if not max_text:
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "标准循环 loopMaximum 不得为空",
                    element_id=node_id,
                    element_type=local,
                    property="loopMaximum",
                )
            elif _INTEGER_RE.fullmatch(max_text) is not None and int(max_text) < 1:
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "标准循环 loopMaximum 须为正整数",
                    element_id=node_id,
                    element_type=local,
                    property="loopMaximum",
                )
            else:
                has_maximum = True
                if _INTEGER_RE.fullmatch(max_text) is None:
                    self._add_expression_issue(
                        self._expression_engine.validate_numeric(max_text, schema),
                        element_id=node_id,
                        element_type=local,
                        property_name="loopMaximum",
                    )
        loop_conditions = [child for child in loop if _is_bpmn_element(child, "loopCondition")]
        has_condition = False
        if len(loop_conditions) > 1:
            self._add(
                "LOOP_CONFIG_INVALID",
                "标准循环只允许一个 loopCondition",
                element_id=node_id,
                element_type=local,
                property="loopCondition",
            )
            return
        if len(loop_conditions) == 1:
            condition_text = loop_conditions[0].text
            if condition_text is None or not condition_text.strip():
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "标准循环 loopCondition 不得为空",
                    element_id=node_id,
                    element_type=local,
                    property="loopCondition",
                )
            else:
                has_condition = True
                self._add_expression_issue(
                    self._expression_engine.validate_condition(condition_text, schema),
                    element_id=node_id,
                    element_type=local,
                    property_name="loopCondition",
                )
        test_before = loop.attrib.get("testBefore")
        if test_before is not None:
            self._validate_bool_attr(test_before, "testBefore", node_id, local)
        if not has_maximum and not has_condition:
            self._add(
                "LOOP_CONFIG_INVALID",
                "标准循环须指定 loopMaximum 或 loopCondition",
                element_id=node_id,
                element_type=local,
                property="standardLoopCharacteristics",
            )

    def _validate_multi_instance_loop(self, loop: ET.Element, node_id: str, local: str, schema: VariableSchema) -> None:
        """校验多实例 loopCardinality / loopDataInputRef / completionCondition。

        Args:
            loop: multiInstanceLoopCharacteristics 元素。
            node_id: 节点标识。
            local: 节点类型。
            schema: 所属流程变量 schema。
        """
        sequential = loop.attrib.get("isSequential")
        if sequential is not None:
            self._validate_bool_attr(sequential, "isSequential", node_id, local)
        cardinalities = [child for child in loop if _is_bpmn_element(child, "loopCardinality")]
        data_inputs = [child for child in loop if _is_bpmn_element(child, "loopDataInputRef")]
        if len(cardinalities) + len(data_inputs) != 1:
            self._add(
                "LOOP_CONFIG_INVALID",
                "多实例须在 loopCardinality 与 loopDataInputRef 中恰选一个",
                element_id=node_id,
                element_type=local,
                property="multiInstanceLoopCharacteristics",
            )
        elif len(cardinalities) == 1:
            cardinality_text = cardinalities[0].text
            if cardinality_text is None or not cardinality_text.strip():
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "多实例 loopCardinality 不得为空",
                    element_id=node_id,
                    element_type=local,
                    property="loopCardinality",
                )
            else:
                stripped = cardinality_text.strip()
                if _INTEGER_RE.fullmatch(stripped) is not None and int(stripped) < 1:
                    self._add(
                        "LOOP_CONFIG_INVALID",
                        "多实例 loopCardinality 字面量须为正整数",
                        element_id=node_id,
                        element_type=local,
                        property="loopCardinality",
                    )
                elif _INTEGER_RE.fullmatch(stripped) is None:
                    self._add_expression_issue(
                        self._expression_engine.validate_numeric(cardinality_text, schema),
                        element_id=node_id,
                        element_type=local,
                        property_name="loopCardinality",
                    )
        else:
            data_input_text = data_inputs[0].text
            if data_input_text is None or not data_input_text.strip():
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "多实例 loopDataInputRef 不得为空",
                    element_id=node_id,
                    element_type=local,
                    property="loopDataInputRef",
                )
            else:
                referenced = schema.resolve(data_input_text.strip())
                if referenced is None:
                    self._add(
                        "EXPRESSION_UNKNOWN_VARIABLE",
                        f"表达式引用了未声明的变量：{data_input_text.strip()}",
                        element_id=node_id,
                        element_type=local,
                        property="loopDataInputRef",
                    )
                elif referenced.kind not in (TYPE_LIST, TYPE_ANY):
                    self._add(
                        "EXPRESSION_TYPE_MISMATCH",
                        f"循环数据输入引用类型须为 list，实际为 {referenced.kind}",
                        element_id=node_id,
                        element_type=local,
                        property="loopDataInputRef",
                    )
        completion_conditions = [child for child in loop if _is_bpmn_element(child, "completionCondition")]
        if len(completion_conditions) > 1:
            self._add(
                "LOOP_CONFIG_INVALID",
                "多实例只允许一个 completionCondition",
                element_id=node_id,
                element_type=local,
                property="completionCondition",
            )
        elif len(completion_conditions) == 1:
            completion_text = completion_conditions[0].text
            if completion_text is None or not completion_text.strip():
                self._add(
                    "LOOP_CONFIG_INVALID",
                    "多实例 completionCondition 不得为空",
                    element_id=node_id,
                    element_type=local,
                    property="completionCondition",
                )
            else:
                self._add_expression_issue(
                    self._expression_engine.validate_condition(completion_text, schema),
                    element_id=node_id,
                    element_type=local,
                    property_name="completionCondition",
                )

    def _validate_flows(
        self,
        scope_element: ET.Element,
        *,
        scope_local: str,
        scope_id: str | None,
        executable: bool,
        node_types: ConcurrentStableDict[str, str],
        node_elements: ConcurrentStableDict[str, ET.Element],
        flows: ConcurrentStableList[ET.Element],
        schema: VariableSchema,
    ) -> None:
        """校验顺序流引用、条件 / 默认流、连通性与事件网关出线。

        Args:
            scope_element: 作用域元素。
            scope_local: 作用域类型。
            scope_id: 作用域标识。
            executable: 是否按可执行流程校验起止与可达性。
            node_types: 节点类型映射。
            node_elements: 节点元素映射。
            flows: 顺序流元素列表。
            schema: 所属流程变量 schema。
        """
        del scope_element
        if scope_local == _ADHOC_ELEMENT:
            return
        incoming_counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        outgoing_counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        outgoing_targets: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
        incoming_sources: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
        flow_by_id: ConcurrentStableDict[str, ET.Element] = ConcurrentStableDict()
        for flow in flows:
            flow_id = _optional_id(flow)
            if flow_id is None:
                self._add(
                    "MISSING_REQUIRED_ATTRIBUTE",
                    "sequenceFlow 缺少必填属性：id",
                    element_id=None,
                    element_type="sequenceFlow",
                    property="id",
                )
            else:
                flow_by_id.set(flow_id, flow)
            source_ref = _optional_attr(flow, "sourceRef")
            target_ref = _optional_attr(flow, "targetRef")
            source_valid = False
            if source_ref is None:
                self._add(
                    "MISSING_REQUIRED_ATTRIBUTE",
                    "sequenceFlow 缺少必填属性：sourceRef",
                    element_id=flow_id,
                    element_type="sequenceFlow",
                    property="sourceRef",
                )
            elif source_ref not in node_types:
                self._add(
                    "REFERENCE_NOT_FOUND",
                    f"顺序流起点不存在：{source_ref}",
                    element_id=flow_id,
                    element_type="sequenceFlow",
                    property="sourceRef",
                )
            else:
                source_valid = True
                outgoing_counts.set(source_ref, outgoing_counts.get(source_ref, 0) + 1)
            target_valid = False
            if target_ref is None:
                self._add(
                    "MISSING_REQUIRED_ATTRIBUTE",
                    "sequenceFlow 缺少必填属性：targetRef",
                    element_id=flow_id,
                    element_type="sequenceFlow",
                    property="targetRef",
                )
            elif target_ref not in node_types:
                self._add(
                    "REFERENCE_NOT_FOUND",
                    f"顺序流终点不存在：{target_ref}",
                    element_id=flow_id,
                    element_type="sequenceFlow",
                    property="targetRef",
                )
            else:
                target_valid = True
                incoming_counts.set(target_ref, incoming_counts.get(target_ref, 0) + 1)
            if source_valid and target_valid and source_ref is not None and target_ref is not None:
                self._append_map_list(outgoing_targets, source_ref, target_ref)
                self._append_map_list(incoming_sources, target_ref, source_ref)
            condition_children = [child for child in flow if _is_bpmn_element(child, "conditionExpression")]
            if len(condition_children) > 1:
                self._add(
                    "CONDITION_NOT_ALLOWED",
                    "顺序流至多允许一个条件表达式",
                    element_id=flow_id,
                    element_type="sequenceFlow",
                    property="conditionExpression",
                )
            elif len(condition_children) == 1:
                condition_text = condition_children[0].text
                if condition_text is None or not condition_text.strip():
                    self._add(
                        "CONDITION_REQUIRED",
                        "条件表达式不得为空",
                        element_id=flow_id,
                        element_type="sequenceFlow",
                        property="conditionExpression",
                    )
                else:
                    source_type = node_types.get(source_ref) if source_ref is not None else None
                    if source_type not in CONDITION_SOURCE_ELEMENTS:
                        self._add(
                            "CONDITION_NOT_ALLOWED",
                            "条件表达式仅允许出现在排他 / 包容网关的出线",
                            element_id=flow_id,
                            element_type="sequenceFlow",
                            property="conditionExpression",
                        )
                    else:
                        self._add_expression_issue(
                            self._expression_engine.validate_condition(condition_text, schema),
                            element_id=flow_id,
                            element_type="sequenceFlow",
                            property_name="conditionExpression",
                        )
        self._validate_gateway_conditions(node_types, node_elements, flows, flow_by_id)
        self._validate_event_based_gateways(node_types, flows)
        self._validate_graph_degrees(node_types, incoming_counts, outgoing_counts)
        self._validate_reachability(
            scope_local,
            scope_id,
            executable,
            node_types,
            node_elements,
            outgoing_targets,
            incoming_sources,
        )

    @staticmethod
    def _append_map_list(
        mapping: ConcurrentStableDict[str, ConcurrentStableList[str]],
        key: str,
        value: str,
    ) -> None:
        """向映射的列表值追加元素（惰性创建列表）。

        Args:
            mapping: 目标映射。
            key: 键。
            value: 追加值。
        """
        targets = mapping.get(key)
        if targets is None:
            created: ConcurrentStableList[str] = ConcurrentStableList()
            mapping.set(key, created)
            targets = created
        targets.add(value)

    def _validate_gateway_conditions(
        self,
        node_types: ConcurrentStableDict[str, str],
        node_elements: ConcurrentStableDict[str, ET.Element],
        flows: ConcurrentStableList[ET.Element],
        flow_by_id: ConcurrentStableDict[str, ET.Element],
    ) -> None:
        """校验排他 / 包容网关默认流与非默认出线条件。

        Args:
            node_types: 节点类型映射。
            node_elements: 节点元素映射。
            flows: 顺序流列表。
            flow_by_id: 顺序流 id → 元素映射。
        """
        for node_id, node_type in node_types.items():
            if node_type not in CONDITION_SOURCE_ELEMENTS:
                continue
            node_element = node_elements[node_id]
            default_raw = node_element.attrib.get("default")
            default_id: str | None = None
            if default_raw is not None:
                default_id = default_raw.strip()
                if not default_id:
                    self._add(
                        "DEFAULT_FLOW_INVALID",
                        "默认流标识不得为空",
                        element_id=node_id,
                        element_type=node_type,
                        property="default",
                    )
                else:
                    default_flow = flow_by_id.get(default_id)
                    if default_flow is None or _optional_attr(default_flow, "sourceRef") != node_id:
                        self._add(
                            "DEFAULT_FLOW_INVALID",
                            f"默认流必须指向本网关的出线：{default_id}",
                            element_id=node_id,
                            element_type=node_type,
                            property="default",
                        )
                    else:
                        default_conditions = [
                            child for child in default_flow if _is_bpmn_element(child, "conditionExpression")
                        ]
                        if len(default_conditions) > 0:
                            self._add(
                                "DEFAULT_FLOW_INVALID",
                                "默认流不得携带条件表达式",
                                element_id=node_id,
                                element_type=node_type,
                                property="default",
                            )
            outgoing_flows = [flow for flow in flows if _optional_attr(flow, "sourceRef") == node_id]
            implicit_single_default = len(outgoing_flows) == 1 and default_id is None
            for flow in outgoing_flows:
                flow_id = _optional_id(flow)
                if default_id is not None and flow_id == default_id:
                    continue
                if implicit_single_default:
                    continue
                flow_conditions = [child for child in flow if _is_bpmn_element(child, "conditionExpression")]
                if len(flow_conditions) == 0:
                    self._add(
                        "CONDITION_REQUIRED",
                        "非默认出线必须配置条件表达式",
                        element_id=flow_id,
                        element_type="sequenceFlow",
                        property="conditionExpression",
                    )

    def _validate_event_based_gateways(
        self,
        node_types: ConcurrentStableDict[str, str],
        flows: ConcurrentStableList[ET.Element],
    ) -> None:
        """校验事件网关出线目标必须为中间捕获事件。

        Args:
            node_types: 节点类型映射。
            flows: 顺序流列表。
        """
        for node_id, node_type in node_types.items():
            if node_type != "eventBasedGateway":
                continue
            for flow in flows:
                if _optional_attr(flow, "sourceRef") != node_id:
                    continue
                target_ref = _optional_attr(flow, "targetRef")
                target_type = node_types.get(target_ref) if target_ref is not None else None
                if target_type != "intermediateCatchEvent":
                    self._add(
                        "EVENT_CONFIG_INVALID",
                        "事件网关出线目标必须为中间捕获事件",
                        element_id=node_id,
                        element_type=node_type,
                        property="sequenceFlow",
                    )

    def _validate_graph_degrees(
        self,
        node_types: ConcurrentStableDict[str, str],
        incoming_counts: ConcurrentStableDict[str, int],
        outgoing_counts: ConcurrentStableDict[str, int],
    ) -> None:
        """校验节点入线 / 出线约束与孤立节点。

        Args:
            node_types: 节点类型映射。
            incoming_counts: 入线计数。
            outgoing_counts: 出线计数。
        """
        for node_id, node_type in node_types.items():
            incoming_count = incoming_counts.get(node_id, 0)
            outgoing_count = outgoing_counts.get(node_id, 0)
            if node_type in ("boundaryEvent", "startEvent") and incoming_count > 0:
                self._add(
                    "INVALID_CONNECTION",
                    f"{node_type} 不允许有入线",
                    element_id=node_id,
                    element_type=node_type,
                )
            if node_type not in GATEWAY_ELEMENTS and node_type not in ("startEvent", "endEvent") and outgoing_count > 1:
                self._add(
                    "UNSUPPORTED_MULTIPLE_OUTGOING",
                    "非网关 / 开始事件节点不支持多条出线",
                    element_id=node_id,
                    element_type=node_type,
                )
            if node_type == "endEvent" and outgoing_count > 0:
                self._add(
                    "INVALID_CONNECTION",
                    "结束事件不允许有出线",
                    element_id=node_id,
                    element_type=node_type,
                )
            if node_type != "endEvent" and outgoing_count == 0:
                self._add(
                    "ISOLATED_NODE",
                    "节点缺少出线（孤立节点）",
                    element_id=node_id,
                    element_type=node_type,
                )
            if node_type not in ("startEvent", "boundaryEvent") and incoming_count == 0:
                self._add(
                    "ISOLATED_NODE",
                    "节点缺少入线（孤立节点）",
                    element_id=node_id,
                    element_type=node_type,
                )

    def _validate_reachability(
        self,
        scope_local: str,
        scope_id: str | None,
        executable: bool,
        node_types: ConcurrentStableDict[str, str],
        node_elements: ConcurrentStableDict[str, ET.Element],
        outgoing_targets: ConcurrentStableDict[str, ConcurrentStableList[str]],
        incoming_sources: ConcurrentStableDict[str, ConcurrentStableList[str]],
    ) -> None:
        """校验起止事件存在性与节点可达性 / 可达结束路径。

        Args:
            scope_local: 作用域类型。
            scope_id: 作用域标识。
            executable: 是否可执行流程。
            node_types: 节点类型映射。
            node_elements: 节点元素映射（用于边界事件挂载主机可达性）。
            outgoing_targets: 出边邻接表。
            incoming_sources: 入边邻接表。
        """
        if not executable:
            return
        start_ids: ConcurrentStableList[str] = ConcurrentStableList()
        end_ids: ConcurrentStableList[str] = ConcurrentStableList()
        for node_id, node_type in node_types.items():
            if node_type == "startEvent":
                start_ids.add(node_id)
            elif node_type == "endEvent":
                end_ids.add(node_id)
        if scope_local == "process":
            if len(start_ids) == 0:
                self._add(
                    "MISSING_START_EVENT",
                    "可执行流程缺少开始事件",
                    element_id=scope_id,
                    element_type=scope_local,
                )
            if len(end_ids) == 0:
                self._add(
                    "MISSING_END_EVENT",
                    "可执行流程缺少结束事件",
                    element_id=scope_id,
                    element_type=scope_local,
                )
        if len(start_ids) == 0 or len(end_ids) == 0:
            return
        initial_reachable = self._reachable(start_ids, outgoing_targets)
        seeds: ConcurrentStableList[str] = ConcurrentStableList(start_ids)
        for node_id, node_type in node_types.items():
            if node_type != "boundaryEvent":
                continue
            attached = _optional_attr(node_elements[node_id], "attachedToRef")
            if attached is not None and attached in initial_reachable:
                seeds.add(node_id)
        reachable = self._reachable(seeds, outgoing_targets)
        can_reach_end = self._reachable(end_ids, incoming_sources)
        for node_id, node_type in node_types.items():
            if node_type != "boundaryEvent" and node_id not in reachable:
                self._add(
                    "UNREACHABLE_NODE",
                    "节点从开始事件不可达",
                    element_id=node_id,
                    element_type=node_type,
                )
            elif node_id not in can_reach_end:
                self._add(
                    "ISOLATED_NODE",
                    "节点无法到达结束事件",
                    element_id=node_id,
                    element_type=node_type,
                )

    @staticmethod
    def _reachable(
        start_ids: ConcurrentStableList[str],
        adjacency: ConcurrentStableDict[str, ConcurrentStableList[str]],
    ) -> ConcurrentStableSet[str]:
        """按邻接表做可达性遍历。

        Args:
            start_ids: 起始节点列表。
            adjacency: 邻接表。

        Returns:
            ConcurrentStableSet[str]: 可达节点集合。
        """
        visited: ConcurrentStableSet[str] = ConcurrentStableSet()
        pending: ConcurrentStableList[str] = ConcurrentStableList(start_ids)
        while len(pending) > 0:
            current = pending.pop()
            if current in visited:
                continue
            visited.add(current)
            targets = adjacency.get(current)
            if targets is None:
                continue
            for target in targets:
                if target not in visited:
                    pending.add(target)
        return visited

    def _validate_bool_attr(
        self,
        raw: str,
        attr_name: str,
        element_id: str | None,
        element_type: str,
        *,
        code: str = "INVALID_ATTRIBUTE_VALUE",
    ) -> None:
        """校验布尔字面量属性（仅允许 true / false）。

        Args:
            raw: 属性原文（调用方确认属性存在）。
            attr_name: 属性名。
            element_id: 元素标识。
            element_type: 元素类型。
            code: 错误码。
        """
        if raw.strip() not in ("true", "false"):
            self._add(
                code,
                f"属性 {attr_name} 仅支持 true / false",
                element_id=element_id,
                element_type=element_type,
                property=attr_name,
            )


class BpmnDefinitionValidator(BaseFrameworkObject):
    """流程定义 BPMN 结构校验入口（纯同步，可在专用线程池内执行）。"""

    def __init__(
        self,
        *,
        expression_engine: SafeExpressionEngine | None = None,
        handler_catalog: ServiceTaskHandlerCatalog | None = None,
    ) -> None:
        """初始化校验器。

        Args:
            expression_engine: 统一安全表达式引擎（缺省新建）。
            handler_catalog: 服务任务处理器目录端口（缺省空实现）。
        """
        self._expression_engine: SafeExpressionEngine = expression_engine or SafeExpressionEngine()
        self._handler_catalog: ServiceTaskHandlerCatalog = handler_catalog or EmptyServiceTaskHandlerCatalog()

    def validate(self, bpmn_xml: str) -> BpmnValidationReport:
        """校验 BPMN XML 并返回结构化报告。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。

        Returns:
            BpmnValidationReport: 校验结果报告。
        """
        collector = _IssueCollector()
        if "<!DOCTYPE" in bpmn_xml.upper() or "<!ENTITY" in bpmn_xml.upper():
            collector.add("XML_UNSAFE", "XML 不允许 DOCTYPE / ENTITY 声明")
            return collector.report(parse_error=True)
        try:
            root = ET.fromstring(bpmn_xml)
        except ET.ParseError as exc:
            collector.add("XML_INVALID", f"XML 解析失败：{exc}"[:255])
            return collector.report(parse_error=True)
        namespace, local = _split_tag(root.tag)
        root_id = _optional_id(root)
        if is_dmn_namespace(namespace):
            collector.add("DMN_UNSUPPORTED", f"不支持 DMN 元素：{local}", element_id=root_id, element_type=local)
            return collector.report()
        if namespace != BPMN_NAMESPACE or local != "definitions":
            collector.add(
                "UNSUPPORTED_ELEMENT",
                f"根元素必须为 bpmn:definitions，实际为：{local or root.tag}",
                element_id=root_id,
                element_type=local,
            )
            return collector.report()
        _ValidationPass(
            root=root,
            collector=collector,
            expression_engine=self._expression_engine,
            handler_catalog=self._handler_catalog,
        ).run()
        return collector.report()
