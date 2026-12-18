"""db 租户上下文与注册快照（Kiwi 2615）：解析链、来源形态校验、快照载荷。

为什么「形态先于取数」值得逐条钉住：请求侧的脏值（IP 直连、超长「id」、非法域名）一旦被当成
租户来源，就会派生出非法库名（`bms_platform_127.0.0.1`）并冒泡 5xx；正确的表现是**等同未提供
来源**，按兜底策略决定回演示租户还是 4xx 拒绝。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.context import (
    reset_current_tenant,
    reset_current_tenant_id,
    reset_tenant_context,
    set_current_tenant,
    set_current_tenant_id,
    set_tenant_context,
)
from bms_core.core.exceptions import ConfigError, TenantNotFoundError
from bms_core.db.tenant import (
    DEFAULT_DEFERRED_PATHS,
    DEFAULT_EXEMPT_PATHS,
    DEMO_TENANT,
    TenantContext,
    current_tenant_context,
    current_tenant_id_str,
    get_tenant,
    is_deferred_path,
    is_exempt_path,
    is_local_hostname,
    is_tenant_code,
    is_tenant_domain,
    is_tenant_id,
    parse_tenant_db_key,
    resolve_request_tenant,
    tenant_hostname,
)
from bms_core.db.tenant_registry import (
    ACTIVE_STATUS,
    TENANT_VERSION_KEY,
    TenantSnapshot,
    _tenant_id,
    snapshot_cache_key,
    to_tenant_context,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2616)

DEMO_ID = 9000000000000000001
"""演示用租户主键（雪花 id 形态）。"""


class _StubLookup:
    """租户源替身：记录调用并按配置返回 / 抛错。"""

    def __init__(self, *, result: TenantContext | None = None, missing: bool = False) -> None:
        """初始化。

        Args:
            result: 返回的上下文。
            missing: 是否抛「未知租户」。
        """
        self._result = result
        self._missing = missing
        self.calls: ConcurrentStableList[tuple[str, str, bool]] = ConcurrentStableList()

    def _answer(self, kind: str, value: str, readonly: bool) -> TenantContext:
        """记录并给出结果。

        Args:
            kind: 来源类型。
            value: 来源值。
            readonly: 只读通道。

        Returns:
            TenantContext: 上下文。

        Raises:
            TenantNotFoundError: 构造时要求未命中。
        """
        self.calls.add((kind, value, readonly))
        if self._missing:
            raise TenantNotFoundError(f"未知租户：{value}")
        assert self._result is not None
        return self._result

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按编码取上下文。

        Args:
            code: 租户编码。
            readonly: 只读通道。

        Returns:
            TenantContext: 上下文。
        """
        return self._answer("code", code, readonly)

    async def by_domain(self, domain: str, *, readonly: bool = False) -> TenantContext:
        """按域名取上下文。

        Args:
            domain: 子域名。
            readonly: 只读通道。

        Returns:
            TenantContext: 上下文。
        """
        return self._answer("domain", domain, readonly)

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按主键取上下文。

        Args:
            tenant_id: 主键字符串。
            readonly: 只读通道。

        Returns:
            TenantContext: 上下文。
        """
        return self._answer("id", tenant_id, readonly)


class TestTenantShapes(UnitCase):
    """键反解、编码 / 主键 / 域名形态、主机名与路径判定。"""

    async def test_parse_tenant_db_key(self) -> None:
        """相对键与全限定键都能反解出编码；非租户键即拒。"""
        assert parse_tenant_db_key("tenant_demo") == "demo"
        assert parse_tenant_db_key("tenant_identity_demo") == "demo"
        with pytest.raises(ConfigError, match="非租户数据源键"):
            parse_tenant_db_key("platform")

    async def test_code_and_id_patterns(self) -> None:
        """编码字母开头、≤64；主键纯数字、≤39 位（126 位雪花口径）。"""
        assert is_tenant_code("demo") is True
        assert is_tenant_code("") is False
        assert is_tenant_code("1demo") is False
        assert is_tenant_code("a" * 65) is False
        assert is_tenant_id("123") is True
        assert is_tenant_id("12a") is False
        assert is_tenant_id("") is False
        assert is_tenant_id("1" * 40) is False

    async def test_domain_pattern(self) -> None:
        """域名须 ≥ 两段且总长 ≤ 253。"""
        assert is_tenant_domain("demo.bms.example.com") is True
        assert is_tenant_domain("a.b") is True
        assert is_tenant_domain("single") is False
        assert is_tenant_domain("") is False
        assert is_tenant_domain("a." + "b" * 252) is False

    async def test_local_hostname_detection(self) -> None:
        """空值 / `localhost` / IP 字面量（v4 / v6）都算本机主机名。"""
        assert is_local_hostname("") is True
        assert is_local_hostname("localhost") is True
        assert is_local_hostname("LOCALHOST.localdomain") is True
        assert is_local_hostname("127.0.0.1") is True
        assert is_local_hostname("::1") is True
        assert is_local_hostname("demo.bms.example.com") is False

    async def test_tenant_hostname_extraction(self) -> None:
        """Host 去端口 / 去方括号；三段以上合法域名才算带子域名。"""
        assert tenant_hostname(None) is None
        assert tenant_hostname("") is None
        assert tenant_hostname("localhost:8000") is None
        assert tenant_hostname("127.0.0.1:8000") is None
        assert tenant_hostname("[::1]:8000") is None
        assert tenant_hostname("example.com") is None
        assert tenant_hostname("bad host") is None
        assert tenant_hostname("demo.bms.example.com:8443") == "demo.bms.example.com"
        assert tenant_hostname("bms.example.com") == "bms.example.com"

    async def test_exempt_and_deferred_paths(self) -> None:
        """豁免精确匹配；延迟路径按「相等或前缀 + `/`」匹配。"""
        assert is_exempt_path("/healthz") is True
        assert is_exempt_path("/api/v1/users") is False
        assert is_deferred_path("/api/v1/captcha") is True
        assert is_deferred_path("/api/v1/captcha/scenes/login/policy") is True
        assert is_deferred_path("/api/v1/captchaX") is False
        assert is_exempt_path("/custom", ConcurrentStableList(["/custom"])) is True
        assert is_deferred_path("/v1/a/b", ConcurrentStableList(["/v1/a"])) is True
        assert len(DEFAULT_EXEMPT_PATHS) > 0 and len(DEFAULT_DEFERRED_PATHS) > 0


class TestTenantAccessors(UnitCase):
    """上下文取值器：完整上下文优先、仅编码次之、最后回落演示租户。"""

    async def test_current_tenant_context_prefers_full_context(self) -> None:
        """完整上下文直接返回；仅编码时按编码派生库键；都没有回落演示租户。"""
        assert current_tenant_context() is DEMO_TENANT
        token = set_current_tenant("acme")
        try:
            derived = current_tenant_context()
            assert derived.code == "acme"
            assert derived.db_key == "tenant_acme"
        finally:
            reset_current_tenant(token)
        full = TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=DEMO_ID)
        token = set_tenant_context(full)
        try:
            assert current_tenant_context() is full
        finally:
            reset_tenant_context(token)

    async def test_current_tenant_id_str(self) -> None:
        """主键：完整上下文优先；无主键回落上下文变量；都没有为空。"""
        assert current_tenant_id_str() is None
        token = set_current_tenant_id("77")
        try:
            assert current_tenant_id_str() == "77"
        finally:
            reset_current_tenant_id(token)
        without_id = TenantContext(code="demo", db_key="tenant_demo", name="演示租户")
        token = set_tenant_context(without_id)
        try:
            assert current_tenant_id_str() is None
        finally:
            reset_tenant_context(token)
        with_id = TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=DEMO_ID)
        token = set_tenant_context(with_id)
        try:
            assert current_tenant_id_str() == str(DEMO_ID)
        finally:
            reset_tenant_context(token)


class TestResolveChain(UnitCase):
    """解析链：子域名 → 请求头（编码 / 主键）→ 令牌主键；形态非法等同未提供。"""

    async def test_exempt_path_returns_none(self) -> None:
        """豁免路径不解析租户。"""
        assert await resolve_request_tenant(path="/healthz") is None

    async def test_sources_and_readonly_variants(self) -> None:
        """三类来源 × 常规 / 只读通道都按对应方法取数，参数原样透传。"""
        resolved = TenantContext(code="demo", db_key="tenant_demo", name="演示租户")
        for readonly in (False, True):
            lookup = _StubLookup(result=resolved)
            assert (
                await resolve_request_tenant(
                    path="/api/v1/users",
                    host="demo.bms.example.com",
                    source=cast("Any", lookup),
                    readonly=readonly,
                )
                is resolved
            )
            assert (
                await resolve_request_tenant(
                    path="/api/v1/users", header="demo", source=cast("Any", lookup), readonly=readonly
                )
                is resolved
            )
            assert (
                await resolve_request_tenant(
                    path="/api/v1/users", header=str(DEMO_ID), source=cast("Any", lookup), readonly=readonly
                )
                is resolved
            )
            assert (
                await resolve_request_tenant(
                    path="/api/v1/users",
                    token_tenant_id=str(DEMO_ID),
                    source=cast("Any", lookup),
                    readonly=readonly,
                )
                is resolved
            )
            assert [call[0] for call in lookup.calls] == ["domain", "code", "id", "id"]
            assert all(call[2] is readonly for call in lookup.calls)

    async def test_invalid_shapes_are_treated_as_missing(self) -> None:
        """形态非法的来源值不送租户源（`1bad` / 超长主键），按无来源回落。"""
        lookup = _StubLookup(result=TenantContext(code="demo", db_key="tenant_demo", name="演示租户"))
        resolved = await resolve_request_tenant(
            path="/api/v1/users",
            host="127.0.0.1",
            header="1bad",
            token_tenant_id="9" * 40,
            source=cast("Any", lookup),
        )
        assert len(lookup.calls) == 1
        assert lookup.calls[0][0] == "code"
        assert resolved is not None and resolved.code == "demo"

    async def test_no_source_uses_builtin_demo_only(self) -> None:
        """未装配租户源时只有编码来源可用，且仅演示租户；主键来源直接拒。"""
        assert await resolve_request_tenant(path="/api/v1/users", header="demo") is DEMO_TENANT
        with pytest.raises(TenantNotFoundError, match="未知租户"):
            await resolve_request_tenant(path="/api/v1/users", header="acme")
        with pytest.raises(TenantNotFoundError, match="缺少租户源"):
            await resolve_request_tenant(path="/api/v1/users", header=str(DEMO_ID))

    async def test_deferred_path_without_fallback_returns_none(self) -> None:
        """免登录链路无来源且不回落演示租户 → 置空放行（不硬拒）。"""
        assert (
            await resolve_request_tenant(path="/api/v1/captcha/scenes/login/policy", allow_demo_fallback=False) is None
        )

    async def test_missing_source_without_fallback_raises(self) -> None:
        """非延迟路径无来源且不回落 → 拒绝。"""
        with pytest.raises(TenantNotFoundError, match="未提供租户标识"):
            await resolve_request_tenant(path="/api/v1/users", allow_demo_fallback=False)

    async def test_fallback_paths(self) -> None:
        """回落：无源给演示租户；有源按演示编码查，查不到仍给演示租户。"""
        assert await resolve_request_tenant(path="/api/v1/users") is DEMO_TENANT
        found = _StubLookup(result=TenantContext(code="demo", db_key="tenant_demo", name="演示租户"))
        found_result = await resolve_request_tenant(path="/api/v1/users", source=cast("Any", found))
        assert found_result is not None and found_result.code == "demo"
        missing = _StubLookup(missing=True)
        assert await resolve_request_tenant(path="/api/v1/users", source=cast("Any", missing)) is DEMO_TENANT


class TestGetTenantDependency(UnitCase):
    """请求级依赖：请求态优先；键缺失时就地按同一编排解析。"""

    def _request(self, *, state: ConcurrentStableDict[str, Any], settings: Settings | None, source: Any) -> Request:
        """拼请求（应用槽位只放配置与租户源）。

        Args:
            state: 请求态（可能已含 `tenant`）。
            settings: 应用配置；None 表示不带该槽位。
            source: 租户源。

        Returns:
            Request: 请求对象。
        """
        app_state: Any = SimpleNamespace(settings=settings, tenant_source=source)
        if settings is None:
            app_state = SimpleNamespace(tenant_source=source)
        app = SimpleNamespace(state=app_state)
        scope: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {
                "type": "http",
                "app": app,
                "state": dict(state),
                "headers": [],
                "method": "GET",
                "path": "/api/v1/users",
                "query_string": b"",
                "scheme": "http",
                "server": ("test", 80),
                "client": ("test", 1),
            }
        )
        return Request(cast("Any", scope))

    async def test_request_state_wins(self) -> None:
        """请求态已有租户（含 None）时直接返回，不重复解析。"""
        resolved = TenantContext(code="demo", db_key="tenant_demo", name="演示租户")
        request = self._request(state=ConcurrentStableDict({"tenant": resolved}), settings=None, source=None)
        assert await get_tenant(request) is resolved
        empty = self._request(state=ConcurrentStableDict({"tenant": None}), settings=None, source=None)
        assert await get_tenant(empty) is None

    async def test_resolves_from_settings_and_source(self) -> None:
        """请求态无租户时按配置的路径清单与租户源解析。"""
        cfg = Settings()
        # test 配置按生产基线对齐（`allow_demo_fallback=false`）；本用例验证豁免路径与回落分支。
        cfg.tenant.allow_demo_fallback = True
        cfg.tenant.exempt_paths = ConcurrentStableList(["/api/v1/users"])
        request = self._request(state=ConcurrentStableDict(), settings=cfg, source=None)
        assert await get_tenant(request) is None
        cfg.tenant.exempt_paths = ConcurrentStableList(["/healthz"])
        lookup = _StubLookup(result=TenantContext(code="demo", db_key="tenant_demo", name="演示租户"))
        request = self._request(state=ConcurrentStableDict(), settings=cfg, source=lookup)
        resolved = await get_tenant(request)
        assert resolved is not None and resolved.code == "demo"

    async def test_without_settings_uses_defaults(self) -> None:
        """应用未带配置槽位时按内置路径清单与「允许回落」解析。"""
        request = self._request(state=ConcurrentStableDict(), settings=None, source=None)
        assert await get_tenant(request) is DEMO_TENANT


class TestTenantRegistry(UnitCase):
    """注册快照：载荷往返、主键归一、缓存键与上下文派生。"""

    async def test_snapshot_payload_round_trip(self) -> None:
        """载荷附版本戳；往返后字段一致（含字符串主键归一为整数）。"""
        snapshot = TenantSnapshot(
            code="demo",
            name="演示租户",
            domain="demo.bms.example.com",
            expire_at="2027-01-01",
            tenant_id=DEMO_ID,
            db_basis="demo-basis",
        )
        payload = snapshot.to_payload(version=3)
        assert payload["version"] == 3
        restored = TenantSnapshot.from_payload(ConcurrentStableDict(dict(payload)))
        assert restored == snapshot
        plain = snapshot.to_payload()
        assert "version" not in plain
        from_contract = TenantSnapshot.from_payload(
            ConcurrentStableDict({"code": "demo", "tenant_id": str(DEMO_ID), "db_basis": "demo-basis"})
        )
        assert from_contract.tenant_id == DEMO_ID
        assert from_contract.name == "demo"
        assert from_contract.status == ACTIVE_STATUS
        assert from_contract.db_basis == "demo-basis"

    async def test_snapshot_rejects_missing_or_blank_code(self) -> None:
        """缺 `code` / `code` 为空即非法（缓存损坏按未命中处理的上游依据）。"""
        with pytest.raises(KeyError):
            TenantSnapshot.from_payload(ConcurrentStableDict({"name": "x"}))
        with pytest.raises(KeyError):
            TenantSnapshot.from_payload(ConcurrentStableDict({"code": ""}))

    async def test_payload_fallbacks(self) -> None:
        """`db_basis` 非字符串时回落编码；主键形态非法归为 None。"""
        snapshot = TenantSnapshot.from_payload(
            ConcurrentStableDict({"code": "demo", "db_basis": 123, "tenant_id": True})
        )
        assert snapshot.db_basis == "demo"
        assert snapshot.tenant_id is None

    async def test_tenant_id_normalization(self) -> None:
        """主键归一：bool 不算、int 直取、数字串转换、其它 None。"""
        assert _tenant_id(True) is None
        assert _tenant_id(DEMO_ID) == DEMO_ID
        assert _tenant_id(str(DEMO_ID)) == DEMO_ID
        assert _tenant_id("not-a-number") is None
        assert _tenant_id(None) is None

    async def test_cache_key_and_context_derivation(self) -> None:
        """缓存键租户位取 `global`；上下文库键按库名基派生（缺失回落编码）。"""
        assert snapshot_cache_key("code", "demo") == "bms:global:tenant:code:demo"
        assert TENANT_VERSION_KEY == "bms:global:tenant:version"
        with_basis = to_tenant_context(TenantSnapshot(code="demo", name="演示", db_basis="demo-basis"))
        assert with_basis.db_key == "tenant_demo-basis"
        without_basis = to_tenant_context(TenantSnapshot(code="demo", name="演示"))
        assert without_basis.db_key == "tenant_demo"
