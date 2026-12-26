"""db 远程租户源（Kiwi 2616）：契约取数 + 缓存版本比对 + 失败分支映射。

为什么失败分支要逐条钉：这层的每个「不抛错」都可能让脏来源派生出非法库名或让停用租户继续
读写——未知租户必须 4xx、停用要先回收引擎再拒、契约不可达在非开发环境必须冒泡而不是静默兜底，
「不可达 + 来源不可作编码」还要降级成 4xx 而不是 5xx。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import (
    MultipleActiveTenantsError,
    ServiceUnavailableError,
    TenantNotFoundError,
    TenantSuspendedError,
)
from bms_core.db import tenant_source as source_module
from bms_core.db.tenant_registry import TENANT_VERSION_KEY, TenantSnapshot, snapshot_cache_key
from bms_core.db.tenant_remote import (
    ACTIVE_TENANTS_PATH,
    SINGLE_ACTIVE_PATH,
    TENANT_REGISTRY_PATH,
    RemoteTenantSource,
    _payload_code,
    _payload_data,
    register_remote_tenant_source,
)
from bms_core.servicecall.base import ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase
from tests_support.component_app import LocalComponentAppMixin

pytestmark = pytest.mark.kiwi_id(2617)

TENANT_ID = 9000000000000000001
"""演示用租户主键（雪花 id 形态）。"""


def _response(status: int, payload: object | None = None) -> ServiceResponse:
    """构造统一响应（非空载荷序列化为 JSON 字节）。

    Args:
        status: HTTP 状态码。
        payload: 响应体对象（None 表示空体）。

    Returns:
        ServiceResponse: 响应实例。
    """
    content = b"" if payload is None else json.dumps(payload).encode("utf-8")
    return ServiceResponse(status_code=status, content=content)


def _ok(snapshot: TenantSnapshot) -> ServiceResponse:
    """构造 2xx 单条快照响应。

    Args:
        snapshot: 注册快照。

    Returns:
        ServiceResponse: 响应实例。
    """
    return _response(200, {"code": 0, "data": dict(snapshot.to_payload())})


def _snapshot(**overrides: object) -> TenantSnapshot:
    """构造注册快照。

    Args:
        **overrides: 覆盖字段。

    Returns:
        TenantSnapshot: 快照。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"code": "demo", "name": "演示租户", "tenant_id": TENANT_ID, "db_basis": "demo"}
    )
    payload.update(overrides)
    return TenantSnapshot.from_payload(cast("Any", payload))


class _StubClient:
    """服务间调用客户端替身：按序返回预置响应并记录请求。"""

    def __init__(self, *responses: ServiceResponse) -> None:
        """初始化。

        Args:
            *responses: 依次返回的响应。
        """
        self._responses: ConcurrentStableList[ServiceResponse] = ConcurrentStableList(responses)
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回下一个响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预置响应。
        """
        self.requests.add(request)
        return self._responses.pop(0)


class _ReleaseRecorder:
    """停用租户的引擎回收回调替身。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def __call__(self, db_basis: str) -> None:
        """记录被回收的库名基。

        Args:
            db_basis: 库名基。
        """
        self.calls.add(db_basis)


