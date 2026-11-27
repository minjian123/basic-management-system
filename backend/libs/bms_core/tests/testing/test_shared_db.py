"""共享测试库准备集（Kiwi 2592）：建什么、播什么、幂等与回落。

重写口径：准备集是「统一初始化」的唯一内容来源，用例在**临时库**（`tmp_path` 下的探针库）
上验证五件事——建表集按数据源划分、种子主键对齐、重复执行行数不增、域布局不可用时回落全模型、
SQLite 并发口径落在建引擎处。不碰会话共享库（那是初始化阶段的职责）；同步入口一律
`asyncio.to_thread` 跑（它与驱动夹具同口径，不在事件循环里再 `asyncio.run`）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.migration import BASE_MODEL_MODULES, COMMON_MODEL_MODULES
from bms_core.db.sqlite import create_async_engine
from bms_core.models.base import Base
from bms_core.models.tenant.tenant import SysTenant
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_core.testing import shared_db
from bms_core.testing.case import UnitCase

pytestmark = [
    pytest.mark.kiwi_id(2592),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="create"),
]


def _url(tmp_path: Path, name: str) -> str:
    """临时库连接串（每个用例一份库文件）。"""
    return f"sqlite+aiosqlite:///{(tmp_path / f'{name}.db').as_posix()}"


async def _count(url: str, table: str) -> int:
    """在探针库上数某表行数。"""
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return int((await connection.execute(text(f"SELECT COUNT(*) FROM {table}"))).scalar_one())
    finally:
        await engine.dispose()


async def _query(url: str, statement: Any) -> ConcurrentStableList[Any]:
    """在探针库上执行查询并取回全部行（行形态随 `select(...)` 而定，故取 `Any`）。"""
    engine: AsyncEngine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            return ConcurrentStableList((await session.execute(statement)).all())
    finally:
        await engine.dispose()


class TestModelModules(UnitCase):
    """建表集清单。"""

    async def test_covers_base_and_infrastructure(self) -> None:
        """建表集 = 共享模型模块 + 基座基础设施模型；集合完整。"""
        modules = shared_db.default_model_modules()

        assert tuple(modules[: len(COMMON_MODEL_MODULES)]) == tuple(COMMON_MODEL_MODULES)
        assert set(modules) == set(COMMON_MODEL_MODULES) | set(BASE_MODEL_MODULES)


class TestPreparePlatform(UnitCase):
    """平台库准备集：建表 / 种子 / 对齐 / 服务目录。"""

    async def test_creates_tables_without_seeding(self) -> None:
        """`seed_tenant_ids=()` 只建表：不播租户、不对齐主键（产品仓口径）。"""
        url = _url(self.workdir, "platform")

        await asyncio.to_thread(shared_db.prepare_platform, url, seed_tenant_ids=())

        assert await _count(url, "sys_tenant") == 0
        assert await _count(url, "sys_table_ownership") > 0

    async def test_seeds_and_aligns_tenants(self) -> None:
        """默认口径：播种子租户并把主键对齐到测试租户源；重复执行行数不增。"""
        url = _url(self.workdir, "seeded")

        await asyncio.to_thread(shared_db.prepare_platform, url)
        await asyncio.to_thread(shared_db.prepare_platform, url)

        rows = await _query(url, select(SysTenant.code, SysTenant.id))
        assert {str(code): int(ident) for code, ident in rows} == {
            code: ident for code, ident in shared_db.SEED_TENANT_IDS
        }
        assert await _count(url, "sys_tenant") == len(shared_db.SEED_TENANT_IDS)

        database_rows = await _query(url, select(SysTenantDatabase.tenant_id))
        assert {int(row[0]) for row in database_rows} == {ident for _, ident in shared_db.SEED_TENANT_IDS}

    async def test_seeds_service_catalog(self) -> None:
        """`seed_catalog=True`：服务目录与产品档案一并 upsert（平台仓口径）。"""
        url = _url(self.workdir, "catalog")

        await asyncio.to_thread(shared_db.prepare_platform, url, seed_catalog=True)

        assert await _count(url, "sys_module") > 0

    async def test_async_entry_accepts_extra_modules_and_custom_ids(self) -> None:
        """异步入口：额外模型模块被导入，自定义种子主键生效。"""
        url = _url(self.workdir, "custom")

        await shared_db.prepare_platform_async(
            url,
            model_modules=("bms_core.models.base",),
            seed_tenant_ids=(("demo", 5005),),
        )

        rows = await _query(url, select(SysTenant.code, SysTenant.id))
        assert {str(code): int(ident) for code, ident in rows}["demo"] == 5005


class TestAlignSeedTenantIds(UnitCase):
    """种子主键对齐：空清单 / 未知编码 / 正常。"""

    async def test_empty_is_noop(self) -> None:
        """空种子清单直接返回，不建引擎、不写库。"""
        await shared_db.align_seed_tenant_ids(_url(self.workdir, "empty"), ())

    async def test_skips_unknown_code(self) -> None:
        """库里没有的租户编码跳过（不插入新行，也不报错）。"""
        url = _url(self.workdir, "missing")
        await asyncio.to_thread(shared_db.prepare_platform, url, seed_tenant_ids=())

        await shared_db.align_seed_tenant_ids(url, (("nope", 7007),))

        assert await _count(url, "sys_tenant") == 0


class TestSeedTableOwnership(UnitCase):
    """表归属登记：只播一次。"""

    async def test_is_idempotent(self) -> None:
        """第二次命中已有行即返回，不重复插入。"""
        url = _url(self.workdir, "ownership")
        await asyncio.to_thread(shared_db.prepare_platform, url, seed_tenant_ids=())

        await shared_db.seed_table_ownership(url)
        first = await _count(url, "sys_table_ownership")
        await shared_db.seed_table_ownership(url)

        assert first > 0
        assert await _count(url, "sys_table_ownership") == first


class TestPrepareTenant(UnitCase):
    """租户库准备集：按域建表 + 参数种子。"""

    async def test_creates_tables_and_configs(self) -> None:
        """建表 + 系统参数种子；重复执行不增行。"""
        url = _url(self.workdir, "tenant")

        await asyncio.to_thread(shared_db.prepare_tenant, url, domains=("platform_config",))
        first = await _count(url, "sys_config")
        await asyncio.to_thread(shared_db.prepare_tenant, url, domains=("platform_config",))

        assert first > 0
        assert await _count(url, "sys_config") == first

    async def test_async_entry_imports_extra_model_modules(self) -> None:
        """异步入口：额外模型模块先导入再建表（域派生取不到时兜底）。"""
        url = _url(self.workdir, "tenant_extra")

        await shared_db.prepare_tenant_async(url, domains=("platform_config",), model_modules=("bms_core.models.base",))

        assert await _count(url, "sys_config") > 0


class TestTenantMetadata(UnitCase):
    """租户建表集派生与回落。"""

    async def test_uses_known_domains_when_unspecified(self) -> None:
        """`domains=None` 取本仓已知域；返回的元数据是平台元数据的子集（只含租户侧表）。"""
        metadata = shared_db.tenant_metadata()

        assert metadata.tables
        assert set(metadata.tables) <= set(Base.metadata.tables)

    async def test_falls_back_to_all_models_on_layout_error(self) -> None:
        """域布局不可用 → 打印提示并回落到全模型并集：宁可多建表，不少建。"""
        from bms_core.core.exceptions import ConfigError

        def _raise(domains: object, datasource: str) -> None:
            raise ConfigError("domain layout missing")

        self.monkeypatch.setattr(shared_db, "domains_metadata", _raise)
        metadata = shared_db.tenant_metadata(("platform_config",))

        assert metadata is Base.metadata
        assert "域布局不可用" in self.capsys.readouterr().out


class TestSqliteConcurrency(UnitCase):
    """SQLite 并发口径与建表幂等。"""

    async def test_sets_wal_and_busy_timeout(self) -> None:
        """WAL + 忙等上限 + 关闭自动检查点（连接级兜底）。"""
        engine = create_async_engine(_url(self.workdir, "pragma"))
        try:
            await shared_db.enable_concurrency(engine)
            async with engine.connect() as connection:
                journal = (await connection.execute(text("PRAGMA journal_mode"))).scalar_one()
                timeout = (await connection.execute(text("PRAGMA busy_timeout"))).scalar_one()
                checkpoint = (await connection.execute(text("PRAGMA wal_autocheckpoint"))).scalar_one()
        finally:
            await engine.dispose()

        assert str(journal).lower() == "wal"
        assert int(timeout) > 0
        assert int(checkpoint) == 0

    async def test_create_tables_is_idempotent(self) -> None:
        """同一元数据重复建表不抛错（建表集幂等是初始化阶段的前提）。"""
        url = _url(self.workdir, "twice")

        await shared_db.create_tables(url, Base.metadata)
        await shared_db.create_tables(url, Base.metadata)

        assert await _count(url, "sys_tenant") == 0

    async def test_enable_concurrency_skips_non_sqlite(self) -> None:
        """PostgreSQL 引擎不发 SQLite 的 PRAGMA（并发由真库承担），直接返回不报错。"""
        engine = SimpleNamespace(url=make_url("postgresql+psycopg://u:p@h/db"))

        await shared_db.enable_concurrency(engine)  # type: ignore[arg-type]
