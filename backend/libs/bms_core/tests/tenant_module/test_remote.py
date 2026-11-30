"""租户模块门禁远端实现与缓存降级（Kiwi 3049）。

为什么钉住：真实门禁是「tenant 服务内部契约 + 本地缓存 + fail-open」——缓存键或 TTL 写错会让
模块开关长期不生效；失败不 fail-open 则 tenant 服务一抖全站 403；把非法回包当「已开通」与当
「未开通」的处置也必须明确（本域口径一律 fail-open 为已开通）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from collections.abc import Iterable

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tenant_module.base import (
    TENANT_MODULE_STATE_ABSENT,
    TENANT_MODULE_STATE_DISABLED,
    TENANT_MODULE_STATE_ENABLED,
)
from bms_core.tenant_module.remote import (
    REMOTE_TENANT_MODULE_GATE,
    RemoteTenantModuleGate,
    build_remote_gate,
    tenant_module_cache_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3049)

_OPTIONAL_MODULE = "pur"


class _StubClient(BaseServiceClient):
    """按预设响应回包或抛错的客户端（记录每次请求）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None, raises: bool = False) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化）。
            raises: 是否直接抛错。
        """
        self._status_code = status_code
        self._payload = payload
        self._raises = raises
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            ConnectionError: 预设抛错时。
        """
        self.requests.add(request)
        if self._raises:
            raise ConnectionError("tenant service down")
        content = b"" if self._payload is None else json.dumps(self._payload).encode("utf-8")
        return ServiceResponse(status_code=self._status_code, content=content)


def _ok(enabled: Iterable[str] | None = None, disabled: Iterable[str] | None = None) -> object:
    """构造成功响应体。

    Args:
        enabled: 已启用模块。
        disabled: 已停用模块。

    Returns:
        object: `{code: 0, data: {enabled, disabled}}`。
    """
    return {"code": 0, "data": {"enabled": list(enabled or ()), "disabled": list(disabled or ())}}


class TestRemoteGateState(UnitCase):
    """状态取数：放行范围、回源与三态。"""

    async def test_non_optional_module_is_enabled_without_request(self) -> None:
        """非可勾选模块：恒启用，不回源。"""
        stub = _StubClient(payload=_ok())
        gate = RemoteTenantModuleGate(client=stub)

        assert await gate.state(tenant_id=1, tenant_code="demo", module_key="platform") == TENANT_MODULE_STATE_ENABLED
        assert not stub.requests

    async def test_non_positive_tenant_is_absent_without_request(self) -> None:
        """租户主键非正（无租户上下文）：视为未开通，不回源。"""
        stub = _StubClient(payload=_ok())
        gate = RemoteTenantModuleGate(client=stub)

        assert (
            await gate.state(tenant_id=0, tenant_code=None, module_key=_OPTIONAL_MODULE) == TENANT_MODULE_STATE_ABSENT
        )
        assert not stub.requests

    async def test_three_states_from_remote(self) -> None:
        """回源后按启用 / 停用 / 未开通三态回答。"""
        stub = _StubClient(payload=_ok(enabled=["pur"], disabled=["pay"]))
        gate = RemoteTenantModuleGate(client=stub)

        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pur") == TENANT_MODULE_STATE_ENABLED
        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pay") == TENANT_MODULE_STATE_DISABLED
        assert await gate.state(tenant_id=1, tenant_code=None, module_key="sale") == TENANT_MODULE_STATE_ABSENT

    async def test_request_targets_internal_status_contract(self) -> None:
        """回源请求：租户服务内部状态出口，租户位与查询参数齐全。"""
        stub = _StubClient(payload=_ok())
        gate = RemoteTenantModuleGate(client=stub)

        await gate.state(tenant_id=7, tenant_code="demo", module_key=_OPTIONAL_MODULE)

        request = stub.requests[0]
        assert request.service == "tenant"
        assert request.path == "/api/v1/tenant/internal/modules/status"
        assert request.tenant_id == "demo"
        assert request.query is not None
        assert dict(request.query) == {"tenant_id": "7"}
        assert list(request.policy.scopes) == ["tenant_module"]


