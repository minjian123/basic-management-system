"""限流能力域：Redis 固定窗口限流实现（多副本一致；异常降级 memory）。

- `RedisRateLimiter`（插件名 `redis`）：`INCR` + 首次 `EXPIRE` 的固定窗口计数；TTL 即窗口。
- **客户端**：统一取进程共享客户端（`bms_core.redis`；禁止各自 `from_url`）。
- **降级口径（03_04 / 需求 03-5 定稿）**：Redis 不可用（连接 / 命令异常）时**保留**委托 `fallback`
  （缺省 `MemoryRateLimiter`，单机计数仍有保护）并记「降级」日志与 `is_degraded` 状态（供指标 / 告警）——
  判据＝「**降级后语义仍正确才允许降级**」；限流若 fail-closed，Redis 抖动会把受保护入口整体拒客。
- **可观测（14_02_02）**：`check` / `reset` / `peek` 统一维护降级 / 恢复状态；经可选注入 `BaseMetrics`
  记录 `bms_rate_limit_degraded`（gauge）/ `bms_rate_limit_transition_total`（counter）/
  `bms_rate_limit_fallback_total`（counter）；日志仅事件名 + `dependency` / `operation` / `error_type`，
  不打印 key / target / 租户 / 账号 / 手机 / IP / URL / 异常消息原文；指标异常吞掉并 warning 不阻断业务。
"""

from __future__ import annotations

from redis.asyncio import Redis as AsyncRedis

from bms_core.core.capability import BaseAsyncResource
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.logging import get_logger
from bms_core.metrics.base import BaseMetrics
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_core.ratelimit.memory import MemoryRateLimiter

__all__ = ["RedisRateLimiter"]

_LOGGER = get_logger("bms")

RATE_LIMIT_DEPENDENCY = "redis"
"""降级指标与日志的依赖标签值（与 `DEPENDENCIES` 口径一致）。"""

RATE_LIMIT_DEGRADED_GAUGE = "bms_rate_limit_degraded"
"""限流降级状态 gauge 指标名（1 降级 / 0 Redis 正常）。"""

RATE_LIMIT_TRANSITION_COUNTER = "bms_rate_limit_transition_total"
"""限流降级状态转换计数指标名（`to` ∈ degraded / recovered）。"""

RATE_LIMIT_FALLBACK_COUNTER = "bms_rate_limit_fallback_total"
"""限流回落进程内实现次数指标名（`operation` ∈ check / reset / peek）。"""


