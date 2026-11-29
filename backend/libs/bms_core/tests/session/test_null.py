"""占位会话存储（Kiwi 2818）：写入空操作、读取回显占位会话、黑名单恒未命中。

为什么钉住：占位实现是「会话能力尚未接真实存储」时的落地件。它的 `load` **故意返回占位会话**
而不是空——因为验签链路把「空」当作「会话不存在 = 已踢出」，返回空会让所有请求直接被拒；
同时它不写黑名单（没有可写的介质），所以登出 / 踢出在占位态下不生效，这是已知边界而非缺陷。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.session.null import NullSessionStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2818)


class TestNullStore(UnitCase):
    """占位实现的行为面。"""

    async def test_load_echoes_session_id(self) -> None:
        """读恒返回占位会话（含会话 id），写入与删除无副作用。"""
        store = NullSessionStore()

        await store.save("s-1", ConcurrentStableDict({"user": "u1"}), tenant="t1")
        loaded = await store.load("s-1", tenant="t1")
        await store.delete("s-1", tenant="t1")

        assert loaded is not None
        assert dict(loaded) == {"session_id": "s-1"}
        assert dict(await store.load("s-1") or {}) == {"session_id": "s-1"}

    async def test_blacklist_never_hits(self) -> None:
        """黑名单写入空操作、判定恒假（占位不承载踢出语义）。"""
        store = NullSessionStore()

        await store.blacklist("bl-1", ttl=30)

        assert await store.is_blacklisted("bl-1") is False

    async def test_placeholder_metadata(self) -> None:
        """占位标记与实现名就位。"""
        store = NullSessionStore()

        assert store.placeholder is True
        assert store.plugin_name == "null"
