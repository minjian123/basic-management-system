"""Redis 统一客户端真实实现（Kiwi 2811）：单进程共享 + 惰性建连。

为什么钉住：连接参数必须**全部**来自 `[redis]` 且各域共用同一份客户端——把毫秒当秒用会让超时放大
一百倍（故障时线程全堵），把池上限 0 当「一个连接」会让并发突然串行。`setup()` 只登记不建连，
是「启动不因 Redis 抖动而失败」的前提；`aclose()` 只清自己登记的共享实例，否则多实例同进程时
会把别家的共享客户端一并摘掉。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import fakeredis
import fakeredis.aioredis
import pytest
from redis import Redis as SyncRedis

from bms_core.redis.base import clear_shared_redis_client, current_shared_redis_client, set_shared_redis_client
from bms_core.redis.redis import RedisRedisClient
from bms_core.testing.case import UnitCase
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2811)

_URL = "redis://127.0.0.1:6391/0"
"""连接串（不建连，仅作参数来源）。"""


class _ClientCase(UnitCase):
    """公共前置：每例前后清空共享登记。"""

    async def setup_layer(self) -> None:
        """清空登记。"""
        await super().setup_layer()
        clear_shared_redis_client()

    async def cleanup_layer(self) -> None:
        """清空登记。"""
        clear_shared_redis_client()
        await super().cleanup_layer()

    def fake_clients(self) -> tuple[object, object]:
        """建 fakeredis 同步 / 异步客户端（不连外部 Redis）。

        Returns:
            tuple[object, object]: 同步与异步假客户端。
        """
        return (
            fakeredis.FakeRedis(decode_responses=True),
            fakeredis.aioredis.FakeRedis(decode_responses=True),
        )


class TestParameters(_ClientCase):
    """构造参数归一。"""

    async def test_milliseconds_convert_with_floor(self) -> None:
        """毫秒转秒且不小于 1 毫秒；健康探测间隔不为负。"""
        client = RedisRedisClient(_URL, socket_timeout_ms=250, socket_connect_timeout_ms=0, health_check_interval_s=-5)

        assert client._socket_timeout_s == 0.25
        assert client._connect_timeout_s == 0.001
        assert client._health_check_interval_s == 0

    async def test_pool_size_zero_means_client_default(self) -> None:
        """池上限 0 表示用客户端缺省（None），正数原样传下去。"""
        assert RedisRedisClient(_URL)._max_connections is None
        assert RedisRedisClient(_URL, pool_size=5)._max_connections == 5

    async def test_url_and_prefix_are_exposed(self) -> None:
        """连接串与键前缀可读（健康检查与运维核对用）。"""
        client = RedisRedisClient(_URL, key_prefix="bms-test")

        assert client.url == _URL
        assert client.key_prefix == "bms-test"
        assert client.plugin_name == "redis"


class TestClients(_ClientCase):
    """客户端取用：注入优先、惰性建连、参数同源。"""

    async def test_injected_clients_are_used_as_is(self) -> None:
        """注入的客户端优先返回，且只建一次。"""
        sync_client, async_client = self.fake_clients()
        client = RedisRedisClient(_URL, sync_client=sync_client, async_client=async_client)  # pyright: ignore[reportArgumentType]

        assert client.sync_client() is sync_client
        assert client.async_client() is async_client
        assert client.sync_client() is sync_client

    async def test_ping_delegates_to_async_client(self) -> None:
        """就绪探测走异步客户端 `PING`。"""
        sync_client, async_client = self.fake_clients()
        client = RedisRedisClient(_URL, sync_client=sync_client, async_client=async_client)  # pyright: ignore[reportArgumentType]

        await client.ping()

    async def test_lazy_clients_carry_section_parameters(self) -> None:
        """未注入时按 `[redis]` 建同步 / 异步客户端（不建连），池上限随配置。"""
        client = RedisRedisClient(
            _URL,
            db=2,
            pool_size=3,
            socket_timeout_ms=250,
            socket_connect_timeout_ms=300,
            health_check_interval_s=45,
        )

        sync_client = client.sync_client()

        assert isinstance(sync_client, SyncRedis)
        assert sync_client.connection_pool.connection_kwargs["socket_timeout"] == 0.25
        assert sync_client.connection_pool.connection_kwargs["socket_connect_timeout"] == 0.3
        assert sync_client.connection_pool.connection_kwargs["health_check_interval"] == 45
        assert sync_client.connection_pool.max_connections == 3
        assert client.sync_client() is sync_client
        assert client.async_client() is not None
        await client.aclose()


class TestLifecycle(_ClientCase):
    """登记与释放：只清自己那份共享登记。"""

    async def test_setup_registers_shared_instance(self) -> None:
        """`setup()` 把自身登记为进程共享实例（不建连）。"""
        client = RedisRedisClient(_URL)

        await client.setup()

        assert current_shared_redis_client() is client

    async def test_close_clears_only_own_registration(self) -> None:
        """共享登记是自己时清除；是别人时保留（多实例同进程不得互相摘）。"""
        own = RedisRedisClient(_URL)
        await own.setup()
        await own.aclose()
        assert current_shared_redis_client() is None

        foreign = FakeSharedRedisClient()
        set_shared_redis_client(foreign)
        other = RedisRedisClient(_URL)

        await other.aclose()

        assert current_shared_redis_client() is foreign

    async def test_close_is_idempotent(self) -> None:
        """释放可重复调用，且会关闭注入的同步 / 异步客户端。"""
        sync_client, async_client = self.fake_clients()
        client = RedisRedisClient(_URL, sync_client=sync_client, async_client=async_client)  # pyright: ignore[reportArgumentType]

        await client.aclose()
        await client.aclose()

        assert client._sync is None
        assert client._async is None
