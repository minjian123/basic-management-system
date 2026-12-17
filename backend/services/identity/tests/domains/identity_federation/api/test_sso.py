"""SSO 登录端点：入口清单 / 授权跳转 / 授权 URL / 回调闭环。

端点层只做三件事：解析生效租户（无租户不报错、多启用租户不回码）、拼响应（`302` 或 JSON + cookie）、
失败按配置分流（配了 `failure_redirect` 就跳转，否则抛统一错误体）。装配态流程状态存储是占位实现
（`consume` 恒 None），故回调两态一律直调端点并注入内存实现——不替换引擎 / 会话。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.responses import RedirectResponse

from bms_core.api.deps import (
    get_realtime_publisher,
    get_service_client,
    get_session_security,
    get_session_store,
    get_user_token_issuer,
)
from bms_core.core.exceptions import MultipleActiveTenantsError, SsoProviderNotFoundError
from bms_core.db.tenant import TenantNotFoundError
from bms_core.lock.null import NullDistributedLock
from bms_core.schemas.common import ApiResponse
from bms_identity.domains.identity_federation.api import sso as sso_api
from tests_support.identity import (
    OIDC_TEST_ISSUER,
    MemoryIdpStateStore,
    RecordingOutbox,
    ScriptedRateLimiter,
    app_scope,
    build_request,
    install_mock_transport,
)
from tests_support.service_cases import IdentityDualSessionCase

# 用例直调端点私有件（`_resolve_sso_tenant` / `_success_response` / `_failure_response` / `_with_query`），
# 并以最小命名空间对象替代 FastAPI `Request` 与结果值对象（只取两三个字段）。
# pyright: reportPrivateUsage=false
# pyright: reportArgumentType=false
# pyright: reportUnknownMemberType=false

pytestmark = pytest.mark.kiwi_id(3470)

_BASE = "/api/v1/auth/sso"


class _Case(IdentityDualSessionCase):
    """本文件共用：租户源 / 直调端点 / 假请求。"""

    def source(self) -> Any:
        """取装配态假租户源（`demo ↔ 1001`、`acme ↔ 2002`）。

        Returns:
            Any: 租户源。
        """
        return self.app.state.tenant_source

    def request(self, *, path: str = f"{_BASE}/providers") -> Any:
        """构造最小请求（只带 app，端点经 `request.app.state` 取配置）。

        Args:
            path: 请求路径。

        Returns:
            Any: `Request` 实例。
        """
        return build_request(self.app, path=path, method="GET")

    async def authorize_url(self, memo: MemoryIdpStateStore, *, idp_key: str | None = None) -> Any:
        """直调授权 URL 端点（注入内存状态存储）。

        Args:
            memo: 内存流程状态存储。
            idp_key: IdP 标识（缺省本用例默认行）。

        Returns:
            Any: 端点响应（`ApiResponse`）。
        """
        request = self.request(path=f"{_BASE}/{idp_key or self.key('idp')}/authorize-url")
        with app_scope(self.app):
            return await sso_api.authorize_url(
                request,
                idp_key or self.key("idp"),
                None,
                self.source(),
                memo,
                ScriptedRateLimiter(),
                NullDistributedLock(),
                RecordingOutbox(),
                get_service_client(request),
                "demo",
            )

    async def callback(
        self,
        memo: MemoryIdpStateStore,
        *,
        state: str,
        code: str | None = "auth-code",
        error: str | None = None,
    ) -> Any:
        """直调回调端点（注入内存状态存储与真实签发构件）。

        Args:
            memo: 内存流程状态存储。
            state: 流程状态。
            code: IdP 回传授权码。
            error: IdP 回传错误。

        Returns:
            Any: 端点响应（`Response`）。
        """
        request = self.request(path=f"{_BASE}/{self.key('idp')}/callback")
        with app_scope(self.app):
            return await sso_api.callback(
                request,
                self.key("idp"),
                None,
                self.source(),
                memo,
                ScriptedRateLimiter(),
                NullDistributedLock(),
                RecordingOutbox(),
                get_service_client(request),
                get_user_token_issuer(request),
                get_session_security(request),
                get_session_store(request),
                get_realtime_publisher(request),
                state,
                code,
                None,
                error,
            )


class TestProviders(_Case):
    """入口清单。"""

    async def test_empty_when_no_tenant_resolvable(self) -> None:
        """无参数、无上下文且无法唯一解析 → 空清单（不报错，前端整块不渲染）。

        装配态 `get_tenant` 会把匿名请求回落到演示租户，故本分支只能直调端点（上下文与参数都为空）
        驱动 `except MultipleActiveTenantsError`。
        """
        request = self.request()

        with app_scope(self.app):
            result = await sso_api.providers(
                request,
                None,
                self.source(),
                MemoryIdpStateStore(),
                ScriptedRateLimiter(),
                NullDistributedLock(),
                RecordingOutbox(),
                get_service_client(request),
                None,
            )

        assert isinstance(result, ApiResponse)
        assert result.data is not None
        assert result.data.items == []  # premise: own-data 无租户可解析时不返回任何租户行

    async def test_lists_own_enabled_providers(self) -> None:
        """按租户参数列出启用行（停用行不出现）。"""
        await self.create_identity_provider(suffix="p1", sort=10)
        await self.create_identity_provider(suffix="p2", sort=20)
        await self.create_identity_provider(suffix="p3", sort=0, status="disabled")

        response = await self.http.get(f"{_BASE}/providers", params={"tenant": "demo"})

        self.assert_no_error(response)
        items = response.json()["data"]["items"]
        mine = [item for item in items if self.ns.owns(item["idp_key"])]
        assert [item["idp_key"] for item in mine] == [self.key("p1"), self.key("p2")]


class TestAuthorize(_Case):
    """授权跳转与授权 URL。"""

    async def test_authorize_redirects(self) -> None:
        """`/authorize` 直接 `302` 到外部授权端点（局部组件直调，注入 MockTransport）。"""
        from bms_core.api.deps import get_service_client as resolve_service_client

        await self.create_identity_provider(suffix="idp")
        install_mock_transport(self.monkeypatch, sso_api)
        request = self.request(path=f"{_BASE}/{self.key('idp')}/authorize")
        with app_scope(self.app):
            response = await sso_api.authorize(
                request,
                self.key("idp"),
                None,
                self.source(),
                MemoryIdpStateStore(),
                ScriptedRateLimiter(),
                NullDistributedLock(),
                RecordingOutbox(),
                resolve_service_client(request),
                "demo",
            )

        assert response.status_code == 302
        assert response.headers["location"].startswith(f"{OIDC_TEST_ISSUER}/authorize?")

    async def test_authorize_url_json(self) -> None:
        """`/authorize-url` 回 JSON 三段（URL / state / 有效期；局部组件直调）。"""
        from bms_core.api.deps import get_service_client as resolve_service_client

        await self.create_identity_provider(suffix="idp")
        install_mock_transport(self.monkeypatch, sso_api)
        request = self.request(path=f"{_BASE}/{self.key('idp')}/authorize-url")
        with app_scope(self.app):
            result = await sso_api.authorize_url(
                request,
                self.key("idp"),
                None,
                self.source(),
                MemoryIdpStateStore(),
                ScriptedRateLimiter(),
                NullDistributedLock(),
                RecordingOutbox(),
                resolve_service_client(request),
                "demo",
            )

        assert isinstance(result, ApiResponse)
        data = result.data
        assert data is not None
        assert data.authorize_url.startswith(f"{OIDC_TEST_ISSUER}/authorize?")
        assert data.state
        assert data.expires_in == 300

    async def test_direct_authorize_url(self) -> None:
        """直调形态与 HTTP 同口径（便于后续回调用例复用同一状态存储）。"""
        await self.create_identity_provider(suffix="idp")
        install_mock_transport(self.monkeypatch, sso_api)
        memo = MemoryIdpStateStore()

        result = await self.authorize_url(memo)

        assert isinstance(result, ApiResponse)
        assert result.data is not None
        assert memo.saved

    async def test_authorize_missing_provider(self) -> None:
        """IdP 不存在 → 20051 / 404。"""
        response = await self.http.get(_BASE + "/absent/authorize-url", params={"tenant": "demo"})

        self.assert_error(response, code=20051, status=404)


class TestCallback(_Case):
    """回调闭环（成功跳转 / 失败分流）。"""

    async def test_success_sets_cookie_and_tenant(self) -> None:
        """成功：回 JSON（未配成功跳转）+ 下发 refresh cookie。"""
        from tests_support.identity import create_user_row

        await self.create_identity_provider(suffix="idp")
        user = await create_user_row(self.session, username=self.ns.code("sso"), name="SSO 用户")
        await self.create_user_identity(
            suffix="map", idp_suffix="idp", external_id="case-external-subject", user_id=user.id
        )
        install_mock_transport(self.monkeypatch, sso_api)
        memo = MemoryIdpStateStore()
        issued = await self.authorize_url(memo)
        state = str(issued.data.state)

        response = await self.callback(memo, state=state)

        assert response.status_code == 200
        body = response.body.decode()
        assert '"tenant":"demo"' in body
        cookies = [value.decode() for name, value in response.raw_headers if name.lower() == b"set-cookie"]
        assert any("bms_refresh_token=" in cookie for cookie in cookies)

    async def test_failure_raises_without_failure_redirect(self) -> None:
        """未配失败跳转 → 抛业务异常（走统一错误体），码 20052。"""
        await self.create_identity_provider(suffix="idp")
        install_mock_transport(self.monkeypatch, sso_api)
        memo = MemoryIdpStateStore()
        issued = await self.authorize_url(memo)
        state = str(issued.data.state)

        with pytest.raises(Exception) as exc:
            await self.callback(memo, state=state, code=None, error="access_denied")

        self.assert_error(exc.value, code=20052)

    async def test_expired_state(self) -> None:
        """状态已消费 / 过期 → 20052。"""
        await self.create_identity_provider(suffix="idp")
        install_mock_transport(self.monkeypatch, sso_api)
        memo = MemoryIdpStateStore()

        with pytest.raises(Exception) as exc:
            await self.callback(memo, state="never-issued")

        self.assert_error(exc.value, code=20052)


class TestResponses(_Case):
    """响应分流与地址拼接（纯函数 + 配置两态）。"""

    async def test_success_redirect_branch(self) -> None:
        """配了 `success_redirect` → `302` 并带 `tenant` 查询串。"""
        settings = SimpleNamespace(
            sso=SimpleNamespace(success_redirect="https://web.test/after"),
            login=SimpleNamespace(cookie_secure=False),
        )
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(settings=settings)),
            base_url="http://test/",
            headers={},
        )
        issued = SimpleNamespace(
            access_token="a", refresh_token="r", access_expires_in=1, refresh_expires_in=2, session_id="1"
        )
        result = SimpleNamespace(tenant_code="demo", issued=issued)

        response = sso_api._success_response(request, result)  # pyright: ignore[reportPrivateUsage]  # 端点内部响应分流只在私有件里

        assert isinstance(response, RedirectResponse)
        assert response.headers["location"] == "https://web.test/after?tenant=demo"

    async def test_failure_redirect_branch(self) -> None:
        """配了 `failure_redirect` → `302` 带错误码与消息。"""
        exc = SsoProviderNotFoundError()

        response = sso_api._failure_response("https://web.test/fail?from=sso", exc)  # pyright: ignore[reportPrivateUsage]  # 同上

        assert isinstance(response, RedirectResponse)
        location = response.headers["location"]
        assert location.startswith("https://web.test/fail?from=sso&")
        assert "error=20051" in location
        assert "message=" in location

    async def test_with_query_both_forms(self) -> None:
        """跳转地址拼接符两种形态。"""
        assert sso_api._with_query("https://a.test/x", "k=1") == "https://a.test/x?k=1"  # pyright: ignore[reportPrivateUsage]  # 同上
        assert sso_api._with_query("https://a.test/x?a=1", "k=1") == "https://a.test/x?a=1&k=1"  # pyright: ignore[reportPrivateUsage]  # 同上


class TestTenantResolution(_Case):
    """生效租户解析（上下文 / 参数 / 唯一启用三源）。"""

    async def test_param_conflicts_with_context(self) -> None:
        """参数与上下文租户不一致 → 20051。"""
        context = await self.source().by_code("demo")

        with pytest.raises(SsoProviderNotFoundError) as exc:
            await sso_api._resolve_sso_tenant("acme", context, self.source())  # pyright: ignore[reportPrivateUsage]  # 解析链只在私有件里

        self.assert_error(exc.value, code=20051)

    async def test_context_used_when_param_absent(self) -> None:
        """无参数时用上下文租户。"""
        context = await self.source().by_code("demo")

        resolved = await sso_api._resolve_sso_tenant(None, context, self.source())  # pyright: ignore[reportPrivateUsage]  # 同上

        assert resolved.code == "demo"

    async def test_no_source_raises_multiple_active(self) -> None:
        """无参数无上下文时改问「唯一启用租户」，替身恒报多启用（生产同型）。"""
        with pytest.raises(MultipleActiveTenantsError):
            await sso_api._resolve_sso_tenant(None, None, self.source())  # pyright: ignore[reportPrivateUsage]  # 同上

    async def test_multiple_active_maps_to_provider_not_found(self) -> None:
        """多启用租户在授权面转 20051（不向授权面暴露租户段码）。"""
        with pytest.raises(SsoProviderNotFoundError):
            await sso_api._resolve_sso_tenant_required(None, None, self.source())  # pyright: ignore[reportPrivateUsage]  # 同上

    async def test_multiple_active_error_type(self) -> None:
        """替身租户源本身按 `MultipleActiveTenantsError` 报多启用（与生产同型）。"""
        with pytest.raises(MultipleActiveTenantsError):
            await self.source().single_active()


class TestTenantResolutionExtra(_Case):
    """`_resolve_sso_tenant` 的「唯一启用租户」与「缺主键」分支。"""

    class _Source:
        """可控租户源：`by_code` 与 `single_active` 都回预设上下文（None 表示无可解析租户）。"""

        def __init__(self, inner: Any, single: Any) -> None:
            self._inner = inner
            self._single = single

        async def by_code(self, code: str, *, readonly: bool = False) -> Any:
            if self._single is not None:
                return self._single
            return await self._inner.by_code(code, readonly=readonly)

        async def by_domain(self, domain: str, *, readonly: bool = False) -> Any:
            return await self._inner.by_domain(domain, readonly=readonly)

        async def by_id(self, tenant_id: str, *, readonly: bool = False) -> Any:
            return await self._inner.by_id(tenant_id, readonly=readonly)

        async def single_active(self) -> Any:
            return self._single

    async def test_single_active_fallback(self) -> None:
        """无参数无上下文时回落到唯一启用租户。"""
        inner = self.source()
        context = await inner.by_code("demo")

        resolved = await sso_api._resolve_sso_tenant(None, None, self._Source(inner, context))  # pyright: ignore[reportPrivateUsage]  # 解析链只在私有件里

        assert resolved.code == "demo"

    async def test_no_single_active_raises(self) -> None:
        """无唯一启用租户 → TenantNotFoundError。"""
        inner = self.source()

        with pytest.raises(TenantNotFoundError):
            await sso_api._resolve_sso_tenant(None, None, self._Source(inner, None))  # pyright: ignore[reportPrivateUsage]  # 同上

    async def test_tenant_without_id_raises(self) -> None:
        """解析出的租户缺主键 → TenantNotFoundError。"""
        from bms_core.db.keys import build_tenant_db_key
        from bms_core.db.tenant import TenantContext

        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(TenantNotFoundError):
            await sso_api._resolve_sso_tenant("demo", None, self._Source(self.source(), context))  # pyright: ignore[reportPrivateUsage]  # 同上
