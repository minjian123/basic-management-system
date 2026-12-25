"""备份执行记录查询与恢复演练登记服务（05_03）。

- **查询**：按任务 / 目标 / 状态 / 开始时间范围筛选分页，固定 `id DESC`；`task_name` 同库批量补取；
- **恢复演练登记**：仅成功且未软删记录可登记 `restore_verified_at`（非成功 / 不存在 `94005`）；
  未带幂等键重复登记更新为最新验证时刻；`Idempotency-Key` 可选（1~64 位受限字符），
  同键回放首次结果、处理中 `10004`、幂等存储不可用 `10012`；
- **事务**：平台库工作单元；操作日志由接口层中间件自动留痕，`sys_backup_log` 不纳入字段级审计。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import (
    BackupRestoreVerifyInvalidError,
    ConcurrentConflictError,
    RedisUnavailableError,
)
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.idempotency.base import IdempotencyStore, build_idempotency_key
from bms_core.models.platform.backup import BACKUP_LOG_STATUS_SUCCESS, SysBackupLog
from bms_platform.domains.backup.repositories.task import BackupLogRepository, BackupTaskRepository
from bms_platform.domains.backup.schemas.backup import BackupLogItem, BackupLogPage
from bms_platform.domains.backup.services.common import validate_idempotency_key

__all__ = ["BACKUP_RESTORE_IDEMPOTENCY_TTL", "BackupLogService"]

_LOGGER = get_logger("bms")

BACKUP_RESTORE_IDEMPOTENCY_TTL = 86400
"""恢复演练登记幂等结果保留时长（秒，24 小时）。"""


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，与表列同形）。

    Returns:
        datetime: 当前时刻。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def _to_item(log: SysBackupLog, task_name: str | None) -> BackupLogItem:
    """ORM 记录 + 任务名 → 响应条目。

    Args:
        log: 执行记录。
        task_name: 任务名称（任务已删为空）。

    Returns:
        BackupLogItem: 响应条目。
    """
    item = BackupLogItem.model_validate(log)
    return item.model_copy(update={"task_name": task_name})


class BackupLogService(BaseFrameworkObject):
    """备份执行记录查询与恢复演练登记服务（事务边界由工作单元开启）。"""

    def __init__(
        self,
        log_repo: BackupLogRepository,
        task_repo: BackupTaskRepository,
        uow: UnitOfWork,
        *,
        idempotency: IdempotencyStore,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """初始化。

        Args:
            log_repo: 执行记录仓储。
            task_repo: 任务仓储（批量补取任务名）。
            uow: 平台库工作单元。
            idempotency: 幂等存储（恢复演练登记结果回放）。
            clock: 时钟（测试注入；缺省当前 UTC naive）。
        """
        self._logs = log_repo
        self._tasks = task_repo
        self._uow = uow
        self._idempotency = idempotency
        self._clock = clock if clock is not None else _utc_now

    async def page(
        self,
        *,
        page: int,
        size: int,
        task_id: int | None = None,
        target: str | None = None,
        status: str | None = None,
        started_from: datetime | None = None,
        started_to: datetime | None = None,
    ) -> BackupLogPage:
        """分页查询备份执行记录（筛选 + 固定主键倒序 + 任务名补取）。

        Args:
            page: 页码（从 1 起）。
            size: 每页条数。
            task_id: 任务主键精确筛选。
            target: 目标精确筛选。
            status: 状态精确筛选。
            started_from: 开始时间下限（UTC 闭区间）。
            started_to: 开始时间上限（UTC 闭区间）。

        Returns:
            BackupLogPage: 分页结果。
        """
        async with self._uow.begin():
            rows, total = await self._logs.page_filtered(
                page=page,
                size=size,
                task_id=task_id,
                target=target,
                status=status,
                started_from=started_from,
                started_to=started_to,
            )
            items = await self._items(rows)
        return BackupLogPage(list=items, total=total, page=page, size=size)

    async def restore_verify(
        self,
        log_id: int,
        *,
        idempotency_key: str | None = None,
    ) -> BackupLogItem:
        """登记恢复演练验证时间（仅成功记录；可选幂等键回放首次结果）。

        Args:
            log_id: 执行记录主键。
            idempotency_key: 请求头 `Idempotency-Key`（可选）。

        Returns:
            BackupLogItem: 登记后的执行记录条目。

        Raises:
            ParamError: 幂等键形态非法（`10001`）。
            BackupRestoreVerifyInvalidError: 记录不存在或非成功状态（`94005`）。
            ConcurrentConflictError: 同一幂等键的登记正在处理中（`10004`）。
            RedisUnavailableError: 幂等存储不可用（`10012`）。
        """
        raw_key = validate_idempotency_key(idempotency_key)
        header_idem_key = f"backup:restore:{log_id}:{raw_key}" if raw_key else None
        idem_scope = build_idempotency_key(key=header_idem_key, tenant=None) if header_idem_key else None
        idem_claimed = False
        if idem_scope is not None:
            try:
                claimed = await self._idempotency.begin(idem_scope, ttl=BACKUP_RESTORE_IDEMPOTENCY_TTL)
                if not claimed:
                    cached = await self._idempotency.load(idem_scope)
                    if cached is None:
                        raise ConcurrentConflictError("同一幂等键的恢复演练登记正在处理中")
                    return BackupLogItem.model_validate(cached)
                idem_claimed = True
            except ConcurrentConflictError:
                raise
            except Exception as exc:
                _LOGGER.warning(
                    "backup_restore_verify_idempotency_unavailable",
                    log_id=log_id,
                    error_type=type(exc).__name__,
                )
                raise RedisUnavailableError("恢复演练登记幂等存储不可用") from exc
        try:
            item = await self._verify_in_transaction(log_id)
            if idem_scope is not None:
                try:
                    await self._idempotency.save(
                        idem_scope,
                        item.model_dump(mode="json"),
                        ttl=BACKUP_RESTORE_IDEMPOTENCY_TTL,
                    )
                    idem_claimed = False
                except Exception as exc:
                    _LOGGER.warning(
                        "backup_restore_verify_idempotency_save_failed",
                        log_id=log_id,
                        error_type=type(exc).__name__,
                    )
                    await self._safe_release_idempotency(idem_scope)
                    idem_claimed = False
            _LOGGER.info("backup_restore_verified", log_id=log_id, task_id=int(item.task_id))
            return item
        finally:
            if idem_claimed and idem_scope is not None:
                await self._safe_release_idempotency(idem_scope)

    async def _verify_in_transaction(self, log_id: int) -> BackupLogItem:
        """事务内校验成功状态、写验证时间并回读条目。

        Args:
            log_id: 执行记录主键。

        Returns:
            BackupLogItem: 登记后的执行记录条目。

        Raises:
            BackupRestoreVerifyInvalidError: 记录不存在 / 非成功状态 / 并发状态变化（`94005`）。
        """
        now = self._clock()
        async with self._uow.begin():
            log = await self._logs.get(log_id)
            if log is None or log.status != BACKUP_LOG_STATUS_SUCCESS:
                raise BackupRestoreVerifyInvalidError(f"仅成功状态的备份记录可登记恢复演练：{log_id}")
            updated = await self._logs.mark_restore_verified(log_id, now=now)
            if not updated:
                raise BackupRestoreVerifyInvalidError(f"备份记录状态已变化，无法登记恢复演练：{log_id}")
            detail = await self._logs.get(log_id)
            if detail is None:  # pragma: no cover - 同一事务内刚更新的未软删行必然可读
                raise BackupRestoreVerifyInvalidError(f"备份记录不存在：{log_id}")
            items = await self._items(ConcurrentStableList((detail,)))
            item = items[0]
        return item

    async def _items(self, rows: ConcurrentStableList[SysBackupLog]) -> ConcurrentStableList[BackupLogItem]:
        """批量补取任务名并组装条目。

        Args:
            rows: 当页执行记录。

        Returns:
            ConcurrentStableList[BackupLogItem]: 响应条目（顺序与入参一致）。
        """
        task_ids: ConcurrentStableSet[int] = ConcurrentStableSet()
        for row in rows:
            task_ids.add(int(row.task_id))
        names: ConcurrentStableDict[int, str] = await self._tasks.names_by_ids(ConcurrentStableList(task_ids))
        return ConcurrentStableList(_to_item(row, names.get(int(row.task_id))) for row in rows)

    async def _safe_release_idempotency(self, key: str) -> None:
        """尽力释放幂等键（失败只告警，不掩盖原始异常）。

        Args:
            key: 幂等键。
        """
        try:
            await self._idempotency.release(key)
        except Exception as exc:
            _LOGGER.warning("backup_restore_verify_idempotency_release_failed", error_type=type(exc).__name__)
