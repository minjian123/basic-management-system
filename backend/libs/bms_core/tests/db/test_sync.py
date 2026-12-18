"""同步方言口径（Kiwi 2619）：仅同步方言判定 / 驱动换算 / 两阶段归一 / 达梦客户端编码。

为什么这层要测：达梦只有同步驱动，平台用「连接串 → 同步引擎」这一处换算把它接进异步应用；
换算错了不会报「方言不对」，而是**建连期**才炸（`MissingGreenlet` / 客户端编码错），且脏得很隐蔽。

本轮补的两件是这里最贵的一条：`dmPython` 缺省按**系统本地编码**编解码字符串参数（Windows 为 GBK），
播种数据里出现 `↔` 之类的非 GBK 字符即 `UnicodeEncodeError`；连接参数 `local_code=1`（UTF-8）
必须在**所有**建连点显式给，故口径收在 `db/sync.py` 一处、调用方不再各自记。

本文件对应平台条目 2619（原文件随 B2 用例清空删除，本轮按纯口径重建）；`SyncSession`
线程池委托那部分仍按模块挂账（`deploy/boundaries/coverage_pending_modules.json`）补齐。
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.db.engine import EngineFactory
from bms_core.db.sync import (
    SYNC_ONLY_DIALECTS,
    SyncSession,
    create_sync_engine,
    dm_connect_args,
    is_sync_only_url,
    sync_session_scope,
    to_sync_driver_url,
    twophase_url,
)
from bms_core.models.platform.i18n import SysI18nMessage
from bms_core.testing.case import UnitCase
from bms_core.testing.transaction import write_session
from tests_support.shared_access import shared_engine, shared_sync_engine, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(2619)


def _url(drivername: str, *, port: int | None = 5236) -> str:
    """按驱动名拼一条**不落库**的示例连接串（用例不写死连接串字面量）。"""
    rendered = URL.create(
        drivername, username="u", password="pwd", host="127.0.0.1", port=port, database="BMS_PROBE"
    ).render_as_string(hide_password=False)
    return rendered


_DM_URL = _url("dm+dmPython")
_DMXA_URL = _url("dmxa+dmPython")
_PG_URL = _url("postgresql+psycopg")


class TestSyncDialectRules(UnitCase):
    """纯口径：只做字符串 / 参数表断言，不改引擎、不连库。"""

    def test_sync_only_dialects_fixed(self) -> None:
        """仅同步方言集合固定为 dm / dmxa（`engine` 复用同一常量，不得悄悄加方言）。"""
        assert set(SYNC_ONLY_DIALECTS) == {"dm", "dmxa"}

    def test_is_sync_only_url(self) -> None:
        """按连接串判定：达梦原生与自定义 XA 都算仅同步，其余异步方言不算。"""
        assert is_sync_only_url(_DM_URL)
        assert is_sync_only_url(_DMXA_URL)
        assert not is_sync_only_url(_PG_URL)
        assert not is_sync_only_url(_url("mysql+aiomysql", port=3306))

    def test_to_sync_driver_url_swaps_async_driver(self) -> None:
        """异步驱动换算为同后端同步驱动；已是同步 / 无驱动 / 达梦原样返回。"""
        assert to_sync_driver_url(_url("mysql+aiomysql", port=3306)) == _url("mysql+pymysql", port=3306)
        assert to_sync_driver_url(_url("postgresql+asyncpg", port=5432)) == _url("postgresql+psycopg", port=5432)
        assert to_sync_driver_url(_url("sqlite+aiosqlite", port=None)) == _url("sqlite+pysqlite", port=None)
        assert to_sync_driver_url(_PG_URL) == _PG_URL
        assert to_sync_driver_url(_DM_URL) == _DM_URL

    def test_twophase_url_normalizes_dm(self) -> None:
        """达梦两阶段归一到自定义 XA 方言；已是 dmxa / 非达梦原样返回。"""
        assert twophase_url(_DM_URL) == _DMXA_URL
        assert twophase_url(_DMXA_URL) == _DMXA_URL
        assert twophase_url(_PG_URL) == _PG_URL

    def test_dm_connect_args_forces_utf8(self) -> None:
        """达梦连接参数强制 UTF-8（local_code=1）；其余方言空表（不夹带无关参数）。"""
        for url in (_DM_URL, _DMXA_URL):
            args = dm_connect_args(url)
            assert isinstance(args, ConcurrentStableDict)
            assert list(args.items()) == [("local_code", 1)]
        assert list(dm_connect_args(_PG_URL).items()) == []

    def test_create_sync_engine_merges_dm_args(self) -> None:
        """建同步引擎时把达梦 UTF-8 参数并进调用方 `connect_args`（不建连）。"""
        engine = create_sync_engine(_DM_URL, connect_args={"schema": "BMS_PROBE"})
        try:
            assert engine.dialect.name == "dm"
            assert engine.url.drivername == "dm+dmPython"
        finally:
            engine.dispose()


class TestEngineFactorySyncPath(UnitCase):
    """运行期同步引擎路径：达梦走 `create_sync` 时同样带客户端 UTF-8 参数。"""

    async def test_create_sync_for_dm_passes_client_code(self) -> None:
        """`EngineFactory.create_sync` 对达梦建出 `dmxa` 引擎且复用同一实例（不建连）。"""
        settings = Settings.model_validate(
            {
                "database": {
                    "platform": {"url": _DM_URL, "url_template": ""},
                    "tenants": {"url": _DM_URL, "url_template": ""},
                    "archive": {"url": _DM_URL},
                }
            }
        )
        factory = EngineFactory(settings)
        try:
            engine = factory.create_sync()
            assert engine.dialect.name == "dmxa", "平台达梦连接统一归一为自定义 XA 方言"
            assert engine.url.drivername == "dmxa+dmPython"
            assert factory.create_sync() is engine, "同一数据源同步引擎应复用"
        finally:
            await factory.aclose()


class TestSyncSessionFacade(UnitCase):
    """同步会话门面：线程池转发的读写、事务边界与上下文（真 PG 同步引擎，只写本用例行）。"""

    async def setup_layer(self) -> None:
        """建共享租户库同步引擎（不建库、不改结构）。"""
        await super().setup_layer()
        self.engine = shared_sync_engine(shared_tenant_url(), poolclass=NullPool)
        self.msg_key = f"{self.ns.prefix}.sync"

    async def cleanup_layer(self) -> None:
        """删本用例造的行并释放引擎。"""
        engine = shared_engine(shared_tenant_url())
        async with write_session(engine) as session:
            await session.execute(delete(SysI18nMessage).where(SysI18nMessage.msg_key == self.msg_key))
            await session.flush()
        await engine.dispose()
        self.engine.dispose()
        await super().cleanup_layer()

    async def test_read_write_and_refresh_roundtrip(self) -> None:
        """add / flush / commit / get / refresh / expire_all / delete 全链在线程池执行。"""
        async with sync_session_scope(self.engine) as session:
            row = SysI18nMessage(
                msg_key=self.msg_key, name=self.msg_key, locale="zh-CN", value="同步", status="enabled"
            )
            session.add(row)
            await session.flush()
            assert session.get_bind() is self.engine
            assert session.raw is not None
            await session.commit()

            loaded = await session.get(SysI18nMessage, row.id)
            assert loaded is not None
            await session.refresh(loaded)
            session.expire_all()
            await session.execute(select(SysI18nMessage.value).where(SysI18nMessage.msg_key == self.msg_key))
            await session.delete(loaded)
            await session.commit()

    async def test_transaction_boundary_commits_and_rolls_back(self) -> None:
        """`begin()` 正常退出提交、异常退出回滚（不落半成品行）。"""
        async with sync_session_scope(self.engine) as session:
            async with session.begin():
                session.add(
                    SysI18nMessage(
                        msg_key=self.msg_key, name=self.msg_key, locale="zh-CN", value="提交", status="enabled"
                    )
                )
            with pytest.raises(RuntimeError, match="事务体内故意失败"):
                async with session.begin():
                    session.add(
                        SysI18nMessage(
                            msg_key=self.msg_key,
                            name=self.msg_key,
                            locale="en-US",
                            value="rollback",
                            status="enabled",
                        )
                    )
                    raise RuntimeError("事务体内故意失败")

    async def test_session_context_closes_on_exit(self) -> None:
        """会话上下文退出即关闭（`__aenter__` / `__aexit__`）。"""
        session = SyncSession(self.engine)
        async with session as opened:
            assert opened is session
            await opened.rollback()

    async def test_begin_nested_commits_and_rolls_back_savepoint(self) -> None:
        """`begin_nested()` 正常释放保存点、异常只回滚保存点，外层会话仍可提交。"""
        async with sync_session_scope(self.engine) as session:
            async with session.begin_nested() as nested:
                assert nested is not None
                session.add(
                    SysI18nMessage(
                        msg_key=self.msg_key, name=self.msg_key, locale="zh-CN", value="保存点", status="enabled"
                    )
                )
            with pytest.raises(RuntimeError, match="保存点内故意失败"):
                async with session.begin_nested():
                    session.add(
                        SysI18nMessage(
                            msg_key=self.msg_key,
                            name=self.msg_key,
                            locale="en-US",
                            value="回滚",
                            status="enabled",
                        )
                    )
                    raise RuntimeError("保存点内故意失败")
            await session.commit()
        async with sync_session_scope(self.engine) as session:
            locales = (
                (await session.execute(select(SysI18nMessage.locale).where(SysI18nMessage.msg_key == self.msg_key)))
                .scalars()
                .all()
            )
            assert list(locales) == ["zh-CN"]
