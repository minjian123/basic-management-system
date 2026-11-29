"""Redis 缺省实现（Kiwi 2810）：fail-closed，取客户端即报不可用。

为什么钉住：占位实现**故意不降级**。若它「返回一个空客户端让业务继续跑」，去重、幂等、分布式锁
会全部静默失效——业务以为自己上了防护，实际多副本下毫无互斥。把失败留在取客户端这一刻，
错误出现在调用点而不是事后对账，是这套口径的核心。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import RedisUnavailableError
from bms_core.redis.base import DEFAULT_KEY_PREFIX
from bms_core.redis.null import NullRedisClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2810)


class TestNullClient(UnitCase):
    """占位实现的三个入口与元信息。"""

    async def test_metadata(self) -> None:
        """连接串为空、键前缀取缺省、实现名与占位标记就位。"""
        client = NullRedisClient()

        assert client.url == ""
        assert client.key_prefix == DEFAULT_KEY_PREFIX
        assert client.plugin_name == "null"
        assert client.placeholder is True

    async def test_clients_raise_unavailable(self) -> None:
        """同步 / 异步客户端取用即抛 `10012`，并携带实现名便于排障。"""
        client = NullRedisClient()

        with pytest.raises(RedisUnavailableError) as sync_exc:
            client.sync_client()
        with pytest.raises(RedisUnavailableError) as async_exc:
            client.async_client()

        self.assert_error(sync_exc.value, code=10012)
        self.assert_error(async_exc.value, code=10012)
        assert sync_exc.value.http_status == 503
        assert sync_exc.value.data == {"provider": "null"}

    async def test_ping_raises_unavailable(self) -> None:
        """就绪探测同样抛错（健康检查据此把实例判为不可用）。"""
        client = NullRedisClient()

        with pytest.raises(RedisUnavailableError) as exc:
            await client.ping()

        self.assert_error(exc.value, code=10012)
