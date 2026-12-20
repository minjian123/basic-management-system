"""BPMN 人工节点图解析与上一节点回溯（03_03）：只读固定版本 XML，纯函数。

口径见 03_03 详细设计 §7.1 / §7.2：
- 人工节点 = `userTask` / `manualTask`，定义顺序按入口流程出边文档深度优先遍历；
- 边表包含 `sequenceFlow`、子流程 / 事务 / 特化子流程内外部衔接与 `callActivity` 调用展开；
- `resolve_previous_human_node` 从当前节点沿反向边 BFS，跳过已访问与当前节点，遇到本实例已走过
  （`walked_node_ids`）的人工节点即返回（最短跳数、同跳数按文档顺序）；无命中返回 None。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.objects import BaseValueObject

__all__ = [
    "BpmnSequenceGraph",
    "HumanTaskNode",
    "parse_sequence_graph",
]

_HUMAN_TASK_LOCALS = ("userTask", "manualTask")
_CONTAINER_LOCALS = ConcurrentStableFrozenSet({"subProcess", "transaction", "adHocSubProcess"})
_EMPTY_NODES: ConcurrentStableList[str] = ConcurrentStableList()


@dataclass(frozen=True)
class HumanTaskNode(BaseValueObject):
    """人工审批节点（节点标识 / 名称 / 元素类型）。"""

    node_id: str
    """BPMN 节点标识。"""

    name: str
    """节点名称（BPMN `name`，缺失回落节点标识）。"""

    node_type: str
    """节点类型（`userTask` / `manualTask`）。"""


@dataclass(frozen=True)
class BpmnSequenceGraph(BaseValueObject):
    """BPMN 人工节点序列图（定义顺序 + 反向边表）。"""

    human_tasks: ConcurrentStableList[HumanTaskNode]
    """人工节点清单（按定义图遍历顺序）。"""

    human_ids: ConcurrentStableSet[str]
    """人工节点标识集合。"""

    in_edges: ConcurrentStableDict[str, ConcurrentStableList[str]]
    """反向边表：目标节点 → 前驱节点清单（按文档顺序）。"""

    def resolve_previous_human_node(
        self,
        current_node_id: str,
        walked_node_ids: ConcurrentStableSet[str],
    ) -> str | None:
        """按反向边 BFS 解析最近一个已走过的人工节点（排除当前节点、防环路）。

        Args:
            current_node_id: 当前节点标识。
            walked_node_ids: 本实例已走过（`done`）的人工节点标识集合。

        Returns:
            str | None: 上一人工节点标识；无命中返回 None。
        """
        queue: ConcurrentStableList[str] = ConcurrentStableList(self.in_edges.get(current_node_id, _EMPTY_NODES))
        visited: ConcurrentStableSet[str] = ConcurrentStableSet()
        visited.add(current_node_id)
        cursor = 0
        while cursor < len(queue):
            node_id = queue[cursor]
            cursor += 1
            if node_id in visited:
                continue
            visited.add(node_id)
            if node_id in self.human_ids and node_id in walked_node_ids:
                return node_id
            for prev in self.in_edges.get(node_id, _EMPTY_NODES):
                if prev not in visited:
                    queue.add(prev)
        return None


def _local_name(element: ET.Element) -> str:
    """取元素本地名（去掉 XML 命名空间）。

    Args:
        element: XML 元素。

    Returns:
        str: 本地标签名。
    """
    tag = str(element.tag)
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _element_text(element: ET.Element, attribute: str, fallback: str = "") -> str:
    """取元素属性文本（去首尾空白，空白回落默认值）。

    Args:
        element: XML 元素。
        attribute: 属性名。
        fallback: 缺失 / 空白时的默认值。

    Returns:
        str: 非空文本。
    """
    value = element.get(attribute)
    if value is None:
        return fallback
    stripped = value.strip()
    return stripped if stripped else fallback


def _add_edge(
    out_edges: ConcurrentStableDict[str, ConcurrentStableList[str]],
    in_edges: ConcurrentStableDict[str, ConcurrentStableList[str]],
    source: str,
    target: str,
) -> None:
    """追加一条有向边（按文档顺序记录正向与反向表）。

    Args:
        out_edges: 正向边表。
        in_edges: 反向边表。
        source: 起点节点标识。
        target: 终点节点标识。
    """
    out_bucket = out_edges.get(source)
    if out_bucket is None:
        out_bucket = ConcurrentStableList[str]()
        out_edges.set(source, out_bucket)
    out_bucket.add(target)
    in_bucket = in_edges.get(target)
    if in_bucket is None:
        in_bucket = ConcurrentStableList[str]()
        in_edges.set(target, in_bucket)
    in_bucket.add(source)


def _direct_children_by_local(element: ET.Element, local: str) -> ConcurrentStableList[str]:
    """取元素直接子级中指定本地名的节点标识清单（按文档顺序）。

    Args:
        element: 父元素。
        local: 子元素本地名。

    Returns:
        ConcurrentStableList[str]: 命中的子元素 `id` 清单。
    """
    found: ConcurrentStableList[str] = ConcurrentStableList()
    for child in element:
        if _local_name(child) != local:
            continue
        child_id = child.get("id")
        if child_id:
            found.add(str(child_id))
    return found


def parse_sequence_graph(bpmn_xml: str) -> BpmnSequenceGraph:
    """解析 BPMN XML 为人工节点序列图（定义顺序 + 反向边表）。

    Args:
        bpmn_xml: BPMN 2.0 定义 XML 文本。

    Returns:
        BpmnSequenceGraph: 人工节点序列图。

    Raises:
        ValueError: XML 解析失败。
    """
    try:
        root = ET.fromstring(bpmn_xml)
    except ET.ParseError as exc:
        raise ValueError(f"BPMN XML 解析失败：{exc}") from exc
    processes = ConcurrentStableList(element for element in root if _local_name(element) == "process")
    human_nodes: ConcurrentStableDict[str, HumanTaskNode] = ConcurrentStableDict()
    human_process: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    human_xml_order: ConcurrentStableList[str] = ConcurrentStableList()
    out_edges: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    in_edges: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    container_starts: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    container_ends: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    process_starts: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    process_ends: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    process_executable: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    call_targets: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    base_edges: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    for index, proc in enumerate(processes):
        proc_id = _element_text(proc, "id", f"__process_{index}")
        process_starts.set(proc_id, _direct_children_by_local(proc, "startEvent"))
        process_ends.set(proc_id, _direct_children_by_local(proc, "endEvent"))
        process_executable.set(proc_id, proc.get("isExecutable") == "true")
        for desc in proc.iter():
            local = _local_name(desc)
            element_id = desc.get("id")
            if local == "sequenceFlow":
                source = desc.get("sourceRef")
                target = desc.get("targetRef")
                if source and target:
                    base_edges.add((str(source), str(target)))
                continue
            if element_id is None:
                continue
            if local in _HUMAN_TASK_LOCALS and element_id not in human_nodes:
                human_nodes.set(
                    element_id,
                    HumanTaskNode(
                        node_id=element_id,
                        name=_element_text(desc, "name", element_id),
                        node_type=local,
                    ),
                )
                human_process.set(element_id, proc_id)
                human_xml_order.add(element_id)
            if local in _CONTAINER_LOCALS:
                inner_starts = _direct_children_by_local(desc, "startEvent")
                inner_ends = _direct_children_by_local(desc, "endEvent")
                if inner_starts:
                    container_starts.set(element_id, inner_starts)
                if inner_ends:
                    container_ends.set(element_id, inner_ends)
            if local == "callActivity":
                called = desc.get("calledElement")
                if called:
                    call_targets.set(element_id, str(called))

    for source, target in base_edges:
        _add_edge(out_edges, in_edges, source, target)

    for container_id, inner_starts in container_starts.items():
        outer_in = ConcurrentStableList(in_edges.get(container_id, _EMPTY_NODES))
        for source in outer_in:
            for inner_start in inner_starts:
                _add_edge(out_edges, in_edges, source, inner_start)
        for inner_start in inner_starts:
            _add_edge(out_edges, in_edges, container_id, inner_start)
        outer_out = ConcurrentStableList(out_edges.get(container_id, _EMPTY_NODES))
        inner_ends = container_ends.get(container_id, _EMPTY_NODES)
        if outer_out and inner_ends:
            for inner_end in inner_ends:
                for target in outer_out:
                    _add_edge(out_edges, in_edges, inner_end, target)

    for call_id, called_process in call_targets.items():
        target_starts = process_starts.get(called_process)
        if target_starts is None:
            continue
        target_ends = process_ends.get(called_process, _EMPTY_NODES)
        container_starts.set(call_id, target_starts)
        if target_ends:
            container_ends.set(call_id, target_ends)
        outer_out = ConcurrentStableList(out_edges.get(call_id, _EMPTY_NODES))
        for start_id in target_starts:
            _add_edge(out_edges, in_edges, call_id, start_id)
        if target_ends and outer_out:
            for end_id in target_ends:
                for target in outer_out:
                    _add_edge(out_edges, in_edges, end_id, target)

    called_process_ids = ConcurrentStableSet(call_targets.values())
    entry_processes = ConcurrentStableList(
        proc_id
        for proc_id in process_starts
        if process_executable.get(proc_id, False) is True and proc_id not in called_process_ids
    )
    if not entry_processes:
        entry_processes = ConcurrentStableList(
            proc_id for proc_id in process_starts if process_executable.get(proc_id, False) is True
        )
    if not entry_processes:
        entry_processes = ConcurrentStableList(process_starts)

    human_ids = ConcurrentStableSet(human_nodes)
    visited: ConcurrentStableSet[str] = ConcurrentStableSet()
    ordered_human_ids: ConcurrentStableList[str] = ConcurrentStableList()

    def visit(node_id: str) -> None:
        if node_id in visited:
            return
        visited.add(node_id)
        if node_id in human_ids:
            ordered_human_ids.add(node_id)
        for inner_start in container_starts.get(node_id, _EMPTY_NODES):
            visit(inner_start)
        for next_id in out_edges.get(node_id, _EMPTY_NODES):
            visit(next_id)

    for proc_id in entry_processes:
        for start_id in process_starts.get(proc_id, _EMPTY_NODES):
            visit(start_id)
    participating_processes = ConcurrentStableSet(entry_processes)
    participating_processes.update(called_process_ids)
    for human_id in human_xml_order:
        if human_id not in visited and human_process.get(human_id) in participating_processes:
            ordered_human_ids.add(human_id)

    human_tasks = ConcurrentStableList(
        cast("HumanTaskNode", human_nodes.get(human_id)) for human_id in ordered_human_ids
    )
    return BpmnSequenceGraph(
        human_tasks=human_tasks,
        human_ids=ConcurrentStableSet(ordered_human_ids),
        in_edges=in_edges,
    )
