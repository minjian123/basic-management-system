"""缓存读穿三防公共辅助（01_01）：空值负缓存 / 同键互斥回源 / TTL 抖动 + 指标日志。

- 三态语义：命中（`hit`）/ 确认不存在（空值标记＋短 TTL，`empty_hit` / `missing`）/ 未命中回源
  （`loaded`）；互斥等待超时返回 `lock_skip`，总开关关闭时返回 `bypass`。
- 载荷信封：内置 dict `{"v": version, "value": value, "missing": bool}`（与 `[config]` 同构，JSON 可往返）；
  `missing=True` 表达确认不存在，`value=""` 与缺失严格区分；`version=0` 不校验版本。
- 互斥锁：复用 `CacheRegion.aacquire_refill_lock` / `arelease_refill_lock`（Redis Region 委托既有
  `asetnx` / `arelease_lock` 的统一客户端 SETNX + Lua 安全释放；内存 / 无 Redis 由 Region 默认进程内
  令牌表兜底）；获锁后二次检查缓存，同键并发回源仅一次。
- TTL 抖动：辅助按 `[cache_guard].jitter_ratio` 对正 / 负写入统一叠加，经 `CacheRegion.aset_exact`
  原样写入（避免 Redis Region 既有 `set/aset` 固定抖动再叠加一次）。
- 降级：loader 异常不写缓存、释放锁、记 `error` 指标与脱敏 warning 后原样上抛；缓存 / 锁层异常
  （自定义 Region 抛出）记 warning 并降级继续，不阻断业务；不伪造命中 / 空值。
- 观测：可选注入 `BaseMetrics`，记录 `bms_cache_readthrough_total`（`domain` / `result`）与
  `bms_cache_readthrough_load_seconds`（`domain`）；日志仅事件名 / 域 / phase / 异常类名，不含 key 与值。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from random import randint
from time import monotonic
from typing import cast
from uuid import uuid4

from bms_core.cache.base import CacheRegion
from bms_core.core.config import Settings
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.metrics.base import BaseMetrics

__all__ = [
    "CACHE_READTHROUGH_COUNTER",
    "CACHE_READTHROUGH_LOAD_DURATION",
    "PAYLOAD_MISSING",
    "PAYLOAD_VALUE",
    "PAYLOAD_VERSION",
    "CacheGuardOptions",
    "CacheReadResult",
    "CacheReadState",
    "CacheReadThrough",
]

_LOGGER = get_logger("bms")

CACHE_READTHROUGH_COUNTER = "bms_cache_readthrough_total"
"""读穿结果计数指标名（counter；标签 `domain` / `result`）。"""

CACHE_READTHROUGH_LOAD_DURATION = "bms_cache_readthrough_load_seconds"
"""回源耗时直方图指标名（histogram；标签 `domain`）。"""

PAYLOAD_VERSION = "v"
"""载荷版本字段名。"""

PAYLOAD_VALUE = "value"
"""载荷值字段名。"""

PAYLOAD_MISSING = "missing"
"""载荷「确认不存在」标记字段名。"""

RESULT_ERROR = "error"
"""异常结果标签值（回源异常 / 保护层异常）。"""


class CacheReadState(StrEnum):
    """读穿结果状态（六态）。"""

    HIT = "hit"
    """正值缓存命中。"""

    EMPTY_HIT = "empty_hit"
    """空值（负缓存）命中。"""

    LOADED = "loaded"
    """未命中后回源成功并已写缓存（写失败仍返回 loaded）。"""

    MISSING = "missing"
    """回源确认不存在（开关开启时已写负缓存）。"""

    LOCK_SKIP = "lock_skip"
    """未获互斥锁且等待二次读仍无缓存，未调用 loader。"""

    BYPASS = "bypass"
    """总开关关闭旁路回源（不读不写缓存、不取锁）。"""


@dataclass(frozen=True)
class CacheReadResult(BaseValueObject):
    """读穿结果值对象。"""

    state: CacheReadState
    """结果状态。"""

    value: object | None = None
    """命中 / 回源值；`missing` / `empty_hit` / `lock_skip` 为 None。"""


@dataclass(frozen=True)
class CacheGuardOptions(BaseValueObject):
    """读穿三防运行参数（缺省值与 `CacheGuardSettings` 一致）。"""

    enabled: bool = True
    """总开关（false = 整体旁路）。"""

    empty_cache_enabled: bool = True
    """空值负缓存开关。"""

    lock_enabled: bool = True
    """回源互斥锁开关。"""

    jitter_enabled: bool = True
    """TTL 抖动开关。"""

    empty_ttl_seconds: int = 30
    """空值负缓存 TTL（秒；防穿透）。"""

    lock_ttl_seconds: int = 5
    """回源互斥锁 TTL（秒；防击穿）。"""

    lock_wait_seconds: float = 0.05
    """未获锁时等待后二次重读缓存的时长（秒）。"""

    jitter_ratio: float = 0.1
    """TTL 抖动比例（0~1，防雪崩）。"""

    @classmethod
    def from_settings(cls, settings: Settings) -> CacheGuardOptions:
        """按应用配置构造（`[cache_guard]` 节）。

        Args:
            settings: 应用配置。

        Returns:
            CacheGuardOptions: 读穿三防运行参数。
        """
        configured = settings.cache_guard
        return cls(
            enabled=configured.enabled,
            empty_cache_enabled=configured.empty_cache_enabled,
            lock_enabled=configured.lock_enabled,
            jitter_enabled=configured.jitter_enabled,
            empty_ttl_seconds=configured.empty_ttl_seconds,
            lock_ttl_seconds=configured.lock_ttl_seconds,
            lock_wait_seconds=configured.lock_wait_seconds,
            jitter_ratio=configured.jitter_ratio,
        )


@dataclass(frozen=True)
class _CachedEnvelope(BaseValueObject):
    """解码后的缓存信封（内部结构）。"""

    version: int
    value: object | None
    missing: bool


def _encode_payload(*, value: object | None, missing: bool, version: int) -> object:
    """构造读穿缓存信封（内置 dict，保证 JSON 可往返）。

    Args:
        value: 缓存值（`missing=True` 时为 None）。
        missing: 是否「确认不存在」。
        version: 写入时版本号（0 = 不校验）。

    Returns:
        object: 信封载荷。
    """
    return dict({PAYLOAD_VERSION: version, PAYLOAD_VALUE: value, PAYLOAD_MISSING: missing})


def _decode_payload(raw: object, *, version: int) -> _CachedEnvelope | None:
    """解析读穿缓存信封（脏载荷 / 版本不符按未命中）。

    Args:
        raw: 缓存原始值。
        version: 期望版本号（0 = 不校验）。

    Returns:
        _CachedEnvelope | None: 解析结果；未命中返回 None。
    """
    if not isinstance(raw, Mapping):
        return None
    data = cast("Mapping[str, object]", raw)
    stored_version = data.get(PAYLOAD_VERSION)
    missing = data.get(PAYLOAD_MISSING)
    if not isinstance(stored_version, int) or isinstance(stored_version, bool):
        return None
    if not isinstance(missing, bool):
        return None
    if version > 0 and stored_version != version:
        return None
    if missing:
        return _CachedEnvelope(version=stored_version, value=None, missing=True)
    if PAYLOAD_VALUE not in data:
        return None
    value = data.get(PAYLOAD_VALUE)
    if value is None:
        return None
    return _CachedEnvelope(version=stored_version, value=value, missing=False)


class CacheReadThrough(BaseFrameworkObject):
    """统一读穿三防辅助：命中 / 确认不存在 / 回源三态 + 互斥锁 + TTL 抖动 + 指标日志。"""

    def __init__(
        self,
        *,
        cache: CacheRegion,
        options: CacheGuardOptions | None = None,
        metrics: BaseMetrics | None = None,
        domain: str | None = None,
    ) -> None:
        """初始化。

        Args:
            cache: 缓存 Region（读写与互斥锁原语来源）。
            options: 三防运行参数；缺省取内置默认值（与 `[cache_guard]` 缺省一致）。
            metrics: 可选指标器；None 时跳过指标记录。
            domain: 指标与日志域名覆盖；缺省取 `cache.domain`（接入域注入各自域简称）。
        """
        self._cache = cache
        self._options = options if options is not None else CacheGuardOptions()
        self._metrics = metrics
        self._domain = domain if domain is not None else cache.domain

    @property
    def cache(self) -> CacheRegion:
        """缓存 Region（供测试与登记核对）。

        Returns:
            CacheRegion: 缓存 Region 实例。
        """
        return self._cache

    @property
    def domain(self) -> str:
        """指标与日志域名（缺省为 `cache.domain`，可由构造参数覆盖）。

        Returns:
            str: 业务域简称。
        """
        return self._domain

    @property
    def options(self) -> CacheGuardOptions:
        """三防运行参数。

        Returns:
            CacheGuardOptions: 参数值对象。
        """
        return self._options

    @property
    def metrics(self) -> BaseMetrics | None:
        """可选指标器。

        Returns:
            BaseMetrics | None: 指标器；未注入为 None。
        """
        return self._metrics

    async def fetch(
        self,
        *,
        key: str,
        lock_key: str,
        loader: Callable[[], Awaitable[object | None]],
        ttl: int,
        empty_ttl: int | None = None,
        version: int = 0,
    ) -> CacheReadResult:
        """读穿取值（缓存优先，未命中按互斥回源）。

        Args:
            key: 值缓存 key（完整 key，调用方按域 key 规范构造）。
            lock_key: 同域互斥锁 key（完整 key，约定 `build_key("lock:{业务键}")`）。
            loader: 异步回源函数；返回 None 表示确认不存在，抛异常表示回源失败。
            ttl: 正值缓存 TTL（秒）。
            empty_ttl: 缺失负缓存 TTL（秒）；None 取 `options.empty_ttl_seconds`。
            version: 版本号（0 = 不校验）；写入信封并在读取时比对。

        Returns:
            CacheReadResult: 状态与值；loader 异常向上抛出。
        """
        if not self._options.enabled:
            value = await self._invoke_loader(loader)
            await self._record_counter(CacheReadState.BYPASS.value)
            return CacheReadResult(state=CacheReadState.BYPASS, value=value)

        missing_ttl = self._options.empty_ttl_seconds if empty_ttl is None else empty_ttl
        cached = await self._read_cached(key, version)
        if cached is not None:
            return await self._hit_result(cached)

        if not self._options.lock_enabled:
            cached = await self._read_cached(key, version)
            if cached is not None:
                return await self._hit_result(cached)
            return await self._load_and_store(
                key=key,
                loader=loader,
                ttl=ttl,
                empty_ttl=missing_ttl,
                version=version,
            )

        token = uuid4().hex
        acquired = await self._acquire_lock(lock_key, token)
        if not acquired:
            if self._options.lock_wait_seconds > 0:
                await asyncio.sleep(self._options.lock_wait_seconds)
            cached = await self._read_cached(key, version)
            if cached is not None:
                return await self._hit_result(cached)
            await self._record_counter(CacheReadState.LOCK_SKIP.value)
            return CacheReadResult(state=CacheReadState.LOCK_SKIP, value=None)

        try:
            cached = await self._read_cached(key, version)
            if cached is not None:
                return await self._hit_result(cached)
            return await self._load_and_store(
                key=key,
                loader=loader,
                ttl=ttl,
                empty_ttl=missing_ttl,
                version=version,
            )
        finally:
            await self._release_lock(lock_key, token)

    async def _hit_result(self, envelope: _CachedEnvelope) -> CacheReadResult:
        """把命中的信封转为结果并记指标。

        Args:
            envelope: 解码后的缓存信封。

        Returns:
            CacheReadResult: 命中 / 空值命中结果。
        """
        if envelope.missing:
            await self._record_counter(CacheReadState.EMPTY_HIT.value)
            return CacheReadResult(state=CacheReadState.EMPTY_HIT, value=None)
        await self._record_counter(CacheReadState.HIT.value)
        return CacheReadResult(state=CacheReadState.HIT, value=envelope.value)

    async def _load_and_store(
        self,
        *,
        key: str,
        loader: Callable[[], Awaitable[object | None]],
        ttl: int,
        empty_ttl: int,
        version: int,
    ) -> CacheReadResult:
        """调用 loader 并按结果写缓存（确认不存在走短 TTL 空值标记）。

        Args:
            key: 值缓存 key。
            loader: 异步回源函数。
            ttl: 正值缓存 TTL（秒）。
            empty_ttl: 缺失负缓存 TTL（秒）。
            version: 版本号（0 = 不校验）。

        Returns:
            CacheReadResult: 回源成功 / 确认不存在结果；loader 异常向上抛出。
        """
        loaded = await self._invoke_loader(loader)
        if loaded is None:
            if self._options.empty_cache_enabled:
                await self._write_cached(
                    key,
                    _encode_payload(value=None, missing=True, version=version),
                    empty_ttl,
                )
            await self._record_counter(CacheReadState.MISSING.value)
            return CacheReadResult(state=CacheReadState.MISSING, value=None)
        await self._write_cached(
            key,
            _encode_payload(value=loaded, missing=False, version=version),
            ttl,
        )
        await self._record_counter(CacheReadState.LOADED.value)
        return CacheReadResult(state=CacheReadState.LOADED, value=loaded)

    async def _invoke_loader(self, loader: Callable[[], Awaitable[object | None]]) -> object | None:
        """调用回源函数并记录耗时（异常记 error 后上抛）。

        Args:
            loader: 异步回源函数。

        Returns:
            object | None: 回源结果。
        """
        started = monotonic()
        try:
            loaded = await loader()
        except Exception as exc:
            self._log_error(phase="load", exc=exc)
            await self._record_counter(RESULT_ERROR)
            raise
        await self._record_load_duration(max(0.0, monotonic() - started))
        return loaded

    async def _read_cached(self, key: str, version: int) -> _CachedEnvelope | None:
        """读缓存并解码（缓存层异常降级为未命中）。

        Args:
            key: 值缓存 key。
            version: 版本号（0 = 不校验）。

        Returns:
            _CachedEnvelope | None: 命中信封；未命中 / 异常返回 None。
        """
        try:
            raw = await self._cache.aget(key)
        except Exception as exc:
            self._log_error(phase="cache_read", exc=exc)
            await self._record_counter(RESULT_ERROR)
            return None
        return _decode_payload(raw, version=version)

    async def _write_cached(self, key: str, payload: object, base_ttl: int) -> None:
        """按抖动后 TTL 精确写缓存（写失败不阻断业务，记 warning / error）。

        Args:
            key: 值缓存 key。
            payload: 信封载荷。
            base_ttl: 基础 TTL（秒）。
        """
        try:
            await self._cache.aset_exact(key, payload, self._jittered_ttl(base_ttl))
        except Exception as exc:
            self._log_error(phase="cache_write", exc=exc)
            await self._record_counter(RESULT_ERROR)

    async def _acquire_lock(self, lock_key: str, token: str) -> bool:
        """获取回源互斥锁（异常按放行降级，记 warning / error）。

        Args:
            lock_key: 锁 key。
            token: 持有者令牌。

        Returns:
            bool: 获锁为 True；异常降级也返回 True（放行回源）。
        """
        try:
            return await self._cache.aacquire_refill_lock(lock_key, token, self._options.lock_ttl_seconds)
        except Exception as exc:
            self._log_error(phase="lock_acquire", exc=exc)
            await self._record_counter(RESULT_ERROR)
            return True

    async def _release_lock(self, lock_key: str, token: str) -> None:
        """释放回源互斥锁（异常只告警，不覆盖业务结果 / 异常）。

        Args:
            lock_key: 锁 key。
            token: 持有者令牌。
        """
        try:
            await self._cache.arelease_refill_lock(lock_key, token)
        except Exception as exc:
            self._log_error(phase="lock_release", exc=exc)
            await self._record_counter(RESULT_ERROR)

    def _jittered_ttl(self, base: int) -> int:
        """计算叠加随机抖动后的 TTL（关闭 / 比例 0 / 非正 TTL 原样返回）。

        Args:
            base: 基础 TTL（秒）。

        Returns:
            int: 抖动后 TTL（秒）。
        """
        if base <= 0 or not self._options.jitter_enabled or self._options.jitter_ratio <= 0:
            return base
        span = int(base * self._options.jitter_ratio)
        if span <= 0:
            return base
        return base + randint(0, span)

    async def _record_counter(self, result: str) -> None:
        """记录读穿结果计数（指标异常吞掉并 warning，不阻断业务）。

        Args:
            result: 结果标签值（命中 / 空值 / 回源 / 跳过 / 异常 / 旁路）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        try:
            await metrics.counter(
                CACHE_READTHROUGH_COUNTER,
                labels={"domain": self._domain, "result": result},
            )
        except Exception as exc:
            self._log_metrics_failure(exc)

    async def _record_load_duration(self, seconds: float) -> None:
        """记录回源耗时直方图（指标异常吞掉并 warning，不阻断业务）。

        Args:
            seconds: 回源耗时（秒）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        try:
            await metrics.histogram(
                CACHE_READTHROUGH_LOAD_DURATION,
                value=seconds,
                labels={"domain": self._domain},
            )
        except Exception as exc:
            self._log_metrics_failure(exc)

    def _log_error(self, *, phase: str, exc: BaseException) -> None:
        """记录脱敏异常日志（仅事件 / 域 / 阶段 / 异常类名，不含 key 与值）。

        Args:
            phase: 阶段（cache_read / cache_write / lock_acquire / lock_release / load）。
            exc: 原始异常。
        """
        _LOGGER.warning(
            "cache_readthrough_error",
            domain=self._domain,
            phase=phase,
            error_type=type(exc).__name__,
        )

    def _log_metrics_failure(self, exc: BaseException) -> None:
        """记录指标记录失败警告。

        Args:
            exc: 原始异常。
        """
        _LOGGER.warning(
            "cache_readthrough_metrics_failed",
            domain=self._domain,
            error_type=type(exc).__name__,
        )
