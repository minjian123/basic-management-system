"""缓存读穿三防基座与指标（Kiwi 3659）：辅助行为 / 配置 / 并发 / 降级 / 指标 / 日志。

为什么钉住：读穿辅助是后续缓存域接入的统一三防入口，错一处不会立即报错只会表现为
「空值与空串混淆」「并发首次未命中多打主库」「Redis 不可用时业务被拖死」或「故障被当成确认不存在缓存下来」，
因此把三态、锁等待跳过、二次检查、抖动边界、失败分支与日志脱敏都按可复现口径固定。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportArgumentType=false

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, cast

import fakeredis
import fakeredis.aioredis
import pytest
from pydantic import ValidationError
from redis.exceptions import RedisError

import bms_core.cache.base as base_module
import bms_core.cache.readthrough as readthrough_module
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.null import NullCacheRegion
from bms_core.cache.readthrough import (
    CACHE_READTHROUGH_COUNTER,
    CACHE_READTHROUGH_LOAD_DURATION,
    CacheGuardOptions,
    CacheReadResult,
    CacheReadState,
    CacheReadThrough,
)
from bms_core.cache.redis import RedisCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import CacheGuardSettings, Settings
from bms_core.metrics.base import METRIC_NAMES, BaseMetrics, MetricLabels
from bms_core.metrics.prometheus import METRIC_DOCS, PrometheusMetrics
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3659)


class _RecordingLogger:
    """记录型日志门面替身（只收集 warning 事件与字段）。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning。"""
        self.events.add((event, ConcurrentStableDict(fields)))

    def matching(self, event: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """取指定事件的字段清单。"""
        return ConcurrentStableList(fields for name, fields in self.events if name == event)

    def all_text(self) -> str:
        """拼出全部事件名与字段文本（脱敏断言用）。"""
        pieces: ConcurrentStableList[str] = ConcurrentStableList()
        for name, fields in self.events:
            pieces.add(name)
            for key, value in fields.items():
                pieces.add(f"{key}={value}")
        return " ".join(pieces)


class _RecordingMetrics(BaseMetrics):
    """记录型指标替身（计数 / 直方图均留存标签与值）。"""

    plugin_name = "recording_readthrough"
    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        self.counters.add((name, value, labels))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值（本域未使用）。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录直方图。"""
        self.histograms.add((name, value, labels))

    def results(self, name: str = CACHE_READTHROUGH_COUNTER) -> ConcurrentStableList[str]:
        """取某计数指标的结果标签序列。"""
        results: ConcurrentStableList[str] = ConcurrentStableList()
        for recorded, _value, labels in self.counters:
            if recorded == name and labels is not None:
                results.add(str(labels.get("result", "")))
        return results


class _BoomMetrics(BaseMetrics):
    """三入口全部抛异常的指标替身。"""

    plugin_name = "boom_readthrough"
    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")


class _Clock:
    """可控时钟（替换模块级 `monotonic`）。"""

    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        """取当前时刻。"""
        return self.now


class _InitializingGuard:
    """模拟进程内锁表并发初始化窗口：进入持锁段时置入既有锁表。"""

    def __init__(self, region: MemoryCacheRegion) -> None:
        self._region = region

    def __enter__(self) -> None:
        self._region._process_lock_table = ConcurrentStableDict({"pre": ("holder", 1e18)})  # pyright: ignore[reportAttributeAccessIssue]

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return False


class _RecordingCache(MemoryCacheRegion):
    """记录每次精确写入（key / 载荷 / TTL）的内存区域。"""

    def __init__(self, *, domain: str = "dict") -> None:
        super().__init__(domain=domain)
        self.writes: ConcurrentStableList[tuple[str, object, int]] = ConcurrentStableList()

    async def aset_exact(self, key: str, value: object, ttl: int) -> None:
        """记录写入后再按默认实现写内存。"""
        self.writes.add((key, value, ttl))
        await super().aset_exact(key, value, ttl)


