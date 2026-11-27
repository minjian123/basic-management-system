"""测试期 DDL 串行化（Kiwi 2582）：门锁退场后只验「建表助手」的判定与幂等。

重写口径：`file_lock` 已退场为空区间，本文件不再验「谁在等锁」，只钉四件事——
库身份判定（文件 / 内存 / 非 SQLite）、存在性重判与幂等容错、非 SQLite 直通、
安装幂等且不落锁文件（防止有人把锁逻辑加回来）。探针库一律落 `tmp_path`。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import ddl
from bms_core.testing.case import UnitCase

pytestmark = [
    pytest.mark.kiwi_id(2582),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="ddl"),
]


def _metadata(name: str) -> MetaData:
    """构造单表元数据（表名带用例前缀，避免与其它元数据串味）。"""
    metadata = MetaData()
    Table(name, metadata, Column("id", Integer, primary_key=True))
    return metadata


class _FakeBind:
    """只有 `url` 的假绑定（非 SQLite / 无 URL 两种情形用）。"""

    def __init__(self, url: Any) -> None:
        """保存 URL 或 `None`。"""
        self.url = url


class _MissingInspector:
    """「表不存在」的检查器替身（用来强制走建表分支）。"""

    def has_table(self, name: str) -> bool:
        """一律报不存在。"""
        del name
        return False


def _fake_inspect(bind: Any) -> _MissingInspector:
    """替换 `ddl.inspect`：不碰真实库，让存在性判定恒为假。"""
    del bind
    return _MissingInspector()


class TestSqliteDatabase(UnitCase):
    """`_sqlite_database`：哪些绑定需要排队。"""

    async def test_recognises_file_engine(self) -> None:
        """文件型 SQLite 引擎 → 返回库文件路径；内存库 / 无 URL → None。"""
        database = self.workdir / "probe.db"
        engine = create_engine(f"sqlite:///{database.as_posix()}")
        try:
            assert ddl._sqlite_database(engine) == database.as_posix()  # pyright: ignore[reportPrivateUsage]
        finally:
            engine.dispose()

        memory = create_engine("sqlite://")
        try:
            assert ddl._sqlite_database(memory) is None  # pyright: ignore[reportPrivateUsage]
        finally:
            memory.dispose()

        assert ddl._sqlite_database(_FakeBind(None)) is None  # pyright: ignore[reportPrivateUsage]
        # 无库名（`sqlite://`）同样不取锁
        assert ddl._sqlite_database(_FakeBind(make_url("sqlite://"))) is None  # pyright: ignore[reportPrivateUsage]

    async def test_accepts_connection_bind(self) -> None:
        """`Connection` 绑定走 `.engine.url` 分支，与引擎同口径。"""
        database = self.workdir / "conn.db"
        engine = create_engine(f"sqlite:///{database.as_posix()}")
        try:
            with engine.connect() as connection:
                assert ddl._sqlite_database(connection) == database.as_posix()  # pyright: ignore[reportPrivateUsage]
        finally:
            engine.dispose()

    async def test_ignores_other_dialects(self) -> None:
        """非 SQLite 方言不取锁：并行档 PostgreSQL 的建表由数据库自身承担。"""
        bind = _FakeBind(make_url("postgresql+psycopg://u:p@h/db"))

        assert ddl._sqlite_database(bind) is None  # pyright: ignore[reportPrivateUsage]


class TestLockedCreateAll(UnitCase):
    """`_locked_create_all`：存在性重判、幂等容错、直通。"""

    async def test_builds_missing_table_and_skips_existing(self) -> None:
        """同一库上第二次建表按存在性重判：不重复发 `CREATE`，也不抛错。"""
        database = self.workdir / "build.db"
        engine = create_engine(f"sqlite:///{database.as_posix()}")
        metadata = _metadata("ddl_probe_build")
        try:
            metadata.create_all(engine)
            assert inspect(engine).has_table("ddl_probe_build")

            # 第二次（`tables=None` 走 sorted_tables；`checkfirst=True` 仍按存在性重判）
            metadata.create_all(engine)
            assert inspect(engine).has_table("ddl_probe_build")
        finally:
            engine.dispose()

    async def test_accepts_explicit_table_subset(self) -> None:
        """显式 `tables` 子集只建该表（不进 `sorted_tables` 全量）。"""
        database = self.workdir / "subset.db"
        engine = create_engine(f"sqlite:///{database.as_posix()}")
        metadata = MetaData()
        wanted = Table("ddl_probe_wanted", metadata, Column("id", Integer, primary_key=True))
        Table("ddl_probe_unwanted", metadata, Column("id", Integer, primary_key=True))
        try:
            metadata.create_all(engine, tables=[wanted])
            inspector = inspect(engine)
            assert inspector.has_table("ddl_probe_wanted")
            assert not inspector.has_table("ddl_probe_unwanted")
        finally:
            engine.dispose()

    async def test_passes_through_for_memory_database(self) -> None:
        """内存库不取锁（无库文件可排队），直接交给原实现——真建表成功。"""
        engine = create_engine("sqlite://")
        metadata = _metadata("ddl_probe_memory")
        try:
            metadata.create_all(engine)
            assert inspect(engine).has_table("ddl_probe_memory")
        finally:
            engine.dispose()

    async def test_passes_through_for_other_dialects(self) -> None:
        """非 SQLite 绑定直通原实现（不建锁、不查存在性）。"""
        calls: ConcurrentStableList[tuple[Any, Any, Any]] = ConcurrentStableList()

        def _record(self: MetaData, bind: Any, tables: Any = None, checkfirst: bool = True) -> None:
            calls.append((self, bind, (tables, checkfirst)))

        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _record)
        metadata = _metadata("ddl_probe_other")
        bind = _FakeBind(make_url("postgresql+psycopg://u:p@h/db"))

        # 假绑定只用于判定「非 SQLite 直通」，不进原实现的真实建表
        metadata.create_all(cast("Any", bind), checkfirst=False)

        assert calls == [(metadata, bind, (None, False))]

    async def test_tolerates_concurrent_already_exists(self) -> None:
        """并发下同名建表撞 `already exists`：视为幂等成功，不向上抛。"""
        engine = create_engine(f"sqlite:///{(self.workdir / 'race.db').as_posix()}")
        metadata = _metadata("ddl_probe_race")

        def _boom(self: MetaData, bind: Any, tables: Any = None, checkfirst: bool = True) -> None:
            raise OperationalError("CREATE TABLE ddl_probe_race", {}, Exception("table ddl_probe_race already exists"))

        self.monkeypatch.setattr(ddl, "inspect", _fake_inspect)
        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _boom)
        try:
            metadata.create_all(engine)
        finally:
            engine.dispose()

    async def test_propagates_other_operational_error(self) -> None:
        """非 `already exists` 的库错误照抛：不能把真实故障吞成「建好了」。"""
        engine = create_engine(f"sqlite:///{(self.workdir / 'err.db').as_posix()}")
        metadata = _metadata("ddl_probe_err")

        def _boom(self: MetaData, bind: Any, tables: Any = None, checkfirst: bool = True) -> None:
            raise OperationalError("CREATE TABLE ddl_probe_err", {}, Exception("disk I/O error"))

        self.monkeypatch.setattr(ddl, "inspect", _fake_inspect)
        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _boom)
        try:
            with pytest.raises(OperationalError, match="disk I/O error"):
                metadata.create_all(engine)
        finally:
            engine.dispose()

    async def test_serialize_is_idempotent_and_leaves_no_lock_file(self) -> None:
        """安装幂等：已装即返回；未装则安装；全过程不落锁文件（锁已退场）。"""
        self.monkeypatch.chdir(self.workdir)
        self.monkeypatch.setattr(MetaData, "create_all", ddl._ORIGINAL_CREATE_ALL)  # pyright: ignore[reportPrivateUsage]

        ddl.serialize_ddl()
        assert MetaData.create_all is ddl._locked_create_all  # pyright: ignore[reportPrivateUsage]

        ddl.serialize_ddl()
        assert MetaData.create_all is ddl._locked_create_all  # pyright: ignore[reportPrivateUsage]

        metadata = _metadata("ddl_probe_lockless")
        engine = create_engine(f"sqlite:///{(self.workdir / 'lockless.db').as_posix()}")
        try:
            metadata.create_all(engine)
        finally:
            engine.dispose()

        assert list(self.workdir.rglob("*.lock")) == []
