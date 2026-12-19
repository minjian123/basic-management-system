"""审计白名单与请求级暂存（唯一判定点、注册与配置增删、上下文缓冲）。"""

from __future__ import annotations

import asyncio

import pytest

from bms_core.audit import tables as tables_module
from bms_core.audit.staging import drain_staged, reset_staged, stage_event, staged_count
from bms_core.audit.tables import (
    AUDIT_SELF_TABLES,
    AUDITED_TABLES,
    INFRA_TABLES,
    is_audited_table,
    register_audited_tables,
    reset_audited_tables,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import AuditCaptureSettings, Settings
from bms_core.events.base import EventEnvelope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2687)


def _settings(
    *,
    extra: ConcurrentStableList[str] | None = None,
    exclude: ConcurrentStableList[str] | None = None,
) -> Settings:
    """构造独立配置（不改装配态）。"""
    return Settings(
        audit_capture=AuditCaptureSettings(
            extra_tables=extra if extra is not None else ConcurrentStableList(),
            exclude_tables=exclude if exclude is not None else ConcurrentStableList(),
        )
    )


class TestAuditedTables(UnitCase):
    """白名单三个来源与两类硬排除。"""

    def test_constants(self) -> None:
        for table in ("sys_user", "sys_role", "sys_user_role", "sys_help_article"):
            assert table in AUDITED_TABLES
        for table in ("sys_outbox", "sys_event_dead_letter", "sys_job"):
            assert table in INFRA_TABLES
        for table in ("sys_data_audit_log", "sys_operation_log", "sys_audit_shard"):
            assert table in AUDIT_SELF_TABLES

    def test_hard_exclusions(self) -> None:
        self.monkeypatch.setattr(tables_module, "get_settings", lambda: _settings())

        assert is_audited_table("") is False
        for table in ("sys_outbox", "sys_event_consumed", "sys_data_audit_log", "sys_login_log"):
            assert is_audited_table(table) is False

    def test_base_tables_and_unknown(self) -> None:
        self.monkeypatch.setattr(tables_module, "get_settings", lambda: _settings())

        assert is_audited_table("sys_user") is True
        assert is_audited_table("sys_role") is True
        assert is_audited_table("biz_not_registered") is False

    def test_registered_tables_take_effect(self) -> None:
        self.monkeypatch.setattr(tables_module, "get_settings", lambda: _settings())
        try:
            # 同值重复登记是幂等的（装载期可能被多个模块各调一次）。
            register_audited_tables(["biz_order", "biz_order"])
            register_audited_tables(["biz_order"])

            assert is_audited_table("biz_order") is True
        finally:
            reset_audited_tables()

        assert is_audited_table("biz_order") is False

    def test_extra_tables_from_config(self) -> None:
        self.monkeypatch.setattr(
            tables_module,
            "get_settings",
            lambda: _settings(extra=ConcurrentStableList(["biz_custom"])),
        )

        assert is_audited_table("biz_custom") is True

    def test_exclude_tables_win(self) -> None:
        self.monkeypatch.setattr(
            tables_module,
            "get_settings",
            lambda: _settings(
                extra=ConcurrentStableList(["biz_custom"]),
                exclude=ConcurrentStableList(["sys_user", "biz_custom"]),
            ),
        )

        # 排除优先级最高：基座关键表被现场关掉、配置追加表同样被关掉。
        assert is_audited_table("sys_user") is False
        assert is_audited_table("biz_custom") is False
        assert is_audited_table("sys_role") is True


class TestStaging(UnitCase):
    """请求级暂存：计数、排空、复位、上下文隔离。"""

    def test_stage_count_and_drain(self) -> None:
        reset_staged()
        try:
            assert staged_count() == 0
            stage_event(EventEnvelope(event_type="audit.one"))
            stage_event(EventEnvelope(event_type="audit.two"))

            assert staged_count() == 2
            drained = drain_staged()
            assert [event.event_type for event in drained] == ["audit.one", "audit.two"]
            assert staged_count() == 0
            assert list(drain_staged()) == []
        finally:
            reset_staged()

    def test_reset_discards_without_returning(self) -> None:
        reset_staged()
        stage_event(EventEnvelope(event_type="audit.one"))

        reset_staged()

        assert staged_count() == 0
        assert list(drain_staged()) == []

    def test_can_stage_after_drain(self) -> None:
        reset_staged()
        try:
            stage_event(EventEnvelope(event_type="audit.one"))
            drain_staged()
            stage_event(EventEnvelope(event_type="audit.two"))

            assert staged_count() == 1
            assert [event.event_type for event in drain_staged()] == ["audit.two"]
        finally:
            reset_staged()

    async def test_contexts_are_isolated(self) -> None:
        reset_staged()

        async def _child() -> int:
            stage_event(EventEnvelope(event_type="audit.inner"))
            return staged_count()

        # 子任务拿到的是上下文副本：它的暂存不回流到父上下文（不跨请求泄漏）。
        assert await asyncio.create_task(_child()) == 1
        assert staged_count() == 0
