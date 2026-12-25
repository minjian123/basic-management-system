"""备份域作业：`platform.backup.run` 最小占位 handler（05_01）。

05_01 只负责任务配置与手动触发提交；真实备份执行器、失败指标与 `platform.backup.cleanup` 归 05_02。
占位 handler 存在只为保证作业类型声明与处理器对齐、worker 可启动；被误执行时仅把对应 `running`
记录收敛为 `failed`（错误摘要写「备份执行器归 05_02 接入」）并返回不可重试失败，不执行任何备份动作。
"""

from __future__ import annotations

from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.db.session import DbSession
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.spec import now_utc
from bms_platform.domains.backup.repositories.task import BackupLogRepository

__all__ = ["BACKUP_PLACEHOLDER_MESSAGE", "BackupRunJob"]

BACKUP_PLACEHOLDER_MESSAGE = "备份执行器归 05_02 接入"
"""占位 handler 收敛失败记录与返回结果的统一摘要。"""


class BackupRunJob(BaseJobHandler):
    """备份执行作业（05_01 最小占位；05_02 替换为真实执行器）。"""

    job_type = "platform.backup.run"
    description = "执行备份任务（任务 / 记录 / 幂等标识；05_01 占位，05_02 替换真实执行器）"

    async def run(self, ctx: JobContext) -> JobResult:
        """占位执行：仅收敛记录为 failure，不执行备份。

        Args:
            ctx: 作业上下文（负载含 `log_id`）。

        Returns:
            JobResult: 不可重试失败（提示备份执行器归 05_02 接入）。
        """
        raw_log_id = ctx.payload.get("log_id")
        try:
            log_id = int(str(raw_log_id)) if raw_log_id is not None and str(raw_log_id).strip() else None
        except ValueError:
            log_id = None
        if log_id is not None:
            async with ctx.session() as session, session.begin():
                await BackupLogRepository(cast("DbSession", session)).mark_placeholder_failed(
                    log_id,
                    message=BACKUP_PLACEHOLDER_MESSAGE,
                    now=now_utc(),
                )
        output: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"log_id": log_id, "placeholder": True} if log_id is not None else {"placeholder": True}
        )
        return JobResult.failed(BACKUP_PLACEHOLDER_MESSAGE, retryable=False, output=output)
