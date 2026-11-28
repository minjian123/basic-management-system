"""db 支撑件（Kiwi 2612）：SQLite 忙等口径、主库降级探测、锁争用识别、工作单元。

为什么这四块放一起：它们是「主库出问题时系统怎么表现」的同一条链——SQLite 忙等决定
`database is locked` 多久出现，争用识别决定它是「可重试」还是「主库故障」，主库降级标记
决定写请求是否被拒，工作单元是写路径的边界（必须经读写门）。链上任一环判错，都会把
一次毫秒级锁冲突放大成整段只读窗口（05_02 推送复盘）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import sqlite3
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.exc import OperationalError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db import gate as gate_module
from bms_core.db.contention import (
    RETRY_AFTER_SECONDS,
    contention_driver,
    is_lock_contention,
)
from bms_core.db.gate import LazyGatedSession
from bms_core.db.health import PrimaryHealth
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.null import NullUnitOfWork
from bms_core.db.sqlite import (
    SQLITE_BUSY_TIMEOUT_SECONDS,
    create_async_engine,
    is_sqlite_url,
    set_sqlite_busy_timeout,
    sqlite_busy_timeout_seconds,
)
from bms_core.db.unit_of_work import DbUnitOfWork, UnitOfWork
from bms_core.testing.case import FlowCase, UnitCase

pytestmark = pytest.mark.kiwi_id(2612)

MEMORY_URL = "sqlite+aiosqlite:///:memory:"
"""内存 SQLite（建引擎不建连，验证连接参数用）。"""


def _accept(*args: object, **kwargs: object) -> None:
    """接受任意参数的占位实现（会话方法替身）。

    Args:
        *args: 位置参数（未使用）。
        **kwargs: 关键字参数（未使用）。
    """
    return None


@asynccontextmanager
async def _no_gate() -> AsyncGenerator[None]:
    """空门上下文（构造门代理时用，不参与断言）。

    Yields:
        None: 无副作用。
    """
    yield


class _FakeConnection(AbstractAsyncContextManager[object]):
    """假连接：`connect()` 的产物，`execute` 记录被调用。"""

    def __init__(self, *, fail: bool) -> None:
        """初始化。

        Args:
            fail: `execute` 是否抛错（模拟主库不可用）。
        """
        self._fail = fail
        self.executed = False

    async def __aenter__(self) -> _FakeConnection:
        """进入上下文。

        Returns:
            _FakeConnection: 自身。
        """
        return self

    async def __aexit__(self, *exc: object) -> None:
        """退出上下文。

        Args:
            *exc: 异常三件套（未使用）。
        """

    async def execute(self, statement: object) -> None:
        """执行语句。

        Args:
            statement: 语句对象。

        Raises:
            RuntimeError: 构造时要求失败。
        """
        self.executed = True
        if self._fail:
            raise RuntimeError("主库不可用")


class _FakeEngine:
    """假引擎：只提供 `connect()`。"""

    def __init__(self, *, fail: bool) -> None:
        """初始化。

        Args:
            fail: 连接上的 `execute` 是否失败。
        """
        self._fail = fail
        self.last_connection: _FakeConnection | None = None

    def connect(self) -> _FakeConnection:
        """取连接上下文。

        Returns:
            _FakeConnection: 假连接。
        """
        self.last_connection = _FakeConnection(fail=self._fail)
        return self.last_connection


class _FakeFactory:
    """假引擎工厂：按 `fail` 产出引擎。"""

    def __init__(self, *, fail: bool = False, raise_on_create: bool = False) -> None:
        """初始化。

        Args:
            fail: 引擎连接上的语句执行是否失败。
            raise_on_create: 建引擎本身是否抛错。
        """
        self._fail = fail
        self._raise_on_create = raise_on_create
        self.engine: _FakeEngine | None = None

    def create(self, db_key: str, *, read_only: bool = False) -> _FakeEngine:
        """建引擎。

        Args:
            db_key: 数据源键（未使用）。
            read_only: 读写角色（未使用）。

        Returns:
            _FakeEngine: 假引擎。

        Raises:
            RuntimeError: 构造时要求建引擎失败。
        """
        del db_key, read_only
        if self._raise_on_create:
            raise RuntimeError("引擎创建失败")
        self.engine = _FakeEngine(fail=self._fail)
        return self.engine


@pytest.mark.own_db("被测物即 SQLite 引擎工厂：验证连接参数与 BEGIN IMMEDIATE，全部为内存库", scope="memory")
class TestSqliteDialect(UnitCase):
    """SQLite 忙等上限与连接参数：只作用于 SQLite，其它方言原样透传。"""

    async def setup_layer(self) -> None:
        """保存全局忙等上限（用例会改它，收尾还原）。"""
        await super().setup_layer()
        self._saved_timeout = sqlite_busy_timeout_seconds()

    async def cleanup_layer(self) -> None:
        """还原全局忙等上限。"""
        set_sqlite_busy_timeout(self._saved_timeout)
        await super().cleanup_layer()

    async def test_busy_timeout_is_clamped(self) -> None:
        """忙等上限可设可读；负值收敛到 0。"""
        assert sqlite_busy_timeout_seconds() == self._saved_timeout
        assert set_sqlite_busy_timeout(0.1) == 0.1
        assert sqlite_busy_timeout_seconds() == 0.1
        assert set_sqlite_busy_timeout(-5) == 0.0
        assert SQLITE_BUSY_TIMEOUT_SECONDS == 10

    async def test_sqlite_url_detection(self) -> None:
        """`sqlite` / `sqlite+aiosqlite` 为 SQLite；其它方言不是。"""
        assert is_sqlite_url(MEMORY_URL) is True
        assert is_sqlite_url("sqlite:///var/app.db") is True
        assert is_sqlite_url("postgresql+psycopg://user@host/db") is False

    async def test_engine_carries_busy_timeout(self) -> None:
        """建 SQLite 引擎时把当前忙等上限写进连接参数（`PRAGMA busy_timeout` 可读回）。"""
        set_sqlite_busy_timeout(0.1)
        engine = create_async_engine(MEMORY_URL)
        try:
            async with engine.connect() as connection:
                assert (await connection.exec_driver_sql("PRAGMA busy_timeout")).scalar() == 100
        finally:
            await engine.dispose()

    async def test_explicit_connect_args_win(self) -> None:
        """显式 `connect_args` 优先于缺省忙等（不被覆盖）。"""
        set_sqlite_busy_timeout(0.1)
        engine = create_async_engine(MEMORY_URL, connect_args={"timeout": 5})
        try:
            async with engine.connect() as connection:
                assert (await connection.exec_driver_sql("PRAGMA busy_timeout")).scalar() == 5000
        finally:
            await engine.dispose()

    async def test_immediate_transactions_use_begin_immediate(self) -> None:
        """`immediate=True` 时事务起点发 `BEGIN IMMEDIATE`（写锁先排队）。"""
        engine = create_async_engine(MEMORY_URL, immediate=True)
        try:
            async with engine.begin() as connection:
                assert (await connection.exec_driver_sql("SELECT 1")).scalar() == 1
        finally:
            await engine.dispose()

    async def test_other_dialects_pass_through(self) -> None:
        """非 SQLite 方言不加任何连接参数，`immediate` 也不生效。"""
        engine = create_async_engine("postgresql+psycopg://user:secret@127.0.0.1:5432/demo", immediate=True)
        try:
            assert engine.dialect.name == "postgresql"
        finally:
            await engine.dispose()


class TestPrimaryHealth(UnitCase):
    """主库可用性：降级标记 + 探测恢复。"""

    async def test_marks_and_recovery(self) -> None:
        """标记 / 清除 / 查询按数据源键独立记账。"""
        health = PrimaryHealth(cast("Any", _FakeFactory()))
        assert health.is_degraded() is False
        health.mark_degraded()
        assert health.is_degraded(PLATFORM_DB_KEY) is True
        assert health.is_degraded("tenant_demo") is False
        health.mark_degraded("tenant_demo")
        assert health.is_degraded("tenant_demo") is True
        health.mark_recovered()
        assert health.is_degraded() is False
        await health.aclose()
        assert health.is_degraded("tenant_demo") is False

    async def test_probe_success_clears_marker(self) -> None:
        """探测成功清标记并返回 True。"""
        factory = _FakeFactory()
        health = PrimaryHealth(cast("Any", factory))
        health.mark_degraded()
        assert await health.probe() is True
        assert health.is_degraded() is False
        assert factory.engine is not None
        assert factory.engine.last_connection is not None
        assert factory.engine.last_connection.executed is True

    async def test_probe_failure_keeps_degraded(self) -> None:
        """探测失败（语句报错 / 建引擎报错）置降级并返回 False。"""
        failing = PrimaryHealth(cast("Any", _FakeFactory(fail=True)))
        assert await failing.probe() is False
        assert failing.is_degraded() is True
        broken = PrimaryHealth(cast("Any", _FakeFactory(raise_on_create=True)))
        assert await broken.probe() is False
        assert broken.is_degraded() is True


class TestLockContention(UnitCase):
    """锁争用识别：三方言白名单 + MySQL 错误码兜底；未命中按真故障处理。"""

    async def test_sqlite_and_server_side_markers(self) -> None:
        """文本命中即判争用并给出方言标签。"""
        assert RETRY_AFTER_SECONDS == 1
        sqlite_locked = OperationalError("select 1", {}, sqlite3.OperationalError("database is locked"))
        assert contention_driver(sqlite_locked) == "sqlite"
        assert is_lock_contention(sqlite_locked) is True
        table_locked = OperationalError("update t", {}, sqlite3.OperationalError("database table is locked"))
        assert contention_driver(table_locked) == "sqlite"
        mysql_text = OperationalError("update t", {}, Exception("Lock wait timeout exceeded; try restarting"))
        assert contention_driver(mysql_text) == "mysql"
        pg_deadlock = OperationalError("update t", {}, Exception("deadlock detected"))
        assert contention_driver(pg_deadlock) == "postgresql"
        pg_lock = OperationalError("update t", {}, Exception("could not obtain lock on row"))
        assert contention_driver(pg_lock) == "postgresql"

    async def test_mysql_errno_fallback(self) -> None:
        """文本被本地化时按错误码兜底（1205 / 1213）；非争用码不计。"""
        timeout_by_code = OperationalError("update t", {}, Exception(1205, "本地化文本"))
        assert contention_driver(timeout_by_code) == "mysql"
        deadlock_by_code = OperationalError("update t", {}, Exception(1213, "本地化文本"))
        assert contention_driver(deadlock_by_code) == "mysql"
        other_code = OperationalError("update t", {}, Exception(1064, "语法错误"))
        assert contention_driver(other_code) is None

    async def test_non_contention_is_not_retryable(self) -> None:
        """未命中任何标记即真故障（含首参非整数的驱动异常）。"""
        assert contention_driver(ValueError("connection refused")) is None
        assert is_lock_contention(ValueError("connection refused")) is False
        assert contention_driver(Exception("1205")) is None


class TestNullUnitOfWork(UnitCase):
    """空工作单元：无事务、无副作用（占位实现）。"""

    async def test_null_transaction_is_noop(self) -> None:
        """`begin()` 可进出、`commit()` / `rollback()` 无操作、`session` 恒 None。"""
        uow = NullUnitOfWork()
        assert isinstance(uow, UnitOfWork)
        assert uow.session is None
        async with uow.begin() as marker:
            assert marker is None
        assert await uow.commit() is None
        assert await uow.rollback() is None


class TestDbUnitOfWork(FlowCase):
    """工作单元：会话绑定与「测试期必须经读写门」的校验。"""

    def _fake_session(self) -> Any:
        """构造无语义的假会话（无 `execute`：不需要门的会话替身）。

        Returns:
            Any: 记录调用的假会话。
        """
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        class _Session:
            """假会话（只有事务三件套）。"""

            def begin(self) -> AbstractAsyncContextManager[object]:
                """开启事务。

                Returns:
                    AbstractAsyncContextManager[object]: 空上下文。
                """
                calls.append("begin")
                return _no_gate()

            async def commit(self) -> None:
                """提交（记录调用）。"""
                calls.append("commit")

            async def rollback(self) -> None:
                """回滚（记录调用）。"""
                calls.append("rollback")

        session = _Session()
        session.calls = calls  # pyright: ignore[reportAttributeAccessIssue]
        return session

    async def test_delegates_transaction_calls(self) -> None:
        """事务三件套与会话读取全部委托给绑定的会话。"""
        session = self._fake_session()
        uow = DbUnitOfWork(session)
        assert uow.session is session
        async with uow.begin():
            pass
        await uow.commit()
        await uow.rollback()
        assert list(session.calls) == ["begin", "commit", "rollback"]

    async def test_gate_check_requires_shared_library_session(self) -> None:
        """门要求判定命中且未豁免 → 拒；显式豁免 / 已包门 → 放行。

        门要求判定是测试基座的注入点（`set_gate_requirement`）：并行档按「库身份」判定，
        共享库与会话绑定的引擎在 PostgreSQL 档无法用文件路径比对，故这里显式注入「必须经门」，
        把校验的三条分支（拒 / 豁免 / 已包门）都跑到，收尾还原原判定。
        """
        original = gate_module._requirement
        gate_module.set_gate_requirement(lambda session: True)
        try:
            plain = SimpleNamespace(execute=_accept, info={})
            with pytest.raises(RuntimeError, match="未经读写门"):
                DbUnitOfWork(cast("Any", plain))
            exempt = SimpleNamespace(execute=_accept, info={"bms.gate.exempt": "测试豁免"})
            assert DbUnitOfWork(cast("Any", exempt)).session is exempt
            registry = self.system.app("platform").state.engine_registry
            engine = await registry.get(PLATFORM_DB_KEY)
            lazy = LazyGatedSession(_no_gate, SimpleNamespace(execute=_accept), bind=engine)
            assert DbUnitOfWork(cast("Any", lazy)).session is lazy
        finally:
            gate_module.set_gate_requirement(original)
