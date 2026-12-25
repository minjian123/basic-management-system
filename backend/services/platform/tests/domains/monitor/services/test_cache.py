"""缓存管理服务与端点函数（Kiwi 3647）：统计 / 清理 / 刷新全分支。"""

# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportUnknownVariableType=false, reportOptionalMemberAccess=false

from __future__ import annotations

from typing import Any, cast
from unittest.mock import patch

import fakeredis.aioredis
import pytest
from redis.exceptions import ResponseError
from starlette.requests import Request

from bms_core.cache.admin import build_domain_version_keys
from bms_core.config.base import BaseConfigSource
from bms_core.config.monitor_config import (
    CACHE_ALLOWED_PREFIXES_KEY,
    CACHE_REFRESH_DOMAINS_KEY,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import (
    CacheCleanFailedError,
    CacheDependencyUnavailableError,
    CachePersistentKeyForbiddenError,
    CachePrefixInvalidError,
    CachePrefixUnknownError,
    CacheRefreshFailedError,
    RedisUnavailableError,
)
from bms_core.lock.base import BaseDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.metrics.null import NullMetrics
from bms_platform.domains.monitor.api.monitor import clean_cache, get_cache_stats, refresh_cache
from bms_platform.domains.monitor.schemas.cache import MonitorCacheCleanRequest, MonitorCacheRefreshRequest
from bms_platform.domains.monitor.services.cache import (
    CACHE_CATEGORY_CACHE,
    CACHE_CATEGORY_PERSISTENT,
    CACHE_CATEGORY_UNKNOWN,
    CACHE_REASON_LOCKED,
    CACHE_STATUS_REFRESHED,
    CACHE_STATUS_SKIPPED,
    MonitorCacheService,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3647)

_TENANT = "123"
_OTHER_TENANT = "999"


class _MapSource:
    """配置源替身：按映射返回值，可模拟取数异常。"""

    def __init__(
        self,
        values: ConcurrentStableFrozenDict[str, str] | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.values: ConcurrentStableDict[str, str] = (
            ConcurrentStableDict(values) if values is not None else ConcurrentStableDict()
        )
        self.error = error

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按 `MonitorConfig.load` 约定返回命中键值。"""
        if self.error is not None:
            raise self.error
        hits: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self.values:
                hits.set(key, self.values[key])
        return hits


def _source(
    values: ConcurrentStableFrozenDict[str, str] | None = None, *, error: BaseException | None = None
) -> BaseConfigSource:
    """把替身强转为配置源契约类型。"""
    return cast("BaseConfigSource", _MapSource(values, error=error))


class _InfoRedis:
    """补齐 fakeredis 未实现的 INFO 命令包装。"""

    def __init__(self, inner: fakeredis.aioredis.FakeRedis, info: ConcurrentStableDict[str, object]) -> None:
        self._inner = inner
        self._info = info

    def __getattr__(self, name: str) -> object:
        """把其余命令转发给内层 fake 客户端。"""
        return getattr(self._inner, name)

    async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
        """返回固定内存统计映射。"""
        del args, kwargs
        return self._info


class _BrokenRedis:
    """ping 恒抛指定异常的假客户端。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    async def ping(self) -> None:
        """恒抛错。"""
        raise self._error


class _RecordingLock(BaseDistributedLock):
    """记录锁键与并发冲突的分布式锁替身。"""

    def __init__(
        self,
        *,
        busy: ConcurrentStableSet[str] | None = None,
        acquire_error: BaseException | None = None,
        release_error: BaseException | None = None,
    ) -> None:
        self.busy = busy if busy is not None else ConcurrentStableSet()
        self.acquire_error = acquire_error
        self.release_error = release_error
        self.acquired: ConcurrentStableList[str] = ConcurrentStableList()
        self.released: ConcurrentStableList[str] = ConcurrentStableList()

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """记录获取的键；配置异常抛错、busy 键返回 None。"""
        del ttl, wait
        if self.acquire_error is not None:
            raise self.acquire_error
        if key in self.busy:
            return None
        self.acquired.add(key)
        return "token"

    async def release(self, key: str, token: str) -> bool:
        """记录释放的键；可模拟释放异常。"""
        del token
        if self.release_error is not None:
            raise self.release_error
        self.released.add(key)
        return True

    async def extend(self, key: str, token: str, *, ttl: int = 30) -> bool:
        """未使用。"""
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


def _api_data(response: Any) -> Any:
    """取端点统一响应 `data`（dict 形态）。"""
    return response.data.model_dump(mode="json") if hasattr(response.data, "model_dump") else response.data


class _CacheServiceCase(PlatformUnitCase):
    """缓存服务公共前置：fakeredis + 配置源 + 当前租户上下文。"""

    async def setup_layer(self) -> None:
        """建假客户端。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.info_redis = _InfoRedis(
            self.redis,
            ConcurrentStableDict(
                {
                    "used_memory": 2048,
                    "used_memory_human": "2.00K",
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
        *,
        source: BaseConfigSource | None = None,
        lock: BaseDistributedLock | None = None,
        client: object | None = None,
    ) -> MonitorCacheService:
        """构造服务（缺省注入 info 假客户端）。"""
        return MonitorCacheService(
            client=cast("Any", client if client is not None else self.info_redis),
            config_source=source,
            lock=lock,
        )


class TestStatsService(_CacheServiceCase):
    """缓存统计服务。"""

    async def test_stats_domains_categories_and_effective_lists(self) -> None:
        """统计返回分类 / 可清理可刷新标记与配置收窄后的有效清单。"""
        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            await self.redis.set(f"bms:{tenant}:dict:zh-CN:role", "v")
            await self.redis.set("bms:global:sess:abc", "v")
            await self.redis.set(f"bms:{tenant}:zzz:1", "v")
            source = _source(
                ConcurrentStableFrozenDict(
                    {
                        CACHE_ALLOWED_PREFIXES_KEY: "form, dict ,lock,ignored",
                        CACHE_REFRESH_DOMAINS_KEY: "dict,form",
                    }
                )
            )

            view = await self.service(source=source).stats()

        assert view.scan_limit == 10000
        assert view.scanned_keys == 3
        assert view.truncated is False
        assert view.memory.used_memory_bytes == 2048
        assert list(view.allowed_prefixes) == ["dict", "form"]
        assert list(view.refresh_domains) == ["dict", "form"]
        domains = {item.domain: item for item in view.domains}
        assert domains["dict"].category == CACHE_CATEGORY_CACHE
        assert domains["dict"].cleanable is True
        assert domains["dict"].refreshable is True
        assert domains["sess"].category == CACHE_CATEGORY_PERSISTENT
        assert domains["sess"].cleanable is False
        assert domains["zzz"].category == CACHE_CATEGORY_UNKNOWN
        assert domains["zzz"].cleanable is False

    async def test_stats_dependency_unavailable_raises_93104(self) -> None:
        """Redis 异常统一 93104，不返回伪造空数据。"""
        with pytest.raises(CacheDependencyUnavailableError) as exc:
            await self.service(client=_BrokenRedis(ConnectionError("down"))).stats()

        assert exc.value.code == 93104
        assert exc.value.http_status == 503

    async def test_config_all_invalid_fails_closed(self) -> None:
        """配置非空但全部非法：有效集合为空并告警（告警计数分支）。"""
        source = _source(
            ConcurrentStableFrozenDict(
                {
                    CACHE_ALLOWED_PREFIXES_KEY: "lock,unknown",
                    CACHE_REFRESH_DOMAINS_KEY: "lock,unknown",
                }
            )
        )
        view = await self.service(source=source).stats()
        assert list(view.allowed_prefixes) == []
        assert list(view.refresh_domains) == []


class TestCleanService(_CacheServiceCase):
    """按前缀清理服务。"""

    async def test_clean_pre_validation_order_zero_delete(self) -> None:
        """形态 93102 → 持久 93103 → 白名单 / 配置 93101，前置失败零删除。"""
        await self.redis.set(f"bms:{_TENANT}:dict:x", "v")
        await self.redis.set(f"bms:{_TENANT}:sess:y", "v")
        source = _source(ConcurrentStableFrozenDict({CACHE_ALLOWED_PREFIXES_KEY: "dict"}))
        service = self.service(source=source)

        with pytest.raises(CachePrefixInvalidError) as shape_exc:
            await service.clean("")
        assert (shape_exc.value.code, shape_exc.value.http_status) == (93102, 400)

        with pytest.raises(CachePersistentKeyForbiddenError) as persistent_exc:
            await service.clean("lock")
        assert (persistent_exc.value.code, persistent_exc.value.http_status) == (93103, 403)

        with pytest.raises(CachePrefixUnknownError) as unknown_exc:
            await service.clean("config")
        assert (unknown_exc.value.code, unknown_exc.value.http_status) == (93101, 400)

        with pytest.raises(CachePrefixUnknownError):
            await service.clean("not_registered")
        assert await self.redis.dbsize() == 2

    async def test_clean_success_skips_protected_and_is_idempotent(self) -> None:
        """白名单清理成功删值键、保留版本 / 锁键；重复清理幂等 deleted=0。"""
        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            await self.redis.set(f"bms:{tenant}:dict:zh-CN:role", "v")
            await self.redis.set(f"bms:{tenant}:dict:version", "1")
            await self.redis.set(f"bms:{tenant}:dict:lock:zh-CN:role", "t")
            service = self.service()

            first = await service.clean("dict")
            second = await service.clean("dict")

        assert (first.prefix, first.scanned, first.deleted, first.skipped) == ("dict", 3, 1, 2)
        assert (second.scanned, second.deleted, second.skipped) == (2, 0, 2)

    async def test_clean_unavailable_raises_93104(self) -> None:
        """ping / 清理执行中 Redis 不可用 → 93104。"""
        with pytest.raises(CacheDependencyUnavailableError) as exc:
            await self.service(client=_BrokenRedis(RedisUnavailableError())).clean("dict")

        assert exc.value.code == 93104

    async def test_clean_non_unavailable_error_raises_93105(self) -> None:
        """ping 抛非连接类异常 → 93105。"""
        with pytest.raises(CacheCleanFailedError) as exc:
            await self.service(client=_BrokenRedis(ResponseError("bad"))).clean("dict")

        assert exc.value.code == 93105

    async def test_clean_partial_failure_raises_93105(self) -> None:
        """删除批次部分失败（failed>0）→ 93105。"""

        class _FlakyUnlink:
            def __getattr__(self, name: str) -> object:
                return getattr(self.info_redis, name)

            async def ping(self) -> None:
                return None

            async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
                del args, kwargs
                return 0, ConcurrentStableList((f"bms:{_TENANT}:dict:k",))

            async def unlink(self, *keys: str) -> object:
                del keys
                raise ResponseError("unlink failed")

        with pytest.raises(CacheCleanFailedError) as exc:
            await self.service(client=_FlakyUnlink()).clean("dict")

        assert exc.value.code == 93105
        assert exc.value.http_status == 500


class TestRefreshService(_CacheServiceCase):
    """热数据刷新服务。"""

    async def test_refresh_explicit_validation_before_execution(self) -> None:
        """显式域形态 93102 / 持久 93103 / 未登记 93101，前置失败零执行。"""
        lock = _RecordingLock()
        service = self.service(
            source=_source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"})),
            lock=lock,
        )
        for raw, error_type in (
            ("Bad*", CachePrefixInvalidError),
            ("lock", CachePersistentKeyForbiddenError),
            ("config", CachePrefixUnknownError),
        ):
            with pytest.raises(error_type):
                await service.refresh(ConcurrentStableList((raw,)))
        assert list(lock.acquired) == []

    async def test_refresh_all_registered_domains_success(self) -> None:
        """9 个登记域逐域删值键 + 版本递增；menu / tenant 使用全局锁位。"""
        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            for domain in ("dict", "config", "i18n", "menu", "help", "tenant", "permission", "dashboard", "form"):
                await self.redis.set(f"bms:{tenant}:{domain}:value", "v")
            await self.redis.set("bms:global:tenant:snapshot", "v")
            lock = _RecordingLock()
            service = self.service(lock=lock)

            view = await service.refresh()

        assert [item.status for item in view.results] == [CACHE_STATUS_REFRESHED] * 9
        assert all(item.version is not None and item.version >= 1 for item in view.results)
        assert all(item.reason is None for item in view.results)
        domains = [item.domain for item in view.results]
        assert domains == [
            "dict",
            "config",
            "i18n",
            "menu",
            "help",
            "tenant",
            "permission",
            "dashboard",
            "form",
        ]
        assert any(":global:lock:monitor:cache:refresh:menu" in key for key in lock.acquired)
        assert any(f":{tenant}:lock:monitor:cache:refresh:dict" in key for key in lock.acquired)
        assert list(lock.released) == list(lock.acquired)
        for domain in ("dict", "config", "i18n", "menu", "help", "tenant", "permission", "dashboard", "form"):
            for key in build_domain_version_keys(domain, tenant=tenant):
                assert await self.redis.exists(key) == 1
        assert await self.redis.exists(f"bms:{tenant}:dict:value") == 0
        assert await self.redis.exists("bms:global:tenant:snapshot") == 0

    async def test_refresh_explicit_domains_dedupe_and_order(self) -> None:
        """显式域去重保序，只刷新指定域。"""
        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            lock = _RecordingLock()
            view = await self.service(lock=lock).refresh(ConcurrentStableList(("form", "dict", "form")))
        assert [item.domain for item in view.results] == ["form", "dict"]
        assert len(lock.acquired) == 2

    async def test_refresh_empty_enabled_returns_empty_with_warning(self) -> None:
        """配置交集为空且未显式指定域：返回空结果、不加锁不碰 Redis。"""
        lock = _RecordingLock()
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "lock,unknown"}))
        view = await self.service(source=source, lock=lock).refresh()
        assert list(view.results) == []
        assert list(lock.acquired) == []

    async def test_refresh_busy_lock_skips_domain(self) -> None:
        """未获锁返回 skipped/locked，不报错、不删键不递增版本。"""
        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            from bms_core.lock.base import build_lock_key

            busy_key = build_lock_key(tenant=tenant, resource="monitor:cache:refresh:dict")
            lock = _RecordingLock(busy=ConcurrentStableSet((busy_key,)))
            await self.redis.set(f"bms:{tenant}:dict:value", "v")

            view = await self.service(lock=lock).refresh()

        by_domain = {item.domain: item for item in view.results}
        assert by_domain["dict"].status == CACHE_STATUS_SKIPPED
        assert by_domain["dict"].reason == CACHE_REASON_LOCKED
        assert by_domain["dict"].version is None
        assert await self.redis.exists(f"bms:{tenant}:dict:value") == 1
        assert by_domain["config"].status == CACHE_STATUS_REFRESHED

    async def test_refresh_ping_unavailable_raises_93104(self) -> None:
        """刷新入口 ping 失败 → 93104。"""
        with pytest.raises(CacheDependencyUnavailableError) as exc:
            await self.service(client=_BrokenRedis(ConnectionError("down"))).refresh()
        assert exc.value.code == 93104

    async def test_refresh_lock_acquire_error_continues_and_raises_93106(self) -> None:
        """锁获取异常记失败域并继续其余域，最终 93106。"""
        lock = _RecordingLock(acquire_error=ResponseError("lock failed"))
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with pytest.raises(CacheRefreshFailedError) as exc:
            await self.service(source=source, lock=lock).refresh()
        assert exc.value.code == 93106

    async def test_refresh_partial_delete_failure_raises_93106(self) -> None:
        """某域删除部分失败继续其余域后 93106，不静默成功。"""

        class _PartialDeleteRedis:
            def __getattr__(self, name: str) -> object:
                return getattr(self.info_redis, name)

            async def ping(self) -> None:
                return None

            async def scan(self, cursor: object = 0, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
                del kwargs
                if cursor == 0:
                    return 0, ConcurrentStableList(("bms:123:dict:k",))
                return 0, ConcurrentStableList()

            async def unlink(self, *keys: str) -> object:
                del keys
                raise ResponseError("unlink failed")

            async def incr(self, key: str) -> int:
                del key
                return 1

        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
            with pytest.raises(CacheRefreshFailedError) as exc:
                await self.service(source=source, lock=_RecordingLock(), client=_PartialDeleteRedis()).refresh()
        assert exc.value.code == 93106

    async def test_refresh_domain_exception_continues_and_raises_93106(self) -> None:
        """某域版本递增非连接异常：继续其余域，最终 93106；锁异常释放只告警。"""

        class _BumpFailingRedis:
            def __getattr__(self, name: str) -> object:
                return getattr(self.info_redis, name)

            async def ping(self) -> None:
                return None

            async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
                del args, kwargs
                return 0, ConcurrentStableList()

            async def incr(self, key: str) -> int:
                del key
                raise ResponseError("incr failed")

        # dict 失败（incr ResponseError），config 成功（用真实 fake 递增）需分开客户端较繁琐：
        # 直接断言单域失败后整体 93106；并覆盖锁释放异常告警分支。
        lock = _RecordingLock(release_error=RedisUnavailableError())
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with pytest.raises(CacheRefreshFailedError) as exc:
            await self.service(source=source, lock=lock, client=_BumpFailingRedis()).refresh()
        assert exc.value.code == 93106

    async def test_refresh_non_unavailable_error_continues_to_other_domains(self) -> None:
        """第一域非连接异常后仍尝试第二域（捕获异常分支与继续循环）。"""

        class _FirstDomainFailsRedis:
            def __getattr__(self, name: str) -> object:
                return getattr(self.info_redis, name)

            async def ping(self) -> None:
                return None

            async def scan(self, cursor: object = 0, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
                del cursor, kwargs
                return 0, ConcurrentStableList()

            async def incr(self, key: str) -> int:
                if ":dict:" in key:
                    raise ResponseError("incr failed")
                return 7

        tenant = _TENANT
        with patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=tenant):
            source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict,config"}))
            lock = _RecordingLock()
            with pytest.raises(CacheRefreshFailedError):
                await self.service(source=source, lock=lock, client=_FirstDomainFailsRedis()).refresh()
        assert len(lock.acquired) == 2
        assert len(lock.released) == 2

    async def test_refresh_unavailable_during_domain_raises_93104(self) -> None:
        """刷新某域执行中 Redis 不可用 → 立即 93104（不转 93106）。"""

        class _UnavailableOnIncr:
            def __getattr__(self, name: str) -> object:
                return getattr(self.info_redis, name)

            async def ping(self) -> None:
                return None

            async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
                del args, kwargs
                return 0, ConcurrentStableList()

            async def incr(self, key: str) -> int:
                del key
                raise RedisUnavailableError()

        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with pytest.raises(CacheDependencyUnavailableError) as exc:
            await self.service(source=source, lock=_RecordingLock(), client=_UnavailableOnIncr()).refresh()
        assert exc.value.code == 93104

    async def test_refresh_default_null_lock(self) -> None:
        """未注入锁时使用占位锁（NullDistributedLock）仍可完成刷新。"""
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        view = await self.service(source=source).refresh()
        assert view.results[0].domain == "dict"

    async def test_refresh_lock_acquire_unavailable_raises_93104(self) -> None:
        """锁获取时 Redis 不可用 → 立即 93104（不转 93106）。"""
        lock = _RecordingLock(acquire_error=RedisUnavailableError())
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with pytest.raises(CacheDependencyUnavailableError) as exc:
            await self.service(source=source, lock=lock).refresh()
        assert exc.value.code == 93104


class TestCacheEndpoints(PlatformUnitCase):
    """端点函数直调：读审计声明、统一响应封装、可选请求体与异常码。"""

    async def setup_layer(self) -> None:
        """建假客户端。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.info_redis = _InfoRedis(
            self.redis,
            ConcurrentStableDict(
                {
                    "used_memory": 1,
                    "used_memory_human": "1B",
                    "maxmemory": 0,
                    "maxmemory_human": "0B",
                    "maxmemory_policy": "noeviction",
                }
            ),
        )

    async def cleanup_layer(self) -> None:
        """清理假客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()

    async def test_get_cache_stats_marks_audit_read(self) -> None:
        """统计端点：统一响应 + 读审计声明。"""
        with patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis):
            request = _request()
            response = await get_cache_stats(request, _source(), NullMetrics())

        assert response.code == 0
        assert _api_data(response)["scan_limit"] == 10000
        assert request.scope["state"]["audit_read"] is True

    async def test_clean_cache_endpoint_returns_counts(self) -> None:
        """清理端点：统一响应并回传计数。"""
        with (
            patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis),
            patch("bms_platform.domains.monitor.services.cache.current_tenant_id_str", return_value=None),
        ):
            response = await clean_cache(MonitorCacheCleanRequest(prefix="dict"), _source(), NullMetrics())

        assert response.code == 0
        assert _api_data(response)["prefix"] == "dict"

    async def test_clean_cache_endpoint_raises_on_invalid_prefix(self) -> None:
        """清理端点：非法前缀直接抛 93102。"""
        with pytest.raises(CachePrefixInvalidError):
            await clean_cache(MonitorCacheCleanRequest(prefix=""), _source(), NullMetrics())

    async def test_refresh_cache_endpoint_optional_body_and_explicit_domains(self) -> None:
        """刷新端点：可省略请求体 / 显式域，按配置生效域执行。"""
        source = _source(ConcurrentStableFrozenDict({CACHE_REFRESH_DOMAINS_KEY: "dict"}))
        with patch("bms_core.cache.admin.shared_async_client", return_value=self.info_redis):
            response_none = await refresh_cache(source, NullDistributedLock(), NullMetrics())
            response_req = await refresh_cache(
                source,
                NullDistributedLock(),
                NullMetrics(),
                MonitorCacheRefreshRequest(domains=ConcurrentStableList(("dict",))),
            )

        assert _api_data(response_none)["results"][0]["domain"] == "dict"
        assert _api_data(response_req)["results"][0]["domain"] == "dict"
