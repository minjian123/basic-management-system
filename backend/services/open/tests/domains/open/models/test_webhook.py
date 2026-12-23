"""网络回调两表模型与建表落地：表文件口径一致、索引 / 唯一约束命名、归属登记与写入读回。

覆盖（01_02 决策 2 / 7 / 8 / 9 / 10 / 11）：
- `sys_webhook` / `sys_webhook_log` 模型字段 / 类型 / 长度 / 可空 / 应用侧默认值 / 索引与唯一约束命名；
- `bms_open.models.MODEL_MODULES` 解析并指向 webhook 模型模块；
- `TABLE_OWNERSHIP` 三行（两表进 `open:tenant` 清单、`sys_open_log` 为平台审计 `planned`）；
- `open:tenant` 共享租户库会话下写入读回、应用侧默认值与 `(webhook_id, event_id, deleted_at)` 软删除后可复用。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

import pytest
from sqlalchemy import DateTime, Integer, String, Table, Text, UniqueConstraint, select

from bms_core.models.base import Base, BaseModel, SnowflakeId
from bms_core.services.table_registry import Datasource, TableStatus, series_tables, table_record
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from tests_support.package_shape import model_modules
from tests_support.service_cases import OpenDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3613)

_COMMON_COLUMNS = {"id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version"}
_WEBHOOK_COLUMNS = _COMMON_COLUMNS | {"name", "url", "events", "secret", "status", "fail_count"}
_WEBHOOK_LOG_COLUMNS = _COMMON_COLUMNS | {
    "webhook_id",
    "event_id",
    "event",
    "payload",
    "url",
    "status",
    "retry_count",
    "next_retry_at",
    "error_msg",
    "occurred_at",
}
_WEBHOOK_INDEXES = {
    "idx_sys_webhook_status": ("status",),
    "idx_sys_webhook_deleted_at": ("deleted_at",),
}
_WEBHOOK_LOG_INDEXES = {
    "idx_sys_webhook_log_webhook_occurred": ("webhook_id", "occurred_at"),
    "idx_sys_webhook_log_status_occurred": ("status", "occurred_at"),
    "idx_sys_webhook_log_status_next_retry": ("status", "next_retry_at"),
    "idx_sys_webhook_log_deleted_at": ("deleted_at",),
}


def _table(name: str) -> Table:
    """按表名取元数据中的表对象。"""
    return Base.metadata.tables[name]


def _column_default(table: Table, name: str) -> object:
    """取列的应用侧默认值（`default`，非数据库 `server_default`）。"""
    column = table.columns[name]
    default = column.default
    if default is None:
        return None
    return cast("object", getattr(default, "arg", None))


class TestWebhookModelDeclaration(ServiceUnitCase):
    """两表模型声明：表名、字段集合 / 类型 / 可空 / 默认值 / 索引与唯一约束。"""

    def test_table_names_and_common_fields(self) -> None:
        """表名与公共字段（继承 BaseModel 雪花 ID / 审计 / 软删除 / 乐观锁）。"""
        assert SysWebhook.__tablename__ == "sys_webhook"
        assert SysWebhookLog.__tablename__ == "sys_webhook_log"
        for model, name in ((SysWebhook, "sys_webhook"), (SysWebhookLog, "sys_webhook_log")):
            assert issubclass(model, BaseModel)
            assert isinstance(_table(name).columns["id"].type, SnowflakeId)

    def test_column_sets(self) -> None:
        """字段集合与表文件一致（业务字段 + 公共字段）。"""
        assert set(_table("sys_webhook").columns.keys()) == _WEBHOOK_COLUMNS
        assert set(_table("sys_webhook_log").columns.keys()) == _WEBHOOK_LOG_COLUMNS

    def test_webhook_column_types_lengths_and_defaults(self) -> None:
        """`sys_webhook` 列类型 / 长度 / 可空 / 应用侧默认值。"""
        table = _table("sys_webhook")
        assert isinstance(table.c.name.type, String) and table.c.name.type.length == 128
        assert isinstance(table.c.url.type, String) and table.c.url.type.length == 1024
        assert isinstance(table.c.events.type, Text)
        assert isinstance(table.c.secret.type, String) and table.c.secret.type.length == 255
        assert isinstance(table.c.status.type, String) and table.c.status.type.length == 16
        assert isinstance(table.c.fail_count.type, Integer)
        for name in ("name", "url", "events", "secret", "status", "fail_count"):
            assert table.c[name].nullable is False
        assert _column_default(table, "events") == "[]"
        assert _column_default(table, "status") == "enabled"
        assert _column_default(table, "fail_count") == 0

    def test_webhook_log_column_types_lengths_and_defaults(self) -> None:
        """`sys_webhook_log` 列类型 / 长度 / 可空 / 应用侧默认值。"""
        table = _table("sys_webhook_log")
        assert isinstance(table.c.webhook_id.type, SnowflakeId)
        assert table.c.webhook_id.nullable is False
        assert isinstance(table.c.event_id.type, String) and table.c.event_id.type.length == 64
        assert isinstance(table.c.event.type, String) and table.c.event.type.length == 128
        assert isinstance(table.c.payload.type, Text)
        assert isinstance(table.c.url.type, String) and table.c.url.type.length == 1024
        assert isinstance(table.c.status.type, String) and table.c.status.type.length == 16
        assert isinstance(table.c.retry_count.type, Integer)
        assert isinstance(table.c.next_retry_at.type, DateTime)
        assert isinstance(table.c.error_msg.type, String) and table.c.error_msg.type.length == 512
        assert isinstance(table.c.occurred_at.type, DateTime)
        for name in ("event_id", "event", "payload", "url", "status", "retry_count", "occurred_at"):
            assert table.c[name].nullable is False
        assert table.c.next_retry_at.nullable is True
        assert table.c.error_msg.nullable is True
        assert _column_default(table, "status") == "pending"
        assert _column_default(table, "retry_count") == 0

    def test_indexes_and_unique_constraint(self) -> None:
        """索引命名与列口径：`sys_webhook` 1 业务 + 公共软删除；`sys_webhook_log` 3 业务 + 公共软删除 + 1 唯一约束。"""
        webhook = _table("sys_webhook")
        webhook_log = _table("sys_webhook_log")
        webhook_indexes = {str(index.name): tuple(column.name for column in index.columns) for index in webhook.indexes}
        log_indexes = {str(index.name): tuple(column.name for column in index.columns) for index in webhook_log.indexes}
        assert webhook_indexes == _WEBHOOK_INDEXES
        assert log_indexes == _WEBHOOK_LOG_INDEXES
        assert {str(c.name) for c in webhook.constraints if isinstance(c, UniqueConstraint)} == set()
        log_uniques = {str(c.name) for c in webhook_log.constraints if isinstance(c, UniqueConstraint)}
        assert log_uniques == {"uq_sys_webhook_log_webhook_event"}
        constraint = next(
            constraint for constraint in webhook_log.constraints if isinstance(constraint, UniqueConstraint)
        )
        assert tuple(column.name for column in constraint.columns) == ("webhook_id", "event_id", "deleted_at")


class TestOpenModelModulesAndOwnership(ServiceUnitCase):
    """模型清单与表归属登记：两表进 `open:tenant`，`sys_open_log` 归平台审计 `planned`。"""

    def test_model_modules_registered(self) -> None:
        """服务模型清单指向网络回调模型模块（`bms_open.domains.open.models.webhook`）且可导入。"""
        assert list(model_modules("open")) == ["bms_open.domains.open.models.webhook"]

    def test_webhook_ownership_rows(self) -> None:
        """两表归属 `owner=open`、`domain=open`、`datasource=tenant`、`status=enabled` 并进入 `open:tenant` 清单。"""
        chain = series_tables("open", "tenant")
        for table_name in ("sys_webhook", "sys_webhook_log"):
            record = table_record(table_name)
            assert record is not None
            assert record.owner == "open"
            assert record.domain == "open"
            assert record.datasource == Datasource.TENANT
            assert record.status == TableStatus.ENABLED
            assert table_name in chain

    def test_open_log_ownership_row(self) -> None:
        """`sys_open_log` 归平台审计域（`owner=platform`、`domain=log`、`platform`、`planned`，不进迁移链清单）。"""
        record = table_record("sys_open_log")

        assert record is not None
        assert record.owner == "platform"
        assert record.domain == "log"
        assert record.datasource == Datasource.PLATFORM
        assert record.status == TableStatus.PLANNED
        assert "sys_open_log" not in series_tables("log", "platform")


class TestWebhookTablesDatabase(OpenDbCase):
    """`open:tenant` 租户库会话：写入读回、应用侧默认值与唯一约束软删后可复用。"""

    async def test_defaults_and_write_roundtrip(self) -> None:
        """写入使用应用侧默认值（`events="[]"` / `status="enabled"` / `fail_count=0`）并可读回。"""
        webhook = SysWebhook(name=self.slug("hook"), url="https://callback.example.test/hook", secret="enc:v1:cipher")
        self.session.add(webhook)
        await self.session.commit()
        webhook_id = webhook.id

        loaded = await self.session.get(SysWebhook, webhook_id)

        assert loaded is not None
        assert loaded.status == "enabled"
        assert loaded.fail_count == 0
        assert loaded.events == "[]"
        assert loaded.version == 1

    async def test_soft_delete_releases_business_key(self) -> None:
        """同 `(webhook_id, event_id)` 软删除后可再落一条活动记录（复合唯一口径 `(键, deleted_at)`）。"""
        now = datetime(2026, 12, 23, 8, 30, 0)
        webhook = SysWebhook(
            name=self.slug("hook"),
            url="https://callback.example.test/hook",
            events='["wf.task.completed"]',
            secret="enc:v1:cipher",
        )
        self.session.add(webhook)
        await self.session.flush()
        webhook_id = webhook.id
        event_id = self.slug("ev")

        def _new_log() -> SysWebhookLog:
            return SysWebhookLog(
                webhook_id=webhook_id,
                event_id=event_id,
                event="wf.task.completed",
                payload='{"task_id": "1"}',
                url="https://callback.example.test/hook",
                next_retry_at=now,
                occurred_at=now,
            )

        first = _new_log()
        self.session.add(first)
        await self.session.commit()
        first_id = first.id
        assert first.status == "pending"
        assert first.retry_count == 0

        row = await self.session.get(SysWebhookLog, first_id)
        assert row is not None
        row.soft_delete()
        await self.session.commit()

        reused = _new_log()
        self.session.add(reused)
        await self.session.commit()

        assert reused.id != first_id
        assert reused.status == "pending"
        active = await self.session.execute(
            select(SysWebhookLog.id).where(
                SysWebhookLog.webhook_id == webhook_id,
                SysWebhookLog.event_id == event_id,
                SysWebhookLog.deleted_at.is_(None),
            )
        )
        assert [int(row_id) for row_id in active.scalars().all()] == [int(reused.id)]