class TestRemoteFetch(UnitCase):
    """契约取数：三条来源路径、状态码映射、载荷解析。"""

    async def test_single_snapshot_by_code_domain_id(self) -> None:
        """编码 / 域名 / 主键三条路径都打到同一契约，查询参数按类型区分。"""
        client = _StubClient(_ok(_snapshot()), _ok(_snapshot()), _ok(_snapshot()))
        source = RemoteTenantSource(client=cast("Any", client))
        assert (await source.by_code("demo")).db_key == "tenant_demo"
        assert (await source.by_domain("demo.bms.example.com")).code == "demo"
        assert (await source.by_id(str(TENANT_ID))).code == "demo"
        assert [request.path for request in client.requests] == [TENANT_REGISTRY_PATH] * 3
        assert dict(client.requests[0].query or {}) == {"code": "demo"}
        assert dict(client.requests[1].query or {}) == {"domain": "demo.bms.example.com"}
        assert dict(client.requests[2].query or {}) == {"tenant_id": str(TENANT_ID)}

    async def test_status_mapping(self) -> None:
        """404 → 未知租户；403 → 停用；其它非 2xx → 契约不可达；载荷缺 data → 契约不可达。"""
        not_found = RemoteTenantSource(client=cast("Any", _StubClient(_response(404))))
        with pytest.raises(TenantNotFoundError, match="未知租户"):
            await not_found.by_code("ghost")
        forbidden = RemoteTenantSource(client=cast("Any", _StubClient(_response(403))))
        with pytest.raises(TenantSuspendedError, match="租户不可用"):
            await forbidden.by_code("demo")
        broken = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))))
        with pytest.raises(ServiceUnavailableError, match="契约调用失败"):
            await broken.by_code("demo")
        no_data = RemoteTenantSource(client=cast("Any", _StubClient(_response(200, {"code": 0}))))
        with pytest.raises(ServiceUnavailableError, match="缺少 data"):
            await no_data.by_code("demo")
        bad_data = RemoteTenantSource(
            client=cast("Any", _StubClient(_response(200, {"code": 0, "data": {"name": "无编码"}})))
        )
        with pytest.raises(ServiceUnavailableError, match="响应非法"):
            await bad_data.by_code("demo")

    async def test_payload_helpers(self) -> None:
        """载荷助手：`data` 非对象即拒；业务码非整数为 None。"""
        assert _payload_data(_response(200, {"data": {"code": "demo"}})) == {"code": "demo"}
        with pytest.raises(ServiceUnavailableError, match="缺少 data"):
            _payload_data(_response(204))
        assert _payload_code(_response(200, {"code": 80001})) == int(ErrorCode.TENANT_NOT_FOUND)
        assert _payload_code(_response(200, {"code": "80001"})) is None
        assert _payload_code(_response(204)) is None


class TestTenantStatusGate(UnitCase):
    """状态判定：停用先回收引擎再拒；只读通道照常返回。"""

    async def test_suspended_releases_engine_then_raises(self) -> None:
        """常规路径：先按库名基回收引擎，再抛停用。"""
        release = _ReleaseRecorder()
        source = RemoteTenantSource(
            client=cast("Any", _StubClient(_ok(_snapshot(status="suspended", db_basis="demo-basis")))),
            release=release,
        )
        with pytest.raises(TenantSuspendedError, match="租户已停用"):
            await source.by_code("demo")
        assert release.calls == ConcurrentStableList(["demo-basis"])

    async def test_suspended_without_release_callback(self) -> None:
        """未注入回收回调时只拒，不调用任何回收。"""
        source = RemoteTenantSource(client=cast("Any", _StubClient(_ok(_snapshot(status="suspended")))))
        with pytest.raises(TenantSuspendedError, match="租户已停用"):
            await source.by_code("demo")

    async def test_readonly_channel_returns_suspended_context(self) -> None:
        """只读通道（管理面）照常返回上下文，状态透出。"""
        release = _ReleaseRecorder()
        source = RemoteTenantSource(
            client=cast("Any", _StubClient(_ok(_snapshot(status="suspended")))), release=release
        )
        context = await source.by_code("demo", readonly=True)
        assert context.status == "suspended"
        assert release.calls == ConcurrentStableList()


class TestRemoteCache(UnitCase):
    """缓存：版本戳比对、陈旧即回源、失效与无缓存退化。"""

    async def test_cache_hit_avoids_contract(self) -> None:
        """命中且版本一致时不回源。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_ok(_snapshot()))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        await source.by_code("demo")
        await source.by_code("demo")
        assert len(client.requests) == 1

    async def test_version_bump_forces_refetch(self) -> None:
        """全局版本变化后缓存视为陈旧，重新回源。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_ok(_snapshot()), _ok(_snapshot(name="改名后")))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        await source.by_code("demo")
        assert await source.bump_version() == 1
        refreshed = await source.by_code("demo")
        assert refreshed.name == "改名后"
        assert len(client.requests) == 2

    async def test_cache_payload_corruption_is_miss(self) -> None:
        """旧载荷 / 缺信封 / 内层缺字段一律按未命中（重新回源且不抛错）。"""
        cache = MemoryCacheRegion(domain="tenant")
        key = snapshot_cache_key("code", "demo")
        for dirty in ("not-a-mapping", {"version": 0}, {"v": 0, "value": {"name": "无编码"}, "missing": False}):
            cache.set(key, dirty, 60)
            client = _StubClient(_ok(_snapshot()))
            source = RemoteTenantSource(client=cast("Any", client), cache=cache)
            context = await source.by_code("demo")
            assert context.code == "demo"
            if dirty == "not-a-mapping":
                assert len(client.requests) == 1
            else:
                assert len(client.requests) == 1
        assert TENANT_VERSION_KEY.endswith("tenant:version")

    async def test_invalidate_deletes_all_indexes(self) -> None:
        """失效入口按编码 / 域名 / 主键逐个删键（无缓存时为空操作）。"""
        cache = MemoryCacheRegion(domain="tenant")
        source = RemoteTenantSource(client=cast("Any", _StubClient()), cache=cache)
        await source.invalidate("demo", domain="demo.bms.example.com", tenant_id=str(TENANT_ID))
        assert cache.get(snapshot_cache_key("code", "demo")) is None
        assert cache.get(snapshot_cache_key("domain", "demo.bms.example.com")) is None
        assert cache.get(snapshot_cache_key("id", str(TENANT_ID))) is None
        await source.invalidate()
        await RemoteTenantSource(client=cast("Any", _StubClient())).invalidate("demo")

    async def test_without_cache_always_fetches(self) -> None:
        """未配置缓存域时每次回源。"""
        client = _StubClient(_ok(_snapshot()), _ok(_snapshot()))
        source = RemoteTenantSource(client=cast("Any", client), cache=None)
        await source.by_code("demo")
        await source.by_code("demo")
        assert len(client.requests) == 2


