"""Redis 租约注册实现（Kiwi 2743）：占号 / 探测 / 心跳续租 / 重新占号 / 降级 / 释放。

为什么钉住：这层直接决定「多进程会不会撞号」。五条口径错一条就出生产事故：
① 配置值优先占号（`SET NX EX`），占不到再随机起点线性探测（回绕、上限 `probe_limit`）；
② 探测用尽或 Redis 不可用 → **降级回落** `[app].worker_id` 并告警（不抛错、不带病启动由 `assert_ready` 兜）；
③ 心跳续租只在令牌一致时续（`GET == token` → `EXPIRE`），租约被他人接手后不得续命；
④ 心跳连续失败累计达 `lease_ttl_seconds / 3` 才重新占号（偶发失败不换号，换号会让在途 ID 段跳变）；
⑤ 释放先停心跳再按令牌 CAS 删除（迟到释放不得误删他人租约）。

承载用 `tests_support` 的 fakeredis 承载（含 Lua），不连外部 Redis、不新增夹具；本用例只经构造参数
`client=` 注入，不改全局共享客户端。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest
from redis.exceptions import RedisError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase
from bms_core.workerid.base import SOURCE_CONFIG, SOURCE_FALLBACK, SOURCE_NONE, SOURCE_REGISTRY
from bms_core.workerid.redis import PROBE_EXHAUSTED, RedisWorkerIdRegistry
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2743)

_PREFIX = "bms-test:dev:redis:worker_id:v2:"


def _settings(*, configured: int = 0, probe_limit: int = 4, ttl: int = 30, heartbeat: int = 5) -> Settings:
    """构造配置（缺省 dev / 单元 `redis` / 未配置号）。

    Args:
        configured: `[app].worker_id`。
        probe_limit: 探测上限。
        ttl: 租约 TTL（秒）。

    Returns:
        Settings: 应用配置。
    """
    return Settings.model_validate(
        {
            "app": {"env": "dev", "service": "platform", "unit": "redis", "worker_id": configured},
            "redis": {"key_prefix": "bms-test"},
            "worker_id": {
                "enabled": True,
                "provider": "redis",
                "lease_ttl_seconds": ttl,
                "heartbeat_seconds": heartbeat,
                "probe_limit": probe_limit,
            },
        }
    )


class _BrokenRedis:
    """所有命令都抛 `RedisError` 的客户端（模拟 Redis 不可用）。"""

    def set(self, *args: object, **kwargs: object) -> None:
        """恒抛错。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Raises:
            RedisError: 恒抛。
        """
        del args, kwargs
        raise RedisError("redis down")

    def eval(self, *args: object, **kwargs: object) -> None:
        """恒抛错。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Raises:
            RedisError: 恒抛。
        """
        del args, kwargs
        raise RedisError("redis down")


class _OnceEvent:
    """只等一次就绪的事件（驱动心跳循环跑一轮后退出，不用 sleep）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls = 0

    def wait(self, timeout: float | None = None) -> bool:
        """第一轮返回 False（继续循环），其后返回 True（退出）。

        Args:
            timeout: 等待上限（忽略）。

        Returns:
            bool: 是否已置位。
        """
        del timeout
        self.calls += 1
        return self.calls > 1


class _LeaseCase(UnitCase):
    """公共前置：独立 fakeredis 承载 + 用例登记（结束统一释放）。"""

    async def setup_layer(self) -> None:
        """建客户端与登记表（固定 dev 口径，避免 CI `BMS_ENV=test` 改写键前缀）。

        取号会经 `BaseWorkerIdRegistry._apply` 重设进程级雪花生成器 WorkerId；用例结束后由
        `monkeypatch` 自动恢复快照值，避免同一 xdist worker 后续用例沿用被改写的号段。
        """
        await super().setup_layer()
        from bms_core.core.id import id_generator

        self.monkeypatch.setattr(id_generator, "_worker_id", id_generator._worker_id)  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("BMS_ENV", "dev")
        self.redis = FakeSharedRedisClient(key_prefix="bms-test").sync_client()
        self._registries: ConcurrentStableList[RedisWorkerIdRegistry] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """释放全部租约（幂等），不留后台心跳线程。"""
        for registry in self._registries:
            registry.release()
        await super().cleanup_layer()

    def build(self, **overrides: Any) -> RedisWorkerIdRegistry:
        """构造注册实现（注册到清理表）。

        Args:
            **overrides: 构造参数覆盖（`settings` / `client` / `random_start` / `clock`）。

        Returns:
            RedisWorkerIdRegistry: 注册实现。
        """
        options: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {"client": self.redis, "random_start": lambda: 1}
        )
        options.update(overrides)
        registry = RedisWorkerIdRegistry(**dict(options))
        self._registries.append(registry)
        return registry


