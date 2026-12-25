"""缓存管理指标记录（Kiwi 3652）：bms_cache_admin_total 成功 / 失败口径与端点注入。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

import fakeredis.aioredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from bms_core.cache.admin import CacheDeleteResult
from bms_core.config.base import BaseConfigSource
from bms_core.config.monitor_config import CACHE_REFRESH_DOMAINS_KEY
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    CacheCleanFailedError,
    CacheDependencyUnavailableError,
    CachePersistentKeyForbiddenError,
    CachePrefixInvalidError,
    CachePrefixUnknownError,
    CacheRefreshFailedError,
)
from bms_core.lock.base import BaseDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_platform.domains.monitor.api.monitor import clean_cache, get_cache_stats, refresh_cache
from bms_platform.domains.monitor.schemas.cache import MonitorCacheCleanRequest, MonitorCacheRefreshRequest
from bms_platform.domains.monitor.services.cache import (
    CACHE_ADMIN_METRIC,
    CACHE_OP_CLEAN,
    CACHE_OP_REFRESH,
    CACHE_OP_STATS,
    CACHE_RESULT_FAILED,
    CACHE_RESULT_SUCCESS,
    MonitorCacheService,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3652)

_TENANT = "123"


class _NullTestMetrics(BaseMetrics):
    """测试用指标基类：继承 BaseMetrics（不继承 BaseNullObject，避免被插件注册表当作 metrics:null 候选）。"""

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """空操作。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """空操作。"""
        del name, value, labels


class _RecordingMetrics(_NullTestMetrics):
    """记录计数器调用的指标替身。"""

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数条目（指标名 / 值 / 标签）。"""
        entry: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "name": name,
                "value": value,
                "labels": ConcurrentStableDict(labels or {}),
            }
        )
        self.counters.add(entry)

    def last(self) -> ConcurrentStableDict[str, object]:
        """取最后一次记录。"""
        return self.counters[-1]


class _FailingMetrics(_NullTestMetrics):
    """计数恒抛异常（验证指标记录失败不阻断业务）。"""

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """恒抛。"""
        del name, value, labels
        raise RuntimeError("metrics down")


class _MapSource:
    """配置源替身：按映射返回值。"""

    def __init__(self, values: ConcurrentStableFrozenDict[str, str] | None = None) -> None:
        self.values: ConcurrentStableDict[str, str] = (
            ConcurrentStableDict(values) if values is not None else ConcurrentStableDict()
        )

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """返回命中键值。"""
        hits: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self.values:
                hits.set(key, self.values[key])
        return hits


def _source(values: ConcurrentStableFrozenDict[str, str] | None = None) -> BaseConfigSource:
    """把替身强转为配置源契约类型。"""
    return cast("BaseConfigSource", _MapSource(values))


class _InfoRedis:
    """补齐 fakeredis 未实现的 INFO 命令包装。"""

    def __init__(self, inner: fakeredis.aioredis.FakeRedis, info: ConcurrentStableDict[str, object]) -> None:
        self._inner = inner
        self._info = info

    def __getattr__(self, name: str) -> object:
        """转发其余命令给内层 fake 客户端。"""
        return getattr(self._inner, name)

    async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
        """返回固定内存统计。"""
        del args, kwargs
        return self._info


class _BrokenRedis:
    """ping / 命令恒抛指定异常的假客户端。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def ping(self) -> None:
        """恒抛。"""
        raise self._error


class _BusyLock(BaseDistributedLock):
    """热数据刷新锁替身：获取直接失败（模拟锁定跳过）。"""

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """未获锁。"""
        del key, ttl, wait
        return None

    async def release(self, key: str, token: str) -> bool:
        """无需释放。"""
        del key, token
        return True

    async def extend(self, key: str, token: str, *, ttl: int = 30) -> bool:
        """无需续期。"""
        del key, token, ttl
        return True


def _request() -> Request:
    """构造最小 Starlette 请求（端点函数直调）。"""
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/monitor/cache/test",
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
        }
    )


