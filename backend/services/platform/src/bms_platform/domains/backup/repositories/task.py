"""备份管理域仓储：任务配置与执行记录（平台库 `bms_platform`）。

- 两表为平台级跨租户治理数据（不设 `tenant_id`），按 archive 域平台库仓储口径直接持有平台库会话，
  不叠租户 / 数据范围过滤；事务边界归调用方（服务经工作单元开启）；
- 仓储只 `flush` 不 `commit`；写操作保留字段（审计 / 版本）由本层统一维护。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, func, or_, select, update

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.models.platform.backup import (
    BACKUP_LOG_STATUS_FAILED,
    BACKUP_LOG_STATUS_RUNNING,
    BACKUP_TASK_STATUS_ENABLED,
    SysBackupLog,
    SysBackupTask,
)

__all__ = ["BackupLogRepository", "BackupTaskRepository"]

_ERROR_MSG_MAX_LENGTH = 512
"""`sys_backup_log.error_msg` 截断上限（与表文件一致）。"""


def _truncate_error(message: str) -> str:
    """按表列上限截断错误摘要。

    Args:
        message: 原始摘要。

    Returns:
        str: 截断后摘要（≤512 字符）。
    """
    return message if len(message) <= _ERROR_MSG_MAX_LENGTH else message[:_ERROR_MSG_MAX_LENGTH]


class BackupTaskRepository(BaseFrameworkObject):
    """备份任务读写（事务边界归调用方）。"""

    def __init__(self, session: DbSession) -> None:
        """初始化。

        Args:
            session: 平台库会话。
        """
        self._session = session

    async def get(self, task_id: int) -> SysBackupTask | None:
        """按主键取未软删任务。

        Args:
            task_id: 任务主键。

        Returns:
            SysBackupTask | None: 命中返回任务。
        """
        result = await self._session.execute(
            select(SysBackupTask).where(
                SysBackupTask.id == task_id,
                SysBackupTask.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def get_by_name(self, name: str) -> SysBackupTask | None:
        """按名称取未软删任务（判重用）。

        Args:
            name: 任务名称。

        Returns:
            SysBackupTask | None: 命中返回任务。
        """
        result = await self._session.execute(
            select(SysBackupTask).where(
                SysBackupTask.name == name,
                SysBackupTask.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def page_filtered(
        self,
        *,
        page: int,
        size: int,
        name: str | None = None,
        status: str | None = None,
        target: str | None = None,
    ) -> tuple[ConcurrentStableList[SysBackupTask], int]:
        """按名称关键字 / 状态 / 目标筛选分页（固定 `id DESC`）。

        Args:
            page: 页码（从 1 起）。
            size: 每页条数。
            name: 名称关键字（模糊匹配）。
            status: 状态精确匹配。
            target: 目标精确匹配。

        Returns:
            tuple[ConcurrentStableList[SysBackupTask], int]: （当页记录, 总数）。
        """
        conditions: ConcurrentStableList[Any] = ConcurrentStableList((SysBackupTask.deleted_at.is_(None),))
        if name:
            conditions.add(SysBackupTask.name.contains(name, autoescape=True))
        if status:
            conditions.add(SysBackupTask.status == status)
        if target:
            conditions.add(SysBackupTask.target == target)
        total = int(
            (
                await self._session.execute(select(func.count()).select_from(SysBackupTask).where(*conditions))
            ).scalar_one()
        )
        rows = (
            (
                await self._session.execute(
                    select(SysBackupTask)
                    .where(*conditions)
                    .order_by(SysBackupTask.id.desc())
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows), total

    async def add(self, task: SysBackupTask) -> SysBackupTask:
        """新增任务并 flush（取得主键与默认字段）。

        Args:
            task: 任务实体。

        Returns:
            SysBackupTask: 已落库任务。
        """
        self._session.add(task)
        await self._session.flush()
        return task

    async def update_checked(
        self,
        task_id: int,
        *,
        expected_version: int,
        now: datetime,
        **values: object,
    ) -> bool:
        """带乐观锁的字段更新（`version` 不匹配即拒绝）。

        Args:
            task_id: 任务主键。
            expected_version: 期望版本。
            now: 当前时刻（UTC naive）。
            **values: 待更新业务列值。

        Returns:
            bool: 更新成功 True；版本不匹配 / 不存在 / 已软删 False。
        """
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(values)
        payload.set("updated_at", now)
        payload.set("updated_by", current_user_id.get())
        payload.set("version", expected_version + 1)
        statement = (
            update(SysBackupTask)
            .where(
                SysBackupTask.id == task_id,
                SysBackupTask.version == expected_version,
                SysBackupTask.deleted_at.is_(None),
            )
            .values(**payload)
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1

    async def touch_last_run(self, task_id: int, now: datetime) -> bool:
        """记录最近一次触发 / 派发时间（不做版本条件，避免并发编辑阻断应急触发）。

        Args:
            task_id: 任务主键。
            now: 触发 / 派发时刻（UTC naive）。

        Returns:
            bool: 命中未软删任务 True。
        """
        statement = (
            update(SysBackupTask)
            .where(SysBackupTask.id == task_id, SysBackupTask.deleted_at.is_(None))
            .values(
                last_run_at=now,
                updated_at=now,
                updated_by=current_user_id.get(),
                version=SysBackupTask.version + 1,
            )
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1

    async def list_due(self, *, now: datetime, limit: int) -> ConcurrentStableList[SysBackupTask]:
        """取到期启用任务（未软删、启用、`next_run_at` 为空或已到期）。

        Args:
            now: 当前时刻（UTC naive）。
            limit: 单批上限。

        Returns:
            ConcurrentStableList[SysBackupTask]: 候选任务（排期早者在前、空排期优先）。
        """
        statement = (
            select(SysBackupTask)
            .where(
                SysBackupTask.deleted_at.is_(None),
                SysBackupTask.status == BACKUP_TASK_STATUS_ENABLED,
                or_(SysBackupTask.next_run_at.is_(None), SysBackupTask.next_run_at <= now),
            )
            .order_by(
                SysBackupTask.next_run_at.is_(None).desc(),
                SysBackupTask.next_run_at.asc(),
                SysBackupTask.id.asc(),
            )
            .limit(limit)
        )
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def claim_due(self, task_id: int, *, next_run_at: datetime, now: datetime) -> bool:
        """条件 UPDATE 抢占到期任务（推进排期与最近派发时间）。

        Args:
            task_id: 任务主键。
            next_run_at: 抢占成功后的下次到期时刻。
            now: 当前时刻（UTC naive）。

        Returns:
            bool: 抢占成功 True；已被其他派发抢先 / 已停用 / 已删 False。
        """
        statement = (
            update(SysBackupTask)
            .where(
                SysBackupTask.id == task_id,
                SysBackupTask.deleted_at.is_(None),
                SysBackupTask.status == BACKUP_TASK_STATUS_ENABLED,
                or_(SysBackupTask.next_run_at.is_(None), SysBackupTask.next_run_at <= now),
            )
            .values(
                next_run_at=next_run_at,
                last_run_at=now,
                updated_at=now,
                updated_by=current_user_id.get(),
                version=SysBackupTask.version + 1,
            )
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1


class BackupLogRepository(BaseFrameworkObject):
    """备份执行记录读写（事务边界归调用方）。"""

    def __init__(self, session: DbSession) -> None:
        """初始化。

        Args:
            session: 平台库会话。
        """
        self._session = session

    async def get(self, log_id: int) -> SysBackupLog | None:
        """按主键取未软删执行记录。

        Args:
            log_id: 记录主键。

        Returns:
            SysBackupLog | None: 命中返回记录。
        """
        result = await self._session.execute(
            select(SysBackupLog).where(SysBackupLog.id == log_id, SysBackupLog.deleted_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def has_running(self, task_id: int) -> bool:
        """同任务是否存在执行中（`running`）记录。

        Args:
            task_id: 任务主键。

        Returns:
            bool: 存在 True。
        """
        result = await self._session.execute(
            select(SysBackupLog.id)
            .where(
                SysBackupLog.task_id == task_id,
                SysBackupLog.status == BACKUP_LOG_STATUS_RUNNING,
                SysBackupLog.deleted_at.is_(None),
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def add(self, log: SysBackupLog) -> SysBackupLog:
        """新增执行记录并 flush（取得主键）。

        Args:
            log: 执行记录实体。

        Returns:
            SysBackupLog: 已落库记录。
        """
        self._session.add(log)
        await self._session.flush()
        return log

    async def mark_placeholder_failed(
        self,
        log_id: int,
        *,
        message: str,
        now: datetime,
    ) -> bool:
        """占位 handler 将仍为 `running` 的记录收敛为 `failed`。

        Args:
            log_id: 执行记录主键。
            message: 失败摘要（按 512 截断）。
            now: 收敛时刻（UTC naive）。

        Returns:
            bool: 记录原为 `running` 并成功收敛 True。
        """
        statement = (
            update(SysBackupLog)
            .where(
                SysBackupLog.id == log_id,
                SysBackupLog.status == BACKUP_LOG_STATUS_RUNNING,
                SysBackupLog.deleted_at.is_(None),
            )
            .values(
                status=BACKUP_LOG_STATUS_FAILED,
                error_msg=_truncate_error(message),
                finished_at=now,
                updated_at=now,
                updated_by=current_user_id.get(),
                version=SysBackupLog.version + 1,
            )
        )
        result = cast("CursorResult[Any]", await self._session.execute(statement))
        return result.rowcount == 1
