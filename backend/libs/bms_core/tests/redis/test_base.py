"""Redis 统一客户端端口与进程共享实例（Kiwi 2808）：登记 / 取用 / fail-closed。

为什么钉住：十个能力域（缓存 / 字典 / 配置 / 幂等 / 锁 / 限流 / 会话 / IdP 状态 / 验证码 / 健康检查）
取客户端**只经这一处**——单进程同步 / 异步各一个连接池。若共享登记缺失却被静默放行（比如自动造一个
本地客户端），Redis 不可用时会退化成「各域各自连、各自重试」，故障面从一处扩散成十处；因此未登记
必须显式失败（`10012`），要降级的域自己捕获。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import RedisUnavailableError
from bms_core.redis.base import (
    DEFAULT_CONNECT_TIMEOUT_MS,
    DEFAULT_HEALTH_CHECK_INTERVAL_S,
    DEFAULT_KEY_PREFIX,
    DEFAULT_SOCKET_TIMEOUT_MS,
    REDIS_CLIENT_PLUGIN_KEY,
    BaseRedisClient,
    clear_shared_redis_client,
    current_shared_redis_client,
    set_shared_redis_client,
    shared_async_client,
    shared_redis_client,
    shared_sync_client,
)
from bms_core.redis.null import NullRedisClient
from bms_core.testing.case import UnitCase
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2808)


class _SharedCase(UnitCase):
    """公共前置：每个用例前后都清空进程级共享登记（跨用例不串）。"""

    async def setup_layer(self) -> None:
        """清空登记。"""
        await super().setup_layer()
        clear_shared_redis_client()

    async def cleanup_layer(self) -> None:
        """清空登记（用例自己登记过也不外溢）。"""
        clear_shared_redis_client()
        await super().cleanup_layer()


class TestConstants(_SharedCase):
    """端口常量与契约默认值。"""

    async def test_plugin_key_and_prefix_constants(self) -> None:
        """插件键、键前缀、两个超时与健康探测间隔就位（架构要求短超时快速失败）。"""
        assert REDIS_CLIENT_PLUGIN_KEY == "redis_client"
        assert DEFAULT_KEY_PREFIX == "bms"
        assert (DEFAULT_SOCKET_TIMEOUT_MS, DEFAULT_CONNECT_TIMEOUT_MS) == (500, 500)
        assert DEFAULT_HEALTH_CHECK_INTERVAL_S == 30

    async def test_contract_defaults(self) -> None:
        """契约默认：键名 / 插件名 / 契约版本。"""
        assert (BaseRedisClient.key, BaseRedisClient.plugin_key) == ("redis_client", "redis_client")
        assert BaseRedisClient.plugin_name == "null"
        assert BaseRedisClient.contract_version == "0.1.0"


class TestUnregistered(_SharedCase):
    """未登记共享实例：显式失败，不静默造客户端。"""

    async def test_current_returns_none(self) -> None:
        """未登记时读取为空（不构造占位实现）。"""
        assert current_shared_redis_client() is None

    async def test_shared_client_falls_back_to_null(self) -> None:
        """取共享客户端回落占位实现（`provider=null` 语义）。"""
        assert isinstance(shared_redis_client(), NullRedisClient)

    async def test_shared_clients_raise_unavailable(self) -> None:
        """同步 / 异步客户端取用即抛 `10012`（fail-closed，不降级）。"""
        with pytest.raises(RedisUnavailableError) as sync_exc:
            shared_sync_client()
        with pytest.raises(RedisUnavailableError) as async_exc:
            shared_async_client()

        self.assert_error(sync_exc.value, code=10012)
        self.assert_error(async_exc.value, code=10012)
        assert sync_exc.value.http_status == 503


class TestRegistered(_SharedCase):
    """已登记共享实例：三处取用同源。"""

    async def test_registered_instance_is_shared_everywhere(self) -> None:
        """登记后当前实例 / 同步 / 异步客户端都来自同一份。"""
        client = FakeSharedRedisClient(key_prefix="bms-test")

        set_shared_redis_client(client)

        assert current_shared_redis_client() is client
        assert shared_redis_client() is client
        assert shared_sync_client() is client.sync_client()
        assert shared_async_client() is client.async_client()

    async def test_clear_removes_registration(self) -> None:
        """清除登记后回到未登记态。"""
        set_shared_redis_client(FakeSharedRedisClient())

        clear_shared_redis_client()

        assert current_shared_redis_client() is None