class _CacheMetricsCase(PlatformUnitCase):
    """公共前置：fakeredis + INFO 包装替身。"""

    async def setup_layer(self) -> None:
        """建假客户端。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.info_redis = _InfoRedis(
            self.redis,
            ConcurrentStableDict(
                {
                    "used_memory": 1024,
                    "used_memory_human": "1.00K",
                    "maxmemory": 4096,
                    "maxmemory_human": "4.00K",
                    "maxmemory_policy": "allkeys-lru",
                }
            ),
        )

    async def cleanup_layer(self) -> None:
        """清理假客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()

    def service(
        self,
        metrics: BaseMetrics,
        *,
        source: BaseConfigSource | None = None,
        client: object | None = None,
        lock: BaseDistributedLock | None = None,
    ) -> MonitorCacheService:
        """构造服务并注入指标替身。"""
        return MonitorCacheService(
            client=cast("Any", client if client is not None else self.info_redis),
            config_source=source,
            lock=lock,
            metrics=metrics,
        )


class TestCacheMetricsService(_CacheMetricsCase):
    """服务层记录口径。"""

    async def test_stats_records_success_and_failure(self) -> None:
        """统计成功记 success；Redis 异常记 failed 并仍抛 93104。"""
        metrics = _RecordingMetrics()
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=_TENANT):
            view = await self.service(metrics).stats()
        assert view.scan_limit == 10000
        assert metrics.last()["name"] == CACHE_ADMIN_METRIC
        assert metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_STATS, "result": CACHE_RESULT_SUCCESS}
        )

        failing_metrics = _RecordingMetrics()
        with pytest.raises(CacheDependencyUnavailableError):
            await self.service(failing_metrics, client=_BrokenRedis(RedisConnectionError("down"))).stats()
        assert failing_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_STATS, "result": CACHE_RESULT_FAILED}
        )

    async def test_clean_pre_validation_rejects_not_counted(self) -> None:
        """形态 / 持久 / 白名单前置拒绝不记录操作指标。"""
        metrics = _RecordingMetrics()
        service = self.service(metrics)
        with pytest.raises(CachePrefixInvalidError):
            await service.clean("")
        with pytest.raises(CachePersistentKeyForbiddenError):
            await service.clean("lock")
        with pytest.raises(CachePrefixUnknownError):
            await service.clean("unknown")
        assert not len(metrics.counters)

    async def test_clean_success_and_failures_record(self) -> None:
        """清理成功 / 依赖不可用 / 部分失败分别记录 success / failed。"""
        metrics = _RecordingMetrics()
        await self.redis.set("bms:global:dict:k1", "v")
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None):
            view = await self.service(metrics).clean("dict")
        assert view.deleted >= 1
        assert metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_CLEAN, "result": CACHE_RESULT_SUCCESS}
        )

        dependency_metrics = _RecordingMetrics()
        with (
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
            pytest.raises(CacheDependencyUnavailableError),
        ):
            await self.service(dependency_metrics, client=_BrokenRedis(RedisConnectionError("down"))).clean("dict")
        assert dependency_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_CLEAN, "result": CACHE_RESULT_FAILED}
        )

        partial_metrics = _RecordingMetrics()
        partial_service = self.service(partial_metrics)
        failed_result = CacheDeleteResult(scanned=2, deleted=0, skipped=0, failed=2)

        async def _partial_clean(domain: str, *, tenant: str | None) -> CacheDeleteResult:
            del domain, tenant
            return failed_result

        with (
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
            patch.object(partial_service._admin, "clean_domain", new=_partial_clean),
            pytest.raises(CacheCleanFailedError),
        ):
            await partial_service.clean("dict")
        assert partial_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_CLEAN, "result": CACHE_RESULT_FAILED}
        )

        clean_error_metrics = _RecordingMetrics()
        error_service = self.service(clean_error_metrics)

        async def _explode_clean(domain: str, *, tenant: str | None) -> CacheDeleteResult:
            del domain, tenant
            raise RuntimeError("scan broken")

        with (
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
            patch.object(error_service._admin, "clean_domain", new=_explode_clean),
            pytest.raises(CacheCleanFailedError),
        ):
            await error_service.clean("dict")
        assert clean_error_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_CLEAN, "result": CACHE_RESULT_FAILED}
        )

    async def test_refresh_success_skipped_failed_and_no_domains(self) -> None:
        """刷新成功 / 锁定跳过记 success；域失败 / 依赖不可用记 failed；无生效域记 success。"""
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        metrics = _RecordingMetrics()
        await self.redis.set("bms:global:dict:k1", "v")
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None):
            view = await self.service(metrics, source=source).refresh()
        assert view.results[0].domain == "dict"
        assert metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_SUCCESS}
        )

        skipped_metrics = _RecordingMetrics()
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None):
            skipped = await self.service(skipped_metrics, source=source, lock=_BusyLock()).refresh()
        assert skipped.results[0].status == "skipped"
        assert skipped_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_SUCCESS}
        )

        failed_metrics = _RecordingMetrics()
        failed_service = self.service(failed_metrics, source=source)
        failed_result = CacheDeleteResult(scanned=1, deleted=0, skipped=0, failed=1)

        async def _failed_domain(domain: str, *, tenant: str | None) -> CacheDeleteResult:
            del domain, tenant
            return failed_result

        with (
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
            patch.object(failed_service._admin, "clean_domain", new=_failed_domain),
            pytest.raises(CacheRefreshFailedError),
        ):
            await failed_service.refresh()
        assert failed_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_FAILED}
        )

        dependency_metrics = _RecordingMetrics()
        with (
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
            pytest.raises(CacheDependencyUnavailableError),
        ):
            await self.service(
                dependency_metrics, source=source, client=_BrokenRedis(RedisConnectionError("down"))
            ).refresh()
        assert dependency_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_FAILED}
        )

        empty_metrics = _RecordingMetrics()
        empty_source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "lock"}))
        empty = await self.service(empty_metrics, source=empty_source).refresh()
        assert not len(empty.results)
        assert empty_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_SUCCESS}
        )

    async def test_metrics_failure_does_not_break_business(self) -> None:
        """指标记录抛错只告警：成功路径仍返回，失败路径仍抛原业务错误。"""
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=_TENANT):
            view = await self.service(_FailingMetrics()).stats()
        assert view.scan_limit == 10000

        with pytest.raises(CacheDependencyUnavailableError):
            await self.service(_FailingMetrics(), client=_BrokenRedis(RedisConnectionError("down"))).stats()


