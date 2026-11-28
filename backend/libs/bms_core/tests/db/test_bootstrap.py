"""db 启动期建表（Kiwi 2620）：取键、建表集派生、异步 / 同步建表、单元化总入口。

为什么这层值得测：建表是「库结构 = 所含域表集并集」的唯一执行点——取错键会把表建到别的库，
按方言选错路径会让达梦在异步驱动上炸，幂等判据写错会在重复启动时重建表。故这里钉住三条：
键集合（平台 / 租户 / 归档）、异步与同步两条建表路径、以及总入口的四条跳过分支。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Column, Integer, MetaData, Table

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.db import bootstrap
from bms_core.db.bootstrap import (
    SchemaOutcome,
    _apply_async,
    _apply_sync,
    _gate_key_for,
    _is_async_url,
    _tables_of,
    apply_domains_schema,
    apply_unit_schema,
    db_keys_for,
    default_schema_of,
    domains_metadata,
    ensure_unit_schema,
    unit_metadata,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2620)


def _metadata(names: ConcurrentStableList[str]) -> MetaData:
    """构造最小建表集元数据。

    Args:
        names: 表名列表。

    Returns:
        MetaData: 元数据。
    """
    metadata = MetaData()
    for name in names:
        Table(name, metadata, Column("id", Integer, primary_key=True))
    return metadata


class TestKeyResolution(UnitCase):
    """取键与方言判定：平台 / 租户 / 归档三态与异步驱动识别。"""

    async def test_db_keys_per_datasource(self) -> None:
        """平台 / 归档单键；租户按 `dev_tenants` 逐租户；未知数据源为空。"""
        cfg = Settings()
        cfg.tenant.dev_tenants = ConcurrentStableList(["demo", "acme"])
        assert db_keys_for("platform", cfg) == ConcurrentStableList(["platform"])
        assert db_keys_for("archive", cfg) == ConcurrentStableList(["archive"])
        assert db_keys_for("tenant", cfg) == ConcurrentStableList(["tenant_demo", "tenant_acme"])
        cfg.tenant.dev_tenants = ConcurrentStableList()
        assert db_keys_for("tenant", cfg) == ConcurrentStableList()
        assert db_keys_for("unknown", cfg) == ConcurrentStableList()

    async def test_gate_keys(self) -> None:
        """建表写门的键：平台 / 归档取自身，其余归到租户段。"""
        assert _gate_key_for("platform") == "platform"
        assert _gate_key_for("archive") == "archive"
        assert _gate_key_for("tenant") == "tenant"

    @pytest.mark.own_db("验证方言判定：只用连接串字符串，不建库不建连", scope="memory")
    async def test_dialect_helpers(self) -> None:
        """默认模式名只在同步方言（达梦）取 `database` 段；异步驱动按驱动名判定。"""
        assert default_schema_of("sqlite+aiosqlite:///app.db") == ""
        assert default_schema_of("dm+dmPython://u:p@h:5236/DEMO") == "DEMO"
        assert _is_async_url("sqlite+aiosqlite:///app.db") is True
        assert _is_async_url("mysql+aiomysql://u:p@h/db") is True
        assert _is_async_url("postgresql+psycopg://u:p@h/db") is False
        assert _is_async_url("sqlite+pysqlite:///app.db") is False
        assert _is_async_url("dm+dmPython://u:p@h/schema") is False

    async def test_tables_without_infrastructure_enumerates_domains(self) -> None:
        """不含基础设施表时按域逐个并集（数据搬迁口径）。"""
        cfg = Settings()
        cfg.app.service = "platform"
        domains = bootstrap.unit_domains(bootstrap.unit_key(cfg))
        assert domains
        tables = _tables_of(ConcurrentStableList(domains), "platform", include_infrastructure=False)
        assert isinstance(tables, ConcurrentStableSet)
        assert set(tables) <= set(unit_metadata(bootstrap.unit_key(cfg), "platform").tables)

    async def test_schema_outcome_contract(self) -> None:
        """建表结果契约（目标标签 + 总数 / 新建 / 已存在）。"""
        outcome = SchemaOutcome(target="platform", total=3, created=2, existing=1)
        assert (outcome.target, outcome.total, outcome.created, outcome.existing) == ("platform", 3, 2, 1)


@pytest.mark.own_db("被测物即建表：目标库全部落在 tmp_path 的一次性 SQLite 文件", scope="ddl")
class TestSchemaApplication(UnitCase):
    """建表：异步 / 同步两条路径、幂等、表集空即跳过。"""

    async def test_async_path_creates_then_is_idempotent(self) -> None:
        """异步驱动：首次新建全部表，重复执行零新建。"""
        url = f"sqlite+aiosqlite:///{(self.workdir / 'async.db').as_posix()}"
        metadata = _metadata(ConcurrentStableList(["t_a", "t_b"]))
        assert await _apply_async(url, metadata) == (2, 0)
        assert await _apply_async(url, metadata) == (0, 2)

    async def test_sync_path_creates_then_is_idempotent(self) -> None:
        """同步驱动：首次新建，重复执行零新建（不依赖方言 `checkfirst`）。"""
        url = f"sqlite+pysqlite:///{(self.workdir / 'sync.db').as_posix()}"
        metadata = _metadata(ConcurrentStableList(["t_a"]))
        assert _apply_sync(url, metadata, "") == (1, 0)
        assert _apply_sync(url, metadata, "") == (0, 1)

    async def test_apply_domains_schema_routes_by_driver(self) -> None:
        """域集建表：异步 / 同步两条路径都经门执行并回填结果。"""
        cfg = Settings()
        cfg.app.service = "platform"
        async_url = f"sqlite+aiosqlite:///{(self.workdir / 'domains_async.db').as_posix()}"
        sync_url = f"sqlite+pysqlite:///{(self.workdir / 'domains_sync.db').as_posix()}"
        domains = bootstrap.unit_domains(bootstrap.unit_key(cfg))
        assert domains, "平台单元应有已登记域"
        async_outcome = await apply_domains_schema(domains, "platform", async_url, target="async-target")
        assert async_outcome.target == "async-target"
        assert async_outcome.total == async_outcome.created + async_outcome.existing
        sync_outcome = await apply_domains_schema(domains, "platform", sync_url)
        assert sync_outcome.target.endswith(":platform")
        assert sync_outcome.total > 0

    async def test_empty_table_set_skips_connection(self) -> None:
        """表集为空即跳过（不建连、返回全 0）。"""
        from sqlalchemy import MetaData

        def _empty_metadata(*args: object, **kwargs: object) -> MetaData:
            """返回空建表集（模拟该域在该库无表）。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Returns:
                MetaData: 空元数据。
            """
            del args, kwargs
            return MetaData()

        self.monkeypatch.setattr(bootstrap, "domains_metadata", _empty_metadata)
        outcome = await apply_domains_schema(
            ConcurrentStableList(["platform"]), "platform", "sqlite+aiosqlite:///never.db"
        )
        assert (outcome.total, outcome.created, outcome.existing) == (0, 0, 0)

    async def test_unit_metadata_and_domain_subset(self) -> None:
        """单元建表集含基础设施表；数据搬迁口径不含。"""
        unit = bootstrap.unit_key(Settings())
        full = unit_metadata(unit, "platform")
        without_infra = domains_metadata(bootstrap.unit_domains(unit), "platform", include_infrastructure=False)
        assert set(full.tables) >= set(without_infra.tables)
        assert len(full.tables) > 0
        subset = _tables_of(
            ConcurrentStableList(bootstrap.unit_domains(unit)), "platform", include_infrastructure=False
        )
        assert isinstance(subset, ConcurrentStableSet)

    async def test_apply_unit_schema_labels_by_unit(self) -> None:
        """单元建表入口按「单元:数据源」打标签。"""
        cfg = Settings()
        cfg.app.service = "platform"
        unit = bootstrap.unit_key(cfg)
        url = f"sqlite+aiosqlite:///{(self.workdir / 'unit.db').as_posix()}"
        outcome = await apply_unit_schema(unit, "platform", url)
        assert outcome.target == f"{unit}:platform"


class TestEnsureUnitSchema(UnitCase):
    """总入口：开关 / 单元 / 域集三道跳过与键去重。"""

    def _settings(self) -> Settings:
        """构造开启自动建表的配置。

        Returns:
            Settings: 配置实例。
        """
        cfg = Settings()
        cfg.database.auto_create = True
        cfg.app.service = "platform"
        return cfg

    async def test_skips_when_auto_create_disabled(self) -> None:
        """开关关闭：不建表、不取引擎。"""
        cfg = Settings()
        cfg.database.auto_create = False
        assert await ensure_unit_schema(cfg) == ConcurrentStableList()

    async def test_skips_without_unit(self) -> None:
        """未声明部署单元：跳过。"""
        cfg = self._settings()
        cfg.app.unit = ""
        cfg.app.service = ""
        assert await ensure_unit_schema(cfg) == ConcurrentStableList()

    async def test_skips_unregistered_unit(self) -> None:
        """单元未在域布局登记（`unit_domains` 抛错）：跳过并告警。"""
        cfg = self._settings()
        cfg.app.unit = "no-such-unit"
        cfg.app.service = "no-such-unit"
        assert await ensure_unit_schema(cfg) == ConcurrentStableList()

    async def test_unregistered_unit_is_skipped(self) -> None:
        """域布局里查不到该单元（`unit_domains` 抛错）：跳过、不阻断启动。"""

        def _raise(unit: str) -> ConcurrentStableList[str]:
            """恒抛未登记。

            Args:
                unit: 部署单元。

            Raises:
                ConfigError: 恒抛。
            """
            raise ConfigError(f"域布局未登记：{unit}")

        self.monkeypatch.setattr(bootstrap, "unit_domains", _raise)
        cfg = self._settings()
        cfg.app.unit = "ghost-unit"
        assert await ensure_unit_schema(cfg) == ConcurrentStableList()

    async def test_skips_unit_without_domains(self) -> None:
        """单元已声明但域集为空：跳过（脚手架 / 产品自建布局）。"""

        def _no_domains(unit: str) -> ConcurrentStableList[str]:
            """返回空域集。

            Args:
                unit: 部署单元。

            Returns:
                ConcurrentStableList[str]: 空域集。
            """
            del unit
            return ConcurrentStableList()

        self.monkeypatch.setattr(bootstrap, "unit_domains", _no_domains)
        assert await ensure_unit_schema(self._settings()) == ConcurrentStableList()

    @pytest.mark.own_db("连接串为替身字符串（只验证键去重逻辑），不建库不建连", scope="memory")
    async def test_builds_each_distinct_url_once(self) -> None:
        """按「平台 → 租户 → 归档」逐库建表；同一连接串只建一次。"""
        cfg = self._settings()
        cfg.tenant.dev_tenants = ConcurrentStableList(["demo"])
        built: ConcurrentStableList[str] = ConcurrentStableList()

        async def _fake_apply(
            unit: str, datasource: str, url: str, *, target: str = "", schema: str = ""
        ) -> SchemaOutcome:
            """记录建表调用。

            Args:
                unit: 部署单元。
                datasource: 数据源段。
                url: 连接串。
                target: 目标标签。
                schema: 模式名。

            Returns:
                SchemaOutcome: 有新表的建表结果。
            """
            del unit, datasource, schema
            built.add(target)
            return SchemaOutcome(target=target, total=1, created=1, existing=0)

        class _Factory:
            """引擎工厂替身：平台与租户同串（去重）、归档独立串。"""

            def resolved_url(self, db_key: str) -> str:
                """按库键给连接串。

                Args:
                    db_key: 数据源键。

                Returns:
                    str: 连接串。
                """
                return "sqlite:///shared" if db_key != "archive" else "sqlite:///archive"

        self.monkeypatch.setattr(bootstrap, "apply_unit_schema", _fake_apply)
        handled = await ensure_unit_schema(cfg, factory=cast("Any", _Factory()))
        # 租户库与平台库解析到同一连接串 → 去重后只建一次（单库部署的既有行为）
        assert built == ConcurrentStableList(["platform", "archive"])
        assert handled == ConcurrentStableList(["platform", "archive"])

    @pytest.mark.own_db("连接串为替身字符串（只验证键去重逻辑），不建库不建连", scope="memory")
    async def test_empty_outcome_is_not_reported(self) -> None:
        """建表集为空（`total == 0`）的库不计入已建清单。"""
        cfg = self._settings()

        async def _empty(unit: str, datasource: str, url: str, *, target: str = "", schema: str = "") -> SchemaOutcome:
            """返回空表集结果。

            Args:
                unit: 部署单元。
                datasource: 数据源段。
                url: 连接串。
                target: 目标标签。
                schema: 模式名。

            Returns:
                SchemaOutcome: 全 0 结果。
            """
            del unit, datasource, url, schema
            return SchemaOutcome(target=target, total=0, created=0, existing=0)

        class _Factory:
            """引擎工厂替身：所有键同一连接串。"""

            def resolved_url(self, db_key: str) -> str:
                """返回固定连接串。

                Args:
                    db_key: 数据源键。

                Returns:
                    str: 连接串。
                """
                del db_key
                return "sqlite:///shared"

        self.monkeypatch.setattr(bootstrap, "apply_unit_schema", _empty)
        assert await ensure_unit_schema(cfg, factory=cast("Any", _Factory())) == ConcurrentStableList()
