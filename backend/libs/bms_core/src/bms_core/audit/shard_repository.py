"""审计分片仓储（基座）：分片台账、运行期建表、链尾读取、写入与查询（06_01 / 06_02 上移）。

06_02 把分片结构与仓储从 `platform.domains.log` 上移到基座——操作 / 登录日志（`log` 域）与字段级
变更审计（`audit` 域）共用同一份链基础设施，避免两套实现漂移。

- **建表**：`ensure_shard` 幂等建物理表 + upsert 台账（`sys_audit_shard`）；分片表用独立
  `MetaData` 声明，不污染 `Base.metadata`。
- **链尾**：`last_hash_before` 从更早分片中取同租户最后一条 `record_hash`（无则空串 → 链头）。
- **查询**：台账定位分片集合后 `UNION ALL` 合并，按 `(occurred_at, id)` 倒序分页；详情由雪花 ID
  反解月份直接定位单一分片。
- 事务边界归调用方（消费处理器 / 查询服务）；本类只 `execute` / `flush`。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn, cast

from sqlalchemy import Table, case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from bms_core.audit.observability import record_shard_query_rejected
from bms_core.audit.shards import (
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPEN,
    LOG_TYPE_OPERATION,
    LOGIC_TABLES,
    build_shard_table,
    shard_table_name,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.db.sync import SyncSession
from bms_core.metrics.base import BaseMetrics
from bms_core.models.platform.archive import SysArchiveChainTail
from bms_core.models.platform.log import SHARD_STATUS_ACTIVE, SHARD_STATUS_ARCHIVED, SysAuditShard
from bms_core.sharding.months import month_key, month_shift
from bms_core.sharding.query import (
    CROSS_SHARD_LEDGER_ACTIVE,
    SHARD_QUERY_REASON_INVALID_RESULT,
    SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
    SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
    CrossShardQueryRecord,
    ShardQuerySpec,
    require_shard_key,
    shard_key_rejection_reason,
    shard_query_spec_rejection_reason,
    validate_shard_query_spec,
)

__all__ = [
    "OPEN_LOG_SORT_FIELDS",
    "OPEN_LOG_SORT_ORDERS",
    "LogShardRepository",
    "OpenLogStatsRaw",
    "ShardEnsureOutcome",
]

OPEN_LOG_SORT_FIELDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("occurred_at", "cost_time", "status", "id")
)
"""开放调用日志排序白名单字段（其余按参数非法 10001）。"""

OPEN_LOG_SORT_ORDERS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("asc", "desc"))
"""开放调用日志排序方向白名单。"""

_LOGGER = get_logger("bms.platform.log")


@dataclass(frozen=True)
class OpenLogStatsRaw(BaseValueObject):
    """开放调用日志聚合合计（按筛选集合，跨分片累加）。"""

    total_calls: int = 0
    """调用总数。"""

    failed_calls: int = 0
    """失败调用数（`status >= 400`）。"""

    cost_time_sum: int = 0
    """耗时合计（毫秒；仅非空耗时计入）。"""

    cost_time_count: int = 0
    """带耗时记录的条数。"""


@dataclass(frozen=True)
class ShardEnsureOutcome(BaseValueObject):
    """分片建表结果（物理表名 + 是否本次新建台账）。"""

    physical_table: str
    """物理表名。"""

    created: bool
    """是否本次新建（True = 新建并登记台账；False = 台账已存在 / 并发冲突视为已存在）。"""


class LogShardRepository(BaseFrameworkObject):
    """审计日志分片仓储（平台库会话）。"""

    def __init__(self, session: DbSession, *, metrics: BaseMetrics | None = None) -> None:
        """初始化。

        Args:
            session: 平台库会话。
            metrics: 指标器（可选；None = 不记拒绝计数）。
        """
        self._session = session
        self._metrics = metrics

    # ---- 台账 ----

    async def ledger(self, log_type: str) -> ConcurrentStableList[SysAuditShard]:
        """取某类日志的全部分片台账（按月份升序）。

        Args:
            log_type: 日志类型。

        Returns:
            ConcurrentStableList[SysAuditShard]: 台账行。
        """
        result = await self._session.execute(
            select(SysAuditShard)
            .where(SysAuditShard.log_type == log_type, SysAuditShard.deleted_at.is_(None))
            .order_by(SysAuditShard.shard_month)
        )
        return ConcurrentStableList(result.scalars().all())

    async def months(self, log_type: str) -> ConcurrentStableList[str]:
        """取某类日志已建分片月份（升序）。

        Args:
            log_type: 日志类型。

        Returns:
            ConcurrentStableList[str]: 月份键。
        """
        return ConcurrentStableList(row.shard_month for row in await self.ledger(log_type))

    async def active_months(self, log_type: str) -> ConcurrentStableList[str]:
        """取某类日志仍可扫描的分片月份（`status=active`，升序）。

        Args:
            log_type: 日志类型。

        Returns:
            ConcurrentStableList[str]: 月份键（已归档月份不在内）。
        """
        return ConcurrentStableList(
            row.shard_month for row in await self.ledger(log_type) if row.status == SHARD_STATUS_ACTIVE
        )

    async def archived_tails(self, log_type: str, month: str) -> ConcurrentStableList[SysArchiveChainTail]:
        """取已归档月份的按租户链尾（删表后校验依据，按 `tenant_key` 升序）。

        Args:
            log_type: 日志类型。
            month: 分片月份（`yyyyMM`）。

        Returns:
            ConcurrentStableList[SysArchiveChainTail]: 链尾行（无归档记录返回空）。
        """
        result = await self._session.execute(
            select(SysArchiveChainTail)
            .where(
                SysArchiveChainTail.log_type == log_type,
                SysArchiveChainTail.shard_month == month,
                SysArchiveChainTail.deleted_at.is_(None),
            )
            .order_by(SysArchiveChainTail.tenant_key)
        )
        return ConcurrentStableList(result.scalars().all())

    async def mark_archived(self, log_type: str, month: str) -> None:
        """把分片台账置为已归档（幂等；台账行保留供审计追溯）。

        Args:
            log_type: 日志类型。
            month: 分片月份（`yyyyMM`）。
        """
        row = await self._ledger_row(log_type, month)
        if row is None:
            return
        row.status = SHARD_STATUS_ARCHIVED
        await self._session.flush()

    async def months_between(self, log_type: str, start: str | None, end: str | None) -> ConcurrentStableList[str]:
        """取落在 `[start, end]` 内的分片月份（闭区间）。

        Args:
            log_type: 日志类型。
            start: 起始月份（None 不限）。
            end: 结束月份（None 不限）。

        Returns:
            ConcurrentStableList[str]: 月份键（升序）。
        """
        rows = await self.ledger(log_type)
        selected = [
            row.shard_month
            for row in rows
            if (start is None or row.shard_month >= start) and (end is None or row.shard_month <= end)
        ]
        return ConcurrentStableList(selected)

    async def active_months_between(
        self, log_type: str, start: str | None, end: str | None
    ) -> ConcurrentStableList[str]:
        """取落在 `[start, end]` 内的活跃分片月份（闭区间；跳过已归档 / 已删除）。

        Args:
            log_type: 日志类型。
            start: 起始月份（None 不限）。
            end: 结束月份（None 不限）。

        Returns:
            ConcurrentStableList[str]: 活跃月份键（升序）。
        """
        rows = await self.ledger(log_type)
        selected = [
            row.shard_month
            for row in rows
            if row.status == SHARD_STATUS_ACTIVE
            and (start is None or row.shard_month >= start)
            and (end is None or row.shard_month <= end)
        ]
        return ConcurrentStableList(selected)

    async def _ledger_row(self, log_type: str, month: str) -> SysAuditShard | None:
        """取单月台账行。"""
        result = await self._session.execute(
            select(SysAuditShard).where(
                SysAuditShard.log_type == log_type,
                SysAuditShard.shard_month == month,
                SysAuditShard.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    # ---- 建表 ----

    async def ensure_shard(self, log_type: str, month: str) -> str:
        """确保某月分片表存在（幂等；同时 upsert 台账）。

        Args:
            log_type: 日志类型。
            month: 月份键。

        Returns:
            str: 物理表名。
        """
        physical = shard_table_name(log_type, month)
        existing = await self._ledger_row(log_type, month)
        if existing is not None:
            return physical
        table = build_shard_table(log_type, physical)
        await self._create_table(table)
        row = SysAuditShard(
            log_type=log_type,
            shard_month=month,
            physical_table=physical,
            status=SHARD_STATUS_ACTIVE,
        )
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError:
            # 并发预创建：另一实例已登记同月台账 → 视为成功
            await self._session.rollback()
            _LOGGER.debug("audit_shard_ledger_conflict", log_type=log_type, month=month)
        return physical

    async def ensure_shard_outcome(self, log_type: str, month: str) -> ShardEnsureOutcome:
        """确保某月分片表存在并返回是否本次新建（内层保存点吸收并发台账冲突）。

        - 台账已存在：直接返回 `created=False`（不建表、不写台账）；
        - 台账不存在：建物理表（`checkfirst` 幂等）→ 在保存点内登记 `sys_audit_shard` 台账；
          并发实例已登记同月台账触发 `IntegrityError` 时保存点回滚并返回 `created=False`，
          不使外层事务进入失败态；
        - 既有 `ensure_shard` 行为与签名保持不变（写入 / 校验 / 归档调用面不感知本方法）。

        Args:
            log_type: 日志类型。
            month: 月份键。

        Returns:
            ShardEnsureOutcome: 物理表名与是否本次新建。
        """
        physical = shard_table_name(log_type, month)
        existing = await self._ledger_row(log_type, month)
        if existing is not None:
            return ShardEnsureOutcome(physical_table=physical, created=False)
        table = build_shard_table(log_type, physical)
        await self._create_table(table)
        try:
            async with self._session.begin_nested():
                row = SysAuditShard(
                    log_type=log_type,
                    shard_month=month,
                    physical_table=physical,
                    status=SHARD_STATUS_ACTIVE,
                )
                self._session.add(row)
                await self._session.flush()
        except IntegrityError:
            # 并发预创建：另一实例已登记同月台账 → 视为已存在（保存点已回滚，外层事务可用）
            _LOGGER.debug("audit_shard_ledger_conflict", log_type=log_type, month=month)
            return ShardEnsureOutcome(physical_table=physical, created=False)
        return ShardEnsureOutcome(physical_table=physical, created=True)

    async def _create_table(self, table: Table) -> None:
        """幂等建表（按方言走同会话连接，避免 SQLite 跨连接锁）。"""
        session = self._session
        if isinstance(session, SyncSession):
            await asyncio.to_thread(table.metadata.create_all, session.raw.get_bind(), tables=[table], checkfirst=True)
            return

        def _create(sync_session: Session) -> None:
            """异步会话的同步回调：取同一连接建表（避免 SQLite 跨连接锁）。"""
            table.metadata.create_all(sync_session.connection(), tables=[table], checkfirst=True)

        await session.run_sync(_create)

    # ---- 链与写入 ----

    async def event_exists(self, log_type: str, month: str, event_id: str) -> bool:
        """按事件 ID 判重（同分片内）。

        Args:
            log_type: 日志类型。
            month: 月份键。
            event_id: 事件 ID。

        Returns:
            bool: 已存在 True。
        """
        table = self._table(log_type, month)
        result = await self._session.execute(select(table.c.id).where(table.c.event_id == event_id).limit(1))
        return result.first() is not None

    async def event_exists_many(
        self, log_type: str, month: str, event_ids: ConcurrentStableList[str]
    ) -> ConcurrentStableFrozenSet[str]:
        """按事件 ID 批量判重（同分片内一次 `IN` 查询）。

        Args:
            log_type: 日志类型。
            month: 月份键。
            event_ids: 事件 ID 列表（空列表直接返回空集）。

        Returns:
            ConcurrentStableFrozenSet[str]: 已存在的事件 ID。
        """
        if not event_ids:
            return ConcurrentStableFrozenSet()
        table = self._table(log_type, month)
        result = await self._session.execute(select(table.c.event_id).where(table.c.event_id.in_(list(event_ids))))
        return ConcurrentStableFrozenSet(str(row[0]) for row in result)

    async def last_hash(self, log_type: str, month: str, tenant_id: int | None) -> str:
        """取同租户链尾哈希（当月优先，其次更早分片；无则空串）。

        已归档分片（物理表已删除）改读 `sys_archive_chain_tail` 链尾，不访问已删表；
        该租户在归档月份无链尾则继续更早月份。

        Args:
            log_type: 日志类型。
            month: 当前写入月份。
            tenant_id: 租户主键（None 为平台级）。

        Returns:
            str: `record_hash`；无记录返回空串。
        """
        rows = await self.ledger(log_type)
        tenant_key = "global" if tenant_id is None else str(tenant_id)
        candidates = [row for row in rows if row.shard_month <= month]
        for row in reversed(candidates):
            if row.status == SHARD_STATUS_ARCHIVED:
                for tail in await self.archived_tails(log_type, row.shard_month):
                    if tail.tenant_key == tenant_key:
                        return tail.last_record_hash
                continue
            table = self._table(log_type, row.shard_month)
            condition = table.c.tenant_id.is_(None) if tenant_id is None else table.c.tenant_id == tenant_id
            result = await self._session.execute(
                select(table.c.record_hash).where(condition).order_by(table.c.id.desc()).limit(1)
            )
            found = result.first()
            if found is not None:
                return str(found[0])
        return ""

    async def insert(self, log_type: str, month: str, values: ConcurrentStableDict[str, object]) -> None:
        """写入一条日志（调用方负责链计算与幂等判重）。

        Args:
            log_type: 日志类型。
            month: 月份键。
            values: 行值（DB 列名 → 值）。
        """
        table = self._table(log_type, month)
        await self._session.execute(table.insert().values(**dict(values)))

    async def insert_many(
        self, log_type: str, month: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
    ) -> None:
        """批量写入日志（一次 executemany；调用方负责链计算与幂等判重）。

        Args:
            log_type: 日志类型。
            month: 月份键。
            rows: 行值列表（空列表直接返回）。
        """
        if not rows:
            return
        table = self._table(log_type, month)
        await self._session.execute(table.insert(), [dict(row) for row in rows])

    # ---- 查询 ----

    @staticmethod
    def table_for(log_type: str, month: str) -> Table:
        """取分片表定义（校验服务按整月读取用）。

        Args:
            log_type: 日志类型。
            month: 月份键。

        Returns:
            Table: 分片表定义。
        """
        return build_shard_table(log_type, shard_table_name(log_type, month))

    @classmethod
    def _table(cls, log_type: str, month: str) -> Table:
        """兼容内部简写（等同 `table_for`）。"""
        return cls.table_for(log_type, month)

    async def _reject_query(
        self,
        *,
        logical_table: str,
        log_type: str,
        reason: str,
        message: str,
    ) -> NoReturn:
        """记录结构化拒绝日志与拒绝计数后抛出 `ParamError`。"""
        _LOGGER.warning(
            "audit_shard_query_rejected",
            logical_table=logical_table,
            log_type=log_type,
            reason=reason,
        )
        await record_shard_query_rejected(self._metrics, log_type=log_type, reason=reason)
        raise ParamError(message)

    async def _reject_spec(self, log_type: str, spec: ShardQuerySpec, reason: str) -> NoReturn:
        """按规格拒绝原因记录并抛 `ParamError`。"""
        raw_logical: object = cast("object", spec.logical_table)
        logical_table = raw_logical if isinstance(raw_logical, str) else ""
        await self._reject_query(
            logical_table=logical_table,
            log_type=log_type,
            reason=reason,
            message=f"分片查询被拒绝（{reason}）：{logical_table}",
        )

    async def _validated_spec(self, log_type: str, spec: ShardQuerySpec) -> CrossShardQueryRecord:
        """校验规格、声明与日志类型一致性（全部在台账 / 物理表前）。"""
        reason = shard_query_spec_rejection_reason(spec)
        if reason is not None:
            await self._reject_spec(log_type, spec, reason)
        declaration = validate_shard_query_spec(spec)
        expected_logical = LOGIC_TABLES.get(log_type)
        if expected_logical is None or spec.logical_table != expected_logical:
            await self._reject_spec(log_type, spec, SHARD_QUERY_REASON_UNKNOWN_DECLARATION)
        return declaration

    async def _resolve_months(
        self,
        log_type: str,
        spec: ShardQuerySpec,
        declaration: CrossShardQueryRecord,
    ) -> ConcurrentStableList[str]:
        """按声明台账范围解析候选月份（前后各扩一月窗口）。"""
        if spec.occurred_from is not None and spec.occurred_to is not None:
            start_month = month_key(spec.occurred_from)
            end_month = month_key(spec.occurred_to)
        elif isinstance(spec.shard_key, datetime):
            month = month_key(spec.shard_key)
            start_month = month
            end_month = month
        else:
            start_month = cast("str", spec.shard_key)
            end_month = start_month
        lower = month_shift(start_month, -1)
        upper = month_shift(end_month, 1)
        if declaration.ledger_scope == CROSS_SHARD_LEDGER_ACTIVE:
            return await self.active_months_between(log_type, lower, upper)
        return await self.months_between(log_type, lower, upper)

    async def _merge_page(
        self,
        selects: ConcurrentStableList[Any],
        *,
        sort_by: str,
        sort_order: str,
        page: int,
        size: int,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """跨分片合并计数与分页（UNION ALL + 派生表 + NULL 恒末位 + 固定 id DESC）。"""
        union = selects[0].union_all(*selects[1:]) if len(selects) > 1 else selects[0]
        ordered = union.subquery()
        total = int((await self._session.execute(select(func.count()).select_from(ordered))).scalar_one())
        sort_column = ordered.c[sort_by]
        null_last = case((sort_column.is_(None), 1), else_=0).asc()
        direction = sort_column.asc() if sort_order == "asc" else sort_column.desc()
        offset = (page - 1) * size
        statement = select(ordered).order_by(null_last, direction, ordered.c.id.desc()).offset(offset).limit(size)
        result = await self._session.execute(statement)
        return ConcurrentStableList(ConcurrentStableDict(dict(row)) for row in result.mappings().all()), total

    async def page_operation(
        self,
        spec: ShardQuerySpec,
        *,
        user_id: int | None,
        module: str | None,
        action: str | None,
        status: int | None,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """操作日志分页查询。"""
        conditions: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"user_id": user_id, "module": module, "action": action, "status": status}
        )
        return await self.page(
            LOG_TYPE_OPERATION,
            spec,
            conditions=conditions,
            fuzzy=ConcurrentStableDict[str, str](),
        )

    async def page_login(
        self,
        spec: ShardQuerySpec,
        *,
        username: str | None,
        status: str | None,
        ip: str | None,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """登录日志分页查询（用户名模糊匹配）。"""
        conditions: ConcurrentStableDict[str, object] = ConcurrentStableDict({"status": status, "ip": ip})
        fuzzy: ConcurrentStableDict[str, str] = ConcurrentStableDict({"username": username or ""})
        return await self.page(
            LOG_TYPE_LOGIN,
            spec,
            conditions=conditions,
            fuzzy=fuzzy,
        )

    async def page(
        self,
        log_type: str,
        spec: ShardQuerySpec,
        *,
        conditions: ConcurrentStableDict[str, object],
        fuzzy: ConcurrentStableDict[str, str],
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """跨分片分页查询（UNION ALL + 计数；NULL 恒末位 + 固定 id DESC）。

        Args:
            log_type: 日志类型。
            spec: 分片查询规格（显式分片键 / 时间范围 + 排序 + 分页）。
            conditions: 精确筛选（列名 → 值；`None` 忽略）。
            fuzzy: 模糊筛选（列名 → 子串；空串忽略）。

        Returns:
            tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]: （行映射, 总数）。

        Raises:
            ParamError: 规格 / 声明 / 日志类型不一致或筛选参数非法（10001）。
        """
        declaration = await self._validated_spec(log_type, spec)
        months = await self._resolve_months(log_type, spec, declaration)
        if not months:
            return ConcurrentStableList(), 0
        selects: ConcurrentStableList[Any] = ConcurrentStableList()
        for month in months:
            table = self._table(log_type, month)
            statement = select(table)
            for name, value in conditions.items():
                if value is not None:
                    statement = statement.where(table.c[name] == value)
            for name, value in fuzzy.items():
                if value:
                    statement = statement.where(table.c[name].like(f"%{value}%"))
            if spec.occurred_from is not None and spec.occurred_to is not None:
                statement = statement.where(
                    table.c.occurred_at >= spec.occurred_from,
                    table.c.occurred_at <= spec.occurred_to,
                )
            selects.add(statement)
        sort_by = spec.sort_by or declaration.default_sort_by
        return await self._merge_page(
            selects,
            sort_by=sort_by,
            sort_order=spec.sort_order,
            page=spec.page,
            size=spec.size,
        )

    @staticmethod
    def _open_result_reason(result: str | None) -> str | None:
        """校验开放调用日志结果筛选值（仅 `success` / `failed`）。"""
        raw_result: object = cast("object", result)
        if raw_result is None:
            return None
        if isinstance(raw_result, str) and raw_result in ("success", "failed"):
            return None
        return SHARD_QUERY_REASON_INVALID_RESULT

    async def page_open(
        self,
        spec: ShardQuerySpec,
        *,
        client_id: str | None = None,
        path: str | None = None,
        method: str | None = None,
        result: str | None = None,
        status: int | None = None,
    ) -> tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]:
        """开放调用日志跨分片分页查询（`UNION ALL` + 计数；排序白名单 + NULL 恒末位）。

        Args:
            spec: 分片查询规格（必含 `tenant_id`、时间范围或分片键、排序与分页）。
            client_id: 调用方应用标识（精确）。
            path: 请求路径（精确）。
            method: HTTP 方法（精确）。
            result: 结果筛选（`success` / `failed`）。
            status: HTTP 状态码（精确）。

        Returns:
            tuple[ConcurrentStableList[ConcurrentStableDict[str, object]], int]: （行映射, 总数）。

        Raises:
            ParamError: 规格 / 租户 / 排序 / 分页 / 结果值非法（10001）。
        """
        declaration = await self._validated_spec(LOG_TYPE_OPEN, spec)
        result_reason = self._open_result_reason(result)
        if result_reason is not None:
            await self._reject_spec(LOG_TYPE_OPEN, spec, result_reason)
        months = await self._resolve_months(LOG_TYPE_OPEN, spec, declaration)
        if not months:
            return ConcurrentStableList(), 0
        tenant_id = cast("int", spec.tenant_id)
        selects: ConcurrentStableList[Any] = ConcurrentStableList()
        for month in months:
            table = self._table(LOG_TYPE_OPEN, month)
            statement = select(table)
            for condition in self._open_conditions(
                table,
                tenant_id=tenant_id,
                client_id=client_id,
                path=path,
                method=method,
                result=result,
                status=status,
                occurred_from=spec.occurred_from,
                occurred_to=spec.occurred_to,
            ):
                statement = statement.where(condition)
            selects.add(statement)
        sort_by = spec.sort_by or declaration.default_sort_by
        return await self._merge_page(
            selects,
            sort_by=sort_by,
            sort_order=spec.sort_order,
            page=spec.page,
            size=spec.size,
        )

    async def aggregate_open(
        self,
        spec: ShardQuerySpec,
        *,
        client_id: str | None = None,
        path: str | None = None,
        method: str | None = None,
        result: str | None = None,
        status: int | None = None,
    ) -> OpenLogStatsRaw:
        """开放调用日志聚合合计（按筛选集合跨活跃分片累加）。

        Args:
            spec: 分片查询规格（必含 `tenant_id`、时间范围或分片键）。
            client_id: 调用方应用标识（精确）。
            path: 请求路径（精确）。
            method: HTTP 方法（精确）。
            result: 结果筛选（`success` / `failed`）。
            status: HTTP 状态码（精确）。

        Returns:
            OpenLogStatsRaw: 合计（调用总数 / 失败数 / 耗时和 / 耗时条数）。

        Raises:
            ParamError: 规格 / 租户 / 排序 / 分页 / 结果值非法（10001）。
        """
        declaration = await self._validated_spec(LOG_TYPE_OPEN, spec)
        result_reason = self._open_result_reason(result)
        if result_reason is not None:
            await self._reject_spec(LOG_TYPE_OPEN, spec, result_reason)
        months = await self._resolve_months(LOG_TYPE_OPEN, spec, declaration)
        if not months:
            return OpenLogStatsRaw()
        tenant_id = cast("int", spec.tenant_id)
        total_calls = 0
        failed_calls = 0
        cost_time_sum = 0
        cost_time_count = 0
        for month in months:
            table = self._table(LOG_TYPE_OPEN, month)
            statement = select(
                func.count(),
                func.coalesce(func.sum(case((table.c.status >= 400, 1), else_=0)), 0),
                func.coalesce(func.sum(table.c.cost_time), 0),
                func.count(table.c.cost_time),
            )
            for condition in self._open_conditions(
                table,
                tenant_id=tenant_id,
                client_id=client_id,
                path=path,
                method=method,
                result=result,
                status=status,
                occurred_from=spec.occurred_from,
                occurred_to=spec.occurred_to,
            ):
                statement = statement.where(condition)
            row = (await self._session.execute(statement)).one()
            total_calls += int(row[0] or 0)
            failed_calls += int(row[1] or 0)
            cost_time_sum += int(row[2] or 0)
            cost_time_count += int(row[3] or 0)
        return OpenLogStatsRaw(
            total_calls=total_calls,
            failed_calls=failed_calls,
            cost_time_sum=cost_time_sum,
            cost_time_count=cost_time_count,
        )

    def _open_conditions(
        self,
        table: Table,
        *,
        tenant_id: int,
        client_id: str | None,
        path: str | None,
        method: str | None,
        result: str | None,
        status: int | None,
        occurred_from: datetime | None,
        occurred_to: datetime | None,
    ) -> ConcurrentStableList[Any]:
        """构造开放调用日志筛选条件（精确匹配 + 结果 + 租户强制 + 可选时间范围）。

        Args:
            table: 分片表定义。
            tenant_id: 租户主键。
            client_id: 调用方应用标识。
            path: 请求路径。
            method: HTTP 方法。
            result: 结果筛选（`success` / `failed`；已在前置守卫校验）。
            status: HTTP 状态码。
            occurred_from: 事件时间下界（None = 不限定）。
            occurred_to: 事件时间上界（None = 不限定）。

        Returns:
            ConcurrentStableList[Any]: SQLAlchemy 条件清单。
        """
        conditions: ConcurrentStableList[Any] = ConcurrentStableList()
        conditions.add(table.c.tenant_id == tenant_id)
        if client_id:
            conditions.add(table.c.client_id == client_id)
        if path:
            conditions.add(table.c.path == path)
        if method:
            conditions.add(table.c.method == method)
        if status is not None:
            conditions.add(table.c.status == status)
        if result == "success":
            conditions.add(table.c.status < 400)
        elif result == "failed":
            conditions.add(table.c.status >= 400)
        if occurred_from is not None and occurred_to is not None:
            conditions.add(table.c.occurred_at >= occurred_from)
            conditions.add(table.c.occurred_at <= occurred_to)
        return conditions

    async def get(self, log_type: str, record_id: int, *, month: str) -> ConcurrentStableDict[str, object] | None:
        """按主键取单条（定位单一分片；显式月份经注册表守卫校验）。

        Args:
            log_type: 日志类型。
            record_id: 主键。
            month: 月份键（必填）。

        Returns:
            ConcurrentStableDict[str, object] | None: 行值映射；不存在 None。

        Raises:
            ParamError: 日志类型未登记 / 月份缺失或非法（10001）。
        """
        if log_type not in LOGIC_TABLES:
            await self._reject_query(
                logical_table=log_type,
                log_type=log_type,
                reason=SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
                message=f"分片查询被拒绝（{SHARD_QUERY_REASON_TABLE_NOT_ENABLED}）：{log_type}",
            )
        logical_table = cast("str", LOGIC_TABLES.get(log_type))
        reason = shard_key_rejection_reason(logical_table, month)
        if reason is not None:
            await self._reject_query(
                logical_table=logical_table,
                log_type=log_type,
                reason=reason,
                message=f"分片查询被拒绝（{reason}）：{logical_table}",
            )
        normalized = require_shard_key(logical_table, month)
        table = self._table(log_type, cast("str", normalized))
        result = await self._session.execute(select(table).where(table.c.id == record_id).limit(1))
        row = result.mappings().first()
        return None if row is None else ConcurrentStableDict(dict(row))