class RedisRateLimiter(BaseRateLimiter, BaseAsyncResource):
    """Redis 固定窗口限流（异常降级进程内 memory）。"""

    def __init__(
        self,
        *,
        url: str | None = None,
        client: AsyncRedis | None = None,
        fallback: BaseRateLimiter | None = None,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化（懒建连）。

        Args:
            url: Redis 连接串（缺省由装配工厂取 `settings.redis.url` 注入）。
            client: 异步客户端（测试注入 `fakeredis.aioredis.FakeRedis`；缺省按 `url` 懒建）。
            fallback: Redis 异常时的降级限流器（缺省新建进程内实现）。
            metrics: 可选指标器；None 时跳过降级 / 恢复 / 回落指标记录。
        """
        self._url = url
        self._client = client
        self._fallback = fallback if fallback is not None else MemoryRateLimiter()
        self._metrics = metrics
        self._degraded = False

    @property
    def is_degraded(self) -> bool:
        """是否处于降级态（Redis 不可用已回落进程内实现；供指标 / 告警消费）。

        Returns:
            bool: 降级中 True。
        """
        return self._degraded

    @property
    def metrics(self) -> BaseMetrics | None:
        """可选指标器（构造注入；未注入为 None）。

        Returns:
            BaseMetrics | None: 指标实现。
        """
        return self._metrics

    @property
    def client(self) -> AsyncRedis:
        """取异步客户端（显式注入优先，否则取进程共享客户端）。

        Returns:
            AsyncRedis: 异步客户端实例。

        Raises:
            RedisUnavailableError: Redis 未启用 / 不可用（本域据此降级 fallback）。
        """
        if self._client is None:
            from bms_core.redis.base import shared_async_client

            self._client = shared_async_client()
        return self._client

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """判定配额（Redis 固定窗口；异常降级 memory）。

        Args:
            key: 限流 key。
            rule: 限流规则（次数 / 窗口）。

        Returns:
            RateLimitDecision: 判定结果（Redis 不可用时回落进程内实现，单机计数仍有保护）。
        """
        window = max(1, rule.window)
        try:
            client = self.client
            count = int(await client.incr(key))  # pyright: ignore[reportUnknownMemberType]
            if count == 1:
                await client.expire(key, window)  # pyright: ignore[reportUnknownMemberType]
            ttl = int(await client.ttl(key))  # pyright: ignore[reportUnknownMemberType]
            await self._mark_recovered("check")
            return RateLimitDecision(
                allowed=count <= rule.limit,
                limit=rule.limit,
                remaining=max(0, rule.limit - count),
                reset_after=max(0, ttl),
            )
        except Exception as exc:
            await self._mark_degraded("check", exc)
            await self._record_fallback("check")
            return await self._fallback.check(key, rule)

    async def reset(self, key: str) -> None:
        """重置配额计数（成功路径清零；Redis 异常降级 memory）。

        Args:
            key: 限流 key。
        """
        try:
            await self.client.delete(key)  # pyright: ignore[reportUnknownMemberType]
            await self._mark_recovered("reset")
        except Exception as exc:
            await self._mark_degraded("reset", exc)
            await self._record_fallback("reset")
            await self._fallback.reset(key)

    async def peek(self, key: str) -> int:
        """读当前窗口计数（不自增；异常降级 memory）。

        Args:
            key: 限流 key。

        Returns:
            int: 当前窗口计数；无计数 / 非数值返回 0。
        """
        try:
            raw = await self.client.get(key)  # pyright: ignore[reportUnknownMemberType]
        except Exception as exc:
            await self._mark_degraded("peek", exc)
            await self._record_fallback("peek")
            return await self._fallback.peek(key)
        await self._mark_recovered("peek")
        try:
            return int(raw)  # pyright: ignore[reportArgumentType]
        except TypeError, ValueError:
            return 0

    async def _mark_degraded(self, operation: str, exc: BaseException) -> None:
        """首次进入降级态时记转换指标 / 状态 gauge 与脱敏 warning 日志。

        Args:
            operation: 触发操作（check / reset / peek）。
            exc: 原始异常（仅取类名，不记录原文）。
        """
        if self._degraded:
            return
        self._degraded = True
        await self._record_transition(operation=operation, target="degraded")
        await self._record_degraded_gauge(value=1.0, operation=operation)
        _LOGGER.warning(
            "ratelimit_redis_degraded",
            dependency=RATE_LIMIT_DEPENDENCY,
            operation=operation,
            error_type=type(exc).__name__,
        )

    async def _mark_recovered(self, operation: str) -> None:
        """降级态下 Redis 操作成功时恢复状态并记转换指标 / 状态 gauge 与 info 日志。

        Args:
            operation: 触发恢复的操作（check / reset / peek）。
        """
        if not self._degraded:
            return
        self._degraded = False
        await self._record_transition(operation=operation, target="recovered")
        await self._record_degraded_gauge(value=0.0, operation=operation)
        _LOGGER.info(
            "ratelimit_redis_recovered",
            dependency=RATE_LIMIT_DEPENDENCY,
            operation=operation,
        )

    async def _record_transition(self, *, operation: str, target: str) -> None:
        """记录降级 / 恢复状态转换计数（指标异常吞掉并 warning）。

        Args:
            operation: 触发操作（check / reset / peek）。
            target: 目标状态（degraded / recovered）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"dependency": RATE_LIMIT_DEPENDENCY, "to": target}
        )
        try:
            await metrics.counter(RATE_LIMIT_TRANSITION_COUNTER, labels=labels)
        except Exception as exc:
            self._log_metric_error(operation=operation, exc=exc)

    async def _record_degraded_gauge(self, *, value: float, operation: str) -> None:
        """记录当前降级状态 gauge（指标异常吞掉并 warning）。

        Args:
            value: 状态值（1 降级 / 0 正常）。
            operation: 触发操作（check / reset / peek）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict({"dependency": RATE_LIMIT_DEPENDENCY})
        try:
            await metrics.gauge(RATE_LIMIT_DEGRADED_GAUGE, value=value, labels=labels)
        except Exception as exc:
            self._log_metric_error(operation=operation, exc=exc)

    async def _record_fallback(self, operation: str) -> None:
        """记录走进程内回落次数（指标异常吞掉并 warning）。

        Args:
            operation: 回落操作（check / reset / peek）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"dependency": RATE_LIMIT_DEPENDENCY, "operation": operation}
        )
        try:
            await metrics.counter(RATE_LIMIT_FALLBACK_COUNTER, labels=labels)
        except Exception as exc:
            self._log_metric_error(operation=operation, exc=exc)

    def _log_metric_error(self, *, operation: str, exc: BaseException) -> None:
        """记录指标异常警告（仅固定字段，不递归记指标、不含敏感原文）。

        Args:
            operation: 触发操作（check / reset / peek）。
            exc: 原始异常（仅取类名）。
        """
        _LOGGER.warning(
            "ratelimit_metric_error",
            dependency=RATE_LIMIT_DEPENDENCY,
            operation=operation,
            error_type=type(exc).__name__,
        )

    async def aclose(self) -> None:
        """释放客户端（幂等）。"""
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.aclose()  # pyright: ignore[reportUnknownMemberType]
            except Exception as exc:  # pragma: no cover - 关闭失败仅日志
                _LOGGER.warning("限流器关闭失败", error=str(exc))
