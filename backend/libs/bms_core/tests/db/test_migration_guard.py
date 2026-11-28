"""db 迁移执行期护栏（Kiwi 2621）：脚本扫描、五项校验、库级互斥与全量预检。

为什么执行期还要校验：冲突取决于**执行当时的库现状与清单全集**——两条域清单各自看都没问题，
合到同一库才撞表；版本记录表里出现别的库带来的版本号也只有执行时才知道。护栏错一次就是
「半改状态」或「跨域操作别人的表」，故这里把五项校验的通过与拒绝逐条跑出来。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenSet, ConcurrentStableList
from bms_core.db import migration_guard as guard_module
from bms_core.db.migration import MigrationSeries
from bms_core.db.migration_guard import (
    MigrationGuard,
    check_destructive,
    check_monotonic,
    check_script_ownership,
    check_series_disjoint,
    check_version_known,
    destructive_statements,
    library_lock,
    script_revisions,
    script_tables,
    versions_dir,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2622)

SCRIPT_WITH_TABLES = """
revision = "0001"
down_revision = None


def upgrade() -> None:
    op.create_table("t_alpha")
    op.batch_alter_table("t_beta")
    op.add_column("t_gamma")
"""

SCRIPT_WITH_DESTRUCTIVE = """
revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.drop_table("t_gamma")
    op.drop_column("t_beta")
