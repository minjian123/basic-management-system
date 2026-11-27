"""测试侧库会话（门已退场，2026-11-27 拍板）。

口径：

- 会话是**普通异步会话**：不取门、不 patch 会话工厂、不整条用例回滚；
- SQLite 引擎由夹具按方言配 `AUTOCOMMIT`（写入即落库）；PostgreSQL 按原生事务，退出提交；
- 用例隔离靠命名空间与「只删自己造的行」（《测试规范》§4）；
- `gate_for_engine` / `gate_for_database` 保留名字但**恒 `None`**——调用方据此不再取门，
  新增代码也不得在这两个函数里恢复任何锁逻辑。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

__all__ = ("gate_for_database", "gate_for_engine", "rollback_session", "write_session")


def gate_for_database(database: str | None) -> str | None:
    """库标识 → 门名（门已退场）。

    Args:
        database: 库文件 / 库名（未使用）。

    Returns:
        None: 不再有门名。
    """
    del database
    return None


def gate_for_engine(engine: AsyncEngine) -> str | None:
    """引擎 → 门名（门已退场）。

    Args:
        engine: 目标引擎（未使用）。

    Returns:
        None: 不再有门名。
    """
    del engine
    return None


@asynccontextmanager
async def write_session(engine: AsyncEngine, *, wait: float | None = None) -> AsyncGenerator[AsyncSession]:
    """开一个普通写会话：正常提交、异常回滚、退出关闭。

    Args:
        engine: 目标库引擎。
        wait: 历史参数（门已退场，忽略）。

    Yields:
        AsyncSession: 会话。

    Raises:
        BaseException: 用例体内的异常原样抛出（先回滚）。
    """
    del wait
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
        else:
            await session.commit()


@asynccontextmanager
async def rollback_session(engine: AsyncEngine) -> AsyncGenerator[AsyncSession]:
    """历史名保留：行为与 `write_session` 一致（不再整条用例回滚）。

    Args:
        engine: 目标库引擎。

    Yields:
        AsyncSession: 会话。
    """
    async with write_session(engine) as session:
        yield session