class _MissFirstCache(MemoryCacheRegion):
    """首次读恒未命中、之后走真实内存的区域（验证获锁 / 不开锁时二次检查）。"""

    def __init__(self, *, domain: str = "dict") -> None:
        super().__init__(domain=domain)
        self.reads = 0

    async def aget(self, key: str) -> object | None:
        """第一次读返回 None，其余委托内存区。"""
        self.reads += 1
        if self.reads == 1:
            return None
        return await super().aget(key)


class _SignalCache(MemoryCacheRegion):
    """在锁竞争失败时置位事件（确定性控制并发回源时序，无需测试睡眠）。"""

    def __init__(self, missed: asyncio.Event) -> None:
        super().__init__(domain="dict")
        self.missed = missed

    async def aacquire_refill_lock(self, key: str, token: str, ttl: int) -> bool:
        """登记锁获取结果；未获锁时置位等待方可继续断言。"""
        acquired = await super().aacquire_refill_lock(key, token, ttl)
        if not acquired:
            self.missed.set()
        return acquired


class _FlakyCache(MemoryCacheRegion):
    """按开关在指定阶段抛异常的缓存区域（模拟自定义 Region 异常）。"""

    def __init__(self, *, fail: str, domain: str = "dict") -> None:
        super().__init__(domain=domain)
        self.fail = fail

    async def aget(self, key: str) -> object | None:
        """读阶段抛错。"""
        if self.fail == "read":
            raise RuntimeError("secret-read-detail")
        return await super().aget(key)

    async def aset_exact(self, key: str, value: object, ttl: int) -> None:
        """写阶段抛错。"""
        if self.fail == "write":
            raise RuntimeError("secret-value-18800001234")
        await super().aset_exact(key, value, ttl)

    async def aacquire_refill_lock(self, key: str, token: str, ttl: int) -> bool:
        """取锁阶段抛错。"""
        if self.fail == "lock":
            raise RuntimeError("secret-lock-detail")
        return await super().aacquire_refill_lock(key, token, ttl)

    async def arelease_refill_lock(self, key: str, token: str) -> bool:
        """释放锁阶段抛错。"""
        if self.fail == "release":
            raise RuntimeError("secret-release-detail")
        return await super().arelease_refill_lock(key, token)


