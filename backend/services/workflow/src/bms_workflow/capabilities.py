"""工作流服务作为消费方的跨产品能力名常量与使用声明。

能力名与提供方自持清单 `[[collaborations]].name` 同名同值（三段式 `{产品}.{业务域}.{能力}`）；
本服务对以下能力声明 `degrade=none`（不可用时按解析 / 转办失败语义映射 `60002` / `60009`，不降级）：
- `mdm.mdm.approver-resolve`：组织审批人候选解析（岗位 / 部门 / 角色组织链 / 部门负责人 / 发起人主管）；
- `platform.user.query`：平台用户只读查询（批量校验存在性 / 启用状态 / 展示名 / 直接角色过滤）。

待办超时全局阈值 `wf.task_timeout_days` 经平台内部配置读取能力 `platform.platform_config.snapshot`
读取，声明 `degrade=empty`：不可达 / 超时回落 0（不启用超时提醒），不阻断业务。
"""

from __future__ import annotations

from bms_core.collaboration.usage import DEGRADE_EMPTY, DEGRADE_NONE, CapabilityUsage
from bms_core.core.concurrent import ConcurrentStableList

__all__ = [
    "CAPABILITY_MDM_APPROVER_RESOLVE",
    "CAPABILITY_PLATFORM_CONFIG_SNAPSHOT",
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

CAPABILITY_PLATFORM_CONFIG_SNAPSHOT = "platform.platform_config.snapshot"
"""平台系统参数只读快照出口（`kind=read`；提供方 platform；待办超时全局阈值来源）。"""

WORKFLOW_CAPABILITY_USAGES: ConcurrentStableList[CapabilityUsage] = ConcurrentStableList(
    (
        CapabilityUsage(name=CAPABILITY_MDM_APPROVER_RESOLVE, degrade=DEGRADE_NONE),
        CapabilityUsage(name=CAPABILITY_PLATFORM_USER_QUERY, degrade=DEGRADE_NONE),
        CapabilityUsage(
            name=CAPABILITY_PLATFORM_CONFIG_SNAPSHOT,
            degrade=DEGRADE_EMPTY,
            reason="系统参数不可达时回落 0（不启用待办超时提醒），不阻断流程推进",
        ),
    )
)
"""本服务对外部能力的消费声明（审批人 / 用户查询不降级；系统参数读取降级为空回落默认 0）。"""
