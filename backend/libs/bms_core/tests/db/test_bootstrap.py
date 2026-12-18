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

import asyncio
from typing import cast

import pytest
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, UniqueConstraint

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.db.bootstrap import (
    _dm_safe_metadata,
    _prepare_sync_metadata,
    apply_domains_schema,
    apply_metadata_schema,
    apply_unit_schema,
    db_keys_for,
    default_schema_of,
    domains_metadata,
    ensure_unit_schema,
    unit_metadata,
)
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import ARCHIVE_DB_KEY, PLATFORM_DB_KEY
from bms_core.testing.case import UnitCase
from tests_support.init_channel import temporary_databases
from tests_support.shared_access import shared_platform_url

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


def _probe_metadata() -> MetaData:
    """构造单表探针建表集（临时库建表用）。"""
    metadata = MetaData()
    Table(
        "probe_bootstrap_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String(32), nullable=True),
    )
    return metadata


class TestKeyAndSchemaDerivations(UnitCase):
    """数据源键集合与默认模式派生（纯函数）。"""

    async def test_db_keys_follow_datasource(self) -> None:
        """平台 / 归档各一键；租户按开发租户逐个派生；未知段为空。"""
        base = Settings()
        tenant = base.tenant.model_copy(update={"dev_tenants": ConcurrentStableList(("demo", "acme"))})
        settings = base.model_copy(update={"tenant": tenant})

        assert list(db_keys_for("platform", settings)) == [PLATFORM_DB_KEY]
        assert list(db_keys_for("archive", settings)) == [ARCHIVE_DB_KEY]
        assert list(db_keys_for("tenant", settings)) == ["tenant_demo", "tenant_acme"]
        assert list(db_keys_for("unknown", settings)) == []

    async def test_default_schema_only_for_sync_only_dialects(self) -> None:
        """PostgreSQL 无默认模式（空串）；达梦取连接串 database 段作为模式名。"""
        assert default_schema_of(shared_platform_url()) == ""
        assert default_schema_of(DM_URL) == "BMS_TEST_DM"


class TestMetadataDerivations(UnitCase):
    """建表集派生：域集合 / 单元 / 基础设施开关。"""

    async def test_infrastructure_switch_changes_table_set(self) -> None:
        """并入基础设施表与只取域表集不同；空域集合在关闭基础设施时为空表集。"""
        with_infra = domains_metadata(ConcurrentStableList(), "tenant")
        without_infra = domains_metadata(ConcurrentStableList(), "tenant", include_infrastructure=False)

        assert len(with_infra.tables) > len(without_infra.tables)
        assert len(without_infra.tables) == 0

    async def test_unit_metadata_covers_platform_unit(self) -> None:
        """部署单元建表集含平台域表（与单元反推一致）。"""
        metadata = unit_metadata("platform", "platform")

        assert len(metadata.tables) > 0


class TestApplySchemaOnTemporaryDatabase(UnitCase):
    """幂等建表：空表集不建连、临时库首建 / 重跑、域集与单元入口。"""

    async def test_empty_metadata_does_not_connect(self) -> None:
        """空建表集直接返回全 0（不建连，故可用不可达连接串）。"""
        outcome = apply_metadata_schema(DM_URL, MetaData(), target="empty")

        assert outcome.total == 0
        assert outcome.created == 0
        assert outcome.existing == 0
        assert outcome.target == "empty"

    async def test_metadata_schema_is_idempotent(self) -> None:
        """临时库首建得到新建计数，重跑全部命中已存在。"""
        async with temporary_databases("bootstrap_meta") as urls:
            url = urls[0]

            first = await asyncio.to_thread(apply_metadata_schema, url, _probe_metadata(), target="probe")
            assert first.created == 1
            assert first.existing == 0

            second = await asyncio.to_thread(apply_metadata_schema, url, _probe_metadata(), target="probe")
            assert second.created == 0
            assert second.existing == 1

    async def test_domains_and_unit_entrypoints_build_tables(self) -> None:
        """域集入口与单元入口都在临时库建出表集（两者同源）。"""
        async with temporary_databases("bootstrap_unit", count=2) as urls:
            domains_outcome = await apply_domains_schema(
                ConcurrentStableList(("platform_registry",)), "platform", urls[0], target="domains"
            )
            unit_outcome = await apply_unit_schema("platform", "platform", urls[1])

            assert domains_outcome.created > 0
            assert unit_outcome.created > 0