class _BrokenAsyncRedis:
    """异步客户端：全部命令抛 `RedisError`（模拟 Redis 不可用）。"""

    async def get(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def set(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def incr(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")

    async def eval(self, *args: object, **kwargs: object) -> object:
        """恒抛错。"""
        del args, kwargs
        raise RedisError("redis down")


def _loader_returning(
    value: object | None, counter: ConcurrentStableList[int] | None = None
) -> Callable[[], Awaitable[object | None]]:
    """构造记录次数的回源函数。"""

    async def _load() -> object | None:
        if counter is not None:
            counter.add(1)
        return value

    return _load


class TestConfig(UnitCase):
    """配置默认值、映射与非法值校验。"""

    def test_defaults_and_from_settings(self) -> None:
        """[cache_guard] 缺省值与 CacheGuardOptions 对齐，from_settings 映射一致。"""
        settings = CacheGuardSettings()
        assert (
            settings.enabled,
            settings.empty_cache_enabled,
            settings.lock_enabled,
            settings.jitter_enabled,
        ) == (True, True, True, True)
        assert (settings.empty_ttl_seconds, settings.lock_ttl_seconds, settings.lock_wait_seconds) == (30, 5, 0.05)
        assert settings.jitter_ratio == 0.1

        options = CacheGuardOptions.from_settings(Settings())
        assert options == CacheGuardOptions()
        assert options.empty_ttl_seconds == 30

        custom = CacheGuardSettings(
            enabled=False,
            empty_cache_enabled=False,
            lock_enabled=False,
            jitter_enabled=False,
            empty_ttl_seconds=1,
            lock_ttl_seconds=1,
            lock_wait_seconds=0.0,
            jitter_ratio=1.0,
        )
        assert (custom.enabled, custom.empty_cache_enabled, custom.lock_enabled, custom.jitter_enabled) == (
            False,
            False,
            False,
            False,
        )

    def test_invalid_bounds_rejected(self) -> None:
        """越界 / 非法值在配置校验阶段拒绝。"""
        with pytest.raises(ValidationError):
            CacheGuardSettings(empty_ttl_seconds=0)
        with pytest.raises(ValidationError):
            CacheGuardSettings(lock_ttl_seconds=0)
        with pytest.raises(ValidationError):
            CacheGuardSettings(lock_wait_seconds=-0.01)
        with pytest.raises(ValidationError):
            CacheGuardSettings(jitter_ratio=-0.01)
        with pytest.raises(ValidationError):
            CacheGuardSettings(jitter_ratio=1.01)


class TestBasicStates(UnitCase):
    """命中 / 空值 / 回源三态与版本、空串、脏载荷。"""

    async def test_hit_empty_and_empty_string_round_trip(self) -> None:
        """正值、空串与确认不存在严格区分；空值与正值 TTL 各自生效。"""
        cache = _RecordingCache()
        options = CacheGuardOptions(jitter_enabled=False, empty_ttl_seconds=15)
        helper = CacheReadThrough(cache=cache, options=options)
        value_calls: ConcurrentStableList[int] = ConcurrentStableList()
        empty_calls: ConcurrentStableList[int] = ConcurrentStableList()

        first = await helper.fetch(
            key="k1",
            lock_key="lk1",
            loader=_loader_returning("", value_calls),
            ttl=60,
        )
        assert first == CacheReadResult(state=CacheReadState.LOADED, value="")
        second = await helper.fetch(
            key="k1",
            lock_key="lk1",
            loader=_loader_returning("changed", value_calls),
            ttl=60,
        )
        assert second == CacheReadResult(state=CacheReadState.HIT, value="")
        assert len(value_calls) == 1
        assert cache.writes[0][2] == 60

        missing = await helper.fetch(
            key="k2",
            lock_key="lk2",
            loader=_loader_returning(None, empty_calls),
            ttl=60,
        )
        assert missing == CacheReadResult(state=CacheReadState.MISSING, value=None)
        empty_hit = await helper.fetch(
            key="k2",
            lock_key="lk2",
            loader=_loader_returning("never", empty_calls),
            ttl=60,
        )
        assert empty_hit == CacheReadResult(state=CacheReadState.EMPTY_HIT, value=None)
        assert len(empty_calls) == 1
        assert cache.writes[1][2] == 15
        payload = cast("dict[str, object]", cache.writes[1][1])
        assert payload["missing"] is True
        assert payload["value"] is None

    async def test_version_mismatch_reloads_and_rewrites(self) -> None:
        """版本不一致按未命中并回源写回；版本一致命中不调用 loader。"""
        cache = MemoryCacheRegion(domain="dict")
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        current: ConcurrentStableDict[str, str] = ConcurrentStableDict({"value": "v1"})

        async def _load() -> object | None:
            calls.add(1)
            return current.get("value")

        assert (await helper.fetch(key="k", lock_key="lk", loader=_load, ttl=60, version=1)).value == "v1"
        current.set("value", "v2")
        assert (await helper.fetch(key="k", lock_key="lk", loader=_load, ttl=60, version=2)).value == "v2"
        assert (await helper.fetch(key="k", lock_key="lk", loader=_load, ttl=60, version=2)).value == "v2"
        assert len(calls) == 2

    async def test_dirty_payloads_treated_as_miss(self) -> None:
        """非映射 / 字段类型错 / 缺 value / value 为 None 的脏载荷均按未命中回源覆盖。"""
        cache = MemoryCacheRegion(domain="dict")
        helper = CacheReadThrough(cache=cache, options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0))
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        dirty_payloads: ConcurrentStableList[object] = ConcurrentStableList(
            (
                "raw-string",
                dict({"v": True, "value": "x", "missing": False}),
                dict({"v": 0, "value": "x", "missing": "yes"}),
                dict({"v": 0, "value": None, "missing": False}),
                dict({"v": 0, "missing": False}),
            )
        )
        for index, payload in enumerate(dirty_payloads):
            key = f"dirty-{index}"
            await cache.aset_exact(key, payload, 300)
            result = await helper.fetch(
                key=key, lock_key=f"lock-{index}", loader=_loader_returning("fresh", calls), ttl=60
            )
            assert result == CacheReadResult(state=CacheReadState.LOADED, value="fresh")
        assert len(calls) == len(dirty_payloads)

    async def test_empty_cache_switch_disables_negative_write(self) -> None:
        """关闭空值负缓存后不写空值标记，每次均回源。"""
        cache = MemoryCacheRegion(domain="dict")
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, empty_cache_enabled=False, lock_wait_seconds=0),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        loader = _loader_returning(None, calls)

        assert (await helper.fetch(key="k", lock_key="lk", loader=loader, ttl=60)).state == CacheReadState.MISSING
        assert cache.get("k") is None
        assert (await helper.fetch(key="k", lock_key="lk", loader=loader, ttl=60)).state == CacheReadState.MISSING
        assert len(calls) == 2

    async def test_bypass_switch_skips_cache_and_lock(self) -> None:
        """总开关关闭时直接回源、不读写缓存、不取锁，状态为 bypass。"""
        cache = _RecordingCache()
        helper = CacheReadThrough(cache=cache, options=CacheGuardOptions(enabled=False))
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        result = await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("v", calls), ttl=60)

        assert result == CacheReadResult(state=CacheReadState.BYPASS, value="v")
        assert cache.get("k") is None
        assert len(cache.writes) == 0
        assert len(calls) == 1


