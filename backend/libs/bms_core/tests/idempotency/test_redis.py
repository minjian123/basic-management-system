"""Redis 幂等存储（Kiwi 2830）：SETNX 去重 + 首次结果复用 + fail-closed。

为什么钉住：这层直接决定「重复提交会不会二次执行」。四处口径：
① `begin` 用 `SET NX EX` 原子占用——先读再写会留竞态窗口，两条并发请求都判「首次」；
② 处理中占位值必须能识别出来（`load` 返回空），否则重复请求会拿到一个「半个结果」；
③ 结果写入用同一键覆盖占位（TTL 重置），保证窗口内重复请求复用首次响应；
④ Redis 不可用**一律抛 `10012`**，不得「放行 + 靠唯一约束兜底」——那等于「以为去了重」。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import fakeredis.aioredis
import pytest
import redis.exceptions

from bms_core.core.exceptions import RedisUnavailableError
from bms_core.idempotency.base import build_idempotency_key
from bms_core.idempotency.redis import RedisIdempotencyStore, _load
from bms_core.testing.case import UnitCase
from tests_support.redis import install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2830)

_URL = "redis://127.0.0.1:6392/0"
"""连接串（注入客户端时不建连）。"""


class _BrokenAsyncRedis:
    """全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise redis.exceptions.RedisError("redis down")


class _UnavailableAsyncRedis:
    """直接抛 `RedisUnavailableError`（模拟共享客户端未就绪）。"""

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛不可用。"""
        del args, kwargs
        raise RedisUnavailableError("未启用")

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛不可用。"""
        del args, kwargs
        raise RedisUnavailableError("未启用")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛不可用。"""
        del args, kwargs
        raise RedisUnavailableError("未启用")


class _StoreCase(UnitCase):
    """公共前置：fakeredis 承载。"""

    async def setup_layer(self) -> None:
        """建假客户端与存储。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.store = RedisIdempotencyStore(_URL, client=self.redis)
        self.key = build_idempotency_key(key="order-1", tenant="t1")

    async def cleanup_layer(self) -> None:
        """清空键。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()


class TestDedup(_StoreCase):
    """去重与结果复用。"""

    async def test_begin_is_first_only_once(self) -> None:
        """首次占用为真并写下带过期的键；重复占用为假。"""
        assert await self.store.begin(self.key, ttl=60) is True

        assert await self.redis.ttl(self.key) > 0
        assert await self.store.begin(self.key, ttl=60) is False

    async def test_processing_marker_reads_as_none(self) -> None:
        """处理中占位值不被当作首次结果（重复请求应等待而不是拿半个结果）。"""
        await self.store.begin(self.key)

        assert await self.store.load(self.key) is None

    async def test_saved_result_is_reused(self) -> None:
        """写入首次结果后重复请求读到同一载荷（键排序稳定，便于比对）。"""
        await self.store.begin(self.key)

        await self.store.save(self.key, {"b": 2, "a": 1}, ttl=60)

        loaded = await self.store.load(self.key)
        assert loaded == {"a": 1, "b": 2}
        assert await self.redis.get(self.key) == '{"a": 1, "b": 2}'

    async def test_release_allows_retry(self) -> None:
        """释放键后同键可再次作为首次执行（内部失败重试用）。"""
        await self.store.begin(self.key)

        await self.store.release(self.key)

        assert await self.store.begin(self.key) is True


class TestPayloadTolerance(_StoreCase):
    """脏载荷与缺项。"""

    async def test_missing_key_is_none(self) -> None:
        """未写入的键读为空。"""
        assert await self.store.load(self.key) is None

    async def test_non_object_and_dirty_payloads_are_none(self) -> None:
        """非对象 JSON 与脏 JSON 都不当首次结果。"""
        await self.redis.set(self.key, "[1, 2]")
        assert await self.store.load(self.key) is None

        await self.redis.set(self.key, "{broken")
        assert await self.store.load(self.key) is None

    async def test_raw_value_codec(self) -> None:
        """取值口径：空 / bytes 先解码 / 非文本按坏值。"""
        assert _load(None) is None
        assert _load(b'{"ok": true}') == {"ok": True}
        assert _load(5) is None


class TestFailClosed(UnitCase):
    """Redis 不可用：一律抛 `10012`，不静默放行。"""

    async def test_all_operations_raise(self) -> None:
        """四个动作在命令异常时都转成 `RedisUnavailableError`。"""
        store = RedisIdempotencyStore(_URL, client=_BrokenAsyncRedis())  # pyright: ignore[reportArgumentType]
        key = build_idempotency_key(key="order-1")

        with pytest.raises(RedisUnavailableError) as begin_exc:
            await store.begin(key)
        with pytest.raises(RedisUnavailableError) as load_exc:
            await store.load(key)
        with pytest.raises(RedisUnavailableError) as save_exc:
            await store.save(key, {"ok": True})
        with pytest.raises(RedisUnavailableError) as release_exc:
            await store.release(key)

        assert [exc.value.data for exc in (begin_exc, load_exc, save_exc, release_exc)] == [
            {"op": "begin"},
            {"op": "load"},
            {"op": "save"},
            {"op": "release"},
        ]
        self.assert_error(begin_exc.value, code=10012)

    async def test_unavailable_error_passes_through(self) -> None:
        """共享客户端未就绪抛的 `RedisUnavailableError` 原样透传（不二次包装）。"""
        store = RedisIdempotencyStore(_URL, client=_UnavailableAsyncRedis())  # pyright: ignore[reportArgumentType]
        key = build_idempotency_key(key="order-1")

        with pytest.raises(RedisUnavailableError):
            await store.begin(key)
        with pytest.raises(RedisUnavailableError):
            await store.load(key)
        with pytest.raises(RedisUnavailableError):
            await store.save(key, {"ok": True})
        with pytest.raises(RedisUnavailableError):
            await store.release(key)


class TestLifecycle(UnitCase):
    """客户端取用。"""

    async def test_lazy_client_comes_from_shared_instance(self) -> None:
        """未注入客户端时取进程共享客户端。"""
        with install_fake_redis_client():
            store = RedisIdempotencyStore(_URL)
            key = build_idempotency_key(key="order-1")

            assert store.client is not None
            assert await store.begin(key) is True
