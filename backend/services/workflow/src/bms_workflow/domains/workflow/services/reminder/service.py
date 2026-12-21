"""待办超时提醒编排服务（04_02）：到期扫描、提醒去重、失败记录与终态清理。

- 候选：`wf_task.status=pending`、`wf_instance.status=running`、`deadline <= now`、两端未软删，
  且提醒记录（`reminder_key="deadline"`）不存在或为 `failed`；
- 单条提醒在单事务内完成：锁任务行 → 复查状态与查重 → 写 `wf_task_reminder(sent)` 与
  `notification.requested` 发件箱（原子插入后重读落库结果，不依赖驱动 rowcount）；失败另事务写 /
  更新 `failed` 行并计入 `failed`；
- 不自动通过、不改任务 / 实例 / 节点状态、不写 `wf_record` 与 `wf.*` 业务事件；
- 保留期清理仅软删已 `sent` 且关联任务非 `pending` 或实例终态的提醒记录。
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.metrics.base import BaseMetrics
from bms_core.models.base import utc_now
from bms_core.notification.request import enqueue_notification_request
from bms_core.outbox.base import BaseOutboxStore
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.reminder import WfTaskReminderRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.engine_service import (
    METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS,
    METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL,
    SessionOpener,
)
from bms_workflow.domains.workflow.services.publishing import (
    InstanceEventContext,
    build_task_timeout_notification,
)

__all__ = [
    "TASK_REMINDER_KEY_DEADLINE",
    "TASK_REMINDER_RETENTION_DEFAULT_DAYS",
    "TASK_SCAN_BATCH_DEFAULT",
    "TaskScanSummary",
    "WorkflowTaskReminderService",
    "threshold_days_of",
]

TASK_REMINDER_KEY_DEADLINE = "deadline"
"""到期提醒键（同一待办同一键只提醒一次）。"""

TASK_SCAN_BATCH_DEFAULT = 200
"""单次待办扫描作业最多处理到期候选数（默认；配置节 `task_scan_batch_size`）。"""

TASK_REMINDER_RETENTION_DEFAULT_DAYS = 30
"""终态提醒记录保留天数（默认；配置节 `task_reminder_retention_days`）。"""

ERROR_MESSAGE_MAX_CHARS = 512
"""失败原因截断上限（码点，对齐 `wf_task_reminder.error_message` 列长）。"""

_LOGGER = get_logger("bms.workflow.engine")


@dataclass(frozen=True)
class TaskScanSummary(BaseValueObject):
    """待办超时扫描摘要（作业结果 output 同字段）。"""

    scanned: int = 0
    """本轮候选处理数（含跳过 / 失败）。"""

    reminded: int = 0
    """成功发出提醒数。"""

    skipped: int = 0
    """跳过数（状态变化 / 已提醒 / 无租户等）。"""

    failed: int = 0
    """失败数（异常已落 `failed` 记录）。"""

    cleaned: int = 0
    """保留期清理软删数。"""


def threshold_days_of(*, deadline: datetime, created_at: datetime) -> int:
    """按实际超时时长换算阈值天数（向上取整，最小 1）。

    Args:
        deadline: 截止时间（UTC naive）。
        created_at: 任务创建时间（UTC naive）。

    Returns:
        int: 阈值天数（≥1）。
    """
    delta_seconds = (deadline - created_at).total_seconds()
    if delta_seconds <= 0:
        return 1
    return max(1, math.ceil(delta_seconds / 86400))


class WorkflowTaskReminderService(BaseFrameworkObject):
    """待办超时扫描与提醒服务（依赖注入：会话开启器 / 发件箱 / 时钟 / 指标）。"""

    def __init__(
        self,
        *,
        sessions: SessionOpener,
        outbox: BaseOutboxStore | None = None,
        clock: Callable[[], datetime] = utc_now,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化服务。

        Args:
            sessions: 会话开启器（每次短读 / 写事务新建会话）。
            outbox: 事务性发件箱（None 时 `enqueue_notification_request` 取默认 SQL 发件箱）。
            clock: UTC 时钟（测试可注入固定时间）。
            metrics: 指标出口（可选；None 不记录）。
        """
        self._sessions = sessions
        self._outbox = outbox
        self._clock = clock
        self._metrics = metrics

    async def scan_due_tasks(
        self,
        *,
        job_ref: str = "",
        tenant_id: str | None = None,
        limit: int = TASK_SCAN_BATCH_DEFAULT,
        retention_days: int = TASK_REMINDER_RETENTION_DEFAULT_DAYS,
    ) -> TaskScanSummary:
        """扫描到期未处理待办、逐条发提醒并顺带清理终态提醒记录。

        Args:
            job_ref: 作业引用（日志与作业摘要串联）。
            tenant_id: 当前租户主键字符串（None 跳过提醒并告警，不阻断扫描）。
            limit: 单轮最多处理到期候选数（≥1）。
            retention_days: 终态提醒记录保留天数（≥1）。

        Returns:
            TaskScanSummary: 扫描摘要（候选 / 提醒 / 跳过 / 失败 / 清理）。
        """
        started = time.perf_counter()
        now = self._clock()
        batch = max(1, int(limit))
        async with self._sessions() as session:
            candidates = await WfTaskRepository(session).list_due_for_reminder(
                now,
                limit=batch,
                reminder_key=TASK_REMINDER_KEY_DEADLINE,
            )
        scanned = 0
        reminded = 0
        skipped = 0
        failed = 0
        for task, _instance in candidates:
            scanned += 1
            task_id = int(task.id)
            try:
                outcome = await self._remind_one(task_id=task_id, tenant_id=tenant_id, now=now)
            except Exception as exc:
                failed += 1
                _LOGGER.warning(
                    "workflow_task_reminder_failed",
                    task_id=str(task_id),
                    instance_id=str(int(task.instance_id)),
                    reason=type(exc).__name__,
                    error_code=60009,
                )
                await self._record_failure(task, exc, now=now)
                continue
            if outcome == "reminded":
                reminded += 1
            else:
                skipped += 1
        cleaned = await self.cleanup_sent_reminders(retention_days=max(1, int(retention_days)), limit=batch)
        summary = TaskScanSummary(
            scanned=scanned,
            reminded=reminded,
            skipped=skipped,
            failed=failed,
            cleaned=cleaned,
        )
        await self._observe(result="error" if failed > 0 else "ok", started=started)
        _LOGGER.info(
            "workflow_task_scan",
            job_ref=job_ref,
            scanned=scanned,
            reminded=reminded,
            skipped=skipped,
            failed=failed,
            cleaned=cleaned,
        )
        return summary

    async def cleanup_sent_reminders(
        self,
        *,
        retention_days: int = TASK_REMINDER_RETENTION_DEFAULT_DAYS,
        limit: int = TASK_SCAN_BATCH_DEFAULT,
    ) -> int:
        """按保留期软删除终态提醒记录（活跃待办提醒记录永不清理）。

        Args:
            retention_days: 终态提醒记录保留天数（≥1）。
            limit: 单轮最多清理条数（≥1）。

        Returns:
            int: 实际软删除条数。
        """
        cutoff = self._clock() - timedelta(days=max(1, int(retention_days)))
        cleaned = 0
        async with self._sessions() as session, session.begin():
            repo = WfTaskReminderRepository(session)
            rows = await repo.list_cleanup_candidates(cutoff, limit=max(1, int(limit)))
            for row in rows:
                if await repo.soft_delete(int(row.id)):
                    cleaned += 1
        return cleaned

    async def _remind_one(self, *, task_id: int, tenant_id: str | None, now: datetime) -> str:
        """对单条候选待办执行提醒（单事务）；返回 `reminded` / `skipped`。

        Args:
            task_id: 任务主键。
            tenant_id: 当前租户主键字符串（None 跳过并告警）。
            now: 当前时刻（UTC naive）。

        Returns:
            str: `reminded` 或 `skipped`。

        Raises:
            Exception: 写库 / 发件箱写入失败（由调用方计入 `failed` 并记录失败）。
        """
        if not tenant_id:
            _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="tenant_missing")
            return "skipped"
        async with self._sessions() as session, session.begin():
            task_repo = WfTaskRepository(session)
            task = await task_repo.get_for_update(task_id)
            if task is None or task.status != "pending" or task.deadline is None or task.deadline > now:
                _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="state_not_allowed")
                return "skipped"
            instance = await WfInstanceRepository(session).get(int(task.instance_id))
            if instance is None or instance.status != "running":
                _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="state_not_allowed")
                return "skipped"
            reminder_repo = WfTaskReminderRepository(session)
            existing = await reminder_repo.get_by_task_key(task_id, TASK_REMINDER_KEY_DEADLINE)
            threshold_days = threshold_days_of(deadline=task.deadline, created_at=task.created_at)
            if existing is not None:
                if existing.status == "sent":
                    _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="reminder_exists")
                    return "skipped"
                if not await reminder_repo.mark_sent(int(existing.id), threshold_days=threshold_days, reminded_at=now):
                    _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="reminder_exists")
                    return "skipped"
            else:
                values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
                values.set("task_id", task_id)
                values.set("instance_id", int(task.instance_id))
                values.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
                values.set("threshold_days", threshold_days)
                values.set("status", "sent")
                values.set("reminded_at", now)
                # 原子插入不依赖驱动 rowcount（本机 psycopg 下 INSERT ... SELECT 恒返回 0）；
                # 以「落库后重读」判定结果，任务行锁 + 作业并发 1 保证同任务串行。
                await reminder_repo.insert_if_absent(
                    values,
                    match=reminder_repo.task_key_where(task_id, TASK_REMINDER_KEY_DEADLINE),
                )
                latest = await reminder_repo.get_by_task_key(task_id, TASK_REMINDER_KEY_DEADLINE)
                if latest is None:
                    raise RuntimeError("待办提醒记录写入失败")
                if latest.status == "sent" and latest.reminded_at != now:
                    _LOGGER.info("workflow_task_reminder_skipped", task_id=str(task_id), reason="reminder_exists")
                    return "skipped"
            context = InstanceEventContext(
                instance_id=int(instance.id),
                definition_key=str(instance.definition_key),
                definition_version=int(instance.definition_version),
                business_type=str(instance.business_type),
                business_id=str(instance.business_id),
                initiator_id=int(instance.initiator_id),
            )
            request = build_task_timeout_notification(
                context,
                task_id=task_id,
                node_name=str(task.node_name),
                assignee_id=int(task.assignee_id),
                deadline=task.deadline,
            )
            await enqueue_notification_request(session, request, tenant_id=tenant_id, outbox=self._outbox)
        return "reminded"

    async def _record_failure(self, task: WfTask, exc: Exception, *, now: datetime) -> None:
        """失败另开事务写 / 更新 `failed` 提醒记录（写库失败只告警，不阻断扫描）。

        Args:
            task: 候选任务行（提供主键 / 实例 / 截止时间）。
            exc: 本轮提醒异常。
            now: 当前时刻（UTC naive）。
        """
        task_id = int(task.id)
        message = f"{type(exc).__name__}: {exc}"[:ERROR_MESSAGE_MAX_CHARS]
        created_at = task.created_at
        deadline = task.deadline if task.deadline is not None else now
        threshold_days = threshold_days_of(deadline=deadline, created_at=created_at)
        try:
            async with self._sessions() as session, session.begin():
                repo = WfTaskReminderRepository(session)
                existing = await repo.get_by_task_key(task_id, TASK_REMINDER_KEY_DEADLINE)
                if existing is None:
                    values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
                    values.set("task_id", task_id)
                    values.set("instance_id", int(task.instance_id))
                    values.set("reminder_key", TASK_REMINDER_KEY_DEADLINE)
                    values.set("threshold_days", threshold_days)
                    values.set("status", "failed")
                    values.set("reminded_at", None)
                    values.set("error_message", message)
                    await repo.insert_if_absent(
                        values,
                        match=repo.task_key_where(task_id, TASK_REMINDER_KEY_DEADLINE),
                    )
                elif existing.status != "sent":
                    await repo.mark_failed(int(existing.id), threshold_days=threshold_days, error_message=message)
        except Exception as inner:
            _LOGGER.warning(
                "workflow_task_reminder_failure_record_failed",
                task_id=str(task_id),
                reason=type(inner).__name__,
            )

    async def _observe(self, *, result: str, started: float) -> None:
        """记录扫描指标（旁路，失败只告警）。

        Args:
            result: 结果（`ok` / `error`）。
            started: 开始时刻（`time.perf_counter()`）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        duration = max(time.perf_counter() - started, 0.0)
        total_labels: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        total_labels.set("operation", "task_scan")
        total_labels.set("result", result)
        duration_labels: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        duration_labels.set("operation", "task_scan")
        try:
            await metrics.counter(METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL, labels=total_labels)
            await metrics.histogram(METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS, value=duration, labels=duration_labels)
        except Exception:
            _LOGGER.warning("workflow_task_scan_metrics_failed", result=result)