class _UrlResolver:
    """引擎工厂的业务端口替身：只给出「数据源键 → 连接串」，不建引擎。"""

    def __init__(self, mapping: ConcurrentStableDict[str, str]) -> None:
        """初始化。

        Args:
            mapping: 数据源键 → 连接串。
        """
        self._mapping = mapping

    def resolved_url(self, db_key: str) -> str:
        """取数据源连接串（未登记返回空串，使该类别建表集为空）。"""
        return self._mapping.get(db_key, "")


class TestAsyncAndEdgeBranches(UnitCase):
    """异步驱动建表、空表集提前返回与单元建表的开关分支。"""

    async def test_domains_entrypoint_skips_when_table_set_empty(self) -> None:
        """空域集在建表前直接返回全 0（不建连，故可用不可达连接串）。"""
        outcome = await apply_domains_schema(ConcurrentStableList(), "archive", DM_URL, target="empty-domains")

        assert outcome.total == 0
        assert outcome.created == 0

    async def test_domain_metadata_without_infrastructure_is_subset(self) -> None:
        """有域且关闭基础设施：只含该域表集，不含基础设施表。"""
        with_infra = domains_metadata(ConcurrentStableList(("platform_registry",)), "platform")
        without = domains_metadata(
            ConcurrentStableList(("platform_registry",)), "platform", include_infrastructure=False
        )

        assert set(without.tables) <= set(with_infra.tables)
        assert len(without.tables) > 0

    async def test_ensure_unit_schema_skip_branches(self) -> None:
        """开关关闭 / 单元未声明 / 单元未登记域：三种情况都只跳过、不建表。"""
        base = Settings()
        closed = base.model_copy(update={"database": base.database.model_copy(update={"auto_create": False})})
        assert list(await ensure_unit_schema(closed)) == []

        # 后两例必须显式启建表开关：test 环境配置默认 `auto_create=false`，否则会先在开关守卫早退。
        enabled = base.model_copy(update={"database": base.database.model_copy(update={"auto_create": True})})
        undeclared = enabled.model_copy(update={"app": enabled.app.model_copy(update={"unit": "", "service": ""})})
        assert list(await ensure_unit_schema(undeclared)) == []

        unregistered_app = enabled.app.model_copy(update={"unit": "not_a_registered_unit"})
        assert list(await ensure_unit_schema(enabled.model_copy(update={"app": unregistered_app}))) == []

    async def test_ensure_unit_schema_builds_each_datasource_once(self) -> None:
        """正常路径：三库类别各建一次，同一连接串只建一次（去重）。"""
        async with temporary_databases("bootstrap_ensure", count=3) as urls:
            platform_url, tenant_url, archive_url = urls
            base = Settings()
            settings = base.model_copy(
                update={
                    "database": base.database.model_copy(update={"auto_create": True}),
                    "app": base.app.model_copy(update={"unit": "platform"}),
                    "tenant": base.tenant.model_copy(update={"dev_tenants": ConcurrentStableList(("demo",))}),
                }
            )
            resolver = _UrlResolver(
                ConcurrentStableDict(
                    {
                        PLATFORM_DB_KEY: platform_url,
                        "tenant_demo": tenant_url,
                        ARCHIVE_DB_KEY: platform_url,
                    }
                )
            )

            handled = await ensure_unit_schema(settings, factory=cast(EngineFactory, resolver))

            assert PLATFORM_DB_KEY in handled
            assert "tenant_demo" in handled
            assert list(handled).count(PLATFORM_DB_KEY) == 1
            assert archive_url not in [platform_url, tenant_url]
