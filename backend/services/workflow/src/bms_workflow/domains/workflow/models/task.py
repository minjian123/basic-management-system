"""工作流域表模型：审批待办（`wf_task`）与超时提醒记录（`wf_task_reminder`）。

- `wf_task`：待办 / 已办 / 取消（转办旧任务），关联实例、节点实例与审批人，承载截止时间。
- `wf_task_reminder`：同待办同提醒键只提醒一次（`(task_id, reminder_key)` 唯一防重）。
- 表结构以《数据库设计》数据表文件 `wf_task.md` / `wf_task_reminder.md` 为唯一事实源。
"""

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel, SnowflakeId

__all__ = [
    "WfTask",
    "WfTaskReminder",
]


class WfTask(BaseModel):
    """审批待办 / 已办（`wf_task`）：会签节点生成多条任务，转办旧任务置 `canceled`。"""

    __tablename__ = "wf_task"
    __table_args__ = (
        Index("idx_wf_task_assignee_id_status_created_at", "assignee_id", "status", "created_at"),
        Index("idx_wf_task_instance_id_status", "instance_id", "status"),
        Index("idx_wf_task_node_instance_id_status", "node_instance_id", "status"),
        Index("idx_wf_task_status_deadline", "status", "deadline"),
    )

    instance_id: Mapped[int] = mapped_column(SnowflakeId, comment="所属流程实例 ID（逻辑外键 → wf_instance.id）")
    node_instance_id: Mapped[int] = mapped_column(
        SnowflakeId, comment="所属节点实例 ID（逻辑外键 → wf_instance_node.id）"
    )
    node_id: Mapped[str] = mapped_column(String(64), comment="BPMN 节点 ID")
    node_name: Mapped[str] = mapped_column(String(128), default="", comment="节点名称（快照）")
    assignee_id: Mapped[int] = mapped_column(SnowflakeId, comment="审批人用户 ID（逻辑外键 → sys_user.id，跨服务）")
    assignee_name: Mapped[str] = mapped_column(String(128), default="", comment="审批人展示名（快照）")
    status: Mapped[str] = mapped_column(String(16), default="pending", comment="任务状态（pending/done/canceled）")
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="截止时间（UTC；按节点配置 / wf_task_timeout_days 计算）"
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成时间（UTC）")


class WfTaskReminder(BaseModel):
    """待办超时提醒记录（`wf_task_reminder`）：同待办同提醒键唯一防重。"""

    __tablename__ = "wf_task_reminder"
    __table_args__ = (
        UniqueConstraint(
            "task_id", "reminder_key", "deleted_at", name="uq_wf_task_reminder_task_id_reminder_key_deleted_at"
        ),
        Index("idx_wf_task_reminder_instance_id", "instance_id"),
        Index("idx_wf_task_reminder_status_created_at", "status", "created_at"),
        Index("idx_wf_task_reminder_status_reminded_at", "status", "reminded_at"),
    )

    task_id: Mapped[int] = mapped_column(SnowflakeId, comment="关联审批任务 ID（逻辑外键 → wf_task.id，同库）")
    instance_id: Mapped[int] = mapped_column(SnowflakeId, comment="所属流程实例 ID（逻辑外键 → wf_instance.id）")
    reminder_key: Mapped[str] = mapped_column(String(64), comment="阈值 / 规则键（同一待办同一阈值只提醒一次）")
    threshold_days: Mapped[int] = mapped_column(Integer, default=0, comment="触发提醒的阈值天数")
    status: Mapped[str] = mapped_column(String(16), default="pending", comment="状态（pending/sent/failed）")
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="提醒成功时间（UTC）")
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="失败原因")