class TestAcquire(_LeaseCase):
    """取号：探测命中、配置优先、幂等与降级。"""

    async def test_probe_registers_free_id(self) -> None:
        """探测首个空闲号（起点 1）并写入令牌，来源标 `registry`。"""
        registry = self.build(settings=_settings())

        registry.acquire()

        assert registry.worker_id == 1
        assert registry.source == SOURCE_REGISTRY
        assert registry.key_name == f"{_PREFIX}1"
        assert self.redis.get(f"{_PREFIX}1")

    async def test_acquire_is_idempotent(self) -> None:
        """已取号直接返回（不重复占号、不换键）。"""
        registry = self.build(settings=_settings())
        registry.acquire()
        key = registry.key_name

        registry.acquire()

        assert registry.key_name == key

    async def test_configured_id_takes_precedence(self) -> None:
        """配置值优先占号，来源标 `config`。"""
        registry = self.build(settings=_settings(configured=7))

        registry.acquire()

        assert registry.worker_id == 7
        assert registry.source == SOURCE_CONFIG
        assert registry.key_name == f"{_PREFIX}7"

    async def test_configured_id_taken_falls_back_to_probe(self) -> None:
        """配置值已被占用时改探测（不抢占他人租约）。"""
        self.redis.set(f"{_PREFIX}7", "other", ex=30)
        registry = self.build(settings=_settings(configured=7))

        registry.acquire()

        assert registry.worker_id != 7
        assert registry.source == SOURCE_REGISTRY

    async def test_probe_exhausted_degrades_to_configured(self) -> None:
        """探测用尽即降级：回落配置值并标 `fallback`，不抛错。"""
        self.redis.set(f"{_PREFIX}1", "other", ex=30)
        self.redis.set(f"{_PREFIX}5", "other", ex=30)
        registry = self.build(settings=_settings(configured=5, probe_limit=1))

        registry.acquire()

        assert registry.source == SOURCE_FALLBACK
        assert registry.worker_id == 5
        assert registry.key_name is None

    async def test_redis_failure_degrades(self) -> None:
        """Redis 不可用即降级（`redis_unavailable`），不阻断启动。"""
        registry = self.build(settings=_settings(configured=3), client=_BrokenRedis())

        registry.acquire()

        assert registry.source == SOURCE_FALLBACK
        assert registry.worker_id == 3

    async def test_default_start_in_pool(self) -> None:
        """缺省探测起点落在号池区间内（0 是未注册哨兵，不参与）。"""
        registry = self.build(settings=_settings(), random_start=None)

        assert 1 <= registry._default_start() <= 2**40 - 1  # pyright: ignore[reportPrivateUsage]


