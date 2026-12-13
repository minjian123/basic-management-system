"""测试侧库会话门面（Kiwi 2595）：提交 / 异常回滚 / 历史别名。

口径（《测试规范》§4、《测试基类体系说明》）：门与整条用例回滚已退场，会话是普通异步会话——
正常退出提交、异常退出先回滚再原样上抛。本文件把这两条路径与历史别名回到用例覆盖，
用共享租户库真会话，写入行按用例命名空间派生并在收尾删除，不碰他人数据。
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.session import SessionFactory
from bms_core.models.platform.i18n import SysI18nMessage
from bms_core.testing.case import DbCase
from bms_core.testing.transaction import rollback_session, write_session
from tests_support.shared_access import shared_engine, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(2595)

LOCALE = "zh-CN"
"""本用例只用一种语言，回读条件固定（不与种子语言交叉）。"""


class TestSessionFacade(DbCase):
    """`write_session` 的提交 / 回滚与 `rollback_session` 的转发。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建一条共享租户库的独立会话（用于回读，不参与被测会话事务）。"""
        await super().setup_layer()
        self.probe_engine = shared_engine(shared_tenant_url())
        self._created: ConcurrentStableList[str] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """删掉本用例造的行（只按本用例派生的键删）。"""
        if self._created:
            async with write_session(self.probe_engine) as session:
                await session.execute(
                    delete(SysI18nMessage).where(SysI18nMessage.msg_key.in_(list(self._created))),
                )
                await session.flush()
        await self.probe_engine.dispose()
        await super().cleanup_layer()

    def _msg_key(self, suffix: str) -> str:
        """按用例命名空间派生文案键（跨会话不撞号）。"""
        return f"{self.ns.prefix}.tx.{suffix}"

    def _row(self, msg_key: str, value: str) -> SysI18nMessage:
        """构造一条本用例可清理的文案行。"""
        self._created.add(msg_key)
        return SysI18nMessage(msg_key=msg_key, name=msg_key, locale=LOCALE, value=value, status="enabled")

    async def _read_value(self, msg_key: str) -> str | None:
        """用独立会话回读文案（证明被测会话确实落库 / 确实回滚）。"""
        async with write_session(self.probe_engine) as session:
            result = await session.execute(
                select(SysI18nMessage.value).where(
                    SysI18nMessage.msg_key == msg_key,
                    SysI18nMessage.locale == LOCALE,
                )
            )
            value = result.scalars().first()
            return None if value is None else str(value)

    async def test_commit_on_success_persists_row(self) -> None:
        """正常退出即提交：写入行可被另一会话读到。"""
        msg_key = self._msg_key("commit")
        async with write_session(self.probe_engine) as session:
            session.add(self._row(msg_key, "提交"))
            await session.flush()
        assert await self._read_value(msg_key) == "提交"

    async def test_rollback_and_reraise_keeps_no_row(self) -> None:
        """会话体抛异常：先回滚再原样上抛，写入行不落库。"""
        msg_key = self._msg_key("rollback")
        with pytest.raises(RuntimeError, match="用例体内故意失败"):
            async with write_session(self.probe_engine) as session:
                session.add(self._row(msg_key, "回滚"))
                await session.flush()
                raise RuntimeError("用例体内故意失败")
        self._created.discard(msg_key)
        assert await self._read_value(msg_key) is None

    async def test_rollback_session_alias_commits(self) -> None:
        """历史别名行为等同 `write_session`：正常退出提交（不再整条用例回滚）。"""
        msg_key = self._msg_key("alias")
        async with rollback_session(self.probe_engine) as session:
            session.add(self._row(msg_key, "别名"))
            await session.flush()
        assert await self._read_value(msg_key) == "别名"

    async def test_wait_argument_is_ignored(self) -> None:
        """`wait` 是门时代遗留参数：显式传入不改变行为。"""
        msg_key = self._msg_key("wait")
        async with write_session(self.probe_engine, wait=0.0) as session:
            session.add(self._row(msg_key, "忽略"))
            await session.flush()
        assert await self._read_value(msg_key) == "忽略"

    async def test_session_factory_keeps_expire_on_commit_off(self) -> None:
        """缺省会话工厂 `expire_on_commit=False`（种子编排提交后仍可读对象属性）。"""
        maker = SessionFactory().create(self.probe_engine)
        assert maker.kw.get("expire_on_commit") is False
