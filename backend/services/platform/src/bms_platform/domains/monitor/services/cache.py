"""系统监控域缓存管理服务（04_01）：统计 / 按前缀清理 / 热数据刷新。

- **统计**：当前租户 + global 键按域聚合，实例级 `INFO memory` + `DBSIZE`；Redis 不可用 `93104`；
- **清理**：形态 `93102` → 持久状态 `93103` → 白名单 / 配置 `93101`（前置校验零删除）；安全 SCAN + 批量 UNLINK，
  跳过版本计数器与域内互斥锁；部分失败继续剩余批次后 `93105`；
- **刷新**：9 个已登记热数据域逐域分布式锁（`wait=0`，未获锁 `skipped/locked`）→ 删值键 → 递增既有版本键；
  某域失败继续其余域后 `93106`；Redis 不可用统一 `93104`；
- **留痕**：`OperationAuditMiddleware` 自动记录写操作，结构化 INFO 日志记录操作人 / 前缀 / 数量，warning 日志告警；
- **指标**：`bms_cache_admin_total{operation,result}`（03_02）统计操作成功 / 失败，仅前置校验之后执行的操作计入，
  前置校验拒绝（93101 ~ 93103）不计数；指标记录异常只告警不阻断业务。
"""

from __future__ import annotations

from redis.asyncio import Redis as AsyncRedis

from bms_core.cache.admin import (
    CACHE_REFRESH_DOMAINS,
    CACHE_STATS_SCAN_LIMIT,
    CACHE_WHITELIST_DOMAINS,
    CacheAdminClient,
    is_persistent_prefix,
    is_redis_unavailable_error,
    is_valid_cache_prefix,
    is_whitelist_domain,
    parse_config_tokens,
)
from bms_core.config.base import BaseConfigSource
from bms_core.config.monitor_config import MonitorConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import get_current_user_id
from bms_core.core.exceptions import (
    CacheCleanFailedError,
    CacheDependencyUnavailableError,
    CachePersistentKeyForbiddenError,
    CachePrefixInvalidError,
    CachePrefixUnknownError,
    CacheRefreshFailedError,
)
from bms_core.core.logging import get_logger
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.tenant import current_tenant_id_str
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.lock.null import NullDistributedLock
from bms_core.metrics.base import BaseMetrics
from bms_core.metrics.null import NullMetrics
from bms_platform.domains.monitor.schemas.cache import (
    MonitorCacheCleanView,
    MonitorCacheDomainItem,
    MonitorCacheMemoryView,
    MonitorCacheRefreshDomainResult,
    MonitorCacheRefreshView,
    MonitorCacheStatsView,
)

__all__ = [
    "CACHE_ADMIN_METRIC",
    "CACHE_CATEGORY_CACHE",
    "CACHE_CATEGORY_PERSISTENT",
    "CACHE_CATEGORY_UNKNOWN",
    "CACHE_OP_CLEAN",
    "CACHE_OP_REFRESH",
    "CACHE_OP_STATS",
    "CACHE_REASON_LOCKED",
    "CACHE_REFRESH_LOCK_TTL",
    "CACHE_REFRESH_LOCK_WAIT",
    "CACHE_RESULT_FAILED",
    "CACHE_RESULT_SUCCESS",
    "CACHE_STATUS_REFRESHED",
    "CACHE_STATUS_SKIPPED",
    "MonitorCacheService",
]

_LOGGER = get_logger("bms")

CACHE_ADMIN_METRIC = "bms_cache_admin_total"
"""缓存管理操作计数指标名（counter；labels `operation` / `result`）。"""

CACHE_OP_STATS = "stats"
"""缓存管理操作：统计。"""

CACHE_OP_CLEAN = "clean"
"""缓存管理操作：按前缀清理。"""

CACHE_OP_REFRESH = "refresh"
"""缓存管理操作：热数据刷新。"""

CACHE_RESULT_SUCCESS = "success"
"""缓存管理操作结果：成功。"""

CACHE_RESULT_FAILED = "failed"
"""缓存管理操作结果：失败。"""

CACHE_CATEGORY_CACHE = "cache"
"""统计分类：可清理缓存域。"""

