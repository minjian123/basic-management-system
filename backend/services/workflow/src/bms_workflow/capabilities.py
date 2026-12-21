"""工作流服务作为消费方的跨产品能力名常量与使用声明。

能力名与提供方自持清单 `[[collaborations]].name` 同名同值（三段式 `{产品}.{业务域}.{能力}`）；
本服务对以下能力声明 `degrade=none`（不可用时按解析 / 转办失败语义映射 `60002` / `60009`，不降级）：
- `mdm.mdm.approver-resolve`：组织审批人候选解析（岗位 / 部门 / 角色组织链 / 部门负责人 / 发起人主管）；
- `platform.user.query`：平台用户只读查询（批量校验存在性 / 启用状态 / 展示名 / 直接角色过滤）。
"""

from __future__ import annotations

from bms_core.collaboration.usage import DEGRADE_NONE, CapabilityUsage
from bms_core.core.concurrent import ConcurrentStableList

__all__ = [
    "CAPABILITY_MDM_APPROVER_RESOLVE",
    "CAPABILITY_PLATFORM_USER_QUERY",
    "CAPABILITY_WORKFLOW_TODO_COUNT",
    "WORKFLOW_CAPABILITY_USAGES",
]

CAPABILITY_WORKFLOW_TODO_COUNT = "workflow.workflow.todo-count"
"""内部待办计数端点能力名（`kind=read`；提供方 workflow；平台消费方白名单放行）。"""

CAPABILITY_MDM_APPROVER_RESOLVE = "mdm.mdm.approver-resolve"
"""组织审批人候选解析只读出口（`kind=read`；提供方 mdm）。"""

CAPABILITY_PLATFORM_USER_QUERY = "platform.user.query"
"""平台用户只读查询出口（`kind=read`；提供方 platform）。"""

WORKFLOW_CAPABILITY_USAGES: ConcurrentStableList[CapabilityUsage] = ConcurrentStableList(
    (
        CapabilityUsage(name=CAPABILITY_MDM_APPROVER_RESOLVE, degrade=DEGRADE_NONE),
        CapabilityUsage(name=CAPABILITY_PLATFORM_USER_QUERY, degrade=DEGRADE_NONE),
    )
)
"""本服务对外部能力的消费声明（均不降级；失败由审批人解析 / 转办显式映射业务错误）。"""
