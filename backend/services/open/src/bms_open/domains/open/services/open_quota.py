"""开放接口服务：租户开放接口调用量配额扣减、按日惰性重置与告警。

- 防线通过后、进入业务前 `consume(open_calls, 1)`；未通过防线不扣、业务失败不释放；
- 配额服务不可用 / 响应非法由严格配额客户端抛 `ServiceUnavailableError`（10007 / 503 fail-closed）；
- 超限（82005）转 `OpenQuotaExceededError`（81110 / 429），写 `open_quota_exceeded` 日志 +
  `bms_open_quota_exceeded_total` 计数器；
- 达阈值（`limit_value > 0` 且 `used_value * 100 ≥ limit_value * threshold_percent`）写
  `open_quota_alert` 日志 + `bms_open_quota_alert_total` 计数器；无配额行不限制不告警；
- 按日惰性重置（不新增 worker）：Redis 日标记 `bms:{tenant_id}:open:quota:reset_day`（UTC 日期，
  TTL 172800 秒）+ 分布式锁 `bms:{tenant_id}:lock:open:quota:reset`；跨日首个调用经锁只执行一次
  「check(open_calls, 1) 读取用量（含 82005 `data.used`）→ release(used) 归零 → 写当日标记」；
  重置失败 fail-closed 且不写标记（下次调用重试）。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

from redis.asyncio import Redis as AsyncRedis

from bms_core.cache.base import build_cache_key
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import (
    OpenQuotaExceededError,
    RedisUnavailableError,
    ServiceUnavailableError,
    TenantQuotaExceededError,
)
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseFrameworkObject
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.metrics.base import BaseMetrics
from bms_core.redis.base import shared_async_client
from bms_core.tenant_module.quota import TenantQuotaClient

__all__ = [
    "OPEN_QUOTA_DAY_TTL",
    "OPEN_QUOTA_RESET_LOCK_TTL",
    "QUOTA_ALERT_METRIC",
    "QUOTA_EXCEEDED_METRIC",
    "QUOTA_KEY_OPEN_CALLS",
    "OpenQuotaGuard",
    "build_open_quota_day_key",
    "build_open_quota_reset_lock_key",
]

_LOGGER = get_logger("bms")

QUOTA_KEY_OPEN_CALLS = "open_calls"
"""配额维度：开放接口调用量（与租户配额 `sys_tenant_quota.quota_key` 口径一致）。"""

OPEN_QUOTA_DAY_TTL = 172800
"""日重置标记键有效期（秒，2 天，保证跨日可复核）。"""

OPEN_QUOTA_RESET_LOCK_TTL = 10
"""日重置分布式锁 TTL（秒）。"""

QUOTA_ALERT_METRIC = "bms_open_quota_alert_total"
"""配额达到告警阈值计数指标名。"""

QUOTA_EXCEEDED_METRIC = "bms_open_quota_exceeded_total"
"""配额超限拦截计数指标名。"""


def build_open_quota_day_key(*, tenant_id: str) -> str:
    """构造开放接口配额日重置标记键。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。

    Returns:
        str: `bms:{tenant_id}:open:quota:reset_day`。
    """
    return build_cache_key(tenant=tenant_id, domain="open", business_key="quota:reset_day")


def build_open_quota_reset_lock_key(*, tenant_id: str) -> str:
    """构造开放接口配额日重置分布式锁键。

    Args:
        tenant_id: 租户主键（雪花 id 十进制字符串）。

    Returns:
        str: `bms:{tenant_id}:lock:open:quota:reset`。
    """
    return build_lock_key(tenant=tenant_id, resource="open:quota:reset")


class OpenQuotaGuard(BaseFrameworkObject):
    """开放接口调用量配额守卫（按日惰性重置 + 扣减 + 超限拦截 + 阈值告警）。"""

    def __init__(
        self,
        *,
        quota: TenantQuotaClient,
        lock: BaseDistributedLock,
        metrics: BaseMetrics | None = None,
        redis: AsyncRedis | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """初始化。

        Args:
            quota: 严格模式租户配额客户端。
            lock: 跨实例分布式锁（日重置互斥）。
            metrics: 指标记录器（None 不记指标）。
            redis: 显式注入的异步客户端（None 取共享实例）。
            now: 当前时间提供者（测试注入；None 取 UTC 当前时间）。
        """
        self._quota = quota
        self._lock = lock
        self._metrics = metrics
        self._redis = redis
        self._now = now

    async def acquire(self, *, tenant_id: str, threshold_percent: int) -> None:
        """占用一次开放接口调用配额并判定告警 / 超限。

        Args:
            tenant_id: 租户主键（雪花 id 十进制字符串）。
            threshold_percent: 告警阈值百分比（1~100）。

        Raises:
            OpenQuotaExceededError: 配额已用尽（81110 / 429）。
            ServiceUnavailableError: 配额服务不可用 / 响应非法（10007 / 503）。
            RedisUnavailableError: 日重置 / 状态存储不可用（10012 / 503）。
        """
        await self._ensure_daily_reset(tenant_id=tenant_id)
        try:
            snapshot = await self._quota.consume_strict(QUOTA_KEY_OPEN_CALLS, 1)
        except TenantQuotaExceededError as exc:
            limit_value, used_value = _exceeded_values(exc)
            await self._record_exceeded(tenant_id=tenant_id, limit_value=limit_value, used_value=used_value)
            raise OpenQuotaExceededError(
                "租户开放接口调用量配额已用尽",
                data=_quota_data(limit_value=limit_value, used_value=used_value),
            ) from exc
        except ServiceUnavailableError:
            _LOGGER.warning("open_quota_unavailable", tenant_id=tenant_id, quota_key=QUOTA_KEY_OPEN_CALLS)
            raise
        if not snapshot.allowed:
            await self._record_exceeded(
                tenant_id=tenant_id,
                limit_value=snapshot.limit_value or 0,
                used_value=snapshot.used_value,
            )
            raise OpenQuotaExceededError(
                "租户开放接口调用量配额已用尽",
                data=_quota_data(limit_value=snapshot.limit_value or 0, used_value=snapshot.used_value),
            )
        limit = snapshot.limit_value
        if limit is not None and limit > 0 and snapshot.used_value * 100 >= limit * threshold_percent:
            _LOGGER.warning(
                "open_quota_alert",
                tenant_id=tenant_id,
                quota_key=QUOTA_KEY_OPEN_CALLS,
                used_value=snapshot.used_value,
                limit_value=limit,
                threshold_percent=threshold_percent,
            )
            await self._count(QUOTA_ALERT_METRIC)

    async def _record_exceeded(self, *, tenant_id: str, limit_value: int, used_value: int) -> None:
        """记录超限告警日志与计数指标。

        Args:
            tenant_id: 租户主键。
            limit_value: 限额（未知为 0）。
            used_value: 已用量（未知为 0）。
        """
        _LOGGER.warning(
            "open_quota_exceeded",
            tenant_id=tenant_id,
            quota_key=QUOTA_KEY_OPEN_CALLS,
            limit_value=limit_value,
            used_value=used_value,
        )
        await self._count(QUOTA_EXCEEDED_METRIC)

    async def _count(self, name: str) -> None:
        """累加计数指标（未注入指标器时空操作）。

        Args:
            name: 指标名。
        """
        if self._metrics is not None:
            await self._metrics.counter(name, value=1.0)

    async def _ensure_daily_reset(self, *, tenant_id: str) -> None:
        """按 UTC 日界惰性重置当日配额用量。

        Args:
            tenant_id: 租户主键。

        Raises:
            RedisUnavailableError: 日标记 / 锁存储不可用（10012 / 503）。
            ServiceUnavailableError: 配额重置调用不可用（10007 / 503）。
        """
        today = self._today()
        day_key = build_open_quota_day_key(tenant_id=tenant_id)
        if await self._read_day_key(day_key) == today:
            return
        lock_key = build_open_quota_reset_lock_key(tenant_id=tenant_id)
        try:
            token = await self._lock.acquire(lock_key, ttl=OPEN_QUOTA_RESET_LOCK_TTL)
        except RedisUnavailableError:
            raise
        except Exception as exc:
            raise RedisUnavailableError(
                "开放接口配额重置锁获取失败：Redis 不可用", data={"op": "quota_reset_lock"}
            ) from exc
        if token is None:
            _LOGGER.info("open_quota_reset_skipped", tenant_id=tenant_id)
            return
        try:
            if await self._read_day_key(day_key) == today:
                return
            try:
                await self._reset_used()
                await self._write_day_key(day_key, today)
            except Exception:
                _LOGGER.warning("open_quota_reset_failed", tenant_id=tenant_id)
                raise
        finally:
            try:
                await self._lock.release(lock_key, token)
            except Exception:
                _LOGGER.warning("open_quota_reset_release_failed", tenant_id=tenant_id)

    async def _reset_used(self) -> None:
        """读取并释放跨日前累计的 `open_calls` 用量。

        Raises:
            ServiceUnavailableError: 配额服务不可用 / 响应非法（10007 / 503）。
            RedisUnavailableError: 下游返回依赖异常（10012 / 503）。
        """
        try:
            snapshot = await self._quota.check_strict(QUOTA_KEY_OPEN_CALLS, 1)
        except TenantQuotaExceededError as exc:
            _, used_value = _exceeded_values(exc)
            if used_value > 0:
                await self._quota.release_strict(QUOTA_KEY_OPEN_CALLS, used_value)
            return
        if snapshot.limit_value is not None and snapshot.used_value > 0:
            await self._quota.release_strict(QUOTA_KEY_OPEN_CALLS, snapshot.used_value)

    async def _read_day_key(self, day_key: str) -> str:
        """读取日重置标记值（Redis 异常转 10012）。

        Args:
            day_key: 日标记键。

        Returns:
            str: 解码后的标记值（缺失为空串）。

        Raises:
            RedisUnavailableError: Redis 未配置 / 命令异常（10012 / 503）。
        """
        try:
            client = self._redis if self._redis is not None else shared_async_client()
            raw = await client.get(day_key)
        except RedisUnavailableError:
            raise
        except Exception as exc:
            raise RedisUnavailableError(
                "开放接口配额日标记读取失败：Redis 不可用", data={"op": "quota_day_get"}
            ) from exc
        if raw is None:
            return ""
        if isinstance(raw, bytes):
            return raw.decode("utf-8", "replace")
        return str(raw)

    async def _write_day_key(self, day_key: str, today: str) -> None:
        """写入今日日重置标记（Redis 异常转 10012）。

        Args:
            day_key: 日标记键。
            today: 今日 UTC 日期字符串。

        Raises:
            RedisUnavailableError: Redis 未配置 / 命令异常（10012 / 503）。
        """
        try:
            client = self._redis if self._redis is not None else shared_async_client()
            await client.set(day_key, today, ex=OPEN_QUOTA_DAY_TTL)
        except RedisUnavailableError:
            raise
        except Exception as exc:
            raise RedisUnavailableError(
                "开放接口配额日标记写入失败：Redis 不可用", data={"op": "quota_day_set"}
            ) from exc

    def _today(self) -> str:
        """取今日 UTC 日期字符串。

        Returns:
            str: `YYYY-MM-DD`。
        """
        current = self._now() if self._now is not None else datetime.now(UTC)
        return current.strftime("%Y-%m-%d")


def _exceeded_values(exc: TenantQuotaExceededError) -> tuple[int, int]:
    """从配额超限异常载荷读取限额与已用量（缺失 / 非法回落 0）。

    Args:
        exc: 配额超限异常。

    Returns:
        tuple[int, int]: `(limit_value, used_value)`。
    """
    data = exc.data
    if not isinstance(data, dict):
        return 0, 0
    mapping = cast("dict[str, object]", data)
    limit = mapping.get("limit")
    used = mapping.get("used")
    limit_value = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0 else 0
    used_value = used if isinstance(used, int) and not isinstance(used, bool) and used >= 0 else 0
    return limit_value, used_value


def _quota_data(*, limit_value: int, used_value: int) -> ConcurrentStableDict[str, object]:
    """构造配额超限异常随附数据。

    Args:
        limit_value: 限额。
        used_value: 已用量。

    Returns:
        ConcurrentStableDict[str, object]: 随附数据。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("quota_key", QUOTA_KEY_OPEN_CALLS)
    data.set("limit", limit_value)
    data.set("used", used_value)
    return data