class TestLockingAndJitter(UnitCase):
    """互斥锁、二次检查、等待跳过与抖动边界。"""

    async def test_concurrent_same_key_loads_once(self) -> None:
        """同键并发未命中：仅获锁者回源一次，等待方二次读命中。"""
        lock_missed = asyncio.Event()
        cache = _SignalCache(lock_missed)
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0.1),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _slow_load() -> object | None:
            calls.add(1)
            entered.set()
            await release.wait()
            return "shared"

        first = asyncio.create_task(helper.fetch(key="k", lock_key="lk", loader=_slow_load, ttl=60))
        await entered.wait()
        second = asyncio.create_task(helper.fetch(key="k", lock_key="lk", loader=_slow_load, ttl=60))
        await lock_missed.wait()
        release.set()
        first_result = await first
        second_result = await second
        results = (first_result, second_result)

        assert len(calls) == 1
        assert {result.value for result in results} == {"shared"}
        assert {result.state for result in results} == {CacheReadState.LOADED, CacheReadState.HIT}

    async def test_lock_wait_timeout_returns_lock_skip(self) -> None:
        """未获锁等待后仍未命中返回 lock_skip，不调用 loader。"""
        cache = MemoryCacheRegion(domain="dict")
        assert await cache.aacquire_refill_lock("lk-timed", "holder", 5) is True
        assert await cache.aacquire_refill_lock("lk-nodelay", "holder", 5) is True
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        loader = _loader_returning("never", calls)
        timed = CacheReadThrough(cache=cache, options=CacheGuardOptions(lock_wait_seconds=0.01))
        no_delay = CacheReadThrough(cache=cache, options=CacheGuardOptions(lock_wait_seconds=0))

        first = await timed.fetch(key="k-timed", lock_key="lk-timed", loader=loader, ttl=60)
        second = await no_delay.fetch(key="k-nodelay", lock_key="lk-nodelay", loader=loader, ttl=60)

        assert first == CacheReadResult(state=CacheReadState.LOCK_SKIP, value=None)
        assert second == CacheReadResult(state=CacheReadState.LOCK_SKIP, value=None)
        assert len(calls) == 0

    async def test_post_lock_second_check_hits_without_loader(self) -> None:
        """获锁后二次检查命中直接返回并释放锁，不调用 loader。"""
        cache = _MissFirstCache()
        await cache.aset_exact(
            "k",
            dict({"v": 0, "value": "preloaded", "missing": False}),
            300,
        )
        helper = CacheReadThrough(cache=cache, options=CacheGuardOptions(jitter_enabled=False))
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        result = await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("never", calls), ttl=60)

        assert result == CacheReadResult(state=CacheReadState.HIT, value="preloaded")
        assert len(calls) == 0
        assert cache.reads == 2
        assert await cache.aacquire_refill_lock("lk", "probe", 1) is True

    async def test_lock_disabled_rechecks_cache_and_loads_on_miss(self) -> None:
        """关闭互斥锁时先二次读缓存，仍未命中则直接回源写入。"""
        cache = _MissFirstCache()
        await cache.aset_exact(
            "k",
            dict({"v": 0, "value": "preloaded", "missing": False}),
            300,
        )
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, lock_enabled=False),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        hit = await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("never", calls), ttl=60)
        assert hit == CacheReadResult(state=CacheReadState.HIT, value="preloaded")
        assert len(calls) == 0

        loaded = await helper.fetch(key="k2", lock_key="lk2", loader=_loader_returning("fresh", calls), ttl=60)
        assert loaded == CacheReadResult(state=CacheReadState.LOADED, value="fresh")
        assert len(calls) == 1
        assert cache.get("k2") is not None

    async def test_jitter_bounds_and_switches(self) -> None:
        """正 / 负写入抖动范围、关闭开关与零比例 / 非正 TTL 边界。"""
        captured: ConcurrentStableList[tuple[int, int]] = ConcurrentStableList()

        def _fake_randint(low: int, high: int) -> int:
            captured.add((low, high))
            return high

        self.monkeypatch.setattr(readthrough_module, "randint", _fake_randint)
        cache = _RecordingCache()
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(empty_ttl_seconds=40, jitter_ratio=0.1),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        await helper.fetch(key="pos", lock_key="lk-pos", loader=_loader_returning("v", calls), ttl=100)
        await helper.fetch(key="neg", lock_key="lk-neg", loader=_loader_returning(None, calls), ttl=100)
        assert cache.writes[0][2] == 110
        assert cache.writes[1][2] == 44
        assert captured[0] == (0, 10)
        assert captured[1] == (0, 4)

        frozen = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, empty_ttl_seconds=40, jitter_ratio=0.5),
        )
        await frozen.fetch(key="frozen", lock_key="lk-frozen", loader=_loader_returning("v", calls), ttl=100)
        assert cache.writes[2][2] == 100

        zero_ratio = CacheReadThrough(cache=cache, options=CacheGuardOptions(jitter_ratio=0))
        await zero_ratio.fetch(key="zero", lock_key="lk-zero", loader=_loader_returning("v", calls), ttl=100)
        assert cache.writes[3][2] == 100

        tiny_span = CacheReadThrough(cache=cache, options=CacheGuardOptions(jitter_ratio=0.1))
        await tiny_span.fetch(key="tiny", lock_key="lk-tiny", loader=_loader_returning("v", calls), ttl=5)
        assert cache.writes[4][2] == 5

        no_expiry = CacheReadThrough(cache=cache, options=CacheGuardOptions(jitter_ratio=0.5))
        await no_expiry.fetch(key="forever", lock_key="lk-forever", loader=_loader_returning("v", calls), ttl=0)
        assert cache.writes[5][2] == 0


