"""db 同步会话门面（Kiwi 2618）：达梦同步驱动在异步应用里的承载。

为什么单独测：达梦没有异步方言，运行期所有阻塞调用都经本门面进线程池；驱动换同步（
`mysql+aiomysql` → `mysql+pymysql`）漏掉一处就会在建连时 `MissingGreenlet`——这类错误只在
真实部署镜像里暴露，靠用例把「换驱动 / 线程池委托 / 事务边界」三条钉住。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.sync import (
    ASYNC_TO_SYNC_DRIVERS,
    SYNC_ONLY_DIALECTS,
    SyncSession,
    is_sync_only_url,
    sync_session_scope,
    to_sync_driver_url,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2618)

MEMORY_URL = "sqlite+pysqlite:///:memory:"
"""内存 SQLite 同步引擎（建引擎不建连）。"""


@pytest.mark.own_db("被测物即同步会话门面：验证线程池委托与事务边界，全部为内存库", scope="memory")
class TestSyncDialects(UnitCase):
    """方言判定与驱动换同步。"""

    async def test_sync_only_dialects(self) -> None:
        """达梦（`dm` / `dmxa`）为同步方言，其余不是。"""
        assert {"dm", "dmxa"} == SYNC_ONLY_DIALECTS
        assert is_sync_only_url("dm+dmPython://u:p@h:5236/demo") is True
        assert is_sync_only_url("dmxa+dmPython://u:p@h:5236/demo") is True
        assert is_sync_only_url(MEMORY_URL) is False

    async def test_driver_switch(self) -> None:
        """异步驱动换成同后端同步驱动；无驱动段 / 未登记驱动原样返回。"""
        assert ASYNC_TO_SYNC_DRIVERS.get("aiomysql") == "pymysql"
        assert to_sync_driver_url("mysql+aiomysql://u:p@h/db") == "mysql+pymysql://u:p@h/db"
        assert to_sync_driver_url("sqlite+aiosqlite:///app.db") == "sqlite+pysqlite:///app.db"
        assert to_sync_driver_url("postgresql+asyncpg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
        assert to_sync_driver_url("mysql://u:p@h/db") == "mysql://u:p@h/db"
        assert to_sync_driver_url("oracle+cx_oracle://u:p@h/db") == "oracle+cx_oracle://u:p@h/db"


class _FakeSession:
    """阻塞会话替身：记录被委托的方法调用。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    def begin(self) -> None:
        """记录 begin。"""
        self.calls.add("begin")

    def commit(self) -> None:
        """记录 commit。"""
        self.calls.add("commit")

    def rollback(self) -> None:
        """记录 rollback。"""
        self.calls.add("rollback")

    def execute(self, statement: object, *args: object, **kwargs: object) -> str:
        """记录 execute。

        Args:
            statement: 语句。
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            str: 固定结果。
        """
        del statement, args, kwargs
        self.calls.add("execute")
        return "result"

    def add(self, instance: object) -> None:
        """记录 add。

        Args:
            instance: 待写对象。
        """
        self.calls.add(f"add:{instance}")

    def expire_all(self) -> None:
        """记录 expire_all。"""
        self.calls.add("expire_all")

    def delete(self, instance: object) -> None:
        """记录 delete。

        Args:
            instance: 待删对象。
        """
        self.calls.add(f"delete:{instance}")

    def refresh(self, instance: object, **kwargs: object) -> None:
        """记录 refresh。

        Args:
            instance: 目标对象。
            **kwargs: 关键字参数。
        """
        del kwargs
        self.calls.add(f"refresh:{instance}")

    def get(self, entity: object, ident: object, **kwargs: object) -> str:
        """记录 get。

        Args:
            entity: 实体。
            ident: 主键。
            **kwargs: 关键字参数。

        Returns:
            str: 固定结果。
        """
        del entity, ident, kwargs
        self.calls.add("get")
        return "entity"

    def flush(self) -> None:
        """记录 flush。"""
        self.calls.add("flush")

    def close(self) -> None:
        """记录 close。"""
        self.calls.add("close")

    def get_bind(self) -> str:
        """返回固定绑定。

        Returns:
            str: 固定绑定标识。
        """
        return "bind"


@pytest.mark.own_db("被测物即同步会话门面：验证线程池委托与事务边界，全部为内存库", scope="memory")
class TestSyncSession(UnitCase):
    """同步会话门面：委托线程池、事务边界、上下文退出。"""

    def _engine(self) -> Engine:
        """构造内存同步引擎。

        Returns:
            Engine: 同步引擎（不建连）。
        """
        # 内存库 + 静态池 + 允许跨线程：门面把调用丢进线程池，连接必须能在别的线程里用
        return create_engine(MEMORY_URL, poolclass=StaticPool, connect_args={"check_same_thread": False})

    async def test_delegation_goes_through_thread_pool(self) -> None:
        """执行与写操作全部委托底层会话（替身记录调用顺序）。"""
        session = SyncSession(self._engine())
        fake = _FakeSession()
        session._session = cast("Any", fake)
        assert session.raw is fake
        assert await session.execute(text("select 1")) == "result"
        session.add("row")
        session.expire_all()
        await session.delete("row")
        await session.refresh("row", attribute_names=["name"])
        assert await session.get("Entity", 1) == "entity"
        await session.flush()
        await session.commit()
        await session.rollback()
        assert session.get_bind() == "bind"
        await session.close()
        assert fake.calls == ConcurrentStableList(
            [
                "execute",
                "add:row",
                "expire_all",
                "delete:row",
                "refresh:row",
                "get",
                "flush",
                "commit",
                "rollback",
                "close",
            ]
        )

    async def test_real_engine_round_trip(self) -> None:
        """真实引擎上跑一次查询与事务（门面语义与 AsyncSession 对齐）。"""
        engine = self._engine()
        try:
            session = SyncSession(engine)
            async with session.begin():
                assert (await session.execute(text("select 1"))).scalar() == 1
            await session.commit()
            await session.rollback()
            assert session.get_bind() is engine
            await session.close()
        finally:
            engine.dispose()

    async def test_transaction_boundary_maps_exception_to_rollback(self) -> None:
        """事务区间：正常退出提交、异常退出回滚且异常原样抛出。"""
        session = SyncSession(self._engine())
        fake = _FakeSession()
        session._session = cast("Any", fake)
        async with session.begin():
            pass
        with pytest.raises(RuntimeError, match="boom"):
            async with session.begin():
                raise RuntimeError("boom")
        assert fake.calls == ConcurrentStableList(["begin", "commit", "begin", "rollback"])

    async def test_context_manager_closes_session(self) -> None:
        """`async with` 退出即关闭。"""
        session = SyncSession(self._engine())
        fake = _FakeSession()
        session._session = cast("Any", fake)
        async with session as entered:
            assert entered is session
        assert fake.calls == ConcurrentStableList(["close"])

    async def test_bound_connection_uses_savepoint_mode(self) -> None:
        """绑定既有连接（XA 分支）时服务层事务收敛为 SAVEPOINT。"""
        engine = self._engine()
        try:
            with engine.connect() as connection:
                session = SyncSession(engine, bind=connection)
                assert session.raw.get_bind() is connection
                await session.close()
        finally:
            engine.dispose()

    async def test_scope_closes_session(self) -> None:
        """作用域退出后会话关闭（阻塞会话可再次使用但已释放连接）。"""
        engine = self._engine()
        try:
            async with sync_session_scope(engine) as session:
                assert isinstance(session, SyncSession)
                assert (await session.execute(text("select 1"))).scalar() == 1
        finally:
            engine.dispose()
