"""免登录链路的租户解析（登录 / 找回密码共用）：请求体 → 请求上下文 → 唯一启用租户。

三条口径必须分开验：**宽松请求体**（未知编码视为未提供、继续解析，不揭示租户存在性）、
**唯一启用兜底**（恰好一个才采用，多个抛 `20007`）、**上下文优先**（子域名 / `X-Tenant-ID`
命中即用，不再回源）。停用 / 契约不可达照常上抛，不吞错。
"""

from __future__ import annotations

# 租户源替身只实现被测解析路径用到的方法（`by_code` / `single_active`），不整套实现 `TenantLookup`。
# pyright: reportArgumentType=false
import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import MultipleActiveTenantsError, NeedTenantError, TenantSuspendedError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext, TenantNotFoundError
from bms_identity.api.tenancy import resolve_request_tenant
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3445)

_DEMO = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户", tenant_id=1001)
_ACME = TenantContext(code="acme", db_key=build_tenant_db_key("acme"), name="示例租户", tenant_id=2002)


class _Source:
    """可编排的租户源替身（只实现解析链用到的两路）。"""

    def __init__(
        self,
        *,
        by_code: ConcurrentStableDict[str, TenantContext] | None = None,
        single: TenantContext | None = None,
        single_error: Exception | None = None,
        suspended: bool = False,
    ) -> None:
        """初始化。

        Args:
            by_code: 编码 → 租户上下文。
            single: 唯一启用租户（None 表示没有）。
            single_error: `single_active` 抛出的异常（优先于 `single`）。
            suspended: `by_code` 是否抛停用错误。
        """
        self._by_code = by_code or ConcurrentStableDict()
        self._single = single
        self._single_error = single_error
        self._suspended = suspended
        self.calls: ConcurrentStableDict[str, int] = ConcurrentStableDict()

    def _count(self, name: str) -> None:
        """记录调用次数。

        Args:
            name: 方法名。
        """
        self.calls.set(name, self.calls.get(name, 0) + 1)

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按编码取租户。

        Args:
            code: 租户编码。
            readonly: 只读通道（未使用）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantSuspendedError: 配置为停用。
            TenantNotFoundError: 编码未登记。
        """
        del readonly
        self._count("by_code")
        if self._suspended:
            raise TenantSuspendedError("租户已停用")
        tenant = self._by_code.get(code)
        if tenant is None:
            raise TenantNotFoundError(f"未知租户：{code}")
        return tenant

    async def single_active(self) -> TenantContext | None:
        """取唯一启用租户。

        Returns:
            TenantContext | None: 唯一启用租户。

        Raises:
            Exception: 配置的 `single_error`。
        """
        self._count("single_active")
        if self._single_error is not None:
            raise self._single_error
        return self._single


class TestResolveRequestTenant(ServiceUnitCase):
    """解析优先级与失败语义。"""

    async def test_body_tenant_wins(self) -> None:
        """请求体携带已登记编码 → 直接采用（不再看上下文与兜底）。"""
        source = _Source(by_code=ConcurrentStableDict({"acme": _ACME}))

        tenant = await resolve_request_tenant("acme", _DEMO, source)

        assert tenant is _ACME
        assert source.calls.get("single_active") is None

    async def test_unknown_body_tenant_falls_through(self) -> None:
        """未知请求体编码视为未提供（继续用上下文），不揭示租户存在性。"""
        source = _Source()

        tenant = await resolve_request_tenant("ghost", _DEMO, source)

        assert tenant is _DEMO

    async def test_single_active_fallback(self) -> None:
        """无请求体、无上下文时，唯一启用租户被采用。"""
        source = _Source(single=_ACME)

        tenant = await resolve_request_tenant(None, None, source)

        assert tenant is _ACME

    async def test_multiple_active_raises_need_tenant(self) -> None:
        """启用租户不唯一 → 20007（需要用户补租户标识）。"""
        source = _Source(single_error=MultipleActiveTenantsError("多个启用租户"))

        with pytest.raises(NeedTenantError):
            await resolve_request_tenant(None, None, source)

    async def test_no_tenant_at_all_raises_not_found(self) -> None:
        """无任何来源且无启用租户 → 租户不存在（沿用既有失败语义）。"""
        source = _Source(single=None)

        with pytest.raises(TenantNotFoundError):
            await resolve_request_tenant(None, None, source)

    async def test_context_skips_fallback(self) -> None:
        """请求上下文命中即用（子域名 / `X-Tenant-ID` 优先于唯一启用兜底）。"""
        source = _Source(single=_ACME)

        tenant = await resolve_request_tenant(None, _DEMO, source)

        assert tenant is _DEMO
        assert source.calls.get("single_active") is None

    async def test_suspended_tenant_propagates(self) -> None:
        """请求体编码命中但租户停用 → 原样上抛（不降级为「未提供」）。"""
        source = _Source(suspended=True)

        with pytest.raises(TenantSuspendedError):
            await resolve_request_tenant("demo", None, source)

    async def test_empty_body_string_treated_as_absent(self) -> None:
        """空串请求体等同未提供（前端清空输入框的场景）。"""
        source = _Source(single=_DEMO)

        tenant = await resolve_request_tenant("", None, source)

        assert tenant is _DEMO