class TestFailuresAndMetrics(UnitCase):
    """失败分支、降级、指标与日志脱敏。"""

    async def test_loader_exception_does_not_cache_and_raises(self) -> None:
        """loader 异常不写缓存、释放锁、记 error 指标 + 脱敏 warning 后原样上抛。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(readthrough_module, "_LOGGER", logger)
        cache = MemoryCacheRegion(domain="dict")
        metrics = _RecordingMetrics()
        helper = CacheReadThrough(
            cache=cache,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=metrics,
        )
        error = ValueError("loader failed raw-token-987654")

        async def _failing_load() -> object | None:
            raise error

        with pytest.raises(ValueError) as exc_info:
            await helper.fetch(key="sensitive-key-123", lock_key="lock-sensitive-key", loader=_failing_load, ttl=60)
        assert exc_info.value is error
        assert cache.get("sensitive-key-123") is None
        assert await cache.aacquire_refill_lock("lock-sensitive-key", "probe", 1) is True
        assert metrics.results() == ConcurrentStableList(("error",))
        events = logger.matching("cache_readthrough_error")
        assert len(events) == 1
        assert set(events[0]) == {"domain", "phase", "error_type"}
        assert events[0]["domain"] == "dict"
        assert events[0]["phase"] == "load"
        assert events[0]["error_type"] == "ValueError"
        text = logger.all_text()
        for secret in ("sensitive-key-123", "lock-sensitive-key", "raw-token-987654", "loader failed"):
            assert secret not in text

    async def test_bypass_loader_exception_recorded(self) -> None:
        """旁路模式下 loader 异常同样记 error 并上抛（不读不写缓存）。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(readthrough_module, "_LOGGER", logger)
        metrics = _RecordingMetrics()
        helper = CacheReadThrough(
            cache=MemoryCacheRegion(domain="dict"),
            options=CacheGuardOptions(enabled=False),
            metrics=metrics,
        )

        async def _failing_load() -> object | None:
            raise RuntimeError("bypass boom")

        with pytest.raises(RuntimeError):
            await helper.fetch(key="k", lock_key="lk", loader=_failing_load, ttl=60)
        assert metrics.results() == ConcurrentStableList(("error",))
        assert len(logger.matching("cache_readthrough_error")) == 1

    async def test_protection_failures_degrade_with_warning_and_error_metric(self) -> None:
        """自定义 Region 读 / 写 / 取锁 / 释放异常均降级继续并记 warning + error。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(readthrough_module, "_LOGGER", logger)
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        read_fail = _FlakyCache(fail="read")
        read_metrics = _RecordingMetrics()
        reader = CacheReadThrough(
            cache=read_fail,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=read_metrics,
        )
        read_result = await reader.fetch(key="k-read", lock_key="lk-read", loader=_loader_returning("v", calls), ttl=60)
        assert read_result == CacheReadResult(state=CacheReadState.LOADED, value="v")
        assert "error" in read_metrics.results()
        assert "loaded" in read_metrics.results()

        write_fail = _FlakyCache(fail="write")
        write_metrics = _RecordingMetrics()
        writer = CacheReadThrough(
            cache=write_fail,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=write_metrics,
        )
        write_result = await writer.fetch(
            key="k-write", lock_key="lk-write", loader=_loader_returning("v", calls), ttl=60
        )
        assert write_result == CacheReadResult(state=CacheReadState.LOADED, value="v")
        assert write_fail.get("k-write") is None
        assert "error" in write_metrics.results()

        lock_fail = _FlakyCache(fail="lock")
        lock_metrics = _RecordingMetrics()
        locker = CacheReadThrough(
            cache=lock_fail,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=lock_metrics,
        )
        lock_result = await locker.fetch(key="k-lock", lock_key="lk-lock", loader=_loader_returning("v", calls), ttl=60)
        assert lock_result == CacheReadResult(state=CacheReadState.LOADED, value="v")
        assert "error" in lock_metrics.results()

        release_fail = _FlakyCache(fail="release")
        release_metrics = _RecordingMetrics()
        releaser = CacheReadThrough(
            cache=release_fail,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=release_metrics,
        )
        release_result = await releaser.fetch(
            key="k-release", lock_key="lk-release", loader=_loader_returning("v", calls), ttl=60
        )
        assert release_result == CacheReadResult(state=CacheReadState.LOADED, value="v")
        assert "error" in release_metrics.results()

        phases = {str(fields.get("phase", "")) for fields in logger.matching("cache_readthrough_error")}
        assert {"cache_read", "cache_write", "lock_acquire", "lock_release"} <= phases
        text = logger.all_text()
        for secret in ("secret-read-detail", "secret-value-18800001234", "secret-lock-detail", "secret-release-detail"):
            assert secret not in text

    async def test_metrics_none_and_failing_metrics_do_not_break(self) -> None:
        """未注入指标跳过记录；指标自身抛错误只 warning，不阻断返回。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(readthrough_module, "_LOGGER", logger)
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        helper = CacheReadThrough(
            cache=MemoryCacheRegion(domain="dict"),
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=_BoomMetrics(),
        )

        result = await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("v", calls), ttl=60)

        assert result == CacheReadResult(state=CacheReadState.LOADED, value="v")
        failures = logger.matching("cache_readthrough_metrics_failed")
        assert len(failures) == 2
        assert all(set(item) == {"domain", "error_type"} for item in failures)

        no_metrics = CacheReadThrough(cache=MemoryCacheRegion(domain="dict"))
        assert no_metrics.metrics is None
        assert no_metrics.cache.domain == "dict"
        assert no_metrics.options == CacheGuardOptions()
        result2 = await no_metrics.fetch(key="k2", lock_key="lk2", loader=_loader_returning("v2", calls), ttl=60)
        assert result2.value == "v2"

    async def test_recording_metrics_and_prometheus_render(self) -> None:
        """计数 / 直方图标签口径与 Prometheus 渲染（service 注入 + 登记 HELP）。"""
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        recording = _RecordingMetrics()
        helper = CacheReadThrough(
            cache=MemoryCacheRegion(domain="dict"),
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=recording,
        )
        await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("v", calls), ttl=60)
        await helper.fetch(key="k", lock_key="lk", loader=_loader_returning("v", calls), ttl=60)
        assert recording.results() == ConcurrentStableList(("loaded", "hit"))
        assert len(recording.histograms) == 1
        histogram = recording.histograms[0]
        assert histogram[0] == CACHE_READTHROUGH_LOAD_DURATION
        assert histogram[1] >= 0
        assert histogram[2] is not None
        assert dict(histogram[2]) == {"domain": "dict"}

        prometheus = PrometheusMetrics("platform")
        prom_helper = CacheReadThrough(
            cache=MemoryCacheRegion(domain="dict"),
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            metrics=prometheus,
        )
        await prom_helper.fetch(key="k", lock_key="lk", loader=_loader_returning("v", calls), ttl=60)
        body, content_type = prometheus.render() or (b"", "")
        text = body.decode("utf-8")
        assert "text/plain" in content_type
        assert 'bms_cache_readthrough_total{domain="dict",result="loaded",service="platform"} 1.0' in text
        assert 'bms_cache_readthrough_load_seconds_count{domain="dict",service="platform"} 1.0' in text
        assert f"HELP bms_cache_readthrough_total {METRIC_DOCS['bms_cache_readthrough_total']}" in text
        assert "bms_cache_readthrough_total" in METRIC_NAMES
        assert "bms_cache_readthrough_load_seconds" in METRIC_NAMES


