"""Redis 一致性屏障真实实现（Kiwi 2997）。

为什么钉住：屏障是「等待收敛」的唯一实现，四类分支错了会让调用方误判一致：
① 无记录按 0（首次写方还没推进时，等待方不应把「没有键」当成已收敛）；
② 坏值按 0（脏数据不得让读路径 500，也不得假装已应用）；
③ 单调前推（乱序消费不得把版本回退，否则等待方永远等不到）；
④ 不可用一律 fail-closed（读 / 写两条路径都报错，不静默放行）。

Redis 侧一律经注入的进程内假客户端（`fakeredis`，含 Lua），不连外部 Redis。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import fakeredis.aioredis
import pytest

from bms_core.consistency.base import build_consistency_key
from bms_core.consistency.redis import RedisConsistencyBarrier
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConsistencyBarrierTimeout, RedisUnavailableError
from bms_core.redis.base import clear_shared_redis_client, current_shared_redis_client, set_shared_redis_client
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2997)


class _BrokenRedis:
    """故障注入客户端：读写一律抛底层连接异常（模拟 Redis 不可用，不替换任何引擎 / 会话）。"""

    async def get(self, key: str) -> object:
        """读取恒失败。"""
        raise ConnectionError(f"redis down: {key}")

    async def eval(self, *args: object) -> object:
        """Lua 执行恒失败。"""
        raise ConnectionError(f"redis down: {args}")


class _BarrierCase(UnitCase):
    """公共前置：注入进程内假客户端。"""

    async def setup_layer(self) -> None:
        """建假客户端与屏障，并复位共享客户端登记（不碰外部 Redis）。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.barrier = RedisConsistencyBarrier(
            "redis://fake/0", client=self.redis, default_timeout_ms=50, default_poll_ms=1
        )

    async def cleanup_layer(self) -> None:
        """关闭假客户端。"""
        await self.redis.aclose()
        await super().cleanup_layer()


class TestVersion(_BarrierCase):
    """版本读取与单调前推。"""

    async def test_missing_version_is_zero(self) -> None:
        """无记录返回 0。"""
        assert await self.barrier.applied_version(scope="perm", tenant="10086") == 0

    async def test_mark_then_read(self) -> None:
        """推进后可读回同一版本（租户键独立）。"""
        await self.barrier.mark_applied(scope="perm", version=3, tenant="10086")

        assert await self.barrier.applied_version(scope="perm", tenant="10086") == 3
        assert await self.barrier.applied_version(scope="perm", tenant="10087") == 0

    async def test_version_never_regresses(self) -> None:
        """乱序推进不回退（Lua 单调前推：取较大值）。"""
        await self.barrier.mark_applied(scope="perm", version=5)
        await self.barrier.mark_applied(scope="perm", version=2)

        assert await self.barrier.applied_version(scope="perm") == 5

    async def test_bad_value_falls_back_to_zero(self) -> None:
        """键值非数值时回落 0（脏数据不抛错）。"""
        key = build_consistency_key(scope="perm")
        await self.redis.set(key, "not-a-number")

        assert await self.barrier.applied_version(scope="perm") == 0


class TestAwait(_BarrierCase):
    """等待收敛：立即返回与超时。"""

    async def test_returns_when_already_applied(self) -> None:
        """已应用版本 ≥ 目标即返回（不轮询）。"""
        await self.barrier.mark_applied(scope="perm", version=4)

        await self.barrier.await_applied(scope="perm", target_version=4)

    async def test_times_out_when_not_converged(self) -> None:
        """目标版本达不到时有界轮询后抛一致性超时（10011 / 409）。"""
        with pytest.raises(ConsistencyBarrierTimeout) as exc:
            await self.barrier.await_applied(scope="perm", target_version=99, timeout_ms=10, poll_ms=1)

        assert exc.value.http_status == 409


class TestUnavailable(_BarrierCase):
    """存储不可用：读写两条路径都 fail-closed。"""

    async def test_shared_client_missing_fails_closed(self) -> None:
        """未注入客户端且共享客户端未登记：读写两条路径都直接报 10012 / 503（不包装、不放行）。"""
        previous = current_shared_redis_client()
        clear_shared_redis_client()
        try:
            barrier = RedisConsistencyBarrier("redis://fake/0")

            with pytest.raises(RedisUnavailableError) as read_exc:
                await barrier.applied_version(scope="perm")
            with pytest.raises(RedisUnavailableError) as mark_exc:
                await barrier.mark_applied(scope="perm", version=1)
        finally:
            if previous is not None:
                set_shared_redis_client(previous)

        assert read_exc.value.http_status == 503
        assert mark_exc.value.http_status == 503

    async def test_read_error_is_wrapped(self) -> None:
        """客户端读异常统一包装为 RedisUnavailable（不把底层异常泄漏给业务）。"""
        barrier = RedisConsistencyBarrier("redis://fake/0", client=cast("Any", _BrokenRedis()))

        with pytest.raises(RedisUnavailableError) as exc:
            await barrier.applied_version(scope="perm")

        assert exc.value.http_status == 503

    async def test_mark_error_is_wrapped(self) -> None:
        """客户端写异常同样包装为 RedisUnavailable（标记不落库即报错）。"""
        barrier = RedisConsistencyBarrier("redis://fake/0", client=cast("Any", _BrokenRedis()))

        with pytest.raises(RedisUnavailableError) as exc:
            await barrier.mark_applied(scope="perm", version=1)

        assert exc.value.http_status == 503

    async def test_await_applied_polls_until_target(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未达版本先轮询、下一轮达标即返回（覆盖等待分支与循环续转）。"""
        barrier = RedisConsistencyBarrier("redis://fake/0", client=cast("Any", _BrokenRedis()))
        reads: ConcurrentStableList[str] = ConcurrentStableList()

        async def _read(key: str) -> int:
            reads.add(key)
            return 0 if len(reads) == 1 else 3

        monkeypatch.setattr(barrier, "_read", _read)

        await barrier.await_applied(target_version=3, scope="perm", poll_ms=1)

        assert len(reads) == 2
