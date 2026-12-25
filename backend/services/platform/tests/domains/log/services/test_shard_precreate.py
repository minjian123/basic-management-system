"""平台通用分片预创建入口（Kiwi 3644；任务 13/02_03）。

在受控初始化通道开出的**一次性临时库**执行（运行期建分片表属 DDL，共享库禁止）：
- 四类审计日志当月 + 次月建表并写 `sys_audit_shard` 台账，区分新建 / 已存在；
- 幂等重跑零副作用（`created=0` / `existing=类型×月份`）；
- 次月就绪指标 `bms_audit_shard_next_month_ready` 仅对四类启用审计日志按 `log_type` 记录；
- 单类型失败不中断其他类型并跳过该类型剩余月份；无执行器的新增 enabled 表记失败、审计四类不受影响；
- `ai_chat_log` 保持 `planned` 不建表、不写台账、不进类型矩阵。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, cast

import pytest
from sqlalchemy import func, inspect, select

from bms_core.audit.observability import METRIC_SHARD_NEXT_MONTH_READY
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOGIC_TABLES, build_shard_table, shard_table_name
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import CatalogError
from bms_core.metrics.base import MetricLabels
from bms_core.models.platform.log import SysAuditShard
from bms_core.sharding.registry import ShardTableRecord, register_shard_tables, reset_shard_tables
from bms_platform.domains.log.services import shard_bootstrap as shard_bootstrap_module
from bms_platform.domains.log.services.shard_bootstrap import ensure_audit_shards, precreate_shard_tables
from tests_support.init_channel import apply_temporary_schema, temporary_databases
from tests_support.metrics import RecordingMetrics
from tests_support.open_log_archive import build_platform_metadata
from tests_support.service_cases import ServiceUnitCase
from tests_support.shared_access import shared_session

pytestmark = pytest.mark.kiwi_id(3644)

_BASE_TABLES = ("sys_operation_log", "sys_login_log", "sys_data_audit_log", "sys_open_log")


def _clock_at(year: int, month: int) -> Callable[[], datetime]:
    """构造固定月份时钟（避免与共享库预建月份 / 其他用例冲突）。"""
    pinned = datetime(year, month, 10, 0, 0)
    return lambda: pinned


async def _ledger_rows(session: Any) -> ConcurrentStableList[SysAuditShard]:
    """读取未删除的分片台账行（按日志类型、月份排序）。"""
    result = await session.execute(
        select(SysAuditShard)
        .where(SysAuditShard.deleted_at.is_(None))
        .order_by(SysAuditShard.log_type, SysAuditShard.shard_month)
    )
    return ConcurrentStableList(result.scalars().all())


async def _table_exists(session: Any, table_name: str) -> bool:
    """判断物理表是否存在（经会话绑定的 dialect inspector，只读结构查询）。"""

    def _has(sync_session: Any) -> bool:
        return bool(inspect(sync_session.get_bind()).has_table(table_name))

    return bool(await session.run_sync(_has))


class TestPrecreateShardTables(ServiceUnitCase):
    """平台通用入口：真实建表 / 台账 / 幂等 / 指标 / 失败隔离。"""

    async def test_creates_current_and_next_month_and_is_idempotent(self) -> None:
        """四类审计日志当月 + 次月建表写台账；重跑零副作用；指标四类就绪=1。"""
        clock = _clock_at(2031, 12)
        metrics = RecordingMetrics()
        async with temporary_databases("shard_precreate", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                report = await precreate_shard_tables(session, months_ahead=1, clock=clock, metrics=metrics)
                await session.commit()

                assert list(report.types) == list(_BASE_TABLES)
                assert list(report.months) == ["203112", "203201"]
                assert report.created_count == 8
                assert report.existing_count == 0
                assert report.failed_count == 0
                assert report.has_failures is False
                assert all(item.outcome == "created" for item in report.items)
                assert "ai_chat_log" not in list(report.types)
                assert await _table_exists(session, "sys_operation_log_203112") is True
                assert await _table_exists(session, "sys_open_log_203201") is True
                assert await _table_exists(session, "ai_chat_log_203112") is False
                rows = await _ledger_rows(session)
                assert len(rows) == 8
                assert {row.log_type for row in rows} == set(LOGIC_TABLES)
                assert all(row.status == "active" for row in rows)
                assert len(list(metrics.gauges_labeled)) == 4
                assert all(
                    name == METRIC_SHARD_NEXT_MONTH_READY and value == 1.0
                    for name, value, _labels in metrics.gauges_labeled
                )
                assert [
                    cast("MetricLabels", labels)["log_type"] for _name, _value, labels in metrics.gauges_labeled
                ] == list(LOGIC_TABLES)

                again = await precreate_shard_tables(session, months_ahead=1, clock=clock)
                current_only = await precreate_shard_tables(session, months_ahead=0, clock=clock)
                negative = await precreate_shard_tables(session, months_ahead=-2, clock=clock)
                await session.commit()

                assert again.created_count == 0
                assert again.existing_count == 8
                assert again.failed_count == 0
                assert list(current_only.months) == ["203112"]
                assert current_only.existing_count == 4
                assert list(negative.months) == ["203112"]
                assert len(await _ledger_rows(session)) == 8

    async def test_metrics_none_is_noop_and_tables_created(self) -> None:
        """未注入指标器：业务建表与台账正常，无指标副作用。"""
        async with temporary_databases("shard_nometric", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                report = await precreate_shard_tables(session, months_ahead=0, clock=_clock_at(2032, 1), metrics=None)
                await session.commit()

                assert report.created_count == 4
                assert report.failed_count == 0
                assert len(await _ledger_rows(session)) == 4

    async def test_readiness_metrics_skip_not_enabled_audit_table(self) -> None:
        """就绪指标只记注册表已启用审计表：未启用审计逻辑表跳过（不写指标）。"""
        original = shard_bootstrap_module.enabled_shard_records

        def _without_open() -> ConcurrentStableList[ShardTableRecord]:
            return ConcurrentStableList(record for record in original() if record.logical_table != "sys_open_log")

        self.monkeypatch.setattr(shard_bootstrap_module, "enabled_shard_records", _without_open)
        metrics = RecordingMetrics()
        async with temporary_databases("shard_metric_skip", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                report = await precreate_shard_tables(
                    session, months_ahead=0, clock=_clock_at(2037, 1), metrics=metrics
                )
                await session.commit()

                assert report.created_count == 4
                assert [
                    cast("MetricLabels", labels)["log_type"] for _name, _value, labels in metrics.gauges_labeled
                ] == ["operation", "login", "data_audit"]

    async def test_single_type_failure_continues_and_readiness_turns_zero(self) -> None:
        """登录类型失败：跳过该类型次月、其他三类照常创建，登录就绪指标为 0。"""
        original = LogShardRepository.ensure_shard_outcome

        async def _flaky(self: LogShardRepository, log_type: str, month: str) -> Any:
            if log_type == "login":
                raise RuntimeError("模拟登录分片建表故障")
            return await original(self, log_type, month)

        self.monkeypatch.setattr(LogShardRepository, "ensure_shard_outcome", _flaky)
        clock = _clock_at(2033, 1)
        metrics = RecordingMetrics()
        async with temporary_databases("shard_fail", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                report = await precreate_shard_tables(session, months_ahead=1, clock=clock, metrics=metrics)
                await session.commit()

                assert report.created_count == 6
                assert report.failed_count == 1
                assert report.has_failures is True
                failed = [item for item in report.items if item.outcome == "failed"]
                assert len(failed) == 1
                assert failed[0].logical_table == "sys_login_log"
                assert failed[0].month == "203301"
                assert failed[0].error.startswith("RuntimeError: 模拟登录分片建表故障")
                rows = await _ledger_rows(session)
                assert len(rows) == 6
                assert {row.log_type for row in rows} == {"operation", "data_audit", "open"}
                gauges = {
                    cast("MetricLabels", labels)["log_type"]: value for _name, value, labels in metrics.gauges_labeled
                }
                assert gauges == {"operation": 1.0, "login": 0.0, "data_audit": 1.0, "open": 1.0}

                with pytest.raises(CatalogError, match="sys_login_log@203401"):
                    await ensure_audit_shards(session, months_ahead=1, clock=_clock_at(2034, 1))
                await session.rollback()

    async def test_unsupported_enabled_table_fails_without_blocking_audit_tables(self) -> None:
        """新增 enabled 登记（无执行器）记单类型失败；审计四类照常创建；指标仅四类。"""
        reset_shard_tables()
        try:
            register_shard_tables(
                ConcurrentStableList(
                    (
                        ShardTableRecord(
                            logical_table="tmp_precreate_fake",
                            owner="ops",
                            domain="ops",
                            note="02_03 临时登记（未提供执行器）",
                        ),
                    )
                )
            )
            metrics = RecordingMetrics()
            async with temporary_databases("shard_extra", count=1) as urls:
                await apply_temporary_schema(urls[0], build_platform_metadata())
                async with shared_session(urls[0], read_only=False) as session:
                    report = await precreate_shard_tables(
                        session, months_ahead=0, clock=_clock_at(2035, 1), metrics=metrics
                    )
                    await session.commit()

                    assert list(report.types) == [*_BASE_TABLES, "tmp_precreate_fake"]
                    assert report.created_count == 4
                    assert report.failed_count == 1
                    failed = [item for item in report.items if item.outcome == "failed"]
                    assert failed[0].logical_table == "tmp_precreate_fake"
                    assert failed[0].error.startswith("ConfigError: 分片表未提供预创建实现")
                    assert len(await _ledger_rows(session)) == 4
                    assert len(list(metrics.gauges_labeled)) == 4
        finally:
            reset_shard_tables()

    async def test_precreated_shards_are_queryable_tables(self) -> None:
        """建表结果可直接查询（表结构完整，计数为空表）。"""
        async with temporary_databases("shard_query", count=1) as urls:
            await apply_temporary_schema(urls[0], build_platform_metadata())
            async with shared_session(urls[0], read_only=False) as session:
                await precreate_shard_tables(session, months_ahead=0, clock=_clock_at(2036, 1))
                await session.commit()
                for log_type in LOGIC_TABLES:
                    table = build_shard_table(log_type, shard_table_name(log_type, "203601"))
                    count = (await session.execute(select(func.count()).select_from(table))).scalar_one()
                    assert count == 0
