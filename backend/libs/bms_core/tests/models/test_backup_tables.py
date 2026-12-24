"""备份表模型、表归属与域布局（01_01）：模型 / 归属 / 域声明 / 幂等建表护栏。

覆盖范围：
1. `sys_backup_task` / `sys_backup_log` 模型声明：标准列、雪花主键、无物理外键、唯一与索引命名；
2. 表归属登记（`owner=platform`、`domain=backup`、`datasource=platform`、`status=enabled`）与链表集；
3. `domain_layout.json` 含 `monitor` / `backup` 域（`platform` 承载、`placement`）且占位包可导入；
4. 临时 SQLite 上按 `backup:platform` 链幂等建表（重复执行只命中已存在）。
"""

from __future__ import annotations

import asyncio
import importlib
from typing import cast

import pytest
from sqlalchemy import BigInteger, Table, UniqueConstraint

from bms_core.boundary.domains import DEFAULT_LAYOUT_RELATIVE, load_layout
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.bootstrap import apply_metadata_schema, domains_metadata
from bms_core.db.migration import REPO_ROOT
from bms_core.models.base import BaseModel, SnowflakeId
from bms_core.models.platform import MODEL_MODULES
from bms_core.models.platform.backup import SysBackupLog, SysBackupTask
from bms_core.services.table_registry import Datasource, TableStatus, series_tables, table_ownership_view
from bms_core.testing.case import UnitCase
from tests_support.init_channel import temporary_sqlite_url

pytestmark = pytest.mark.kiwi_id(3638)

_STANDARD_COLUMNS = ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version")

_TASK_COLUMNS = (
    *_STANDARD_COLUMNS,
    "name",
    "cron",
    "target",
    "retention_days",
    "status",
    "next_run_at",
    "last_run_at",
    "remark",
)

_LOG_COLUMNS = (
    *_STANDARD_COLUMNS,
    "task_id",
    "target",
    "trigger_source",
    "status",
    "file_key",
    "size",
    "cost_time",
    "started_at",
    "finished_at",
    "error_msg",
    "retention_until",
    "disposed_at",
    "restore_verified_at",
)


class TestBackupModels(UnitCase):
    """备份模型声明与索引 / 约束。"""

    async def test_models_register_and_follow_declaration_rules(self) -> None:
        """两模型继承 BaseModel、标准列齐全、雪花主键且无物理外键。"""
        assert "bms_core.models.platform.backup" in MODEL_MODULES
        task_table = cast("Table", SysBackupTask.__table__)
        log_table = cast("Table", SysBackupLog.__table__)
        assert task_table.name == "sys_backup_task"
        assert log_table.name == "sys_backup_log"
        for model in (SysBackupTask, SysBackupLog):
            assert issubclass(model, BaseModel)
            table = cast("Table", model.__table__)
            assert set(_STANDARD_COLUMNS) <= set(table.columns.keys())
            assert isinstance(table.c.id.type, SnowflakeId)
            assert not table.foreign_keys
            assert "tenant_id" not in table.columns
        assert set(task_table.columns.keys()) == set(_TASK_COLUMNS)
        assert set(log_table.columns.keys()) == set(_LOG_COLUMNS)
        assert isinstance(log_table.c.size.type, BigInteger)

    async def test_indexes_and_unique_constraints_match_table_files(self) -> None:
        """任务表 name 复合唯一 + status/next_run_at；日志表四个业务索引 + 公共软删索引。"""
        task_table = cast("Table", SysBackupTask.__table__)
        log_table = cast("Table", SysBackupLog.__table__)
        task_unique = [item.name for item in task_table.constraints if isinstance(item, UniqueConstraint)]
        assert task_unique == ["uq_sys_backup_task_name_deleted_at"]
        assert {index.name for index in task_table.indexes} == {
            "idx_sys_backup_task_status_next_run_at",
            "idx_sys_backup_task_deleted_at",
        }
        assert {index.name for index in log_table.indexes} == {
            "idx_sys_backup_log_task_started",
            "idx_sys_backup_log_status_started",
            "idx_sys_backup_log_target_started",
            "idx_sys_backup_log_retention",
            "idx_sys_backup_log_deleted_at",
        }


class TestBackupOwnership(UnitCase):
    """表归属登记与 backup 域链表集。"""

    async def test_table_ownership_records_and_series_tables(self) -> None:
        """两表按 owner=platform / domain=backup / datasource=platform / enabled 登记并进链。"""
        records = {record.table_name: record for record in table_ownership_view() if record.domain == "backup"}
        assert set(records) == {"sys_backup_task", "sys_backup_log"}
        for record in records.values():
            assert record.owner == "platform"
            assert record.domain == "backup"
            assert record.datasource == Datasource.PLATFORM
            assert record.status == TableStatus.ENABLED
        owned = series_tables("backup", "platform")
        assert "sys_backup_task" in owned
        assert "sys_backup_log" in owned


class TestBackupDomainLayout(UnitCase):
    """monitor / backup 域布局与占位包可导入。"""

    async def test_domain_layout_declares_monitor_and_backup(self) -> None:
        """两域在域布局中由 platform 承载、placement，backup 域路径含模型文件。"""
        layout = load_layout(REPO_ROOT / DEFAULT_LAYOUT_RELATIVE)
        monitor = layout.entry_of("monitor")
        backup = layout.entry_of("backup")
        assert monitor is not None
        assert backup is not None
        assert monitor.service_key == "platform"
        assert monitor.status == "placement"
        assert list(monitor.public_api) == ["bms_platform.domains.monitor.public"]
        assert backup.service_key == "platform"
        assert backup.status == "placement"
        assert list(backup.public_api) == ["bms_platform.domains.backup.public"]
        assert "backend/libs/bms_core/src/bms_core/models/platform/backup.py" in backup.paths

    async def test_placeholder_domain_packages_importable(self) -> None:
        """两域占位包与公共出口可导入，出口为空占位。"""
        for name in (
            "bms_platform.domains.monitor",
            "bms_platform.domains.monitor.public",
            "bms_platform.domains.backup",
            "bms_platform.domains.backup.public",
        ):
            module = importlib.import_module(name)
            assert module.__name__ == name
        for name in ("bms_platform.domains.monitor.public", "bms_platform.domains.backup.public"):
            assert list(importlib.import_module(name).__all__) == []


class TestBackupSchemaBuild(UnitCase):
    """backup:platform 链幂等建表。"""

    async def test_backup_platform_schema_build_is_idempotent(self) -> None:
        """临时 SQLite 上首建得到新建计数，重跑全部命中已存在且表集恰为两表。"""
        metadata = domains_metadata(ConcurrentStableList(("backup",)), "platform", include_infrastructure=False)
        assert set(metadata.tables.keys()) == {"sys_backup_task", "sys_backup_log"}
        async with temporary_sqlite_url("backup-platform-schema") as url:
            first = await asyncio.to_thread(apply_metadata_schema, url, metadata, target="backup:platform")
            second = await asyncio.to_thread(apply_metadata_schema, url, metadata, target="backup:platform")
        assert (first.total, first.created, first.existing) == (2, 2, 0)
        assert (second.total, second.created, second.existing) == (2, 0, 2)
