"""远程租户源读穿三防接入专项（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

import asyncio
import json
from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.cache.readthrough import CacheGuardOptions, CacheReadState
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import (
    MultipleActiveTenantsError,
    ServiceUnavailableError,
    TenantNotFoundError,
    TenantSuspendedError,
)
from bms_core.db.tenant_registry import (
    TenantSnapshot,
    snapshot_cache_key,
    tenant_lock_key,
    tenant_version_key,
)
from bms_core.db.tenant_remote import RemoteTenantSource
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_core.servicecall.base import ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3660)


def _response(status: int, payload: object | None = None) -> ServiceResponse:
    """构造统一响应。"""
    content = b"" if payload is None else json.dumps(payload).encode("utf-8")
    return ServiceResponse(status_code=status, content=content)


def _snapshot(**overrides: object) -> TenantSnapshot:
    """构造注册快照。"""
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"code": "demo", "name": "演示租户", "tenant_id": 1, "db_basis": "demo"}
    )
    payload.update(overrides)
    return TenantSnapshot.from_payload(cast("Any", payload))


def _ok(snapshot: TenantSnapshot | None = None) -> ServiceResponse:
    """构造 2xx 快照响应。"""
    return _response(200, {"code": 0, "data": dict((snapshot or _snapshot()).to_payload())})


def _active(items: ConcurrentStableList[object]) -> ServiceResponse:
    """构造启用租户清单响应。"""
    return _response(200, {"code": 0, "data": {"items": list(items)}})


class _StubClient:
    """按序返回响应并记录请求的客户端替身。"""

    def __init__(self, *responses: ServiceResponse) -> None:
        self._responses: ConcurrentStableList[ServiceResponse] = ConcurrentStableList(responses)
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录并返回下一个响应。"""
        self.requests.add(request)
        return self._responses.pop(0)


class _SlowClient:
    """首次调用阻塞在事件上（并发单次回源用例）。"""

    def __init__(self, response: ServiceResponse) -> None:
        self._response = response
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """首次阻塞；释放后返回固定响应。"""
        del request
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return self._response


class _FailingVersionCache(MemoryCacheRegion):
    """版本键读取抛错的内存区域替身。"""

    auto_register = False

    async def aget(self, key: str) -> object | None:
        """版本键读抛错，其余委托内存区域。"""
        if key == tenant_version_key():
            raise OSError("version down")
        return await super().aget(key)


class _BumpFailCache(MemoryCacheRegion):
    """版本键递增抛错的内存区域替身。"""

    auto_register = False

    async def aincrease(self, key: str) -> int:
        """递增抛错。"""
        del key
        raise OSError("bump down")