class TestCacheMetricsEndpoints(_CacheMetricsCase):
    """端点函数注入指标器并保留读审计声明。"""

    async def test_endpoints_record_metrics_and_keep_audit_read(self) -> None:
        """统计 / 清理 / 刷新端点直调均记录对应操作结果。"""
        stats_metrics = _RecordingMetrics()
        with patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis):
            request = _request()
            stats_response = await get_cache_stats(request, _source(), stats_metrics)
        assert stats_response.code == 0
        assert request.scope["state"]["audit_read"] is True
        assert stats_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_STATS, "result": CACHE_RESULT_SUCCESS}
        )

        clean_metrics = _RecordingMetrics()
        with (
            patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis),
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
        ):
            clean_response = await clean_cache(MonitorCacheCleanRequest(prefix="dict"), _source(), clean_metrics)
        assert clean_response.code == 0
        assert clean_metrics.last()["labels"] == ConcurrentStableDict(
            {"operation": CACHE_OP_CLEAN, "result": CACHE_RESULT_SUCCESS}
        )

        refresh_metrics = _RecordingMetrics()
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with (
            patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis),
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
        ):
            refresh_none = await refresh_cache(source, NullDistributedLock(), refresh_metrics)
            refresh_explicit = await refresh_cache(
                source,
                NullDistributedLock(),
                refresh_metrics,
                MonitorCacheRefreshRequest(domains=ConcurrentStableList(("dict",))),
            )
        assert refresh_none.code == 0
        assert refresh_explicit.code == 0
        assert len(refresh_metrics.counters) == 2
        for entry in refresh_metrics.counters:
            assert entry["labels"] == ConcurrentStableDict(
                {"operation": CACHE_OP_REFRESH, "result": CACHE_RESULT_SUCCESS}
            )
