"""人工节点序列读模型合并（03_03）：定义顺序 + 运行态节点行 + 快照节点配置。

规则见 03_03 详细设计 §7.3：仅输出人工节点（`userTask` / `manualTask`），未进入节点 `pending`，
同一 `node_id` 多次进入合并取最新进入行；定义未覆盖的运行态人工节点按进入序号追加在末尾。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_workflow.domains.workflow.models.instance import WfInstanceNode
from bms_workflow.domains.workflow.schemas.instance import InstanceAssignee, InstanceNodeItem
from bms_workflow.domains.workflow.services.sequence.graph import BpmnSequenceGraph

__all__ = ["build_instance_nodes"]

_HUMAN_NODE_TYPES = ("userTask", "manualTask")


def _assignees_from_row(raw_assignees: object) -> ConcurrentStableList[InstanceAssignee]:
    """把节点行 `assignees` 快照归一为接口审批人列表。

    Args:
        raw_assignees: 节点行 `assignees` 原始值。

    Returns:
        ConcurrentStableList[InstanceAssignee]: 审批人清单（非法条目跳过）。
    """
    result: ConcurrentStableList[InstanceAssignee] = ConcurrentStableList()
    if not isinstance(raw_assignees, list | tuple | ConcurrentStableList):
        return result
    items = cast("list[object] | tuple[object, ...] | ConcurrentStableList[object]", raw_assignees)
    for item in items:
        if not isinstance(item, Mapping):
            continue
        row = cast("Mapping[str, object]", item)
        raw_uid = row.get("user_id")
        try:
            user_id = int(str(raw_uid))
        except ValueError:
            continue
        raw_name = row.get("name")
        result.add(InstanceAssignee(user_id=user_id, name=raw_name if isinstance(raw_name, str) else ""))
    return result


def _snapshot_signed(raw_snapshot: object, node_id: str) -> bool:
    """从运行态快照 `node_configs` 取节点是否会签（缺失 / 结构非法回落 false）。

    Args:
        raw_snapshot: `wf_instance.engine_snapshot` 原始映射。
        node_id: BPMN 节点标识。

    Returns:
        bool: 节点配置 `multi_rule == "all"` 返回 True。
    """
    if not isinstance(raw_snapshot, Mapping):
        return False
    configs = cast("Mapping[str, object]", raw_snapshot).get("node_configs")
    if not isinstance(configs, Mapping):
        return False
    raw_config = cast("Mapping[str, object]", configs).get(node_id)
    if not isinstance(raw_config, Mapping):
        return False
    return cast("Mapping[str, object]", raw_config).get("multi_rule") == "all"


def _item_from_row(row: WfInstanceNode, deadline: datetime | None) -> InstanceNodeItem:
    """运行态节点行 → 节点序列条目。

    Args:
        row: 节点实例行。
        deadline: 该节点待办截止时间（无 / 未启用为空）。

    Returns:
        InstanceNodeItem: 节点序列条目。
    """
    rejected_target = row.rejected_target_node_id
    return InstanceNodeItem(
        node_id=str(row.node_id),
        name=str(row.node_name),
        node_type=str(row.node_type),
        status=str(row.status),
        assignees=_assignees_from_row(row.assignees),
        signed=str(row.sign_type) == "all",
        signed_done=int(row.signed_done),
        signed_total=int(row.signed_total),
        time=row.completed_at if row.completed_at is not None else row.entered_at,
        deadline=deadline,
        rejected_target=str(rejected_target) if rejected_target is not None else None,
    )


def build_instance_nodes(
    graph: BpmnSequenceGraph,
    node_rows: ConcurrentStableList[WfInstanceNode],
    engine_snapshot: object,
    *,
    task_deadlines: ConcurrentStableDict[int, datetime] | None = None,
) -> ConcurrentStableList[InstanceNodeItem]:
    """合并定义人工节点顺序与运行态节点行，生成实例详情节点序列。

    Args:
        graph: 固定版本 BPMN 人工节点序列图。
        node_rows: 实例节点行（按进入顺序升序）。
        engine_snapshot: 实例运行态快照（读取 `node_configs` 会签配置）。
        task_deadlines: 节点实例主键 → 待办截止时间映射（缺省无截止时间）。

    Returns:
        ConcurrentStableList[InstanceNodeItem]: 节点序列条目清单。
    """
    latest_by_node: ConcurrentStableDict[str, WfInstanceNode] = ConcurrentStableDict()
    for row in node_rows:
        latest_by_node.set(str(row.node_id), row)
    items: ConcurrentStableList[InstanceNodeItem] = ConcurrentStableList()
    for human in graph.human_tasks:
        row = latest_by_node.get(human.node_id)
        if row is not None:
            items.add(_item_from_row(row, task_deadlines.get(int(row.id)) if task_deadlines is not None else None))
            continue
        items.add(
            InstanceNodeItem(
                node_id=human.node_id,
                name=human.name,
                node_type=human.node_type,
                status="pending",
                assignees=ConcurrentStableList(),
                signed=_snapshot_signed(engine_snapshot, human.node_id),
                signed_done=0,
                signed_total=0,
                time=None,
                deadline=None,
                rejected_target=None,
            )
        )
    leftovers: ConcurrentStableList[WfInstanceNode] = ConcurrentStableList(
        row
        for node_id, row in latest_by_node.items()
        if node_id not in graph.human_ids and str(row.node_type) in _HUMAN_NODE_TYPES
    )
    ordered_leftovers = sorted(leftovers, key=lambda row: int(row.sequence_no))
    for row in ordered_leftovers:
        items.add(_item_from_row(row, task_deadlines.get(int(row.id)) if task_deadlines is not None else None))
    return items
