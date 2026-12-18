"""库级建删能力（Kiwi 2620）：目标解析、幂等建删、管理语句与脱敏描述。

口径（16-7 批 3）：建删库只能由初始化通道产生，共享库上不得动库结构。本用例的全部建删都发生在
`tests_support.init_channel` 开出的一次性临时库 / 临时 SQLite 文件上，用例本身不出现建库字面量。
达梦 / MySQL 的管理分支由对应真机档（`integration-dm8` / `integration-mysql`）覆盖。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConfigError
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
from tests_support.init_channel import temporary_databases, temporary_sqlite_url
from tests_support.shared_access import shared_platform_url

pytestmark = pytest.mark.kiwi_id(2620)

_MYSQL_URL = "mysql+aiomysql://user:pass@db-host:3306/bms_migrcheck"
"""MySQL 形态串（只做纯函数解析，不建连）。"""

_DM_URL = "dm+dmPython://SYSDBA:pass@dm-host:5236/BMSCHECK"
"""达梦形态串（只做纯函数解析，不建连）。"""


class TestTargetResolution(UnitCase):
    """目标解析：方言判定、管理连接串推导、非法名拒收、文件型判定。"""

    async def test_postgres_target_uses_postgres_admin_database(self) -> None:
        """PostgreSQL 管理连接串固定换到 `postgres` 库，目标名取连接串库名。"""
        url = shared_platform_url()
        target = resolve_target(url)

        assert target.dialect == "postgresql"
        assert target.name == database_name_of(url)
        assert target.is_file is False
        assert target.describe() == f"postgresql {target.name}"
        assert admin_url_for(url).endswith("/postgres")

    async def test_explicit_admin_url_wins(self) -> None:
        """显式管理连接串优先（覆盖推导结果）。"""
        override = "postgresql+psycopg://admin:secret@db-host/postgres"

        assert admin_url_for(_MYSQL_URL, override=override) == override
        assert resolve_target(_MYSQL_URL, admin_url=override).admin_url == override

    async def test_mysql_admin_url_drops_database(self) -> None:
        """MySQL 管理连接串不带库名（建删库需连服务而非目标库）。"""
        admin = admin_url_for(_MYSQL_URL)

        assert admin.startswith("mysql+aiomysql://user:pass@db-host:3306")
        assert "bms_migrcheck" not in admin

    async def test_dm_target_uppercases_schema_name(self) -> None:
        """达梦以模式为隔离单位：目标名统一大写；管理连接串去掉模式段（目标模式可能尚不存在）。"""
        target = resolve_target(_DM_URL)

        assert target.dialect == "dm"
        assert target.name == "BMSCHECK"
        assert target.admin_url == _DM_URL.rsplit("/", 1)[0]

    async def test_sqlite_target_resolves_absolute_path(self) -> None:
        """SQLite 文件型目标：名即绝对路径，管理连接串回落目标串。"""
        async with temporary_sqlite_url("admin") as url:
            target = resolve_target(url)

            assert target.is_file is True
            assert target.name.endswith("admin.db")
            assert target.admin_url == url

    async def test_rejects_empty_and_illegal_target_names(self) -> None:
        """空名与非法标识符一律拒收（防拼接注入）。"""
        with pytest.raises(ConfigError, match="未指定建库"):
            resolve_target("postgresql+psycopg://user:pass@db-host:5432")

        with pytest.raises(ConfigError, match="形态非法"):
            resolve_target(shared_platform_url(), name="1bad-name")

        with pytest.raises(ConfigError, match="形态非法"):
            resolve_target(shared_platform_url(), name="bad space")

    async def test_sqlite_url_without_path_is_rejected(self) -> None:
        """SQLite 连接串缺文件段：取目标名直接报配置错误。"""
        async with temporary_sqlite_url("nopath", include_path=False) as url:
            with pytest.raises(ConfigError, match="缺少数据库文件路径"):
                database_name_of(url)


class TestCreateDropLifecycle(UnitCase):
    """幂等建删：临时库上的建 → 存在 → 删 → 再删跳过。"""

    async def test_create_exists_drop_are_idempotent(self) -> None:
        """首次建 True、再建 False；首次删 True、再删 False。"""
        async with temporary_databases("admin_life", create=False) as urls:
            target = resolve_target(urls[0])

            assert await database_exists(target) is False
            assert await create_database(target) is True
            assert await database_exists(target) is True
            assert await create_database(target) is False
            assert await drop_database(target) is True
            assert await database_exists(target) is False
            assert await drop_database(target) is False

    async def test_sqlite_file_target_create_and_drop(self) -> None:
        """文件型目标：建出空文件、删掉文件与附属后缀（不存在即跳过）。"""
        async with temporary_sqlite_url("admin_file") as url:
            target = resolve_target(url)

            assert await database_exists(target) is False
            assert await create_database(target) is True
            assert await database_exists(target) is True
            assert await create_database(target) is False
            assert await drop_database(target) is True
            assert await drop_database(target) is False


class TestAdminStatements(UnitCase):
    """管理连接上的语句执行与绑定查询。"""

    async def test_run_statements_and_fetch_rows_share_admin_connection(self) -> None:
        """管理连接可执行语句并按 `:name` 绑定查询（PG 管理库上只读探测）。"""
        target = resolve_target(shared_platform_url())
        rows = await fetch_rows(target.admin_url, "SELECT 1 FROM pg_database WHERE datname = :name", name="postgres")

        assert list(rows)

    async def test_run_statements_executes_against_admin_database(self) -> None:
        """管理语句在管理连接上自动提交执行（用只读语句验证通路，不改任何对象）。"""
        target = resolve_target(shared_platform_url())

        await run_statements(target.admin_url, "SELECT 1")

    async def test_value_contract_is_frozen(self) -> None:
        """目标解析结果是冻结值对象（不可再赋值）。"""
        target = DatabaseTarget(
            dialect="postgresql", name="probe", url="postgresql+psycopg://u:p@h/probe", admin_url=""
        )

        with pytest.raises(AttributeError):
            target.name = "other"  # type: ignore[misc]
