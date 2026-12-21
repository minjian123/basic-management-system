"""工作流查询接口契约模型（04_01）：任务条目与内部待办计数响应。

字段口径见 04_01 详细设计 §5.4；雪花 ID 经 `SnowflakeIdStr` 内部 `int`、JSON 输出字符串。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from bms_core.schemas.base import BaseSchema, SnowflakeIdStr
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceSummary

__all__ = [
    "TodoCountResponse",
    "WorkflowTaskItem",
]


class WorkflowTaskItem(BaseSchema):
    """我的待办 / 已办条目（任务摘要 + 所属实例摘要）。"""

    id: SnowflakeIdStr = Field(description="任务主键（雪花 ID，字符串输出）")
    instance_id: SnowflakeIdStr = Field(description="所属流程实例主键")
    node_instance_id: SnowflakeIdStr = Field(description="所属节点实例主键")
    node_id: str = Field(description="BPMN 节点标识")
    node_name: str = Field(default="", description="节点名称（快照）")
    assignee_id: SnowflakeIdStr = Field(description="审批人用户标识")
    assignee_name: str = Field(default="", description="审批人展示名（快照）")
    status: str = Field(description="任务状态（pending / done）")
    deadline: datetime | None = Field(default=None, description="截止时间（UTC；为空表示未启用超时）")
    completed_at: datetime | None = Field(default=None, description="完成时间（UTC；待办为空）")
    created_at: datetime = Field(description="任务创建时间（UTC）")
    instance: ProcessInstanceSummary = Field(description="所属流程实例摘要")


class TodoCountResponse(BaseSchema):
    """内部待办计数响应（与通知服务内部未读响应同形）。"""

    count: int = Field(ge=0, description="当前用户可见待办数")
