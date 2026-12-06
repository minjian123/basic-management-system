"""建表通道的达梦方言适配：含可空列的唯一约束在达梦建表时跳过。

为什么这层要钉住：达梦把唯一约束里的 NULL 视为**相等**（PostgreSQL 视为互不相等），而本仓
「软删唯一」一律写成 `UNIQUE(业务列, deleted_at)`（活动行 `deleted_at IS NULL`）——在 PostgreSQL
上等价于不生效，在达梦上却退化为「业务列全表唯一」，`form_key` 这类全表同值列直接变成「每表
只允许一条活动行」（`integration-dm8` 播种第二个种子租户即撞 `-6602`）。适配落在达梦建表通道
（模型与 PostgreSQL / MySQL 的 DDL 不动），故这里断言的是「达梦副本剔除了什么、原元数据未被
改动、其它方言原样返回」。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, UniqueConstraint

from bms_core.db.bootstrap import _dm_safe_metadata, _prepare_sync_metadata
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2621)

DM_URL = "dm+dmPython://SYSDBA:secret@127.0.0.1:5236/BMS_TEST_DM"
"""达梦连接串（只取方言名，不建连）。"""

PG_URL = "postgresql+psycopg://bms_test:secret@127.0.0.1:5432/bms_test_pg"
"""非达梦连接串（用于确认原样返回）。"""


def _metadata() -> MetaData:
    """构造带「软删唯一」约束与唯一索引的探针建表集。

    Returns:
        MetaData: 含 `(code, deleted_at)` 复合唯一约束、`code` 单列唯一约束、可空列唯一索引
        与非唯一索引的元数据。
    """
    metadata = MetaData()
    Table(
        "probe_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("code", String(20), nullable=False),
        Column("deleted_at", String(20), nullable=True),
        UniqueConstraint("code", "deleted_at", name="uq_probe_code_deleted_at"),
        UniqueConstraint("code", name="uq_probe_code"),
        Index("uq_probe_deleted_at", "deleted_at", unique=True),
        Index("idx_probe_code", "code"),
    )
    return metadata


class TestDmSafeMetadata(UnitCase):
    """达梦建表集副本：剔除口径、非达梦原样返回、入参零副作用。"""

    async def test_skips_nullable_unique_constraint_and_index(self) -> None:
        """含可空列的唯一约束 / 唯一索引被剔除，非空列的唯一约束保留。"""
        copied = _dm_safe_metadata(_metadata())
        table = copied.tables["probe_table"]
        assert {item.name for item in table.constraints if isinstance(item, UniqueConstraint)} == {"uq_probe_code"}
        assert {item.name for item in table.indexes} == {"idx_probe_code"}

    async def test_keeps_original_untouched(self) -> None:
        """过滤只作用于副本：原元数据的约束与索引一个不少。"""
        metadata = _metadata()
        _dm_safe_metadata(metadata)
        table = metadata.tables["probe_table"]
        assert {item.name for item in table.constraints if isinstance(item, UniqueConstraint)} == {
            "uq_probe_code_deleted_at",
            "uq_probe_code",
        }
        assert {item.name for item in table.indexes} == {"uq_probe_deleted_at", "idx_probe_code"}

    async def test_no_skip_returns_copy(self) -> None:
        """没有可剔除项时仍返回副本（跳过日志的零值分支）。"""
        metadata = MetaData()
        Table(
            "plain_table",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("code", String(20), nullable=False),
            UniqueConstraint("code", name="uq_plain_code"),
        )
        copied = _dm_safe_metadata(metadata)
        assert copied is not metadata
        assert "plain_table" in copied.tables

    async def test_prepare_returns_original_for_other_dialects(self) -> None:
        """非达梦方言原样返回同一对象（不做拷贝）。"""
        metadata = _metadata()
        assert _prepare_sync_metadata(PG_URL, metadata) is metadata

    async def test_prepare_filters_for_dm(self) -> None:
        """达梦方言返回过滤后的副本。"""
        metadata = _metadata()
        prepared = _prepare_sync_metadata(DM_URL, metadata)
        assert prepared is not metadata
        assert {item.name for item in prepared.tables["probe_table"].indexes} == {"idx_probe_code"}
