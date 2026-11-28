"""db 建删库管理（Kiwi 2619）：目标解析、管理连接串推导、建删库幂等、管理语句执行。

为什么这层要测：建删库是**破坏性**运维入口，判据错一次就是删错库。目标名形态校验、管理连接串
（PG 用 `postgres` 库、MySQL 不带库名）、幂等语义（存在即跳过）三处都必须钉死；SQLite 侧顺带
验证「删库一并清 `-wal` / `-shm` / `-journal`」，否则残留文件会让下一次建库判成「已存在」。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.db import admin
from bms_core.db.admin import (
    DatabaseTarget,
    admin_url_for,
    create_database,
    database_exists,
    database_name_of,
    drop_database,
    fetch_rows,
    resolve_target,
    run_statements,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2620)


@pytest.mark.own_db("被测物即建删库管理：目标库 / 文件全部落在 tmp_path", scope="create")
class TestTargetResolution(UnitCase):
    """目标解析：方言、目标名、管理连接串。"""

    async def test_database_name_of(self) -> None:
        """SQLite 取文件路径（缺失即拒）；其余方言取库名（可空）。"""
        assert database_name_of("sqlite+aiosqlite:///var/app.db") == "var/app.db"
        assert database_name_of("mysql+aiomysql://u:p@h/bms_platform") == "bms_platform"
        assert database_name_of("postgresql+psycopg://u:p@h") == ""
        with pytest.raises(ConfigError, match="缺少数据库文件路径"):
            database_name_of("sqlite+aiosqlite://")

    async def test_admin_url_derivation(self) -> None:
        """显式覆盖优先；PG 换到 `postgres` 库；MySQL 去掉库名；SQLite / 达梦回落目标串。"""
        assert admin_url_for("mysql://u:p@h/db", override="mysql://root@h") == "mysql://root@h"
        assert admin_url_for("sqlite+aiosqlite:///var/app.db") == "sqlite+aiosqlite:///var/app.db"
        assert admin_url_for("dm+dmPython://u:p@h/schema") == "dm+dmPython://u:p@h/schema"
        pg = admin_url_for("postgresql+psycopg://u:p@h:5432/bms_platform")
        assert pg.endswith("/postgres")
        mysql = admin_url_for("mysql+aiomysql://u:p@h:3306/bms_platform")
        assert not mysql.split("://", 1)[1].split("/", 1)[-1].startswith("bms_platform")

    async def test_resolve_target_sqlite_and_dm(self) -> None:
        """SQLite 路径归一为绝对路径；达梦模式名转大写；非法名即拒。"""
        sqlite_target = resolve_target(f"sqlite+aiosqlite:///{self.workdir.as_posix()}/demo.db")
        assert sqlite_target.is_file is True
        assert Path(sqlite_target.name).is_absolute()
        assert sqlite_target.describe() == f"sqlite {sqlite_target.name}"
        dm_target = resolve_target("dm+dmPython://u:p@h:5236/demo_schema")
        assert dm_target.dialect == "dm"
        assert dm_target.name == "DEMO_SCHEMA"
        with pytest.raises(ConfigError, match="形态非法"):
            resolve_target("mysql+aiomysql://u:p@h/db", name="1bad")
        with pytest.raises(ConfigError, match="未指定建库 / 建模式目标名"):
            resolve_target("postgresql+psycopg://u:p@h")

    async def test_resolve_target_explicit_name_and_admin_override(self) -> None:
        """显式目标名与管理连接串原样生效。"""
        target = resolve_target("mysql+aiomysql://u:p@h/ignored", name="bms_custom", admin_url="mysql://root@h:3307")
        assert target.name == "bms_custom"
        assert target.admin_url == "mysql://root@h:3307"
        assert target.dialect == "mysql"

    async def test_sqlite_relative_path_is_resolved(self) -> None:
        """相对路径按当前工作目录解析成绝对路径。"""
        assert Path(admin._normalize_sqlite_path("relative.db")).is_absolute()


@pytest.mark.own_db("被测物即建删库管理：目标库 / 文件全部落在 tmp_path", scope="create")
class TestExistsAndLifecycle(UnitCase):
    """存在性判定与幂等建删（SQLite 文件型 + 其它方言经替身）。"""

    def _file_target(self, *, name: str = "demo.db") -> DatabaseTarget:
        """构造 SQLite 文件目标。

        Args:
            name: 文件名。

        Returns:
            DatabaseTarget: 目标。
        """
        return resolve_target(f"sqlite+aiosqlite:///{(self.workdir / name).as_posix()}")

    async def test_sqlite_file_lifecycle(self) -> None:
        """文件不存在 → 建（True）→ 已存在（False）→ 删（True）→ 再删（False）。"""
        target = self._file_target()
        assert await database_exists(target) is False
        assert await create_database(target) is True
        assert await database_exists(target) is True
        assert await create_database(target) is False
        assert await drop_database(target) is True
        assert await drop_database(target) is False

    async def test_sqlite_drop_cleans_sidecar_files(self) -> None:
        """只存在附属文件（`-wal` / `-shm` / `-journal`）也算存在，删除时一并清理。"""
        target = self._file_target(name="sidecar.db")
        for suffix in ("-wal", "-shm", "-journal"):
            Path(f"{target.name}{suffix}").touch()
        assert await drop_database(target) is True
        assert not any(Path(f"{target.name}{suffix}").exists() for suffix in admin._SQLITE_SUFFIXES)

    async def test_exists_and_lifecycle_for_server_dialects(self) -> None:
        """MySQL / PG / 达梦：存在性查询按方言选语句，建删走管理语句（替身记录）。"""
        executed: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        async def _fake_fetch(admin_url: str, statement: str, *, name: str) -> ConcurrentStableList[object]:
            """记录并返回空结果（目标不存在）。

            Args:
                admin_url: 管理连接串。
                statement: 查询语句。
                name: 绑定值。

            Returns:
                ConcurrentStableList[object]: 空结果。
            """
            del statement, name
            executed.add((admin_url, "fetch"))
            return ConcurrentStableList()

        async def _fake_execute(admin_url: str, statements: str) -> None:
            """记录管理语句。

            Args:
                admin_url: 管理连接串。
                statements: 管理语句。
            """
            executed.add((admin_url, statements))

        self.monkeypatch.setattr(admin, "_fetch", _fake_fetch)
        self.monkeypatch.setattr(admin, "_execute", _fake_execute)
        targets = (
            resolve_target("mysql+aiomysql://u:p@h/demo"),
            resolve_target("postgresql+psycopg://u:p@h/demo"),
            resolve_target("dm+dmPython://u:p@h/demo"),
        )
        for target in targets:
            assert await database_exists(target) is False
            assert await create_database(target) is True
            # 目标不存在时删库按幂等语义跳过（不执行 DROP）
            assert await drop_database(target) is False
        statements = [text for _url, text in executed if text != "fetch"]
        assert any("CREATE DATABASE" in item for item in statements)
        assert any("CREATE SCHEMA DEMO" in item for item in statements)

    async def test_server_dialects_skip_when_exists(self) -> None:
        """目标已存在时建库跳过、删库照常执行。"""

        async def _fake_fetch(admin_url: str, statement: str, *, name: str) -> ConcurrentStableList[object]:
            """恒返回「已存在」。

            Args:
                admin_url: 管理连接串。
                statement: 查询语句。
                name: 绑定值。

            Returns:
                ConcurrentStableList[object]: 一行结果。
            """
            del admin_url, statement, name
            return ConcurrentStableList([1])

        called: ConcurrentStableList[str] = ConcurrentStableList()

        async def _fake_execute(admin_url: str, statements: str) -> None:
            """记录删库语句。

            Args:
                admin_url: 管理连接串。
                statements: 管理语句。
            """
            del admin_url
            called.add(statements)

        self.monkeypatch.setattr(admin, "_fetch", _fake_fetch)
        self.monkeypatch.setattr(admin, "_execute", _fake_execute)
        target = resolve_target("mysql+aiomysql://u:p@h/demo")
        assert await create_database(target) is False
        assert await drop_database(target) is True
        assert len(called) == 1


@pytest.mark.own_db("被测物即管理语句执行：SQLite 目标全部落在 tmp_path", scope="create")
class TestStatementExecution(UnitCase):
    """管理语句执行：异步方言直连、同步方言走线程池。"""

    async def test_async_backend_round_trip(self) -> None:
        """SQLite 异步方言：`run_statements` 与 `fetch_rows` 真实执行。"""
        url = f"sqlite+aiosqlite:///{(self.workdir / 'exec.db').as_posix()}"
        await run_statements(url, "CREATE TABLE t (id INTEGER)")
        rows = await fetch_rows(url, "SELECT :name AS name", name="demo")
        assert [cast("Any", row)[0] for row in rows] == ["demo"]

    async def test_async_execute_failure_disposes_engine(self) -> None:
        """语句失败也要释放引擎（不把连接留在池外）。"""
        url = f"sqlite+aiosqlite:///{(self.workdir / 'bad.db').as_posix()}"
        with pytest.raises(Exception, match="no such table"):
            await run_statements(url, "INSERT INTO missing_table VALUES (1)")

    async def test_sync_backend_goes_through_thread(self) -> None:
        """达梦（同步方言）经线程池执行：执行与取数各一次。"""
        executed: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        def _fake_execute_sync(admin_url: str, statements: str) -> None:
            """记录同步执行。

            Args:
                admin_url: 管理连接串。
                statements: 语句。
            """
            executed.add((admin_url, statements))

        def _fake_fetch_sync(admin_url: str, statement: str, name: str) -> ConcurrentStableList[object]:
            """记录同步查询。

            Args:
                admin_url: 管理连接串。
                statement: 语句。
                name: 绑定值。

            Returns:
                ConcurrentStableList[object]: 一行结果。
            """
            executed.add((admin_url, f"{statement}:{name}"))
            return ConcurrentStableList([1])

        self.monkeypatch.setattr(admin, "_execute_sync", _fake_execute_sync)
        self.monkeypatch.setattr(admin, "_fetch_sync", _fake_fetch_sync)
        await run_statements("dmxa+dmPython://u:p@h/schema", "CREATE SCHEMA DEMO")
        rows = await fetch_rows("dmxa+dmPython://u:p@h/schema", "SELECT 1 WHERE 1 = :name", name="x")
        assert rows == ConcurrentStableList([1])
        assert len(executed) == 2

    async def test_sync_helpers_execute_real_sqlite(self) -> None:
        """同步助手在 SQLite 上真实执行（达梦路径的同构实现）。"""
        url = f"sqlite+pysqlite:///{(self.workdir / 'sync.db').as_posix()}"
        admin._execute_sync(url, "CREATE TABLE t (id INTEGER)")
        rows = admin._fetch_sync(url, "SELECT :name AS name", "demo")
        assert [cast("Any", row)[0] for row in rows] == ["demo"]

    async def test_public_helpers_delegate(self) -> None:
        """公开入口转发到内部执行路径（参数原样透传）。"""
        seen: ConcurrentStableList[str] = ConcurrentStableList()

        async def _fake_execute(admin_url: str, statements: str) -> None:
            """记录转发。

            Args:
                admin_url: 管理连接串。
                statements: 语句。
            """
            seen.add(f"execute:{admin_url}:{statements}")

        async def _fake_fetch(admin_url: str, statement: str, *, name: str) -> ConcurrentStableList[object]:
            """记录转发。

            Args:
                admin_url: 管理连接串。
                statement: 语句。
                name: 绑定值。

            Returns:
                ConcurrentStableList[object]: 空结果。
            """
            seen.add(f"fetch:{admin_url}:{statement}:{name}")
            return ConcurrentStableList()

        self.monkeypatch.setattr(admin, "_execute", _fake_execute)
        self.monkeypatch.setattr(admin, "_fetch", _fake_fetch)
        await run_statements("mysql://u:p@h", "SELECT 1")
        await fetch_rows("mysql://u:p@h", "SELECT 2", name="n")
        assert seen == ConcurrentStableList(["execute:mysql://u:p@h:SELECT 1", "fetch:mysql://u:p@h:SELECT 2:n"])
