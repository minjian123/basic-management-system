"""进程内分布式锁（Kiwi 2813）：令牌校验 / 惰性过期 / 等待轮询。

为什么钉住：单副本部署与 Redis 降级场景都用它，三条语义错一条就会「假互斥」——
① 释放必须比令牌（否则 A 释放了 B 的锁，B 的临界区被后来的 C 闯入）；
② 过期必须**惰性判定**（进程崩了没人解锁，只能等 TTL，判断不准就永久死锁）；
③ 等待必须**到点就走**（无限等会把请求线程挂死，`wait=0` 更要不等待直接返回）。
"""

# pyright: reportAttributeAccessIssue=false

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bms_core.lock.memory import MemoryDistributedLock
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2813)


class _Clock:
    """可控时钟（替换模块级 `time.monotonic`）。

    `step` 为每次读取的自动前进量：等待轮询用例必须让它非 0，否则「截止」永远走不到（会真死循环）；
    验证 TTL 的用例保持 0，由用例显式赋值控制时刻。
    """

    def __init__(self, now: float = 100.0) -> None:
        """初始化。

        Args:
            now: 起始时刻（秒）。
        """
        self.now = now
        self.step = 0.0

    def monotonic(self) -> float:
        """取当前时刻并按 `step` 前进。

        Returns:
            float: 本次读取的时刻（秒）。
        """
        current = self.now
        self.now += self.step
        return current


class _LockCase(UnitCase):
    """公共前置：装可控时钟。"""

    async def setup_layer(self) -> None:
        """装入时钟替身（只替时间来源，不替锁表）。"""
        await super().setup_layer()
        self.clock = _Clock()
        self.monkeypatch.setattr("bms_core.lock.memory.time", SimpleNamespace(monotonic=self.clock.monotonic))


class TestAcquire(_LockCase):
    """获取：成功 / 占用 / 过期重取 / 等待超时。"""

    async def test_acquire_returns_token_and_blocks_second(self) -> None:
        """首次拿到令牌，占用期间第二次立即返回空（`wait=0` 不等待）。"""
        lock = MemoryDistributedLock()

        token = await lock.acquire("k", ttl=30)

        assert token
        assert await lock.acquire("k") is None

    async def test_expired_entry_can_be_reacquired(self) -> None:
        """超过 TTL 后视为空闲（惰性过期，新的令牌与旧令牌不同）。"""
        lock = MemoryDistributedLock()
        first = await lock.acquire("k", ttl=1)
        assert first is not None

        self.clock.now += 2

        second = await lock.acquire("k", ttl=1)

        assert second is not None
        assert second != first

    async def test_waits_until_deadline_then_gives_up(self) -> None:
        """占用期间带等待：轮询到截止即返回空（不无限等）。

        时钟按 0.02 秒/次前进，使 `wait=0.06` 的截止能在一两次轮询内走到——时钟不前进的话，
        「到点返回」永远不成立，用例自己就会挂死（这是被测逻辑的截止判定，不是真等待）。
        """
        lock = MemoryDistributedLock()
        assert await lock.acquire("k", ttl=30) is not None
        self.clock.step = 0.02

        assert await lock.acquire("k", wait=0.06) is None
        self.clock.step = 0.0

    async def test_ttl_is_at_least_one_second(self) -> None:
        """TTL 传 0 按 1 秒处理（不给「永不过期」口子）。"""
        lock = MemoryDistributedLock()
        assert await lock.acquire("k", ttl=0) is not None

        self.clock.now += 0.5
        assert await lock.acquire("k") is None
        self.clock.now += 1
        assert await lock.acquire("k") is not None


class TestRelease(_LockCase):
    """释放：只放自己的锁。"""

    async def test_wrong_or_missing_token_is_rejected(self) -> None:
        """令牌不符或键不存在都返回假（不误放他人锁）。"""
        lock = MemoryDistributedLock()
        token = await lock.acquire("k")
        assert token is not None

        assert await lock.release("k", "other-token") is False
        assert await lock.release("absent", token) is False
        assert await lock.acquire("k") is None

    async def test_own_token_releases(self) -> None:
        """自己的令牌释放成功，随后可重新获取。"""
        lock = MemoryDistributedLock()
        token = await lock.acquire("k")
        assert token is not None

        assert await lock.release("k", token) is True

        assert await lock.acquire("k") is not None


class TestExtend(_LockCase):
    """续租：只续自己的锁，且重置 TTL。"""

    async def test_wrong_or_missing_token_is_rejected(self) -> None:
        """令牌不符或不存在的键不续租。"""
        lock = MemoryDistributedLock()
        token = await lock.acquire("k")

        assert await lock.extend("k", "other-token") is False
        assert await lock.extend("absent", token or "") is False

    async def test_extend_resets_expiry(self) -> None:
        """续租把到期时间推后（原 TTL 到期后仍被占用）。"""
        lock = MemoryDistributedLock()
        token = await lock.acquire("k", ttl=1)
        assert token is not None

        self.clock.now += 0.5
        assert await lock.extend("k", token, ttl=5) is True
        self.clock.now += 3
        assert await lock.acquire("k") is None
        self.clock.now += 3
        assert await lock.acquire("k") is not None

    async def test_extend_ttl_is_at_least_one_second(self) -> None:
        """续租 TTL 传 0 也按 1 秒。"""
        lock = MemoryDistributedLock()
        token = await lock.acquire("k", ttl=30)
        assert token is not None

        assert await lock.extend("k", token, ttl=0) is True
        self.clock.now += 0.5
        assert await lock.acquire("k") is None

    async def test_clear_empties_table(self) -> None:
        """清空后同键可立即再取（测试 / 调试路径）。"""
        lock = MemoryDistributedLock()
        assert await lock.acquire("a") is not None
        assert await lock.acquire("b") is not None

        lock.clear()

        assert await lock.acquire("a") is not None
        assert await lock.acquire("b") is not None


class TestDefaults(_LockCase):
    """缺省口径：TTL 30 秒、等待 0 秒。"""

    async def test_uses_contract_defaults(self) -> None:
        """不传 ttl 时 30 秒后到期；不传 wait 时不等待（占用即返回空）。"""
        lock = MemoryDistributedLock()
        assert await lock.acquire("k") is not None

        self.clock.now += 29
        assert await lock.acquire("k") is None
        self.clock.now += 2
        assert await lock.acquire("k") is not None
