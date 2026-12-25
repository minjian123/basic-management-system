"""分片表预创建任务扩展：基座通用预创建编排（Kiwi 3644；任务 13/02_03）。

为什么钉住：
- 预创建类型 / 物理表名 / 模板只认分片注册表已启用项，`planned`（`ai_chat_log`）不预创建；
- 月份计划当月 + 提前月、负数按 0 夹取、跨年正确，复用月份工具不另起算法；
- 单类型某月失败即记失败项并跳过该类型剩余月份，继续其他类型（不中断其他类型）；
- 结果值对象冻结、汇总计数与失败摘要准确，供平台入口 / 内部端点 / 内置任务复用。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from typing import Any

import pytest

from bms_core.audit.shards import LOGIC_TABLES
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.sharding import precreate as precreate_module
from bms_core.sharding.months import month_key, month_shift
from bms_core.sharding.precreate import (
    SHARD_PRECREATE_CREATED,
    SHARD_PRECREATE_EXISTING,
    SHARD_PRECREATE_FAILED,
    ShardPrecreateItem,
    ShardPrecreateReport,
    enabled_shard_records,
    precreate_enabled_shards,
    precreate_months,
)
from bms_core.sharding.registry import (
    SHARD_STATUS_ENABLED,
    SHARD_STATUS_PLANNED,
    ShardTableRecord,
    register_shard_tables,
    reset_shard_tables,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3644)

_FIXED_DEC = datetime(2026, 12, 25, 10, 0, 0)
_BASE_TABLES = ConcurrentStableFrozenList[str](
    ("sys_operation_log", "sys_login_log", "sys_data_audit_log", "sys_open_log")
)


def _extra(
    logical_table: str = "tmp_precreate_extra",
    *,
    status: str = SHARD_STATUS_ENABLED,
) -> ShardTableRecord:
    """构造一条临时分片登记记录（测试后重置装载期注册）。"""
    return ShardTableRecord(
        logical_table=logical_table,
        owner="ops",
        domain="ops",
        status=status,
        note="02_03 临时登记",
    )


class TestPrecreateMonths(UnitCase):
    """月份计划（当月 + 提前月，升序，负数夹取，跨年）。"""

    async def test_default_uses_current_utc_and_next_month(self) -> None:
        """缺省时钟取当前 UTC：两个月连续升序。"""
        months = precreate_months()

        assert len(months) == 2
        assert months[1] == month_shift(months[0], 1)
        assert months[0] == month_key(datetime.now(UTC))

    async def test_fixed_clock_cross_year_and_ahead(self) -> None:
        """注入时钟：提前 0 / 1 / 2 月与跨年（12 月 → 次年 1 月）。"""
        assert list(precreate_months(0, clock=lambda: _FIXED_DEC)) == ["202612"]
        assert list(precreate_months(1, clock=lambda: _FIXED_DEC)) == ["202612", "202701"]
        assert list(precreate_months(2, clock=lambda: _FIXED_DEC)) == ["202612", "202701", "202702"]

    async def test_negative_ahead_clamped_to_zero(self) -> None:
        """直接调用的负数提前量按 0 夹取（仅当月）。"""
        assert list(precreate_months(-3, clock=lambda: _FIXED_DEC)) == ["202612"]


class TestEnabledShardRecords(UnitCase):
    """已启用项枚举（注册表驱动，排除 planned，装载期登记自动纳入）。"""

    async def test_base_enabled_records_exclude_planned(self) -> None:
        """基座只返回四类审计日志 enabled；`ai_chat_log` planned 不在内。"""
        records = enabled_shard_records()

        assert list(record.logical_table for record in records) == list(_BASE_TABLES)
        assert all(record.status == SHARD_STATUS_ENABLED for record in records)
        assert "ai_chat_log" not in {record.logical_table for record in records}
        assert list(LOGIC_TABLES.values()) == list(_BASE_TABLES)

    async def test_registered_enabled_included_and_planned_excluded(self) -> None:
        """装载期登记新增 enabled 自动纳入；新增 planned 不纳入；测后重置。"""
        reset_shard_tables()
        try:
            register_shard_tables(
                ConcurrentStableList(
                    (
                        _extra("tmp_precreate_enabled"),
                        _extra("tmp_precreate_planned", status=SHARD_STATUS_PLANNED),
                    )
                )
            )

            tables = [record.logical_table for record in enabled_shard_records()]

            assert tables == [*_BASE_TABLES, "tmp_precreate_enabled"]
            assert "tmp_precreate_planned" not in tables
        finally:
            reset_shard_tables()


class TestPrecreateEnabledShards(UnitCase):
    """通用编排（按类型外层、月份内层；结果计数 / 失败隔离 / 冻结报告）。"""

    async def test_created_and_existing_counts_and_order(self) -> None:
        """新建 / 已存在按回调返回值计数；类型外层、月份内层顺序；物理表名模板渲染。"""
        calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        created_by_month = {"202612": True, "202701": False}

        async def _ensure(record: ShardTableRecord, month: str) -> bool:
            calls.add((record.logical_table, month))
            return created_by_month[month]

        report = await precreate_enabled_shards(_ensure, months_ahead=1, clock=lambda: _FIXED_DEC)

        assert list(report.types) == list(_BASE_TABLES)
        assert list(report.months) == ["202612", "202701"]
        assert list(calls) == [(table, month) for table in _BASE_TABLES for month in ("202612", "202701")]
        assert len(report.items) == 8
        assert report.created_count == 4
        assert report.existing_count == 4
        assert report.failed_count == 0
        assert report.has_failures is False
        assert report.failure_summary() == ""
        first = report.items[0]
        second = report.items[1]
        assert (first.logical_table, first.month, first.physical_table, first.outcome) == (
            "sys_operation_log",
            "202612",
            "sys_operation_log_202612",
            SHARD_PRECREATE_CREATED,
        )
        assert (second.month, second.physical_table, second.outcome, second.error) == (
            "202701",
            "sys_operation_log_202701",
            SHARD_PRECREATE_EXISTING,
            "",
        )

    async def test_single_type_failure_isolated_and_remaining_months_skipped(self) -> None:
        """某类型首月失败：记失败项（错误摘要截断）并跳过该类型次月，其他类型继续执行。"""
        calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        long_message = "数据库不可用" * 60

        async def _ensure(record: ShardTableRecord, month: str) -> bool:
            calls.add((record.logical_table, month))
            if record.logical_table == "sys_login_log":
                raise ValueError(long_message)
            return True

        report = await precreate_enabled_shards(_ensure, months_ahead=1, clock=lambda: _FIXED_DEC)

        assert list(calls) == [
            ("sys_operation_log", "202612"),
            ("sys_operation_log", "202701"),
            ("sys_login_log", "202612"),
            ("sys_data_audit_log", "202612"),
            ("sys_data_audit_log", "202701"),
            ("sys_open_log", "202612"),
            ("sys_open_log", "202701"),
        ]
        assert report.created_count == 6
        assert report.existing_count == 0
        assert report.failed_count == 1
        assert report.has_failures is True
        failed = [item for item in report.items if item.outcome == SHARD_PRECREATE_FAILED]
        assert len(failed) == 1
        assert failed[0].logical_table == "sys_login_log"
        assert failed[0].month == "202612"
        assert failed[0].physical_table == "sys_login_log_202612"
        assert failed[0].error.startswith("ValueError: 数据库不可用")
        assert len(failed[0].error) == 200
        assert report.failure_summary() == f"sys_login_log@202612（{failed[0].error}）"
        assert [item.logical_table for item in report.items] == [
            "sys_operation_log",
            "sys_operation_log",
            "sys_login_log",
            "sys_data_audit_log",
            "sys_data_audit_log",
            "sys_open_log",
            "sys_open_log",
        ]

    async def test_registered_enabled_table_auto_included(self) -> None:
        """装载期新增 enabled 分片表自动进入编排矩阵。"""
        reset_shard_tables()
        try:
            register_shard_tables(ConcurrentStableList((_extra("tmp_precreate_auto"),)))
            calls: ConcurrentStableList[str] = ConcurrentStableList()

            async def _ensure(record: ShardTableRecord, month: str) -> bool:
                del month
                calls.add(record.logical_table)
                return False

            report = await precreate_enabled_shards(_ensure, months_ahead=0, clock=lambda: _FIXED_DEC)

            assert list(report.types) == [*_BASE_TABLES, "tmp_precreate_auto"]
            assert report.existing_count == 5
            assert calls[-1] == "tmp_precreate_auto"
            assert report.items[-1].physical_table == "tmp_precreate_auto_202612"
        finally:
            reset_shard_tables()

    async def test_no_enabled_records(self) -> None:
        """已启用登记为空：空类型 / 空项、月份仍计划，不抛错。"""

        def _empty() -> ConcurrentStableList[ShardTableRecord]:
            return ConcurrentStableList()

        self.monkeypatch.setattr(precreate_module, "enabled_shard_records", _empty)

        async def _never_called(record: ShardTableRecord, month: str) -> bool:
            del record, month
            raise AssertionError("不应调用建表回调")

        report = await precreate_enabled_shards(_never_called, months_ahead=1, clock=lambda: _FIXED_DEC)

        assert list(report.types) == []
        assert list(report.months) == ["202612", "202701"]
        assert list(report.items) == []
        assert report.created_count == 0
        assert report.existing_count == 0
        assert report.failed_count == 0
        assert report.has_failures is False

    async def test_report_and_item_are_frozen(self) -> None:
        """报告与条目冻结：字段不可改、嵌套集合不可写。"""

        async def _ensure(record: ShardTableRecord, month: str) -> bool:
            del record, month
            return True

        report = await precreate_enabled_shards(_ensure, months_ahead=0, clock=lambda: _FIXED_DEC)
        item = report.items[0]

        assert isinstance(item, ShardPrecreateItem)
        assert isinstance(report, ShardPrecreateReport)
        with pytest.raises(FrozenInstanceError):
            item.outcome = SHARD_PRECREATE_EXISTING  # type: ignore[misc]
        with pytest.raises(TypeError):
            report.types.add("tmp_extra")  # type: ignore[attr-defined]
        with pytest.raises(TypeError):
            report.items.add(item)  # type: ignore[attr-defined]

    async def test_render_error_becomes_type_failure(self) -> None:
        """物理表名渲染异常同样按单类型失败记录，不中断其他类型。"""
        original = precreate_module.render_physical_table

        def _render(record: ShardTableRecord, month: str) -> str:
            if record.logical_table == "sys_data_audit_log":
                raise ValueError("模板渲染异常")
            return original(record, month)

        self.monkeypatch.setattr(precreate_module, "render_physical_table", _render)

        async def _ensure(record: ShardTableRecord, month: str) -> bool:
            del record, month
            return True

        report: Any = await precreate_enabled_shards(_ensure, months_ahead=1, clock=lambda: _FIXED_DEC)

        failed = [item for item in report.items if item.outcome == SHARD_PRECREATE_FAILED]
        assert len(failed) == 1
        assert failed[0].logical_table == "sys_data_audit_log"
        assert failed[0].physical_table == ""
        assert failed[0].error == "ValueError: 模板渲染异常"
        assert report.created_count == 6
        assert report.failed_count == 1