class TestContractUnavailable(UnitCase):
    """契约不可达：开发兜底 / 生产冒泡 / 不可作编码的来源降级 4xx。"""

    async def test_production_raises(self) -> None:
        """不允许兜底时错误原样冒泡。"""
        source = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))))
        with pytest.raises(ServiceUnavailableError):
            await source.by_code("demo")

    async def test_dev_fallback_builds_context_from_code(self) -> None:
        """开发兜底：来源值可作编码时构造最小上下文。"""
        source = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))), allow_fallback=True)
        context = await source.by_code("demo")
        assert context.code == "demo"

    async def test_dev_fallback_rejects_non_code_sources(self) -> None:
        """域名 / 非法编码不可作兜底（避免派生非法库名），按未命中返回 4xx。"""
        source = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))), allow_fallback=True)
        with pytest.raises(TenantNotFoundError, match="不可用作租户编码"):
            await source.by_domain("demo.bms.example.com")
        broken = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))), allow_fallback=True)
        with pytest.raises(TenantNotFoundError, match="不可用作租户编码"):
            await broken.by_code("1bad")


class TestSingleAndDirectory(UnitCase):
    """唯一启用租户与启用清单：业务码归一、缓存、状态判定。"""

    async def test_single_active_success_and_cache(self) -> None:
        """2xx → 上下文；命中缓存后不再回源。"""
        cache = MemoryCacheRegion(domain="tenant")
        client = _StubClient(_response(200, {"code": 0, "data": dict(_snapshot().to_payload())}))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        assert (await source.single_active()) is not None
        assert (await source.single_active()) is not None
        assert len(client.requests) == 1
        assert client.requests[0].path == SINGLE_ACTIVE_PATH

    async def test_single_active_no_tenant(self) -> None:
        """业务码 80001 → 无启用租户返回 None。"""
        response = _response(404, {"code": int(ErrorCode.TENANT_NOT_FOUND)})
        source = RemoteTenantSource(client=cast("Any", _StubClient(response)))
        assert await source.single_active() is None

    async def test_single_active_ambiguous(self) -> None:
        """业务码 80004 → 多启用租户异常。"""
        response = _response(409, {"code": int(ErrorCode.TENANT_SCOPE_AMBIGUOUS)})
        source = RemoteTenantSource(client=cast("Any", _StubClient(response)))
        with pytest.raises(MultipleActiveTenantsError):
            await source.single_active()

    async def test_single_active_other_failures(self) -> None:
        """其余非 2xx / 2xx 但载荷非法 → 契约不可达。"""
        server_error = RemoteTenantSource(client=cast("Any", _StubClient(_response(500))))
        with pytest.raises(ServiceUnavailableError, match="契约调用失败"):
            await server_error.single_active()
        bad_body = RemoteTenantSource(client=cast("Any", _StubClient(_response(200, {"code": 0, "data": {}}))))
        with pytest.raises(ServiceUnavailableError, match="响应非法"):
            await bad_body.single_active()

    async def test_single_active_suspended(self) -> None:
        """唯一启用租户若已停用：先回收引擎再拒。"""
        release = _ReleaseRecorder()
        response = _response(200, {"code": 0, "data": dict(_snapshot(status="suspended").to_payload())})
        source = RemoteTenantSource(client=cast("Any", _StubClient(response)), release=release)
        with pytest.raises(TenantSuspendedError):
            await source.single_active()
        assert release.calls == ConcurrentStableList(["demo"])

    async def test_single_active_suspended_without_release(self) -> None:
        """唯一启用租户已停用且未注入回收回调：直接拒，不调用回收。"""
        response = _response(200, {"code": 0, "data": dict(_snapshot(status="suspended").to_payload())})
        source = RemoteTenantSource(client=cast("Any", _StubClient(response)))
        with pytest.raises(TenantSuspendedError, match="租户已停用"):
            await source.single_active()

    async def test_active_tenants_without_cache(self) -> None:
        """未配置缓存域时每次回源（写缓存路径为空操作）。"""
        items = [dict(_snapshot().to_payload())]
        client = _StubClient(
            _response(200, {"code": 0, "data": {"items": items}}),
            _response(200, {"code": 0, "data": {"items": items}}),
        )
        source = RemoteTenantSource(client=cast("Any", client), cache=None)
        assert [item.code for item in await source.active_tenants()] == ["demo"]
        assert [item.code for item in await source.active_tenants()] == ["demo"]
        assert len(client.requests) == 2

    async def test_active_tenants_list_and_cache(self) -> None:
        """启用清单：解析 `items` 数组；再次读取命中缓存。"""
        cache = MemoryCacheRegion(domain="tenant")
        items = [dict(_snapshot().to_payload()), dict(_snapshot(code="acme", db_basis="acme").to_payload())]
        client = _StubClient(_response(200, {"code": 0, "data": {"items": items}}))
        source = RemoteTenantSource(client=cast("Any", client), cache=cache)
        contexts = await source.active_tenants()
        assert [item.code for item in contexts] == ["demo", "acme"]
        again = await source.active_tenants()
        assert [item.code for item in again] == ["demo", "acme"]
        assert len(client.requests) == 1
        assert client.requests[0].path == ACTIVE_TENANTS_PATH

    async def test_active_tenants_failures(self) -> None:
        """非 2xx、缺 items、元素非对象、元素缺 code 一律契约不可达。"""
        cases = (
            _response(500),
            _response(200, {"code": 0, "data": {}}),
            _response(200, {"code": 0, "data": {"items": ["x"]}}),
            _response(200, {"code": 0, "data": {"items": [{"name": "无编码"}]}}),
        )
        for response in cases:
            source = RemoteTenantSource(client=cast("Any", _StubClient(response)))
            with pytest.raises(ServiceUnavailableError):
                await source.active_tenants()

    async def test_list_cache_corruption_is_miss(self) -> None:
        """清单缓存旧载荷 / 脏内层一律按未命中或回源重建。"""
        cache = MemoryCacheRegion(domain="tenant")
        key = snapshot_cache_key("default", "active-list")
        for dirty in (
            "not-a-mapping",
            {"v": 0, "missing": False, "value": {"items": "x"}},
            {"v": 0, "missing": False, "value": {"items": ["x"]}},
            {"v": 0, "missing": False, "value": {"items": [{"name": "无编码"}]}},
        ):
            cache.set(key, dirty, 60)
            client = _StubClient(_response(200, {"code": 0, "data": {"items": []}}))
            source = RemoteTenantSource(client=cast("Any", client), cache=cache)
            assert await source.active_tenants() == ConcurrentStableList()
        empty_cache = MemoryCacheRegion(domain="tenant")
        assert (
            await RemoteTenantSource(
                client=cast("Any", _StubClient(_response(200, {"code": 0, "data": {"items": []}}))), cache=empty_cache
            ).active_tenants()
            == ConcurrentStableList()
        )


class TestAssemblyRegistration(LocalComponentAppMixin, UnitCase):
    """装配登记：工厂按配置构造远程源（局部组件应用壳，回收走真实引擎注册表）。"""

    async def test_factory_builds_source(self) -> None:
        """`remote` 工厂解析服务客户端、注入缓存 TTL 与回收回调。"""
        registry = self.app.state.engine_registry
        cfg = Settings()
        cfg.tenant.resolve_cache_ttl = 45
        cfg.app.env = "dev"
        cfg.tenant.allow_demo_fallback = True
        factory = source_module._LOOKUP_FACTORIES.get("remote")
        assert factory is not None
        built = factory(settings=cfg, registry=registry, cache=None, session_factory=None)
        assert isinstance(built, RemoteTenantSource)
        assert built._cache_ttl == 45
        assert built._allow_fallback is True
        assert built._release == registry.release
        # 重复登记按同名覆盖（不新增实现名）
        register_remote_tenant_source()
        names = list(source_module.registered_tenant_sources())
        assert names.count("remote") == 1
        assert callable(source_module._LOOKUP_FACTORIES.get("remote"))