CACHE_CATEGORY_PERSISTENT = "persistent"
"""统计分类：持久状态类前缀。"""

CACHE_CATEGORY_UNKNOWN = "unknown"
"""统计分类：未登记域。"""

CACHE_STATUS_REFRESHED = "refreshed"
"""刷新结果状态：已刷新。"""

CACHE_STATUS_SKIPPED = "skipped"
"""刷新结果状态：已跳过。"""

CACHE_REASON_LOCKED = "locked"
"""跳过原因：同域刷新持有互斥锁。"""

CACHE_REFRESH_LOCK_TTL = 10
"""刷新互斥锁 TTL（秒）。"""

CACHE_REFRESH_LOCK_WAIT = 0.0
"""刷新互斥锁等待时长（秒；0 表示不等待，未获锁直接跳过）。"""

_GLOBAL_LOCK_DOMAINS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("menu", "tenant"))
"""使用全局锁租户位的刷新域（版本键为全局或跨租户共享）。"""


class MonitorCacheService(BaseFrameworkObject):
    """缓存管理服务（统计 / 按前缀清理 / 热数据刷新编排）。"""

    def __init__(
        self,
        *,
        client: AsyncRedis | None = None,
        config_source: BaseConfigSource | None = None,
        lock: BaseDistributedLock | None = None,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化。

        Args:
            client: 异步 Redis 客户端（None 表示经共享客户端懒取）。
            config_source: 系统参数取数来源（None 表示全部回落 `[monitor]` 设置）。
            lock: 分布式锁（None 表示占位锁；端点始终注入应用分布式锁）。
            metrics: 指标记录器（None 表示空操作占位；端点注入应用指标器）。
        """
        self._admin = CacheAdminClient(client)
        self._config_source = config_source
        self._lock = lock if lock is not None else NullDistributedLock()
        self._metrics = metrics if metrics is not None else NullMetrics()

    async def _record_metric(self, operation: str, *, failed: bool) -> None:
        """记录缓存管理操作计数（异常只告警，不阻断业务）。

        Args:
            operation: 操作名（`stats` / `clean` / `refresh`）。
            failed: 是否失败。
        """
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"operation": operation, "result": CACHE_RESULT_FAILED if failed else CACHE_RESULT_SUCCESS}
        )
        try:
            await self._metrics.counter(CACHE_ADMIN_METRIC, value=1.0, labels=labels)
        except Exception as exc:
            _LOGGER.warning("monitor_cache_metrics_failed", operation=operation, error_type=type(exc).__name__)

    async def stats(self) -> MonitorCacheStatsView:
        """缓存统计（当前租户 + global 键分布、实例级内存 / 总键数、有效白名单 / 刷新域）。

        Returns:
            MonitorCacheStatsView: 缓存统计视图。

        Raises:
            CacheDependencyUnavailableError: Redis 不可用或读命令异常（`93104` / 503）。
        """
        allowed, refresh_domains = await self._resolve_config()
        try:
            snapshot = await self._admin.stats(tenant=current_tenant_id_str(), scan_limit=CACHE_STATS_SCAN_LIMIT)
        except Exception as exc:
            await self._record_metric(CACHE_OP_STATS, failed=True)
            _LOGGER.warning("monitor_cache_dependency_unavailable", action="stats", error_type=type(exc).__name__)
            raise CacheDependencyUnavailableError() from exc
        items: ConcurrentStableList[MonitorCacheDomainItem] = ConcurrentStableList()
        for entry in snapshot.domains:
            items.add(
                MonitorCacheDomainItem(
                    domain=entry.domain,
                    category=_category_of(entry.domain),
                    key_count=entry.key_count,
                    cleanable=entry.domain in allowed,
                    refreshable=entry.domain in refresh_domains,
                )
            )
        await self._record_metric(CACHE_OP_STATS, failed=False)
        return MonitorCacheStatsView(
            scanned_keys=snapshot.scanned_keys,
            scan_limit=CACHE_STATS_SCAN_LIMIT,
            truncated=snapshot.truncated,
            total_keys=snapshot.total_keys,
            memory=MonitorCacheMemoryView(
                used_memory_bytes=snapshot.memory.used_memory_bytes,
                used_memory_human=snapshot.memory.used_memory_human,
                maxmemory_bytes=snapshot.memory.maxmemory_bytes,
                maxmemory_human=snapshot.memory.maxmemory_human,
                maxmemory_policy=snapshot.memory.maxmemory_policy,
            ),
            domains=items,
            allowed_prefixes=ConcurrentStableList(allowed),
            refresh_domains=ConcurrentStableList(refresh_domains),
        )

    async def clean(self, prefix: str) -> MonitorCacheCleanView:
        """按已登记缓存域前缀清理（前置校验零删除、安全 SCAN + UNLINK、重复清理幂等）。

        Args:
            prefix: 缓存域前缀名。

        Returns:
            MonitorCacheCleanView: 清理结果（扫描 / 删除 / 跳过计数）。

        Raises:
            CachePrefixInvalidError: 前缀形态非法（`93102` / 400）。
            CachePersistentKeyForbiddenError: 持久状态类前缀（`93103` / 403）。
            CachePrefixUnknownError: 不在有效白名单（`93101` / 400）。
            CacheDependencyUnavailableError: Redis 不可用（`93104` / 503）。
            CacheCleanFailedError: 清理部分 / 整体失败（`93105` / 500）。
        """
        _ensure_prefix_shape(prefix)
        if is_persistent_prefix(prefix):
            raise CachePersistentKeyForbiddenError()
        allowed, _ = await self._resolve_config()
        if prefix not in allowed:
            raise CachePrefixUnknownError()
        tenant = current_tenant_id_str()
        try:
            await self._admin.ping()
            result = await self._admin.clean_domain(prefix, tenant=tenant)
        except Exception as exc:
            await self._record_metric(CACHE_OP_CLEAN, failed=True)
            if is_redis_unavailable_error(exc):
                _LOGGER.warning("monitor_cache_dependency_unavailable", action="clean", error_type=type(exc).__name__)
                raise CacheDependencyUnavailableError() from exc
            _LOGGER.warning("monitor_cache_clean_failed", prefix=prefix, error_type=type(exc).__name__)
            raise CacheCleanFailedError() from exc
        if result.failed > 0:
            await self._record_metric(CACHE_OP_CLEAN, failed=True)
            _LOGGER.warning(
                "monitor_cache_clean_failed",
                prefix=prefix,
                scanned=result.scanned,
                deleted=result.deleted,
                skipped=result.skipped,
                failed=result.failed,
            )
            raise CacheCleanFailedError()
        await self._record_metric(CACHE_OP_CLEAN, failed=False)
        _LOGGER.info(
            "monitor_cache_cleaned",
            operator=get_current_user_id(),
            prefix=prefix,
            scanned=result.scanned,
            deleted=result.deleted,
            skipped=result.skipped,
        )
        return MonitorCacheCleanView(
            prefix=prefix,
            scanned=result.scanned,
            deleted=result.deleted,
            skipped=result.skipped,
        )

    async def refresh(self, domains: ConcurrentStableList[str] | None = None) -> MonitorCacheRefreshView:
        """热数据刷新（逐域分布式锁防击穿 + 删值键 + 既有版本键递增）。

        Args:
            domains: 显式刷新域清单；None / 空列表表示按配置生效域全量刷新。

        Returns:
            MonitorCacheRefreshView: 逐域刷新结果。

        Raises:
            CachePrefixInvalidError: 显式刷新域形态非法（`93102` / 400）。
            CachePersistentKeyForbiddenError: 显式刷新域为持久状态类前缀（`93103` / 403）。
            CachePrefixUnknownError: 显式刷新域不在有效刷新域清单（`93101` / 400）。
            CacheDependencyUnavailableError: Redis 不可用（`93104` / 503）。
            CacheRefreshFailedError: 某域刷新失败（`93106` / 500）。
        """
        _, enabled = await self._resolve_config()
        targets = _resolve_refresh_targets(domains, enabled)
        if not targets:
            _LOGGER.warning("monitor_cache_refresh_no_domain")
            await self._record_metric(CACHE_OP_REFRESH, failed=False)
            return MonitorCacheRefreshView(results=ConcurrentStableList())
        tenant = current_tenant_id_str()
        try:
            await self._admin.ping()
        except Exception as exc:
            await self._record_metric(CACHE_OP_REFRESH, failed=True)
            _LOGGER.warning("monitor_cache_dependency_unavailable", action="refresh", error_type=type(exc).__name__)
            raise CacheDependencyUnavailableError() from exc
        results: ConcurrentStableList[MonitorCacheRefreshDomainResult] = ConcurrentStableList()
        refreshed: ConcurrentStableList[str] = ConcurrentStableList()
        failed: ConcurrentStableList[str] = ConcurrentStableList()
        for domain in targets:
            lock_key = build_lock_key(tenant=_lock_tenant(domain, tenant), resource=f"monitor:cache:refresh:{domain}")
            try:
                token = await self._lock.acquire(lock_key, ttl=CACHE_REFRESH_LOCK_TTL, wait=CACHE_REFRESH_LOCK_WAIT)
            except Exception as exc:
                if is_redis_unavailable_error(exc):
                    await self._record_metric(CACHE_OP_REFRESH, failed=True)
                    _LOGGER.warning(
                        "monitor_cache_dependency_unavailable",
                        action="refresh",
                        error_type=type(exc).__name__,
                    )
                    raise CacheDependencyUnavailableError() from exc
                _LOGGER.warning("monitor_cache_refresh_domain_failed", domain=domain, error_type=type(exc).__name__)
                failed.add(f"{domain}:{type(exc).__name__}")
                continue
            if token is None:
                results.add(
                    MonitorCacheRefreshDomainResult(
                        domain=domain,
                        status=CACHE_STATUS_SKIPPED,
                        reason=CACHE_REASON_LOCKED,
                        scanned=0,
                        deleted=0,
                        skipped=0,
                        version=None,
                    )
                )
                continue
            try:
                delete_result = await self._admin.clean_domain(domain, tenant=tenant)
                if delete_result.failed > 0:
                    _LOGGER.warning(
                        "monitor_cache_refresh_domain_failed",
                        domain=domain,
                        scanned=delete_result.scanned,
                        deleted=delete_result.deleted,
                        skipped=delete_result.skipped,
                        failed=delete_result.failed,
                    )
                    failed.add(domain)
                    continue
                version = await self._admin.bump_domain_version(domain, tenant=tenant)
            except Exception as exc:
                if is_redis_unavailable_error(exc):
                    await self._record_metric(CACHE_OP_REFRESH, failed=True)
                    _LOGGER.warning(
                        "monitor_cache_dependency_unavailable",
                        action="refresh",
                        error_type=type(exc).__name__,
                    )
                    raise CacheDependencyUnavailableError() from exc
                _LOGGER.warning("monitor_cache_refresh_domain_failed", domain=domain, error_type=type(exc).__name__)
                failed.add(f"{domain}:{type(exc).__name__}")
                continue
            else:
                results.add(
                    MonitorCacheRefreshDomainResult(
                        domain=domain,
                        status=CACHE_STATUS_REFRESHED,
                        reason=None,
                        scanned=delete_result.scanned,
                        deleted=delete_result.deleted,
                        skipped=delete_result.skipped,
                        version=version,
                    )
                )
                refreshed.add(domain)
            finally:
                try:
                    await self._lock.release(lock_key, token)
                except Exception as exc:
                    _LOGGER.warning(
                        "monitor_cache_lock_release_failed",
                        domain=domain,
                        error_type=type(exc).__name__,
                    )
        if failed:
            await self._record_metric(CACHE_OP_REFRESH, failed=True)
            _LOGGER.warning("monitor_cache_refresh_failed", failed=",".join(failed))
            raise CacheRefreshFailedError()
        await self._record_metric(CACHE_OP_REFRESH, failed=False)
        _LOGGER.info(
            "monitor_cache_refreshed",
            operator=get_current_user_id(),
            domains=",".join(refreshed),
            results=len(results),
        )
        return MonitorCacheRefreshView(results=results)

    async def _resolve_config(self) -> tuple[ConcurrentStableFrozenList[str], ConcurrentStableFrozenList[str]]:
        """读取并解析有效可清理前缀清单与刷新域清单（配置只能收窄）。

        Returns:
            tuple[ConcurrentStableFrozenList[str], ConcurrentStableFrozenList[str]]: （有效白名单，有效刷新域）。
        """
        config = await MonitorConfig.load(self._config_source)
        allowed = _effective_domains("cache_allowed_prefixes", config.cache_allowed_prefixes, CACHE_WHITELIST_DOMAINS)
        refresh = _effective_domains("cache_refresh_domains", config.cache_refresh_domains, CACHE_REFRESH_DOMAINS)
        return allowed, refresh


def _effective_domains(
    field: str,
    raw: str,
    candidates: ConcurrentStableFrozenList[str],
) -> ConcurrentStableFrozenList[str]:
    """解析配置收窄后的有效域清单（空串=全量；非空取交集；非法项忽略并告警）。

    Args:
        field: 配置字段名（告警用）。
        raw: 配置原值。
        candidates: 代码登记候选清单（顺序固定）。

    Returns:
        ConcurrentStableFrozenList[str]: 有效域清单（按候选清单顺序）。
    """
    if not raw.strip():
        return candidates
    tokens = parse_config_tokens(raw)
    effective: ConcurrentStableList[str] = ConcurrentStableList()
    ignored = 0
    for token in tokens:
        if token in candidates:
            effective.add(token)
        else:
            ignored += 1
    if ignored:
        _LOGGER.warning("monitor_cache_config_ignored", field=field, ignored_count=ignored)
    ordered: ConcurrentStableList[str] = ConcurrentStableList()
    for candidate in candidates:
        if candidate in effective:
            ordered.add(candidate)
    return ConcurrentStableFrozenList(ordered)


def _ensure_prefix_shape(prefix: str) -> None:
    """校验前缀形态（非法抛 93102）。

    Args:
        prefix: 域前缀。

    Raises:
        CachePrefixInvalidError: 前缀形态非法（`93102` / 400）。
    """
    if not is_valid_cache_prefix(prefix):
        raise CachePrefixInvalidError()


def _resolve_refresh_targets(
    requested: ConcurrentStableList[str] | None,
    enabled: ConcurrentStableFrozenList[str],
) -> ConcurrentStableFrozenList[str]:
    """确定本次刷新目标域（显式清单先校验并去重；缺省取配置生效域）。

    Args:
        requested: 显式域清单（None / 空列表表示全量）。
        enabled: 配置生效的刷新域清单。

    Returns:
        ConcurrentStableFrozenList[str]: 目标域清单。

    Raises:
        CachePrefixInvalidError: 显式域形态非法（`93102` / 400）。
        CachePersistentKeyForbiddenError: 显式域为持久状态类前缀（`93103` / 403）。
        CachePrefixUnknownError: 显式域不在有效刷新域清单（`93101` / 400）。
    """
    if requested is None or len(requested) == 0:
        return enabled
    targets: ConcurrentStableList[str] = ConcurrentStableList()
    for raw in requested:
        _ensure_prefix_shape(raw)
        if is_persistent_prefix(raw):
            raise CachePersistentKeyForbiddenError()
        if raw not in enabled:
            raise CachePrefixUnknownError()
        if raw not in targets:
            targets.add(raw)
    return ConcurrentStableFrozenList(targets)


def _category_of(domain: str) -> str:
    """按代码登记表给出统计分类。

    Args:
        domain: 域标识。

    Returns:
        str: `cache` / `persistent` / `unknown`。
    """
    if is_whitelist_domain(domain):
        return CACHE_CATEGORY_CACHE
    if is_persistent_prefix(domain):
        return CACHE_CATEGORY_PERSISTENT
    return CACHE_CATEGORY_UNKNOWN


def _lock_tenant(domain: str, tenant: str | None) -> str | None:
    """确定刷新域互斥锁的租户位（全局域固定 None）。

    Args:
        domain: 刷新域。
        tenant: 当前租户标识。

    Returns:
        str | None: 锁租户位（None 表示 global）。
    """
    if domain in _GLOBAL_LOCK_DOMAINS:
        return None
    return tenant
