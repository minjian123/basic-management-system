"""测试辅助模块的统一数据库访问入口（13_08 T7）。

背景：`tests_support/` 下的辅助函数原先各自 `create_async_engine(...)` 直连共享库，口径分散。
本模块把「开会话 / 开写事务」收成一条路：新增辅助函数只调这里，不再自己建引擎。

用法::

    async with shared_session(url) as session:
        ...
    async with engine.begin() as connection:
        ...

口径（2026-11-27 跨进程读写门退场后）：

- 不再取门、不做读写升级；共享库并发由 PostgreSQL 事务隔离与行锁承担（《测试规范》§2 第 12 条）；
- 写会话退出**不自动提交**：辅助函数按需 `await session.commit()`（与原 `async_sessionmaker` 口径一致）；
- **库目录反射**（`shared_table_names` / `shared_column_names`）复用会话**当前连接**：达梦的模式是会话级
  `SET SCHEMA`，另开连接反射不到测试模式。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

from sqlalchemy import inspect
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.sync import DbSession, SyncSession, create_sync_engine
from bms_core.testing.transaction import write_session

__all__ = [
    "shared_archive_url",
    "shared_column_names",
    "shared_dialect_session",
    "shared_engine",
    "shared_platform_url",
    "shared_session",
    "shared_sync_engine",
    "shared_table_names",
    "shared_tenant_url",
    "shared_transaction_session",
]


def shared_platform_url() -> str:
    """共享平台库连接串（两档同源：并行档 PostgreSQL，串行档本机 SQLite）。

    为什么不再自己拼 SQLite 路径：基类用例（`DbCase`）与各辅助模块都经本函数取库地址，
    若这里写死 SQLite，`BMS_TEST_DB_DIALECT=postgres` 的并行档会悄悄跑成「本机文件库」，
    与「并行档连 PostgreSQL、库结构只由初始化通道建」的口径冲突。方言选择只由
    `bms_core.testing.fixtures.shared_db_url` 一处决定（《测试规范》§2 第 12 条）。

    Returns:
        str: 平台库连接串（并行档为环境变量给出的 PostgreSQL 串）。
    """
    from bms_core.testing.fixtures import shared_db_url

    return shared_db_url("platform")


def shared_tenant_url() -> str:
    """共享租户库连接串（与平台库同源判定：并行档 PostgreSQL，串行档本机 SQLite）。

    Returns:
        str: 租户库连接串。
    """
    from bms_core.testing.fixtures import shared_db_url

    return shared_db_url("tenant")


def shared_archive_url() -> str:
    """共享归档库连接串（与平台库同源判定：并行档 PostgreSQL，串行档本机 SQLite）。

    归档库 `bms_archive` 是**独立库**（不服务化）：`sys_archive_record` 在它里，而
    `sys_archive_policy` / `sys_archive_log` / `sys_archive_chain_tail` 在平台库——
    这是设计口径的跨库，不是内存库模拟。故它是**第三个物理测试库**
    （并行档 `bms_test_pg_archive` / 串行档 `.cache/test/archive.db`），由初始化通道建好。

    Returns:
        str: 归档库连接串。
    """
    from bms_core.testing.fixtures import shared_db_url

    return shared_db_url("archive")


def shared_engine(url: str, **kwargs: object) -> AsyncEngine:
    """按连接串建共享库引擎（**本模块是唯一允许直连的地方**，已在 `base_modules` 登记）。

    统一在这里建引擎，是为了让辅助模块不再各自 `create_async_engine`——引擎本身不取门，
    取门由 `shared_session` / `shared_window` 完成。

    Args:
        url: 数据库连接串。
        **kwargs: 传给 `create_async_engine` 的关键字参数（缺省 `NullPool`）。

    Returns:
        AsyncEngine: 引擎（调用方负责 `dispose`）。
    """
    kwargs.setdefault("poolclass", NullPool)
    return create_async_engine(url, **kwargs)


@asynccontextmanager
async def shared_session(url: str, *, read_only: bool) -> AsyncGenerator[AsyncSession]:
    """按连接串开「取门会话」：建引擎 → 取门 → 产出会话（退出关会话并释放引擎）。

    写会话退出**不自动提交**：需要落库的辅助函数在会话内 `await session.commit()`。

    Args:
        url: 数据库连接串。
        read_only: 只读 True（持读门）；写 False（升级写门）。

    Yields:
        AsyncSession: 门内会话。
    """
    engine = shared_engine(url)
    try:
        del read_only
        async with write_session(engine) as session:
            yield session
    finally:
        await engine.dispose()


def shared_sync_engine(url: str, **kwargs: object) -> Engine:
    """按共享库连接串建**同步**引擎（异步驱动名归一为同步驱动）。

    同步门面（`SyncSession`）路径的用例需要同步引擎；与 `shared_session` 一样，
    直连共享库只允许经本模块。驱动归一与达梦客户端自检统一走
    `bms_core.db.sync.create_sync_engine`（本模块原先只剥 `+aiosqlite`，`mysql+aiomysql`
    仍会以异步方言建同步引擎而 `MissingGreenlet`，达梦则无异步驱动可用）。

    Args:
        url: 共享库连接串（可为 `sqlite+aiosqlite:///…` / `mysql+aiomysql://…`）。
        **kwargs: 传给 `create_engine` 的关键字参数。

    Returns:
        Engine: 同步引擎（调用方负责 `dispose`）。
    """
    return create_sync_engine(url, **kwargs)


@asynccontextmanager
async def shared_dialect_session(url: str) -> AsyncGenerator[DbSession]:
    """共享库**按方言**会话（异步会话 / 同步门面），供真库方言集成用例使用。

    口径与运行期同源（`bms_core.testing.shared_db.open_shared_session`）：有异步驱动的方言
    产 `AsyncSession`，仅同步方言（达梦）产 `SyncSession`。用例因此不需要自己判断方言、
    也不需要自建引擎。

    Args:
        url: 共享库连接串。

    Yields:
        DbSession: 会话（`execute` / `add` / `flush` / `commit` 同形）。
    """
    from bms_core.testing.shared_db import open_shared_session

    async with open_shared_session(url) as session:
        yield session


@asynccontextmanager
async def shared_transaction_session(url: str) -> AsyncGenerator[AsyncSession]:
    """共享库**显式事务**会话：未提交的写入只对本连接可见，退出时统一回滚。

    用途：「必须构造损坏行 / 非法状态」的用例。这类数据不能落进共享库——一旦提交，其他
    worker 的启动读取会一并失败。事务内构造、断言后回滚，库里不留痕，也不占用独立库。

    Args:
        url: 共享库连接串（平台库）。

    Yields:
        AsyncSession: 事务内会话（退出回滚）。
    """
    engine = shared_engine(url, connect_args={"isolation_level": "DEFERRED"})
    try:
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            try:
                yield session
            finally:
                await session.rollback()
    finally:
        await engine.dispose()


async def _reflect[Reflected](session: DbSession, probe: Callable[[Connection], Reflected]) -> Reflected:
    """在会话**当前连接**上做一次库目录反射（异步会话 / 同步门面统一入口）。

    为什么必须复用会话连接：达梦的模式是「会话级 `SET SCHEMA`」，另开连接反射会看不到测试模式；
    同步分支因此取 `SyncSession.raw` 的当前连接（门面已声明该逃生口），不新建引擎。

    Args:
        session: 共享库会话（`AsyncSession` 或 `SyncSession` 门面）。
        probe: 以阻塞连接为入参的反射动作（`inspect(...).get_table_names()` 等）。

    Returns:
        Reflected: 反射动作的返回值。
    """
    if isinstance(session, SyncSession):
        return await asyncio.to_thread(lambda: probe(session.raw.connection()))
    connection = await session.connection()
    return await connection.run_sync(probe)


async def shared_table_names(session: DbSession) -> ConcurrentStableList[str]:
    """读共享库已建表名（按方言反射；用于「标识符小写」这类目录级方言断言）。

    Args:
        session: 共享库会话。

    Returns:
        ConcurrentStableList[str]: 表名（方言反射口径，达梦等折叠为大写库内目录时由方言层还原）。
    """
    names = await _reflect(session, lambda connection: inspect(connection).get_table_names())
    return ConcurrentStableList(names)


async def shared_column_names(session: DbSession, table_name: str) -> ConcurrentStableList[str]:
    """读某表的列名（按方言反射）。

    Args:
        session: 共享库会话。
        table_name: 表名（小写写法）。

    Returns:
        ConcurrentStableList[str]: 列名（反射口径）。
    """
    columns = await _reflect(session, lambda connection: inspect(connection).get_columns(table_name))
    return ConcurrentStableList(column["name"] for column in columns)
