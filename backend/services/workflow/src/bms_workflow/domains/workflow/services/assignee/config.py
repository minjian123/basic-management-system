"""运行态节点配置提取（`userTask` 的 `bms:*` 扩展属性）与快照映射转换。

节点配置在启动时从固定版本 BPMN XML 原文提取并写入版本化快照（schema v2 `node_configs`），
推进期只从快照解码，不再重读 `wf_process` 定义行；本模块只做原样提取，不解释业务语义。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast
from xml.etree import ElementTree as ET

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.objects import BaseValueObject
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_INVALID_CONFIG,
    AssigneeResolutionError,
)

__all__ = [
    "BMS_NAMESPACE_XML",
    "BPMN_NAMESPACE_XML",
    "NodeConfig",
    "extract_node_configs",
    "node_config_from_mapping",
    "node_config_to_mapping",
]

BPMN_NAMESPACE_XML = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BMS_NAMESPACE_XML = "http://bms.local/schema/bpmn"

_USER_TASK_TAG = f"{{{BPMN_NAMESPACE_XML}}}userTask"
_ATTR_SOURCE = f"{{{BMS_NAMESPACE_XML}}}assigneeSource"
_ATTR_VALUE = f"{{{BMS_NAMESPACE_XML}}}assigneeValue"
_ATTR_MULTI_RULE = f"{{{BMS_NAMESPACE_XML}}}multiRule"
_ATTR_TIMEOUT_VALUE = f"{{{BMS_NAMESPACE_XML}}}timeoutValue"
_ATTR_TIMEOUT_UNIT = f"{{{BMS_NAMESPACE_XML}}}timeoutUnit"
_ATTR_NOTIFY = f"{{{BMS_NAMESPACE_XML}}}notify"


@dataclass(frozen=True)
class NodeConfig(BaseValueObject):
    """用户任务节点配置（审批人来源 / 取值 / 会签或签规则 / 超时 / 通知开关）。"""

    assignee_source: str = ""
    """审批人来源（`bms:assigneeSource` 原文；缺省空串）。"""

    assignee_value: str = ""
    """审批人取值（`bms:assigneeValue` 原文；缺省空串）。"""

    multi_rule: str = "any"
    """会签 / 或签规则（`bms:multiRule`；缺省 `any`）。"""

    timeout_value: str = ""
    """超时数值原文（`bms:timeoutValue`；缺省空串）。"""

    timeout_unit: str = ""
    """超时单位原文（`bms:timeoutUnit`；缺省空串）。"""

    notify: bool = True
    """是否通知（`bms:notify`；缺省 True）。"""


def node_config_to_mapping(config: NodeConfig) -> ConcurrentStableDict[str, object]:
    """把节点配置转为快照 JSON 映射（固定键，值均为 JSON 标量）。

    Args:
        config: 节点配置。

    Returns:
        ConcurrentStableDict[str, object]: 快照中的节点配置映射。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    payload.set("assignee_source", config.assignee_source)
    payload.set("assignee_value", config.assignee_value)
    payload.set("multi_rule", config.multi_rule)
    payload.set("timeout_value", config.timeout_value)
    payload.set("timeout_unit", config.timeout_unit)
    payload.set("notify", config.notify)
    return payload


def node_config_from_mapping(raw: object) -> NodeConfig:
    """从快照 / 解压后的映射恢复节点配置（缺失键按缺省值，类型不符回落缺省值）。

    Args:
        raw: 节点配置映射（`node_configs[node_id]`）。

    Returns:
        NodeConfig: 节点配置。
    """
    if not isinstance(raw, Mapping):
        return NodeConfig()
    mapping = cast("Mapping[str, object]", raw)

    def _text(key: str, default: str = "") -> str:
        value = mapping.get(key, default)
        return value if isinstance(value, str) else default

    notify_raw = mapping.get("notify", True)
    notify = notify_raw if isinstance(notify_raw, bool) else True
    multi_rule = _text("multi_rule", "any")
    return NodeConfig(
        assignee_source=_text("assignee_source"),
        assignee_value=_text("assignee_value"),
        multi_rule=multi_rule or "any",
        timeout_value=_text("timeout_value"),
        timeout_unit=_text("timeout_unit"),
        notify=notify,
    )


def _attr(element: ET.Element, name: str) -> str:
    """取元素扩展属性原文（去首尾空白；缺失返回空串）。

    Args:
        element: XML 元素。
        name: 属性限定名。

    Returns:
        str: 属性值。
    """
    raw = element.attrib.get(name)
    return raw.strip() if raw is not None else ""


def extract_node_configs(bpmn_xml: str) -> ConcurrentStableDict[str, NodeConfig]:
    """从 BPMN XML 提取全部用户任务的节点配置（含子流程 / 多实例内用户任务）。

    Args:
        bpmn_xml: 固定版本 BPMN 2.0 XML 文本。

    Returns:
        ConcurrentStableDict[str, NodeConfig]: `node_id → 节点配置`（插入序）。

    Raises:
        AssigneeResolutionError: XML 不安全或畸形（`assignee_invalid_config`）。
    """
    if "<!DOCTYPE" in bpmn_xml.upper() or "<!ENTITY" in bpmn_xml.upper():
        raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, "流程定义 XML 不允许 DOCTYPE / ENTITY 声明")
    try:
        root = ET.fromstring(bpmn_xml)
    except ET.ParseError as exc:
        raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, f"流程定义 XML 解析失败：{exc}") from exc
    configs: ConcurrentStableDict[str, NodeConfig] = ConcurrentStableDict()
    for element in root.iter():
        if element.tag != _USER_TASK_TAG:
            continue
        node_id = (element.attrib.get("id") or "").strip()
        if not node_id:
            continue
        configs.set(
            node_id,
            NodeConfig(
                assignee_source=_attr(element, _ATTR_SOURCE),
                assignee_value=_attr(element, _ATTR_VALUE),
                multi_rule=_attr(element, _ATTR_MULTI_RULE) or "any",
                timeout_value=_attr(element, _ATTR_TIMEOUT_VALUE),
                timeout_unit=_attr(element, _ATTR_TIMEOUT_UNIT),
                notify=_attr(element, _ATTR_NOTIFY).lower() != "false",
            ),
        )
    return configs
