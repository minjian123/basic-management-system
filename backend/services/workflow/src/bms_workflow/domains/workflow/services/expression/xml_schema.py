"""从 BPMN XML 进程提取变量 schema（02_03）。

- `extract_process_schema`：读取 `process/@bms:variables` 并收集作用域内所有 `userTask/@bms:formFields`
  字段键，组装 `VariableSchema`；
- `extract_schema_from_xml`：校验入口 `/expressions/validate` / `/expressions/context` 的 `bpmn_xml`
  来源解析（拒绝 DOCTYPE / ENTITY、畸形 XML、非 definitions 根、无可执行流程）；
- 只读不写，不执行 XML 内任何脚本，不访问网络 / 数据库。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast
from xml.etree import ElementTree as ET

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.objects import BaseValueObject
from bms_workflow.domains.workflow.services.expression.issues import ExpressionIssue
from bms_workflow.domains.workflow.services.expression.schema import (
    VariableSchema,
    build_variable_schema,
    empty_variable_schema,
    parse_variables_attribute,
)

__all__ = [
    "BMS_NAMESPACE_XML",
    "BPMN_NAMESPACE_XML",
    "ProcessSchemaResult",
    "XmlSchemaResult",
    "extract_process_schema",
    "extract_schema_from_xml",
]

BPMN_NAMESPACE_XML = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BMS_NAMESPACE_XML = "http://bms.local/schema/bpmn"
_VARIABLES_ATTR = f"{{{BMS_NAMESPACE_XML}}}variables"
_FORM_FIELDS_ATTR = f"{{{BMS_NAMESPACE_XML}}}formFields"
_USER_TASK_TAG = f"{{{BPMN_NAMESPACE_XML}}}userTask"
_PROCESS_TAG = f"{{{BPMN_NAMESPACE_XML}}}process"
_CALL_ACTIVITY_TAG = f"{{{BPMN_NAMESPACE_XML}}}callActivity"


@dataclass(frozen=True)
class ProcessSchemaResult(BaseValueObject):
    """单个流程作用域的变量 schema 提取结果。"""

    schema: VariableSchema
    """组装后的 schema（声明非法时声明部分为空，内置与表单字段仍可用）。"""

    declaration_error: str | None = None
    """`bms:variables` 声明非法时的中文错误文案。"""

    has_declaration: bool = False
    """流程元素是否显式配置了 `bms:variables` 属性（区分空声明与未声明）。"""


@dataclass(frozen=True)
class XmlSchemaResult(BaseValueObject):
    """整份 XML 的入口变量 schema 提取结果。"""

    schema: VariableSchema
    """入口流程的变量 schema（失败时为仅内置空 schema）。"""

    issue: ExpressionIssue | None = None
    """XML / 入口流程 / 变量声明非法时的错误明细。"""

    process_id: str | None = None
    """入口流程标识（可空）。"""

    has_declaration: bool = False
    """入口流程是否显式配置了 `bms:variables` 属性。"""


def _collect_form_field_keys(process: ET.Element) -> ConcurrentStableList[str]:
    """收集流程作用域内所有用户任务的表单字段键（忽略非法 formFields JSON）。

    Args:
        process: 流程元素。

    Returns:
        ConcurrentStableList[str]: 表单字段键（按文档遍历顺序）。
    """
    keys: ConcurrentStableList[str] = ConcurrentStableList()
    for element in process.iter():
        if element.tag != _USER_TASK_TAG:
            continue
        raw = element.attrib.get(_FORM_FIELDS_ATTR)
        if raw is None:
            continue
        try:
            parsed = json.loads(raw)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            for key in cast("Any", parsed):
                keys.add(cast("str", key))
    return keys


def extract_process_schema(process: ET.Element) -> ProcessSchemaResult:
    """提取单个流程元素的变量 schema。

    Args:
        process: `bpmn:process` 元素。

    Returns:
        ProcessSchemaResult: schema 与声明错误文案。
    """
    raw = process.attrib.get(_VARIABLES_ATTR)
    declaration = parse_variables_attribute(raw)
    schema = build_variable_schema(declaration, _collect_form_field_keys(process))
    return ProcessSchemaResult(
        schema=schema,
        declaration_error=declaration.error,
        has_declaration=raw is not None,
    )


def _is_executable(process: ET.Element) -> bool:
    """判定流程是否可执行（isExecutable 缺省 true）。

    Args:
        process: 流程元素。

    Returns:
        bool: 可执行返回 True。
    """
    raw = process.attrib.get("isExecutable")
    if raw is None:
        return True
    return raw.strip().lower() == "true"


def _select_entry_process(root: ET.Element) -> ET.Element | None:
    """选择入口流程（优先未被 callActivity 调用的第一个可执行流程）。

    Args:
        root: definitions 根元素。

    Returns:
        ET.Element | None: 入口流程；无可执行流程返回 None。
    """
    processes: ConcurrentStableList[ET.Element] = ConcurrentStableList()
    for child in root:
        if child.tag == _PROCESS_TAG and _is_executable(child):
            processes.add(child)
    if len(processes) == 0:
        return None
    called_ids: ConcurrentStableSet[str] = ConcurrentStableSet()
    for child in root:
        if child.tag != _PROCESS_TAG:
            continue
        for node in child.iter():
            if node.tag == _CALL_ACTIVITY_TAG:
                called_id = node.attrib.get("calledElement")
                if called_id:
                    called_ids.add(called_id)
    for process in processes:
        if process.attrib.get("id", "") not in called_ids:
            return process
    return processes.to_list()[0]


def extract_schema_from_xml(bpmn_xml: str) -> XmlSchemaResult:
    """从整份 BPMN XML 提取入口流程变量 schema。

    Args:
        bpmn_xml: BPMN 2.0 XML 文本。

    Returns:
        XmlSchemaResult: schema 与可选错误明细。
    """
    if "<!DOCTYPE" in bpmn_xml.upper() or "<!ENTITY" in bpmn_xml.upper():
        return XmlSchemaResult(
            schema=empty_variable_schema(),
            issue=ExpressionIssue(code="XML_UNSAFE", message="XML 不允许 DOCTYPE / ENTITY 声明"),
        )
    try:
        root = ET.fromstring(bpmn_xml)
    except ET.ParseError as exc:
        return XmlSchemaResult(
            schema=empty_variable_schema(),
            issue=ExpressionIssue(code="XML_INVALID", message=f"XML 解析失败：{exc}"[:255]),
        )
    namespace, local = _split_tag(root.tag)
    if namespace != BPMN_NAMESPACE_XML or local != "definitions":
        return XmlSchemaResult(
            schema=empty_variable_schema(),
            issue=ExpressionIssue(code="UNSUPPORTED_ELEMENT", message="根元素必须为 bpmn:definitions"),
        )
    process = _select_entry_process(root)
    if process is None:
        return XmlSchemaResult(
            schema=empty_variable_schema(),
            issue=ExpressionIssue(code="NO_EXECUTABLE_PROCESS", message="流程定义缺少可执行流程"),
        )
    result = extract_process_schema(process)
    process_id = process.attrib.get("id", "").strip() or None
    if result.declaration_error is not None:
        return XmlSchemaResult(
            schema=result.schema,
            issue=ExpressionIssue(code="INVALID_ATTRIBUTE_VALUE", message=result.declaration_error),
            process_id=process_id,
        )
    return XmlSchemaResult(
        schema=result.schema,
        process_id=process_id,
        has_declaration=result.has_declaration,
    )


def _split_tag(tag: str) -> tuple[str, str]:
    """拆分 ElementTree 的 `{namespace}local` 标签。

    Args:
        tag: 标签。

    Returns:
        tuple[str, str]: （命名空间，本地名）。
    """
    if tag.startswith("{"):
        namespace, local = tag[1:].split("}", 1)
        return namespace, local
    return "", tag
