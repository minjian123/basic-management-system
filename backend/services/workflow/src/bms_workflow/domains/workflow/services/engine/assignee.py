"""审批人解析接缝：最小闭环默认取当前用户，五类来源解析由 03_02 注入替换。

- `TaskAssignee`：审批人值对象（用户主键 + 展示名快照）；
- `AssignmentContext`：解析上下文（节点标识 / 名称与流程变量副本）；
- `AssigneeResolver`：解析协议（实现返回审批人清单；空清单由服务层映射异常）；
- `CurrentUserAssigneeResolver`：默认实现，取当前用户上下文 `get_current_user_id()`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import get_current_user_id
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.assignee.config import NodeConfig

__all__ = [
    "AssigneeResolver",
    "AssignmentContext",
    "CurrentUserAssigneeResolver",
    "TaskAssignee",
]


@dataclass(frozen=True)
class TaskAssignee(BaseValueObject):
    """审批人值对象（当前用户 / 后续五类来源解析结果）。"""

    user_id: int
    """审批人用户主键。"""

    name: str = ""
    """审批人展示名快照（缺省空串）。"""


def _empty_variables() -> ConcurrentStableDict[str, object]:
    """构造空的流程变量映射默认值。"""
    return ConcurrentStableDict[str, object]()


@dataclass(frozen=True)
class AssignmentContext(BaseValueObject):
    """审批人解析上下文（节点标识 / 名称、发起人与流程变量）。"""

    node_id: str
    """BPMN 节点标识。"""

    node_name: str
    """BPMN 节点名称。"""

    variables: ConcurrentStableDict[str, object] = field(default_factory=_empty_variables)
    """流程变量副本（供表单字段人员等来源解析；01_02 默认实现不使用）。"""

    initiator_id: int | None = None
    """发起人用户标识（服务身份启动无当前用户上下文时供默认占位解析回落）。"""

    config: NodeConfig | None = None
    """节点配置（五类来源解析用；缺省 None 等价空配置走兼容占位）。"""


class AssigneeResolver(Protocol):
    """审批人解析协议（异步：五类来源经跨服务能力解析；兼容占位实现亦为异步）。"""

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        """解析节点审批人清单。

        Args:
            context: 解析上下文。

        Returns:
            ConcurrentStableList[TaskAssignee]: 审批人清单（空表示无法解析）。
        """
        ...


class CurrentUserAssigneeResolver(BaseFrameworkObject):
    """默认兼容占位解析：取当前用户上下文（无用户上下文返回空清单由服务层报错）。"""

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        """解析当前用户为唯一审批人。

        Args:
            context: 解析上下文（占位实现忽略节点配置）。

        Returns:
            ConcurrentStableList[TaskAssignee]: 当前用户清单或空清单。
        """
        user_id = get_current_user_id()
        if user_id is None:
            user_id = context.initiator_id
        if user_id is None:
            return ConcurrentStableList()
        return ConcurrentStableList((TaskAssignee(user_id=user_id),))
