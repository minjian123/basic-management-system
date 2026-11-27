"""测试侧库会话（Kiwi 2595）：无门会话的提交 / 回滚 / 门判定恒 None。

重写口径：门已退场，`write_session` 就是普通异步会话——本文件只钉三件事：
提交落库、异常不吞、`gate_for_*` 恒 `None`。用 `tmp_path` 下的探针库，
断言限定在该库内（不碰共享测试库）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from bms_core.db.sqlite import create_async_engine
from bms_core.testing.case import UnitCase
from bms_core.testing.transaction import gate_for_database, gate_for_engine, rollback_session, write_session

pytestmark = [
    pytest.mark.kiwi_id(2595),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="ddl"),
]


def _url(tmp_path: Path, name: str) -> str:
    """临时库连接串。

    Args:
        tmp_path: 用例临时目录。
        name: 库文件名。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"


class TestGateLookups(UnitCase):
    """门判定（已退场）。"""

    async def test_gate_lookups_are_always_none(self) -> None:
        """门已退场：库标识与引擎都推不出门名（调用方据此不再取门）。"""
        engine = create_async_engine(_url(self.workdir, "probe.db"))
        try:
            assert gate_for_database("platform.db") is None
            assert gate_for_database(None) is None
            assert gate_for_engine(engine) is None
        finally:
            await engine.dispose()


class TestWriteSession(UnitCase):
    """会话语义：正常提交、异常不吞、历史名同义。"""

    async def test_commits_on_exit(self) -> None:
        """正常退出即提交：另开一个会话能看到写入。"""
        engine = create_async_engine(_url(self.workdir, "commit.db"))
        try:
            async with write_session(engine) as session:
                await session.execute(text("CREATE TABLE probe (v INTEGER)"))
                await session.execute(text("INSERT INTO probe VALUES (1)"))

            async with write_session(engine) as session:
                assert (await session.execute(text("SELECT v FROM probe"))).scalar_one() == 1
        finally:
            await engine.dispose()

    async def test_reraises_on_error(self) -> None:
        """异常路径：异常原样抛出（不吞）。

        回滚的可见性**按档位不同**：SQLite 引擎为真自动提交（`isolation_level=None`），写入已经落库，
        `rollback()` 不撤销；PostgreSQL 档按原生事务，回滚生效。这里只断言「异常不被吞」，
        不把 SQLite 的自动提交当成回滚语义来测。
        """
        engine = create_async_engine(_url(self.workdir, "rollback.db"))
        try:
            async with write_session(engine) as session:
                await session.execute(text("CREATE TABLE probe (v INTEGER)"))

            with pytest.raises(RuntimeError, match="boom"):
                async with write_session(engine) as session:
                    await session.execute(text("INSERT INTO probe VALUES (2)"))
                    raise RuntimeError("boom")

            async with write_session(engine) as session:
                assert (await session.execute(text("SELECT count(*) FROM probe"))).scalar_one() == 1
        finally:
            await engine.dispose()

    async def test_rollback_session_behaves_like_write_session(self) -> None:
        """历史名保留：行为与 `write_session` 一致（不再整条用例回滚）。"""
        engine = create_async_engine(_url(self.workdir, "legacy.db"))
        try:
            async with rollback_session(engine) as session:
                await session.execute(text("CREATE TABLE probe (v INTEGER)"))
                await session.execute(text("INSERT INTO probe VALUES (3)"))

            async with rollback_session(engine) as session:
                assert (await session.execute(text("SELECT v FROM probe"))).scalar_one() == 3
        finally:
            await engine.dispose()