"""


def _series(*, name: str = "demo:platform", tables: ConcurrentStableList[str] | None = None) -> Any:
    """构造迁移清单。

    Args:
        name: 清单名。
        tables: 目标表集（缺省为三张演示表）。

    Returns:
        Any: `MigrationSeries` 实例。
    """
    return MigrationSeries(
        name=name,
        domain=name.split(":", 1)[0],
        datasource="platform",
        tables=ConcurrentStableFrozenSet(
            tables if tables is not None else ConcurrentStableList(["t_alpha", "t_beta", "t_gamma"])
        ),
        scope="测试清单",
    )


class _ScriptCase(UnitCase):
    """公共前置：建临时版本目录并挂到清单属性上（收尾自动还原）。"""

    async def setup_layer(self) -> None:
        """建临时版本目录并挂到清单属性上。"""
        await super().setup_layer()
        location = self.workdir / "versions"
        location.mkdir()
        (location / "0001_init.py").write_text(SCRIPT_WITH_TABLES, encoding="utf-8")
        (location / "0002_change.py").write_text(SCRIPT_WITH_DESTRUCTIVE, encoding="utf-8")
        (location / "notes.txt").write_text("非脚本文件", encoding="utf-8")
        self._location = location
        self.monkeypatch.setattr(
            MigrationSeries, "version_location", property(lambda self: self.__dict__.get("_test_location", location))
        )
        self.series = _series()


class TestScriptScanning(_ScriptCase):
    """脚本扫描：目标表、revision 字面、破坏性操作。"""

    async def test_script_tables_and_revisions(self) -> None:
        """目标表取建表 / 批量改表 / 加列三处；revision 取正反两向字面。"""
        assert script_tables(cast("MigrationSeries", self.series)) == {"t_alpha", "t_beta", "t_gamma"}
        revisions = script_revisions(cast("MigrationSeries", self.series))
        assert {"0001", "0002"} <= set(revisions)
        assert versions_dir(cast("MigrationSeries", self.series)) == self._location

    async def test_destructive_statements(self) -> None:
        """破坏性操作明细带脚本名（drop table / drop column 两类）。"""
        found = destructive_statements(cast("MigrationSeries", self.series))
        assert (
            ConcurrentStableList(["0002_change.py: drop table t_gamma", "0002_change.py: drop column @ t_beta"])
            == found
        )

    async def test_missing_version_dir_yields_empty(self) -> None:
        """版本目录不存在时三项扫描都返回空（清单尚未建脚本）。"""
        missing = self.workdir / "nope"
        self.monkeypatch.setattr(MigrationSeries, "version_location", property(lambda self: missing))
        series = _series()
        assert script_tables(cast("MigrationSeries", series)) == set()
        assert script_revisions(cast("MigrationSeries", series)) == set()
        assert destructive_statements(cast("MigrationSeries", series)) == ConcurrentStableList()


class TestChecks(_ScriptCase):
    """五项校验：归属 / 不相交 / 版本已知 / 单调 / 破坏性放行。"""

    async def test_script_ownership(self) -> None:
        """脚本操作了不属于本域的表即报出。"""
        series = _series(tables=ConcurrentStableList(["t_alpha"]))
        problems = check_script_ownership(cast("MigrationSeries", series))
        assert len(problems) == 2
        assert any("t_beta" in item for item in problems)

    async def test_series_disjoint(self) -> None:
        """同一库内两条清单目标表集相交即报出（含相撞表名）。"""
        left = _series(name="alpha:platform", tables=ConcurrentStableList(["t_shared", "t_left"]))
        right = _series(name="beta:platform", tables=ConcurrentStableList(["t_shared", "t_right"]))

        def _two_series(unit: str, datasource: str) -> ConcurrentStableList[MigrationSeries]:
            """返回两条清单。

            Args:
                unit: 部署单元。
                datasource: 数据源段。

            Returns:
                list[MigrationSeries]: 两条清单。
            """
            del unit, datasource
            return ConcurrentStableList([left, right])

        self.monkeypatch.setattr(guard_module, "unit_series", _two_series)
        problems = check_series_disjoint("platform", "platform")
        assert len(problems) == 1
        assert "t_shared" in problems[0]

        def _one_series(unit: str, datasource: str) -> ConcurrentStableList[MigrationSeries]:
            """返回单条清单。

            Args:
                unit: 部署单元。
                datasource: 数据源段。

            Returns:
                list[MigrationSeries]: 单条清单。
            """
            del unit, datasource
            return ConcurrentStableList([left])

        self.monkeypatch.setattr(guard_module, "unit_series", _one_series)
        assert check_series_disjoint("platform", "platform") == ConcurrentStableList()

    async def test_version_known(self) -> None:
        """版本记录表为空即通过；出现清单内不存在的 revision 即拒。"""
        series = _series()
        assert check_version_known(cast("MigrationSeries", series), None) == ConcurrentStableList()
        assert check_version_known(cast("MigrationSeries", series), "0001") == ConcurrentStableList()
        unknown = check_version_known(cast("MigrationSeries", series), "from-other-db")
        assert len(unknown) == 1 and "未知 revision" in unknown[0]

    async def test_monotonic(self) -> None:
        """无 head 即通过；当前值不在清单内视为分叉。"""
        series = _series()
        assert check_monotonic(cast("MigrationSeries", series), "anything", None) == ConcurrentStableList()
        assert check_monotonic(cast("MigrationSeries", series), "0002", "0002") == ConcurrentStableList()
        fork = check_monotonic(cast("MigrationSeries", series), "diverged", "0002")
        assert len(fork) == 1 and "分叉或跨库污染" in fork[0]

    async def test_destructive_requires_explicit_allow(self) -> None:
        """破坏性操作默认拒绝；显式放行后不再报。"""
        series = _series()
        blocked = check_destructive(cast("MigrationSeries", series), allow_destructive=False)
        assert len(blocked) == 2
        assert check_destructive(cast("MigrationSeries", series), allow_destructive=True) == ConcurrentStableList()

    async def test_preflight_aggregates_series(self) -> None:
        """全量预检：有脚本的清单逐条校验，无脚本的清单跳过。"""
        with_revisions = _series(tables=ConcurrentStableList(["t_alpha", "t_beta", "t_gamma"]))
        without_revisions = _series(name="empty:platform", tables=ConcurrentStableList())

        def _both_series(unit: str, datasource: str) -> ConcurrentStableList[MigrationSeries]:
            """返回两条清单（一有一无脚本）。

            Args:
                unit: 部署单元。
                datasource: 数据源段。

            Returns:
                list[MigrationSeries]: 两条清单。
            """
            del unit, datasource
            return ConcurrentStableList([with_revisions, without_revisions])

        def _only_first(series: MigrationSeries) -> bool:
            """判定是否为有脚本的清单。

            Args:
                series: 清单。

            Returns:
                bool: 有脚本 True。
            """
            return series is with_revisions

        self.monkeypatch.setattr(guard_module, "unit_series", _both_series)
        self.monkeypatch.setattr(guard_module, "has_revisions", _only_first)
        problems = MigrationGuard("platform", "platform").preflight()
        assert problems

        def _no_revisions(series: MigrationSeries) -> bool:
            """判定恒为「无脚本」。

            Args:
                series: 清单。

            Returns:
                bool: 恒 False。
            """
            del series
            return False

        self.monkeypatch.setattr(guard_module, "has_revisions", _no_revisions)
        assert MigrationGuard("platform", "platform").preflight() == ConcurrentStableList()


class _FakeResult:
    """查询结果替身：固定标量。"""

    def __init__(self, value: object) -> None:
        """初始化。

        Args:
            value: 标量值。
        """
        self._value = value

    def scalar(self) -> object:
        """取标量。

        Returns:
            object: 固定值。
        """
        return self._value


class _FakeConnection:
    """连接替身：记录执行的语句。"""

    def __init__(self, *, acquired: bool) -> None:
        """初始化。

        Args:
            acquired: 取锁语句的返回值。
        """
        self._acquired = acquired
        self.statements: ConcurrentStableList[str] = ConcurrentStableList()

    def execute(self, statement: Any, params: Any = None) -> _FakeResult:
        """记录并返回固定结果。

        Args:
            statement: 语句对象。
            params: 绑定参数。

        Returns:
            _FakeResult: 结果替身。
        """
        del params
        self.statements.add(str(statement))
        return _FakeResult(self._acquired)

    def __enter__(self) -> _FakeConnection:
        """进入上下文。

        Returns:
            _FakeConnection: 自身。
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """退出上下文。

        Args:
            *exc: 异常三件套（未使用）。
        """


