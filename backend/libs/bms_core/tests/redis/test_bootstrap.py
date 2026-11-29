"""非应用进程的 Redis 共享客户端登记（Kiwi 2809）：幂等登记 + 按配置选实现。

为什么钉住：`ops` 脚本与作业 worker 不经 FastAPI 装配链，`setup()` 不会被调用；它们若各自 `from_url`
建连，就会出现「同一台机器上 N 个连接池、N 套超时」。本入口是这类进程登记共享实例的唯一通道——
参数必须全部取自 `[redis]`，未启用时必须登记占位实现（取客户端即 `10012`），不得偷偷造连接。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import Settings
from bms_core.redis.base import clear_shared_redis_client, current_shared_redis_client
from bms_core.redis.bootstrap import ensure_shared_redis_client
from bms_core.redis.null import NullRedisClient
from bms_core.redis.redis import RedisRedisClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2809)


def _settings(*, provider: str, url: str = "redis://127.0.0.1:6390/0", key_prefix: str = "bms-test") -> Settings:
    """构造 Redis 配置（只给 `[redis]` 段，其余取缺省）。

    Args:
        provider: 客户端实现名。
        url: 连接串。
        key_prefix: 统一键前缀。

    Returns:
        Settings: 应用配置。
    """
    return Settings.model_validate(
        {
            "redis": {
                "provider": provider,
                "url": url,
                "key_prefix": key_prefix,
                "db": 3,
                "pool_size": 7,
                "socket_timeout_ms": 250,
                "socket_connect_timeout_ms": 300,
                "health_check_interval_s": 45,
            }
        }
    )


class TestEnsure(UnitCase):
    """登记行为。"""

    async def setup_layer(self) -> None:
        """前置也清空登记（同 worker 内前序用例可能装过假共享客户端）。"""
        await super().setup_layer()
        clear_shared_redis_client()

    async def cleanup_layer(self) -> None:
        """清空进程级登记（用例之间不串）。"""
        clear_shared_redis_client()
        await super().cleanup_layer()

    async def test_registers_null_when_provider_disabled(self) -> None:
        """`provider` 非 `redis` 时登记占位实现（取客户端即报不可用）。"""
        client = ensure_shared_redis_client(_settings(provider=""))

        assert isinstance(client, NullRedisClient)
        assert current_shared_redis_client() is client
        assert client.plugin_name == "null"

    async def test_registers_real_client_with_section_parameters(self) -> None:
        """`provider=redis` 时按 `[redis]` 建真实客户端（惰性建连，不探连通性）。"""
        client = ensure_shared_redis_client(_settings(provider="redis"))

        assert isinstance(client, RedisRedisClient)
        assert client.url == "redis://127.0.0.1:6390/0"
        assert client.key_prefix == "bms-test"
        assert client._socket_timeout_s == 0.25  # pyright: ignore[reportPrivateUsage]
        assert client._connect_timeout_s == 0.3  # pyright: ignore[reportPrivateUsage]
        assert client._health_check_interval_s == 45  # pyright: ignore[reportPrivateUsage]
        assert client._db == 3  # pyright: ignore[reportPrivateUsage]
        assert client._max_connections == 7  # pyright: ignore[reportPrivateUsage]
        assert current_shared_redis_client() is client

    async def test_is_idempotent(self) -> None:
        """已登记直接复用（不重复建客户端，配置变化也不换）。"""
        first = ensure_shared_redis_client(_settings(provider=""))

        second = ensure_shared_redis_client(_settings(provider="redis"))

        assert second is first
