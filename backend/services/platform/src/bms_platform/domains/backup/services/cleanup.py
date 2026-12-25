"""备份清理服务（05_02：`platform.backup.cleanup` 作业执行体核心逻辑）。

- 先回收超时 `running` 记录（阈值 `BackupConfig.run_timeout_seconds`，按
  `coalesce(started_at, created_at)` 判断），收敛 `failed` 并写「执行超时回收」与耗时，不删除其对象；
- 再分批清理过期成功记录：删除对象存储产物（幂等）后条件回填 `disposed_at` 留痕，保留 `sys_backup_log`
  行；单条删除 / 回填失败计 `failed` 并继续其余条目，当前批出现失败后结束本轮（交作业中心重试）；
- 指标 `bms_backup_cleanup_total{result=success|failed}` 与结构化 INFO 日志；不新增锁键，
  依赖条件更新与幂等删除保证多实例 / 重试安全。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from bms_core.config.backup_config import BackupConfig
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.metrics.base import BaseMetrics
from bms_core.storage.base import BaseObjectStorage
from bms_platform.domains.backup.repositories.task import BackupLogRepository

__all__ = [
    "BACKUP_CLEANUP_BATCH_SIZE",
    "BACKUP_CLEANUP_MAX_BATCHES",
    "BACKUP_CLEANUP_METRIC",
    "BACKUP_TIMEOUT_MESSAGE",
    "BackupCleanupOutcome",
    "BackupCleanupService",
]

_LOGGER = get_logger("bms")

BACKUP_CLEANUP_BATCH_SIZE = 200
"""单批处理条数（代码常量，不新增配置键）。"""

BACKUP_CLEANUP_MAX_BATCHES = 50
"""单轮最多清理批数（防单次作业过长，剩余由下次作业继续）。"""

BACKUP_TIMEOUT_MESSAGE = "执行超时回收"
"""超时 `running` 记录回收摘要（落 `error_msg`）。"""

BACKUP_CLEANUP_METRIC = "bms_backup_cleanup_total"
"""备份清理结果计数（counter；label `result` ∈ `success` / `failed`）。"""


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，与表列同形）。

    Returns:
        datetime: 当前时刻。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _cost_ms(later: datetime, earlier: datetime) -> int:
    """计算毫秒耗时（非负）。

    Args:
        later: 结束时刻。
        earlier: 开始时刻。

    Returns:
        int: 耗时（毫秒）。
    """
    return max(0, int((later - earlier).total_seconds() * 1000))


@dataclass(frozen=True)
class BackupCleanupOutcome(BaseValueObject):
    """清理结果（作业输出摘要与说明）。"""

    reclaimed: int
    """超时 `running` 回收条数。"""

    scanned: int
    """本轮扫描的过期产物记录数。"""

    disposed: int
    """成功删除对象并回填 `disposed_at` 的条数。"""

    failed: int
    """清理失败条数（删除 / 回填异常）。"""

    batches: int = 0
    """本轮清理批数。"""

    message: str = ""
    """给运营看的一句话说明。"""


class BackupCleanupService(BaseFrameworkObject):
    """备份清理与超时回收服务（依赖可注入便于单测）。"""

    def __init__(
        self,
        log_repo: BackupLogRepository,
        session: DbSession,
        *,
        storage: BaseObjectStorage,
        metrics: BaseMetrics,
        config: BackupConfig,
        clock: Callable[[], datetime] | None = None,
        batch_size: int = BACKUP_CLEANUP_BATCH_SIZE,
    ) -> None:
        """初始化。

        Args:
            log_repo: 执行记录仓储。
            session: 平台库会话。
            storage: 统一对象存储实现（删除过期产物）。
            metrics: 指标记录器。
            config: 生效参数（`run_timeout_seconds` 作超时回收阈值）。
            clock: 时钟（测试注入；缺省当前 UTC naive）。
            batch_size: 单批条数上限（缺省 200）。
        """
        self._logs = log_repo
        self._session = session
        self._storage = storage
        self._metrics = metrics
        self._config = config
        self._clock = clock if clock is not None else _utc_now
        self._batch_size = batch_size if batch_size > 0 else BACKUP_CLEANUP_BATCH_SIZE

    async def run(self, *, batch_limit: int | None = None) -> BackupCleanupOutcome:
        """执行超时回收与过期产物清理。

        Args:
            batch_limit: 单批条数上限（None / 非正取默认 `batch_size`）。

        Returns:
            BackupCleanupOutcome: 清理结果。
        """
        limit = batch_limit if batch_limit is not None and batch_limit > 0 else self._batch_size
        now = self._clock()
        reclaimed = await self._reclaim_timeouts(now, limit=limit)
        scanned, disposed, failed, batches = await self._cleanup_expired(now, limit=limit)
        message = (
            f"备份清理完成：回收超时 running {reclaimed} 条，扫描 {scanned} 条，清理 {disposed} 个，失败 {failed} 个"
        )
        await self._record_metric(failed=failed)
        _LOGGER.info(
            "backup_cleanup_finished",
            reclaimed=reclaimed,
            scanned=scanned,
            disposed=disposed,
            failed=failed,
            batches=batches,
        )
        return BackupCleanupOutcome(
            reclaimed=reclaimed,
            scanned=scanned,
            disposed=disposed,
            failed=failed,
            batches=batches,
            message=message,
        )

    async def _reclaim_timeouts(self, now: datetime, *, limit: int) -> int:
        """回收超时 `running` 记录（单批上限；条件更新防并发重复）。

        Args:
            now: 当前时刻（UTC naive）。
            limit: 单批上限。

        Returns:
            int: 成功回收条数。
        """
        cutoff = now - timedelta(seconds=self._config.run_timeout_seconds)
        reclaimed = 0
        async with self._session.begin():
            stale = await self._logs.list_running_before(cutoff, limit=limit)
            for row in stale:
                base = row.started_at if row.started_at is not None else row.created_at
                if await self._logs.mark_timeout_reclaimed(
                    int(row.id),
                    message=BACKUP_TIMEOUT_MESSAGE,
                    cost_time=_cost_ms(now, base),
                    finished_at=now,
                    now=now,
                ):
                    reclaimed += 1
        return reclaimed

    async def _cleanup_expired(self, now: datetime, *, limit: int) -> tuple[int, int, int, int]:
        """分批清理过期成功记录的产物并回填 `disposed_at`。

        Args:
            now: 当前时刻（UTC naive）。
            limit: 单批上限。

        Returns:
            tuple[int, int, int, int]: （扫描条数 / 已清理条数 / 失败条数 / 批数）。
        """
        scanned = 0
        disposed = 0
        failed = 0
        batches = 0
        for _ in range(BACKUP_CLEANUP_MAX_BATCHES):
            async with self._session.begin():
                candidates = await self._logs.list_expired_success(now, limit=limit)
            if not candidates:
                break
            batches += 1
            batch_failed = 0
            for row in candidates:
                log_id = int(row.id)
                file_key = cast("str", row.file_key)
                scanned += 1
                try:
                    await self._storage.delete(file_key)
                    async with self._session.begin():
                        marked = await self._logs.mark_disposed(log_id, now=now)
                except Exception as exc:
                    failed += 1
                    batch_failed += 1
                    _LOGGER.warning(
                        "backup_cleanup_item_failed",
                        log_id=log_id,
                        error_type=type(exc).__name__,
                    )
                    continue
                if marked:
                    disposed += 1
            if batch_failed > 0 or len(candidates) < limit:
                break
        return scanned, disposed, failed, batches

    async def _record_metric(self, *, failed: int) -> None:
        """记录清理结果指标（指标失败只告警，不影响清理结论）。

        Args:
            failed: 本轮失败条数（决定 `result` 标签）。
        """
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict({"result": "failed" if failed > 0 else "success"})
        try:
            await self._metrics.counter(BACKUP_CLEANUP_METRIC, value=1.0, labels=labels)
        except Exception as exc:
            _LOGGER.warning("backup_cleanup_metrics_failed", error_type=type(exc).__name__)