class _FakeEngine:
    """引擎替身：给出预置连接。"""

    def __init__(self, connection: _FakeConnection) -> None:
        """初始化。

        Args:
            connection: 连接替身。
        """
        self._connection = connection
        self.disposed = False

    def connect(self) -> _FakeConnection:
        """取连接。

        Returns:
            _FakeConnection: 连接替身。
        """
        return self._connection

    def dispose(self) -> None:
        """释放（记录）。"""
        self.disposed = True


class TestLibraryLock(UnitCase):
    """库级互斥：方言不提供锁即放行；拿到锁后释放，拿不到即 False。"""

    def _engine_factory(self, engine: _FakeEngine) -> Any:
        """构造「恒返回给定引擎」的建引擎替身。

        Args:
            engine: 引擎替身。

        Returns:
            Any: 建引擎函数。
        """

        def _build(*args: object, **kwargs: object) -> _FakeEngine:
            """忽略参数返回预置引擎。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Returns:
                _FakeEngine: 引擎替身。
            """
            del args, kwargs
            return engine

        return _build

    @pytest.mark.own_db("验证库级锁方言分支：只用连接串字符串判定，不建库不建连", scope="memory")
    async def test_unsupported_dialect_passes(self) -> None:
        """SQLite / 达梦不提供库级锁（按部署串行）。"""
        with library_lock("sqlite:///app.db") as acquired:
            assert acquired is True

    async def test_postgres_and_mysql_paths(self) -> None:
        """PostgreSQL 咨询锁 / MySQL 命名锁：取锁成功则释放，失败即 False。"""
        for url, expect_unlock in (
            ("postgresql+psycopg://u:p@h/db", "pg_advisory_unlock"),
            ("mysql+pymysql://u:p@h/db", "RELEASE_LOCK"),
        ):
            connection = _FakeConnection(acquired=True)
            engine = _FakeEngine(connection)
            self.monkeypatch.setattr(guard_module, "create_engine", self._engine_factory(engine))
            with library_lock(url) as acquired:
                assert acquired is True
            assert engine.disposed is True
            assert any(expect_unlock in statement for statement in connection.statements)
            blocked = _FakeConnection(acquired=False)
            blocked_engine = _FakeEngine(blocked)
            self.monkeypatch.setattr(guard_module, "create_engine", self._engine_factory(blocked_engine))
            with library_lock(url) as acquired:
                assert acquired is False
            assert len(blocked.statements) == 1
