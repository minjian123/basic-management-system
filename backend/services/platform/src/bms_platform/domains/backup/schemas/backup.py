"""备份管理接口契约：任务配置 / 手动触发 / 调度派发。

- 响应模型继承 `BaseSchema`，集合字段以 `Annotated[集合类, CONTRACT_COLLECTION]` 标注；
- 请求模型不设会触发 422 的业务约束（由服务层按 10001 / 70002 校验）；
- 雪花 ID 一律字符串输出，不返回凭据、连接串、本地路径或任务备注之外的敏感字段。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr
from bms_core.schemas.pagination import BasePageResponse

__all__ = [
    "BackupDispatchFailure",
    "BackupDispatchResult",
    "BackupLogItem",
    "BackupLogPage",
    "BackupTaskCreateRequest",
    "BackupTaskItem",
    "BackupTaskPage",
    "BackupTaskUpdateRequest",
    "BackupTriggerResult",
]


class BackupTaskItem(BaseSchema):
    """备份任务条目（列表 / 新增 / 修改同构）。"""

    model_config = ConfigDict(from_attributes=True)

    id: SnowflakeIdStr = Field(description="任务主键")
    name: str = Field(description="任务名称（唯一）")
    cron: str = Field(description="调度表达式（标准 5 段 UTC）")
    target: str = Field(description="备份目标（db / minio）")
    retention_days: int = Field(description="备份产物保留天数")
    status: str = Field(description="任务状态（enabled / disabled）")
    next_run_at: datetime | None = Field(default=None, description="下次到期时间（UTC；停用为 null）")
    last_run_at: datetime | None = Field(default=None, description="最近一次触发 / 派发时间（UTC）")
    remark: str | None = Field(default=None, description="备注")
    version: int = Field(description="乐观锁版本")
    created_at: datetime = Field(description="创建时间（UTC）")
    updated_at: datetime = Field(description="更新时间（UTC）")


class BackupTaskPage(BasePageResponse[BackupTaskItem]):
    """备份任务分页响应。"""


class BackupLogItem(BaseSchema):
    """备份执行记录条目（查询列表 / 恢复演练登记响应同构）。"""

    model_config = ConfigDict(from_attributes=True)

    id: SnowflakeIdStr = Field(description="执行记录主键")
    task_id: SnowflakeIdStr = Field(description="备份任务主键")
    task_name: str | None = Field(default=None, description="备份任务名称（任务已软删为空）")
    target: str = Field(description="执行时目标快照（db / minio）")
    trigger_source: str = Field(description="触发来源（schedule / manual）")
    status: str = Field(description="执行状态（running / success / failed / skipped）")
    file_key: str | None = Field(default=None, description="备份产物对象 key（不返回本地路径）")
    size: int | None = Field(default=None, description="备份产物字节数")
    cost_time: int | None = Field(default=None, description="耗时（毫秒）")
    started_at: datetime | None = Field(default=None, description="实际开始时间（UTC）")
    finished_at: datetime | None = Field(default=None, description="完成时间（UTC）")
    error_msg: str | None = Field(default=None, description="失败摘要（已脱敏并按 512 截断）")
    retention_until: datetime | None = Field(default=None, description="产物保留到期时刻（UTC）")
    disposed_at: datetime | None = Field(default=None, description="过期产物清理时刻（UTC）")
    restore_verified_at: datetime | None = Field(
        default=None, description="恢复演练验证时间（UTC；仅成功状态记录可登记）"
    )
    created_at: datetime = Field(description="创建时间（UTC）")
    updated_at: datetime = Field(description="更新时间（UTC）")
    version: int = Field(description="乐观锁版本")


class BackupLogPage(BasePageResponse[BackupLogItem]):
    """备份执行记录分页响应。"""


class BackupTaskCreateRequest(BaseSchema):
    """新增备份任务（字段校验在服务层按业务错误码返回）。"""

    name: str = Field(default="", description="任务名称（去首尾空白后 1~128 字符，唯一）")
    cron: str = Field(default="", description="调度表达式（标准 5 段 UTC）")
    target: str = Field(default="db", description="备份目标（db / minio）")
    retention_days: int | None = Field(default=None, description="保留天数（缺省取 BackupConfig 默认值）")
    status: str = Field(default="enabled", description="初始状态（enabled / disabled）")
    remark: str | None = Field(default=None, description="备注（最长 4000 字符）")


class BackupTaskUpdateRequest(BaseSchema):
    """修改备份任务（乐观锁：`version` 必填；省略字段不修改）。"""

    name: str | None = Field(default=None, description="任务名称（去首尾空白后 1~128 字符，唯一）")
    cron: str | None = Field(default=None, description="调度表达式（标准 5 段 UTC）")
    target: str | None = Field(default=None, description="备份目标（db / minio）")
    retention_days: int | None = Field(default=None, description="保留天数（1~3650）")
    status: str | None = Field(default=None, description="任务状态（enabled / disabled；启停）")
    remark: str | None = Field(default=None, description="备注（最长 4000 字符）")
    version: int = Field(ge=1, description="乐观锁版本（取当前条目的 version）")


class BackupTriggerResult(BaseSchema):
    """手动触发结果（执行记录已落库并提交作业）。"""

    task_id: SnowflakeIdStr = Field(description="备份任务主键")
    log_id: SnowflakeIdStr = Field(description="本次执行记录主键")
    job_id: SnowflakeIdStr = Field(description="平台作业主键")


class BackupDispatchFailure(BaseSchema):
    """调度派发失败明细。"""

    task_id: SnowflakeIdStr = Field(description="备份任务主键")
    error: str = Field(description="异常类名（不含堆栈与敏感值）")


class BackupDispatchResult(BaseSchema):
    """调度派发结果汇总。"""

    scanned: int = Field(description="本轮到期候选数")
    dispatched: int = Field(description="成功建记录并提交作业数")
    skipped: int = Field(description="已有执行中 / 锁被占 / 抢占失败跳过数")
    failed: int = Field(description="提交或锁异常失败数")
    failures: Annotated[ConcurrentStableList[BackupDispatchFailure], CONTRACT_COLLECTION] = Field(
        description="失败明细（按任务主键定位）"
    )