class TestRemoteNegativeCache(UnitCase):
    """未知租户 / 无启用租户 / 空清单负缓存与版本键。"""

    def test_lock_key_shape(self) -> None:
        """租户锁键同域 `lock:` 前缀。"""
        assert tenant_lock_key("code", "demo") == "bms:global:tenant:lock:code:demo"

    async def test_unknown_tenant_negative_cache_avoids_contract(self) -> None:
        """未知租户（404）写缺失信封，第二次不再调用契约。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_response(404))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache, options=CacheGuardOptions())
        with pytest.raises(TenantNotFoundError):
            await source.by_code("ghost")
        cached = cache.get(snapshot_cache_key("code", "ghost"))
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["missing"] is True
        with pytest.raises(TenantNotFoundError):
            await source.by_code("ghost")
        assert len(client.requests) == 1
        assert isinstance(source._readthrough, object)

    async def test_single_active_none_negative_cache(self) -> None:
        """无启用租户写缺失信封，第二次不再调用契约。"""
        cache = MemoryCacheRegion(domain="tenant")
        response = _response(404, {"code": int(ErrorCode.TENANT_NOT_FOUND)})
        client = _StubClient(response)
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        assert await source.single_active() is None
        assert await source.single_active() is None
        assert len(client.requests) == 1
        cached = cache.get(snapshot_cache_key("default", "active"))
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["missing"] is True

    async def test_active_tenants_empty_negative_cache(self) -> None:
        """空清单写缺失信封，第二次返回空列表且不回源。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_active(ConcurrentStableList()))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        assert await source.active_tenants() == ConcurrentStableList()
        assert await source.active_tenants() == ConcurrentStableList()
        assert len(client.requests) == 1
        cached = cache.get(snapshot_cache_key("default", "active-list"))
        assert isinstance(cached, dict)
        assert cast("dict[str, Any]", cached)["missing"] is True

    async def test_version_bump_and_version_read_failures(self) -> None:
        """版本键递增 / 读取异常降级；非法版本按 0。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_ok(), _ok())
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        assert await source.bump_version() == 1
        assert await source.bump_version() == 2
        assert await cache.aget(tenant_version_key()) == 2
        cache.set(tenant_version_key(), "bad", 60)
        assert await source._version() == 0
        cache.set(tenant_version_key(), True, 60)
        assert await source._version() == 0

        failing = _FailingVersionCache(domain="tenant")
        failing_source = RemoteTenantSource(client=cast("Any", _StubClient(_ok())), cache=failing)
        assert await failing_source._version() == 0
        assert (await failing_source.by_code("demo")).code == "demo"

        bump_fail = _BumpFailCache(domain="tenant")
        assert await RemoteTenantSource(client=cast("Any", _StubClient()), cache=bump_fail).bump_version() == 0
        assert await RemoteTenantSource(client=cast("Any", _StubClient())).bump_version() == 0


class TestRemoteDirtyPayload(UnitCase):
    """旧载荷 / 脏内层 / 缺失信封与失效分支。"""

    async def test_resolve_dirty_inner_payload_reloads(self) -> None:
        """信封内层非法触发删键并重取一次。"""
        cache = MemoryCacheRegion(domain="tenant")
        key = snapshot_cache_key("code", "demo")
        for dirty in (
            {"v": 0, "missing": False, "value": "not-a-mapping"},
            {"v": 0, "missing": False, "value": {"name": "无编码"}},
        ):
            cache.set(key, dirty, 60)
            client = _StubClient(_ok())
            source = RemoteTenantSource(client=cast("Any", client), cache=cache)
            context = await source.by_code("demo")
            assert context.code == "demo"
            assert len(client.requests) == 1

    async def test_resolve_missing_envelope_returns_not_found_without_contract(self) -> None:
        """缺失信封（EMPTY_HIT）直接命中负缓存。"""
        cache = MemoryCacheRegion(domain="tenant")
        key = snapshot_cache_key("code", "ghost")
        cache.set(key, {"v": 0, "missing": True}, 60)
        client = _StubClient()
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        with pytest.raises(TenantNotFoundError):
            await source.by_code("ghost")
        assert len(client.requests) == 0

    async def test_single_active_dirty_payload_reloads(self) -> None:
        """单一启用租户脏内层删键重取。"""
        cache = MemoryCacheRegion(domain="tenant")
        cache.set(snapshot_cache_key("default", "active"), {"v": 0, "missing": False, "value": "x"}, 60)
        client = _StubClient(_ok())
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        assert (await source.single_active()) is not None
        assert len(client.requests) == 1

    async def test_active_tenants_dirty_payloads_and_missing_envelope(self) -> None:
        """清单脏载荷逐类删键重取；缺失信封返回空列表。"""
        cache = MemoryCacheRegion(domain="tenant")
        key = snapshot_cache_key("default", "active-list")
        item = dict(_snapshot().to_payload())
        dirty_cases = (
            {"v": 0, "missing": False, "value": "not-a-mapping"},
            {"v": 0, "missing": False, "value": {"items": "x"}},
            {"v": 0, "missing": False, "value": {"items": ["x"]}},
            {"v": 0, "missing": False, "value": {"items": [{"name": "无编码"}]}},
        )
        for dirty in dirty_cases:
            cache.set(key, dirty, 60)
            client = _StubClient(_active(ConcurrentStableList([item])))
            source = RemoteTenantSource(client=cast("Any", client), cache=cache)
            contexts = await source.active_tenants()
            assert [ctx.code for ctx in contexts] == ["demo"]
            assert len(client.requests) == 1

        cache.set(key, {"v": 0, "missing": True}, 60)
        source = RemoteTenantSource(client=cast("Any", _StubClient()), cache=cache)
        assert await source.active_tenants() == ConcurrentStableList()

    async def test_invalidate_deletes_only_requested_keys(self) -> None:
        """失效按编码 / 域名 / 主键删值键。"""
        cache = MemoryCacheRegion(domain="tenant")
        source = RemoteTenantSource(client=cast("Any", _StubClient()), cache=cache)
        for kind, value in (("code", "demo"), ("domain", "d"), ("id", "1")):
            cache.set(snapshot_cache_key(kind, value), {"v": 0, "missing": True}, 60)
        await source.invalidate("demo", domain="d", tenant_id="1")
        for kind, value in (("code", "demo"), ("domain", "d"), ("id", "1")):
            assert cache.get(snapshot_cache_key(kind, value)) is None


class TestRemoteLockSkipAndMetrics(UnitCase):
    """互斥等待跳过兜底、并发单次回源与指标域标签。"""

    async def test_lock_skip_fallback_for_all_three_paths(self) -> None:
        """未获锁等待超时：三类路径直接调 loader 兜底且不写缓存。"""
        cache = MemoryCacheRegion(domain="tenant")
        options = CacheGuardOptions(lock_wait_seconds=0.0)
        item = dict(_snapshot().to_payload())
        await cache.aacquire_refill_lock(tenant_lock_key("code", "demo"), "holder", 60)
        await cache.aacquire_refill_lock(tenant_lock_key("default", "active"), "holder", 60)
        await cache.aacquire_refill_lock(tenant_lock_key("default", "active-list"), "holder", 60)
        source = RemoteTenantSource(
            client=cast("Any", _StubClient(_ok(), _ok(), _active(ConcurrentStableList([item])))),
            cache=cache,
            options=options,
        )
        assert (await source.by_code("demo")).code == "demo"
        assert (await source.single_active()) is not None
        assert [ctx.code for ctx in await source.active_tenants()] == ["demo"]
        assert cache.get(snapshot_cache_key("code", "demo")) is None
        assert cache.get(snapshot_cache_key("default", "active")) is None
        assert cache.get(snapshot_cache_key("default", "active-list")) is None

    async def test_concurrent_same_key_loads_once(self) -> None:
        """同键并发首次未命中仅调用契约一次。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _SlowClient(_ok())
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        first = asyncio.create_task(source.by_code("demo"))
        await client.entered.wait()
        second = asyncio.create_task(source.by_code("demo"))
        client.release.set()
        results = await asyncio.gather(first, second)
        assert [ctx.code for ctx in results] == ["demo", "demo"]
        assert client.calls == 1

    async def test_metrics_domain_and_contract_failures_not_cached(self) -> None:
        """指标域为 tenant；契约不可达原样上抛且不写负缓存。"""
        metrics = PrometheusMetrics("platform")
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_ok(), _ok())
        source = RemoteTenantSource(client=cast("Any", client), cache=cache, metrics=metrics)
        await source.by_code("demo")
        await source.by_code("demo")
        rendered, content_type = metrics.render() or (b"", "")
        text = rendered.decode("utf-8")
        assert "text/plain" in content_type
        assert 'domain="tenant"' in text
        assert 'result="loaded"' in text
        assert 'result="hit"' in text
        assert cache.get(snapshot_cache_key("code", "demo")) is not None

        bad_cache = MemoryCacheRegion(domain="tenant")
        failing = RemoteTenantSource(
            client=cast("Any", _StubClient(_response(500))), cache=bad_cache, metrics=PrometheusMetrics("platform")
        )
        with pytest.raises(ServiceUnavailableError):
            await failing.by_code("demo")
        assert bad_cache.get(snapshot_cache_key("code", "demo")) is None
        assert CacheReadState.MISSING.value == "missing"

    async def test_suspended_paths_and_ambiguous_not_cached(self) -> None:
        """停用仍回收并抛错；多启用租户异常不写负缓存。"""
        cache = MemoryCacheRegion(domain="tenant")
        suspended = RemoteTenantSource(client=cast("Any", _StubClient(_ok(_snapshot(status="suspended")))), cache=cache)
        with pytest.raises(TenantSuspendedError):
            await suspended.by_code("demo")
        ambiguous = _response(409, {"code": int(ErrorCode.TENANT_SCOPE_AMBIGUOUS)})
        ambiguous_cache = MemoryCacheRegion(domain="tenant")
        with pytest.raises(MultipleActiveTenantsError):
            await RemoteTenantSource(client=cast("Any", _StubClient(ambiguous)), cache=ambiguous_cache).single_active()
        assert ambiguous_cache.get(snapshot_cache_key("default", "active")) is None