class TestRegionLockAndExactWrite(UnitCase):
    """Region 新增默认行动作语义（内存 / 空实现 / Redis）。"""

    async def test_memory_region_default_process_lock(self) -> None:
        """内存 Region 进程内锁：获取 / 令牌比对 / 过期 / 实例隔离。"""
        clock = _Clock()
        self.monkeypatch.setattr(base_module, "monotonic", clock)
        region = MemoryCacheRegion(domain="dict")

        assert await region.aacquire_refill_lock("lk", "token-a", 5) is True
        assert await region.aacquire_refill_lock("lk", "token-b", 5) is False
        assert await region.arelease_refill_lock("lk", "token-b") is False
        assert await region.arelease_refill_lock("lk", "token-a") is True
        assert await region.arelease_refill_lock("lk", "token-a") is False
        assert await region.aacquire_refill_lock("lk", "token-c", 0) is True

        clock.now = 106.0
        assert await region.aacquire_refill_lock("lk", "token-d", 5) is True
        assert await region.arelease_refill_lock("lk", "token-c") is False

        other = MemoryCacheRegion(domain="dict")
        assert await other.aacquire_refill_lock("lk", "token-other", 5) is True
        await region.aset_exact("plain", "value", 5)
        assert region.get("plain") == "value"

    async def test_process_lock_table_double_check_branch(self) -> None:
        """并发初始化窗口：锁内二次检查命中已有锁表，按同一令牌判定冲突。"""
        region = MemoryCacheRegion(domain="dict")
        self.monkeypatch.setattr(base_module, "_PROCESS_LOCK_GUARD", _InitializingGuard(region))

        assert await region.aacquire_refill_lock("pre", "other-token", 5) is False

    async def test_null_region_lock_and_exact_write_noop(self) -> None:
        """占位 Region 锁恒放行 / 恒 False，精确写入空操作。"""
        null = NullCacheRegion()

        assert await null.aacquire_refill_lock("lk", "token", 5) is True
        assert await null.arelease_refill_lock("lk", "token") is False
        await null.aset_exact("k", "v", 10)
        assert null.get("k") is None

    async def test_redis_region_exact_write_and_unavailable_degrade(self) -> None:
        """Redis Region 精确写不叠抖动、旧 aset 仍抖动；Redis 不可用读回源不中断业务。"""
        sync_client = fakeredis.FakeRedis(decode_responses=True)
        async_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        region = RedisCacheRegion(domain="dict", sync_client=sync_client, async_client=async_client)
        try:
            await region.aset_exact("exact", "v", 100)
            assert await async_client.ttl("exact") == 100
            assert await region.aget("exact") == "v"

            await region.aset_exact("forever", "v", 0)
            assert await async_client.ttl("forever") == -1

            await region.aset("jittered", "v", 100)
            jittered_ttl = await async_client.ttl("jittered")
            assert 100 <= jittered_ttl <= 110

            helper = CacheReadThrough(
                cache=region,
                options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
            )
            calls: ConcurrentStableList[int] = ConcurrentStableList()
            loaded = await helper.fetch(
                key=region.build_key("readthrough"),
                lock_key=region.build_key("lock:readthrough"),
                loader=_loader_returning("v", calls),
                ttl=60,
            )
            assert loaded == CacheReadResult(state=CacheReadState.LOADED, value="v")
            assert await async_client.ttl(region.build_key("readthrough")) == 60
            assert await async_client.exists(region.build_key("lock:readthrough")) == 0
            hit = await helper.fetch(
                key=region.build_key("readthrough"),
                lock_key=region.build_key("lock:readthrough"),
                loader=_loader_returning("never", calls),
                ttl=60,
            )
            assert hit == CacheReadResult(state=CacheReadState.HIT, value="v")
            assert len(calls) == 1
        finally:
            sync_client.flushall()
            await async_client.flushall()
            sync_client.close()  # pyright: ignore[reportUnusedCoroutine]
            await async_client.aclose()

    async def test_unavailable_redis_reads_miss_and_loads_without_interrupting(self) -> None:
        """Redis 不可用：读按未命中回源、写失败不阻断、锁失败放行，结果照常返回。"""
        region = RedisCacheRegion(domain="dict", async_client=cast("Any", _BrokenAsyncRedis()))
        helper = CacheReadThrough(
            cache=region,
            options=CacheGuardOptions(jitter_enabled=False, lock_wait_seconds=0),
        )
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        result = await helper.fetch(
            key=region.build_key("k"),
            lock_key=region.build_key("lock:k"),
            loader=_loader_returning("from-source", calls),
            ttl=60,
        )

        assert result == CacheReadResult(state=CacheReadState.LOADED, value="from-source")
        assert len(calls) == 1
