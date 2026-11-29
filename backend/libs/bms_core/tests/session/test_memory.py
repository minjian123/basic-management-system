"""进程内会话存储（Kiwi 2817）：TTL 惰性过期 / 读取副本 / 黑名单。

为什么钉住：无 Redis 环境与单测都用它，两条语义必须与 Redis 实现一致——
① `load` 返回**副本**：调用方改返回的会话不会污染存储（真实实现每次都是新解析的对象，
   内存实现若直接给内部引用，就会出现「业务改了会话字段但没 save 却生效」的假象）；
② 过期即**按不存在**返回并清理：登出 / 踢出后令牌必须立刻失效，不能等下一次兜底清理。
"""

# pyright: reportAttributeAccessIssue=false

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.session.memory import MemorySessionStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2817)


class _Clock:
    """可控时钟（替换模块级 `time`）。"""

    def __init__(self, now: float = 100.0) -> None:
        """初始化。

        Args:
            now: 起始时刻（秒）。
        """
        self.now = now

    def monotonic(self) -> float:
        """取当前时刻。

        Returns:
            float: 当前时刻（秒）。
        """
        return self.now


class _StoreCase(UnitCase):
    """公共前置：装可控时钟与空存储。"""

    async def setup_layer(self) -> None:
        """装入时钟替身。"""
        await super().setup_layer()
        self.clock = _Clock()
        self.monkeypatch.setattr("bms_core.session.memory.time", SimpleNamespace(monotonic=self.clock.monotonic))
        self.store = MemorySessionStore()


class TestSession(_StoreCase):
    """会话写入 / 读取 / 删除。"""

    async def test_save_then_load_round_trip(self) -> None:
        """写入后可读；读取结果是副本（改副本不影响存储）。"""
        await self.store.save("s-1", ConcurrentStableDict({"user": "u1"}), tenant="t1")

        loaded = await self.store.load("s-1")

        assert loaded is not None
        assert dict(loaded) == {"user": "u1"}
        loaded.set("user", "hacked")
        reloaded = await self.store.load("s-1")
        assert reloaded is not None and reloaded.get("user") == "u1"

    async def test_save_overwrites_previous_payload(self) -> None:
        """同键再写即覆盖（刷新登录态）。"""
        await self.store.save("s-1", ConcurrentStableDict({"v": 1}))

        await self.store.save("s-1", ConcurrentStableDict({"v": 2}))

        loaded = await self.store.load("s-1")
        assert loaded is not None and loaded.get("v") == 2

    async def test_missing_session_reads_as_none(self) -> None:
        """未写入的会话按不存在返回空（= 已踢出 / 已登出）。"""
        assert await self.store.load("absent") is None

    async def test_expired_session_reads_as_none_and_is_removed(self) -> None:
        """超过 TTL 按不存在返回并清理（再读仍为空）。"""
        await self.store.save("s-1", ConcurrentStableDict({"v": 1}), ttl=10)

        self.clock.now += 11

        assert await self.store.load("s-1") is None
        assert await self.store.load("s-1") is None

    async def test_delete_is_idempotent(self) -> None:
        """删除后不可读；重复删除不报错。"""
        await self.store.save("s-1", ConcurrentStableDict({"v": 1}))

        await self.store.delete("s-1")
        await self.store.delete("s-1")

        assert await self.store.load("s-1") is None

    async def test_clear_drops_sessions_and_blacklist(self) -> None:
        """清空同时清会话与黑名单。"""
        await self.store.save("s-1", ConcurrentStableDict({"v": 1}))
        await self.store.blacklist("bl-1", ttl=60)

        self.store.clear()

        assert await self.store.load("s-1") is None
        assert await self.store.is_blacklisted("bl-1") is False


class TestBlacklist(_StoreCase):
    """令牌黑名单。"""

    async def test_blacklist_hit_and_expiry(self) -> None:
        """写入即命中；过期后按未命中并清理。"""
        await self.store.blacklist("bl-1", ttl=30)

        assert await self.store.is_blacklisted("bl-1") is True

        self.clock.now += 31

        assert await self.store.is_blacklisted("bl-1") is False

    async def test_unknown_key_is_not_blacklisted(self) -> None:
        """从未写入的键按未命中。"""
        assert await self.store.is_blacklisted("absent") is False