class TestRemoteGateCache(UnitCase):
    """缓存命中 / 写回 / 关闭缓存。"""

    async def test_hit_returns_from_cache_without_request(self) -> None:
        """缓存有值：直接回填，不回源。"""
        cache = MemoryCacheRegion(domain="memory")
        cache.set(tenant_module_cache_key(1, cache), {"enabled": ["pur"], "disabled": ["pay"]})
        stub = _StubClient(payload=_ok())
        gate = RemoteTenantModuleGate(client=stub, cache=cache)

        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pur") == TENANT_MODULE_STATE_ENABLED
        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pay") == TENANT_MODULE_STATE_DISABLED
        assert not stub.requests

    async def test_miss_writes_sorted_payload(self) -> None:
        """未命中：回源一次并写回（载荷按名称排序，便于比对）。"""
        cache = MemoryCacheRegion(domain="memory")
        stub = _StubClient(payload=_ok(enabled=["sale", "pur"], disabled=["pay"]))
        gate = RemoteTenantModuleGate(client=stub, cache=cache, ttl=30)

        await gate.state(tenant_id=1, tenant_code=None, module_key="pur")
        await gate.state(tenant_id=1, tenant_code=None, module_key="pay")

        assert len(stub.requests) == 1
        cached = cache.get(tenant_module_cache_key(1, cache))
        assert cached == {"enabled": ["pur", "sale"], "disabled": ["pay"]}

    async def test_without_cache_every_call_hits_remote(self) -> None:
        """未配缓存域：每次回源。"""
        stub = _StubClient(payload=_ok(enabled=["pur"]))
        gate = RemoteTenantModuleGate(client=stub)

        await gate.state(tenant_id=1, tenant_code=None, module_key="pur")
        await gate.state(tenant_id=1, tenant_code=None, module_key="pur")

        assert len(stub.requests) == 2

    async def test_zero_ttl_disables_cache(self) -> None:
        """TTL 为 0：不读不写缓存（每次回源）。"""
        cache = MemoryCacheRegion(domain="memory")
        stub = _StubClient(payload=_ok(enabled=["pur"]))
        gate = RemoteTenantModuleGate(client=stub, cache=cache, ttl=0)

        await gate.state(tenant_id=1, tenant_code=None, module_key="pur")
        await gate.state(tenant_id=1, tenant_code=None, module_key="pur")

        assert len(stub.requests) == 2
        assert cache.get(tenant_module_cache_key(1, cache)) is None

    async def test_non_mapping_cache_value_is_ignored(self) -> None:
        """缓存里是脏值（非映射）：视为未命中并重新回源。"""
        cache = MemoryCacheRegion(domain="memory")
        cache.set(tenant_module_cache_key(1, cache), "garbage")
        stub = _StubClient(payload=_ok(enabled=["pur"]))
        gate = RemoteTenantModuleGate(client=stub, cache=cache)

        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pur") == TENANT_MODULE_STATE_ENABLED
        assert len(stub.requests) == 1


class TestRemoteGateFailOpen(UnitCase):
    """失败降级：一律 fail-open 为已启用。"""

    async def test_unreachable_service_is_enabled(self) -> None:
        """下游抛错：视为已启用（只影响模块拦截层）。"""
        gate = RemoteTenantModuleGate(client=_StubClient(raises=True))

        assert (
            await gate.state(tenant_id=1, tenant_code=None, module_key=_OPTIONAL_MODULE) == TENANT_MODULE_STATE_ENABLED
        )

    @pytest.mark.parametrize(
        ("status_code", "payload"),
        (
            (503, None),
            (200, ["not-an-object"]),
            (200, {"code": 1}),
            (200, {"code": 0}),
            (200, {"code": 0, "data": {"enabled": "pur", "disabled": []}}),
            (200, {"code": 0, "data": {"enabled": ["pur"], "disabled": "pay"}}),
        ),
    )
    async def test_invalid_responses_are_enabled(self, status_code: int, payload: object) -> None:
        """非 2xx / 非对象 / 业务码非 0 / 缺 data / 列表字段非法：一律视为已启用。"""
        gate = RemoteTenantModuleGate(client=_StubClient(status_code=status_code, payload=payload))

        assert (
            await gate.state(tenant_id=1, tenant_code=None, module_key=_OPTIONAL_MODULE) == TENANT_MODULE_STATE_ENABLED
        )

    async def test_tuple_lists_are_accepted(self) -> None:
        """列表字段为元组（旧对端形态）同样接受。"""
        payload = {"code": 0, "data": {"enabled": ("pur",), "disabled": ()}}
        gate = RemoteTenantModuleGate(client=_StubClient(payload=payload))

        assert await gate.state(tenant_id=1, tenant_code=None, module_key="pur") == TENANT_MODULE_STATE_ENABLED

    async def test_non_string_items_are_coerced(self) -> None:
        """列表元素非字符串：按字符串归一（不因脏数据整体降级）。"""
        payload = {"code": 0, "data": {"enabled": [123], "disabled": []}}
        gate = RemoteTenantModuleGate(client=_StubClient(payload=payload))

        assert await gate.state(tenant_id=1, tenant_code=None, module_key="123") == TENANT_MODULE_STATE_ENABLED


class TestCacheKeyAndBuilder(UnitCase):
    """缓存键与装配构造。"""

    def test_bare_key_and_region_key(self) -> None:
        """未给缓存域：裸键；给了：按域与全局租户拼前缀。"""
        cache = MemoryCacheRegion(domain="memory")

        assert tenant_module_cache_key(9) == "tenant_modules:9"
        assert tenant_module_cache_key(9, cache) == cache.build_key("tenant_modules:9", tenant="global")

    def test_builder_reads_ttl_from_settings(self) -> None:
        """装配期按 `[tenant_module].ttl` 构造门禁。"""
        settings = Settings.model_validate({"app": {"name": "bms"}, "tenant_module": {"provider": "remote", "ttl": 12}})
        stub = _StubClient(payload=_ok())
        cache = MemoryCacheRegion(domain="memory")

        gate = build_remote_gate(settings, stub, cache)

        assert isinstance(gate, RemoteTenantModuleGate)
        assert gate._ttl == 12
        assert gate._cache is cache
        assert REMOTE_TENANT_MODULE_GATE == "remote"
