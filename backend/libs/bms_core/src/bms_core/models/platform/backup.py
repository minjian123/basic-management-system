"""备份管理模型：任务配置与执行记录（业务域 `backup`）。

- 归属：业务域 `backup`（承载服务 `platform`，库类别 `platform`）；表级归属见
  `bms_core/services/table_registry.py::TABLE_OWNERSHIP`；
- 表结构以《数据库设计》数据表文件为唯一事实源（`sys_backup_task.md` / `sys_backup_log.md`）；
- 两表均为平台级跨租户治理数据（平台库例外），不设 `tenant_id`。
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel, SnowflakeId

__all__ = [
    "BACKUP_LOG_STATUSES",
    "BACKUP_LOG_STATUS_FAILED",
    "BACKUP_LOG_STATUS_RUNNING",
    "BACKUP_LOG_STATUS_SKIPPED",
    "BACKUP_LOG_STATUS_SUCCESS",
    "BACKUP_TARGETS",
    "BACKUP_TARGET_DB",
    "BACKUP_TARGET_MINIO",
    "BACKUP_TASK_STATUS_DISABLED",
    "BACKUP_TASK_STATUS_ENABLED",
    "BACKUP_TRIGGER_MANUAL",
    "BACKUP_TRIGGER_SCHEDULE",
    "SysBackupLog",
    "SysBackupTask",
]

BACKUP_TARGET_DB = "db"
"""备份目标：数据库（平台库 + 租户库 + 归档库）。"""

BACKUP_TARGET_MINIO = "minio"
"""备份目标：对象存储。"""

BACKUP_TARGETS = (BACKUP_TARGET_DB, BACKUP_TARGET_MINIO)
"""备份目标可选值。"""

BACKUP_TASK_STATUS_ENABLED = "enabled"
"""任务状态：启用。"""

BACKUP_TASK_STATUS_DISABLED = "disabled"
"""任务状态：停用。"""

BACKUP_LOG_STATUS_RUNNING = "running"
"""执行记录状态：执行中。"""

BACKUP_LOG_STATUS_SUCCESS = "success"
"""执行记录状态：成功。"""

BACKUP_LOG_STATUS_FAILED = "failed"
"""执行记录状态：失败。"""

BACKUP_LOG_STATUS_SKIPPED = "skipped"
"""执行记录状态：跳过。"""

BACKUP_LOG_STATUSES = (
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_LOG_STATUS_SUCCESS,
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_SKIPPED,
)
"""执行记录状态清单。"""

BACKUP_TRIGGER_SCHEDULE = "schedule"
"""触发来源：定时调度。"""

BACKUP_TRIGGER_MANUAL = "manual"
"""触发来源：页面手动触发。"""


class SysBackupTask(BaseModel):
    """备份任务配置（`sys_backup_task`，平台库）。"""

    __tablename__ = "sys_backup_task"
    __table_args__ = (
        UniqueConstraint("name", "deleted_at", name="uq_sys_backup_task_name_deleted_at"),
        Index("idx_sys_backup_task_status_next_run_at", "status", "next_run_at"),
    )

    name: Mapped[str] = mapped_column(String(128), comment="任务名称（唯一）")
    cron: Mapped[str] = mapped_column(String(64), comment="调度表达式（标准 5 段）")
    target: Mapped[str] = mapped_column(String(16), default=BACKUP_TARGET_DB, comment="备份目标（db / minio）")
    retention_days: Mapped[int] = mapped_column(Integer, default=30, comment="备份产物保留天数")
    status: Mapped[str] = mapped_column(
        String(16), default=BACKUP_TASK_STATUS_ENABLED, comment="任务状态（enabled / disabled）"
    )
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="下次到期时间（UTC；NULL=尚未计算 / 仅手动触发）"
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近一次执行 / 派发时间（UTC）"
    )
    remark: Mapped[str | None] = mapped_column(String(4000), nullable=True, comment="备注")


class SysBackupLog(BaseModel):
    """备份执行记录（`sys_backup_log`，平台库）。"""

    __tablename__ = "sys_backup_log"
    __table_args__ = (
        Index("idx_sys_backup_log_task_started", "task_id", "started_at"),
        Index("idx_sys_backup_log_status_started", "status", "started_at"),
        Index("idx_sys_backup_log_target_started", "target", "started_at"),
        Index("idx_sys_backup_log_retention", "disposed_at", "retention_until"),
    )

    task_id: Mapped[int] = mapped_column(SnowflakeId, comment="备份任务 ID（逻辑外键 → sys_backup_task.id，同库）")
    target: Mapped[str] = mapped_column(String(16), comment="执行时目标快照（db / minio）")
    trigger_source: Mapped[str] = mapped_column(
        String(16), default=BACKUP_TRIGGER_SCHEDULE, comment="触发来源（schedule / manual）"
    )
    status: Mapped[str] = mapped_column(
        String(16), default=BACKUP_LOG_STATUS_RUNNING, comment="执行状态（running / success / failed / skipped）"
    )
    file_key: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备份产物对象 key")
    size: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="备份产物字节数")
    cost_time: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时（毫秒）")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="实际开始时间（UTC）")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="完成时间（UTC）")
    error_msg: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="失败摘要（截断 512）")
    retention_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="产物保留到期时刻（UTC）")
    disposed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="过期产物清理时刻（UTC；清理成功回填，幂等依据）"
    )
    restore_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="恢复演练验证时间（UTC；仅成功状态备份记录可登记）"
    )