class TestHeartbeat(_LeaseCase):
    """心跳：续租、失败计数、重新占号与循环。"""

    async def test_renew_keeps_lease(self) -> None:
        """令牌一致即续期，失败计数清零。"""
        registry = self.build(settings=_settings())
        registry.acquire()

        registry.heartbeat_once()

        assert registry._failed_since is None  # pyright: ignore[reportPrivateUsage]
        assert registry.source == SOURCE_REGISTRY

    async def test_without_lease_is_noop(self) -> None:
        """未持有租约时心跳直接返回（装配期未取号也不会报错）。"""
        registry = self.build(settings=_settings())

        registry.heartbeat_once()

        assert registry.source == SOURCE_NONE

    async def test_lease_lost_starts_failure_window(self) -> None:
        """令牌被他人接手（续期失败）即记一次失败，未达阈值不换号。"""
        registry = self.build(settings=_settings())
        registry.acquire()
        key = registry.key_name
        assert key is not None
        self.redis.set(key, "other", ex=30)

        registry.heartbeat_once()

        assert registry.worker_id == 1
        assert registry._failed_since is not None  # pyright: ignore[reportPrivateUsage]

    async def test_redis_failure_counts_as_failure(self) -> None:
        """心跳期间 Redis 不可用同样计失败（不抛错）。"""
        registry = self.build(settings=_settings())
        registry.acquire()
        registry._client_override = _BrokenRedis()  # pyright: ignore[reportPrivateUsage]

        registry.heartbeat_once()

        assert registry._failed_since is not None  # pyright: ignore[reportPrivateUsage]

    async def test_failure_reaching_threshold_reallocates(self) -> None:
        """失败累计达 TTL/3 即重新占号（新号必未用过）。"""
        now = 1000.0
        registry = self.build(settings=_settings(ttl=30), clock=lambda: now)
        registry.acquire()
        key = registry.key_name
        assert key is not None
        self.redis.set(key, "other", ex=30)

        registry.heartbeat_once()
        now += 5.0
        registry.heartbeat_once()
        assert registry.worker_id == 1

        now += 10.0
        registry.heartbeat_once()

        assert registry.worker_id == 2
        assert registry.source == SOURCE_REGISTRY
        assert registry._failed_since is None  # pyright: ignore[reportPrivateUsage]

    async def test_reallocate_failure_keeps_old_id(self) -> None:
        """重新占号时 Redis 不可用则保留原号，下轮再试。"""
        now = 1000.0
        registry = self.build(settings=_settings(ttl=6, heartbeat=2), clock=lambda: now)
        registry.acquire()
        registry._client_override = _BrokenRedis()  # pyright: ignore[reportPrivateUsage]

        registry.heartbeat_once()
        now += 5.0
        registry.heartbeat_once()

        assert registry.worker_id == 1

    async def test_reallocate_exhausted_keeps_old_id(self) -> None:
        """重新占号时号池用尽同样保留原号。"""
        now = 1000.0
        registry = self.build(settings=_settings(ttl=6, probe_limit=1, heartbeat=2), clock=lambda: now)
        registry.acquire()
        key = registry.key_name
        assert key is not None
        self.redis.set(key, "other", ex=30)

        registry.heartbeat_once()
        now += 5.0
        registry.heartbeat_once()

        assert registry.worker_id == 1

    async def test_loop_runs_until_stopped(self) -> None:
        """心跳循环按间隔跑一轮，停止事件置位即退出。"""
        registry = self.build(settings=_settings())
        registry.acquire()

        once = _OnceEvent()
        registry._stop = once  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
        registry._heartbeat_loop()  # pyright: ignore[reportPrivateUsage]
        registry._thread = None  # pyright: ignore[reportPrivateUsage]

        assert once.calls == 2


class TestRelease(_LeaseCase):
    """释放：令牌一致才删、无租约无副作用、异常只告警。"""

    async def test_release_deletes_only_own_lease(self) -> None:
        """释放删除自己持有的键并清空来源。"""
        registry = self.build(settings=_settings())
        registry.acquire()
        key = registry.key_name
        assert key is not None

        registry.release()

        assert self.redis.get(key) is None
        assert (registry.source, registry.worker_id, registry.key_name) == (SOURCE_NONE, 1, None)

    async def test_release_without_lease_is_noop(self) -> None:
        """未持有租约时释放无副作用（幂等）。"""
        registry = self.build(settings=_settings())

        registry.release()

        assert registry.source == SOURCE_NONE

    async def test_release_failure_only_warns(self) -> None:
        """释放时 Redis 不可用只告警（TTL 会兜底回收）。"""
        registry = self.build(settings=_settings())
        registry.acquire()
        registry._client_override = _BrokenRedis()  # pyright: ignore[reportPrivateUsage]

        registry.release()

        assert registry.source == SOURCE_NONE

    async def test_stop_heartbeat_is_idempotent(self) -> None:
        """无心跳线程时停止操作不报错。"""
        registry = self.build(settings=_settings())

        registry._stop_heartbeat()  # pyright: ignore[reportPrivateUsage]

        assert registry._thread is None  # pyright: ignore[reportPrivateUsage]

    async def test_probe_exhausted_sentinel(self) -> None:
        """就绪哨兵为 -1（与号池最小值 1 不重叠，便于区分「用尽」与「取到号」）。"""
        assert PROBE_EXHAUSTED == -1
