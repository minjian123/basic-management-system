"""分片表预创建与启动预热（02_03；自 06_01 审计分片预创建扩展为注册表通用入口）。

- `precreate_shard_tables`：平台通用预创建入口——按分片注册表已启用项驱动（当前四类审计日志），
  注入审计建表回调（外层保存点隔离每次建表尝试，台账并发冲突由仓储内层保存点吸收），
  完成后对已启用的四类审计日志记录次月分片就绪指标；
- `ensure_audit_shards`：既有兼容函数——委托通用入口；失败数为 0 返回月份列表，任一失败抛
  `CatalogError`（保持原「任一类型失败即报错」语义）；
- `bootstrap_audit_shards`：启动钩子——沿用 `[audit_log].enabled` 开关与失败拒启口径，
  成功记录 `audit_shard_bootstrap` 日志，失败记 critical 并抛 `CatalogError`。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from fastapi import FastAPI

from bms_core.audit.observability import record_shard_readiness
from bms_core.audit.precreate import audit_log_type_of
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.core.concurrent import (
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError, ConfigError
from bms_core.core.logging import get_logger
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession, session_scope
from bms_core.metrics.base import BaseMetrics
from bms_core.sharding.months import month_shift
from bms_core.sharding.precreate import (
    ShardPrecreateReport,
    enabled_shard_records,
    precreate_enabled_shards,
)
from bms_core.sharding.registry import ShardTableRecord
from bms_platform.domains.log.schema import LOGIC_TABLES

__all__ = ["bootstrap_audit_shards", "ensure_audit_shards", "precreate_shard_tables"]

_LOGGER = get_logger("bms.platform.log")


def _utc_now() -> datetime:
    """当前 UTC naive 时间。"""
    return datetime.now(UTC).replace(tzinfo=None)


async def precreate_shard_tables(
    session: DbSession,
    *,
    months_ahead: int = 1,
    clock: Callable[[], datetime] = _utc_now,
    metrics: BaseMetrics | None = None,
) -> ShardPrecreateReport:
    """按分片注册表已启用项预创建分片表（平台通用入口；当前覆盖四类审计日志）。

    Args:
        session: 平台库会话（事务边界由调用方管理）。
        months_ahead: 提前月数（0 = 仅当月；负数按 0 夹取）。
        clock: 当前时钟（测试可注入）。
        metrics: 指标器（可选；记录 `bms_audit_shard_next_month_ready`；None 为空操作）。

    Returns:
        ShardPrecreateReport: 类型 / 月份 / 新建 / 已存在 / 失败汇总与失败明细。
    """
    repo = LogShardRepository(session)

    async def _ensure_table(record: ShardTableRecord, month: str) -> bool:
        """审计四类日志建表回调（未接入执行器的已启用表记单类型失败）。"""
        log_type = audit_log_type_of(record.logical_table)
        if log_type is None:
            raise ConfigError(f"分片表未提供预创建实现：{record.logical_table}")
        async with session.begin_nested():
            outcome = await repo.ensure_shard_outcome(log_type, month)
        return outcome.created

    report = await precreate_enabled_shards(_ensure_table, months_ahead=months_ahead, clock=clock)
    next_month = month_shift(report.months[0], 1)
    enabled_tables = ConcurrentStableFrozenSet(record.logical_table for record in enabled_shard_records())
    for log_type, logical_table in LOGIC_TABLES.items():
        if logical_table not in enabled_tables:
            continue
        ready = next_month in ConcurrentStableFrozenSet(await repo.months(log_type))
        await record_shard_readiness(metrics, log_type=log_type, ready=ready)
    return report


async def ensure_audit_shards(
    session: DbSession,
    *,
    months_ahead: int = 1,
    clock: Callable[[], datetime] = _utc_now,
    metrics: BaseMetrics | None = None,
) -> ConcurrentStableList[str]:
    """确保审计分片存在（兼容函数：委托通用入口，任一类型失败即报错）。

    Args:
        session: 平台库会话（事务边界由调用方管理）。
        months_ahead: 提前月数（0 = 仅当月）。
        clock: 当前时钟（测试可注入）。
        metrics: 指标器（可选；记录 `bms_audit_shard_next_month_ready`）。

    Returns:
        ConcurrentStableList[str]: 已确保存在的月份（升序）。

    Raises:
        CatalogError: 任一已启用类型预创建失败（含失败摘要）。
    """
    report = await precreate_shard_tables(session, months_ahead=months_ahead, clock=clock, metrics=metrics)
    if report.has_failures:
        raise CatalogError(f"审计分片预创建失败：{report.failure_summary()}")
    return ConcurrentStableList(report.months)


async def bootstrap_audit_shards(app: FastAPI) -> None:
    """启动钩子：预热当月 / 次月审计分片（失败即拒启；保留既有名称与开关）。

    Args:
        app: 应用实例（取引擎注册表 / 会话工厂 / 配置）。

    Raises:
        CatalogError: 分片建表失败（库未就绪 / DDL 失败 / 任一类型失败）。
    """
    settings = app.state.settings
    if not settings.audit_log.enabled:
        return
    registry = cast("EngineRegistry", app.state.engine_registry)
    factory = app.state.session_factory
    try:
        async with (
            session_scope(registry, db_key=PLATFORM_DB_KEY, factory=factory) as session,
            session.begin(),
        ):
            months = await ensure_audit_shards(
                session,
                months_ahead=settings.audit_log.precreate_months_ahead,
                metrics=cast("BaseMetrics | None", getattr(app.state, "metrics", None)),
            )
    except Exception as exc:
        _LOGGER.critical("audit_shard_bootstrap_failed", error=repr(exc))
        raise CatalogError(f"审计分片预热失败（{type(exc).__name__}: {exc}）") from exc
    _LOGGER.info("audit_shard_bootstrap", months=list(months))
