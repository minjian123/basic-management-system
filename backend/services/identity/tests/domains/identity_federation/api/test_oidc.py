"""OIDC Provider 端点（`/api/v1/oidc`）：Discovery / JWKS / authorize / token / userinfo。

端点把「租户解析 → 服务编排 → 标准 OAuth2 响应」串起来：Discovery 与 JWKS 是纯读；`authorize` 需要
登录态（未配登录页即 401）；`token` 走标准表单（Basic 头优先、其次表单凭据）；`userinfo` 只认 Bearer。

装配态流程状态存储是占位实现（`consume` 恒 None），故 `token` 的成功路径一律直调端点并注入内存实现
（授权码与换码共用同一存储）——不替换引擎 / 会话，也不改装配配置。
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from urllib.parse import urlencode

import pytest

from bms_core.api.base import AuthContext
from bms_core.api.deps import (
    get_oidc_provider,
    get_password_hasher,
    get_service_client,
    get_tenant_source,
)
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_identity.domains.identity_federation.api import oidc as oidc_api
from bms_identity.domains.identity_federation.services.oidc_provider import OidcProviderService
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import MemoryIdpStateStore, app_scope, build_request, create_user_row
from tests_support.service_cases import IdentitySessionCase

# 用例直调端点私有件（`_resolve` / `_login_redirect` / `_decode_basic`），并以最小命名空间对象替代
# FastAPI `Request`（响应分流用例只需 `app.state.settings` 与 `url` 两处）。
# pyright: reportPrivateUsage=false
# pyright: reportArgumentType=false

pytestmark = pytest.mark.kiwi_id(3469)


def _body(response: Any) -> Any:
    """读取直调端点返回的 JSON 响应体（`starlette.JSONResponse` 无 `.json()`）。

    Args:
        response: 端点响应。

    Returns:
        dict[str, Any]: 解析后的响应体。
    """
    import json

    return json.loads(response.body.decode())


_BASE = "/api/v1/oidc"
_CALLBACK = "https://app.test/cb"
_SECRET = "case-secret"


def _pkce(verifier: str) -> str:
    """按 S256 计算挑战值。

    Args:
        verifier: code_verifier 原文。

    Returns:
        str: code_challenge。
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class _Case(IdentitySessionCase):
    """本文件共用：直调依赖、真实用户与授权码签发。"""

    def request(
        self,
        *,
        path: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: Any = None,
    ) -> Any:
        """构造直调请求。

        Args:
            path: 请求路径。
            method: HTTP 方法。
            body: 表单请求体。
            headers: 请求头。

        Returns:
            Any: `Request` 实例。
        """
        return build_request(self.app, path=path, method=method, body=body, headers=headers)

    def service(self, *, memo: MemoryIdpStateStore) -> OidcProviderService:
        """按端点同构构造编排服务（预置授权码用）。

        Args:
            memo: 内存流程状态存储。

        Returns:
            OidcProviderService: 服务实例。
        """
        request = self.request(path=f"{_BASE}/token")
        return OidcProviderService(
            session=self.session,
            provider=get_oidc_provider(request),
            state_store=memo,
            platform_client=PlatformCredentialClient(get_service_client(request)),
            password_hasher=get_password_hasher(request),
            settings=self.app.state.settings.oidc_provider,
        )

    async def client_row(
        self,
        *,
        suffix: str = "cli",
        public: bool = False,
        redirect: str = _CALLBACK,
        scopes: Any = ("openid", "profile"),
    ) -> Any:
        """造一个 OIDC 客户端行。

        Args:
            suffix: 命名空间内后缀。
            public: 是否公共客户端（无密钥）。
            redirect: 已登记回调地址。
            scopes: 允许申请的 scope。

        Returns:
            Any: 客户端行。
        """
        hasher = Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)
        return await self.create_client(
            suffix=suffix,
            secret_hash=None if public else hasher.hash(_SECRET),
            redirect_uris=(redirect,),
            scopes=scopes,
        )

    async def issue_code(self, memo: MemoryIdpStateStore, *, client: Any, subject: str) -> str:
        """走服务层授权端点签一枚授权码（写入给定存储）。

        Args:
            memo: 内存流程状态存储。
            client: 客户端行。
            subject: 会话主体（本地用户主键字符串）。

        Returns:
            str: 授权码。
        """
        with app_scope(self.app):
            result = await self.service(memo=memo).authorize(
                tenant_id="1001",
                tenant_code="demo",
                client_id=client.client_id,
                redirect_uri=_CALLBACK,
                response_type="code",
                scope="openid",
                state="s",
                nonce="n",
                code_challenge=_pkce("verifier-1"),
                code_challenge_method="S256",
                subject=subject,
                auth_time=1_700_000_000,
            )
        return result.code

    async def prepare(self, *, suffix: str = "cli", public: bool = False) -> tuple[MemoryIdpStateStore, Any, str]:
        """造真实用户 + 客户端并签一枚授权码。

        Args:
            suffix: 客户端标识后缀。
            public: 是否公共客户端。

        Returns:
            tuple[MemoryIdpStateStore, Any, str]: （内存状态存储, 客户端行, 授权码）。
        """
        user = await create_user_row(self.session, username=self.ns.code(f"{suffix}-u"), name="OIDC 用户")
        client = await self.client_row(suffix=suffix, public=public)
        memo = MemoryIdpStateStore()
        code = await self.issue_code(memo, client=client, subject=str(user.id))
        return memo, client, code


class TestDiscovery(_Case):
    """Discovery 与 JWKS（公开只读）。"""

    async def test_discovery_document(self) -> None:
        """按租户派生 issuer 与四端点，响应禁止缓存。"""
        response = await self.http.get(f"{_BASE}/.well-known/openid-configuration", params={"tenant": "demo"})

        self.assert_no_error(response)
        body = response.json()
        issuer = self.app.state.settings.oidc_provider.issuer
        assert body["issuer"] == issuer
        assert body["authorization_endpoint"] == f"{issuer}/authorize"
        assert body["token_endpoint"] == f"{issuer}/token"
        assert response.headers["cache-control"] == "no-store"

    async def test_jwks_publishes_public_keys(self) -> None:
        """JWKS 只发公钥（装配态密钥 `usr-test`）。"""
        response = await self.http.get(f"{_BASE}/jwks", params={"tenant": "demo"})

        self.assert_no_error(response)
        keys = response.json()["keys"]
        assert keys
        assert {key.get("kid") for key in keys} >= {"usr-test"}
        assert all("d" not in key for key in keys)


class TestAuthorize(_Case):
    """授权端点（需要登录态）。"""

    async def test_login_required_without_token(self) -> None:
        """未登录且未配登录页 → 401（80106）。"""
        response = await self.http.get(
            f"{_BASE}/authorize",
            params={"client_id": "x", "redirect_uri": _CALLBACK, "response_type": "code"},
            headers={"Authorization": ""},
        )

        assert response.status_code == 401
        assert "access_denied" in response.text

    async def test_success_redirects_with_code(self) -> None:
        """登录态下签发授权码并 `302` 回跳（带 state / code）。"""
        client = await self.client_row()
        request = self.request(path=f"{_BASE}/authorize")
        auth = AuthContext(subject=str(self.user_id()), user_id=self.user_id(), tenant_code="demo")

        with app_scope(self.app):
            response = await oidc_api.authorize(
                request,
                get_oidc_provider(request),
                MemoryIdpStateStore(),
                get_service_client(request),
                get_password_hasher(request),
                auth,
                None,
                get_tenant_source(request),
                "code",
                client.client_id,
                _CALLBACK,
                "openid",
                "s",
                "n",
                None,
                None,
                "demo",
            )

        assert response.status_code == 302
        location = response.headers["location"]
        assert location.startswith(f"{_CALLBACK}?")
        assert "code=" in location
        assert "state=s" in location

    async def test_unknown_client_returns_oauth_error(self) -> None:
        """客户端未知 → 标准 OAuth2 错误 JSON（80101 / 400）。"""
        request = self.request(path=f"{_BASE}/authorize")
        auth = AuthContext(subject=str(self.user_id()), user_id=self.user_id(), tenant_code="demo")

        with app_scope(self.app):
            response = await oidc_api.authorize(
                request,
                get_oidc_provider(request),
                MemoryIdpStateStore(),
                get_service_client(request),
                get_password_hasher(request),
                auth,
                None,
                get_tenant_source(request),
                "code",
                self.key("absent"),
                _CALLBACK,
                "openid",
                None,
                None,
                None,
                None,
                "demo",
            )

        assert response.status_code == 400
        assert _body(response)["error"] == "invalid_request"

    async def test_tenant_mismatch_with_login_state(self) -> None:
        """查询参数租户与登录态租户不一致 → 80101（防跨租户签发）。"""
        request = self.request(path=f"{_BASE}/authorize")
        auth = AuthContext(subject=str(self.user_id()), user_id=self.user_id(), tenant_code="demo")

        with app_scope(self.app):
            response = await oidc_api.authorize(
                request,
                get_oidc_provider(request),
                MemoryIdpStateStore(),
                get_service_client(request),
                get_password_hasher(request),
                auth,
                None,
                get_tenant_source(request),
                "code",
                "any",
                _CALLBACK,
                "openid",
                None,
                None,
                None,
                None,
                "acme",
            )

        assert response.status_code == 400


class TestToken(_Case):
    """换码端点。"""

    async def _token(self, memo: MemoryIdpStateStore, form: Any, *, basic: str | None = None) -> Any:
        """直调换码端点。

        Args:
            memo: 内存流程状态存储。
            form: 表单字段。
            basic: Basic 头原文（`Basic xxx`），None 不带。

        Returns:
            Any: 端点响应。
        """
        headers = {"authorization": basic} if basic else None
        request = self.request(path=f"{_BASE}/token", method="POST", body=urlencode(form).encode(), headers=headers)
        with app_scope(self.app):
            return await oidc_api.token(
                request,
                get_oidc_provider(request),
                memo,
                get_service_client(request),
                get_password_hasher(request),
                None,
                get_tenant_source(request),
                "demo",
            )

    async def test_success_issues_tokens(self) -> None:
        """换码成功：标准令牌 JSON（含 ID Token 与 access token）。"""
        memo, client, code = await self.prepare()

        response = await self._token(
            memo,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _CALLBACK,
                "client_id": client.client_id,
                "client_secret": _SECRET,
                "code_verifier": "verifier-1",
            },
        )

        body = _body(response)
        assert body["token_type"] == "Bearer"
        assert body["expires_in"] == 300
        assert body["id_token"]
        assert body["access_token"]

    async def test_basic_auth_accepted(self) -> None:
        """Basic 头优先于表单凭据。"""
        memo, client, code = await self.prepare(suffix="basic")
        encoded = base64.b64encode(f"{client.client_id}:{_SECRET}".encode()).decode()

        response = await self._token(
            memo,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": _CALLBACK,
                "code_verifier": "verifier-1",
            },
            basic=f"Basic {encoded}",
        )

        assert response.status_code == 200
        assert _body(response)["access_token"]

    async def test_invalid_basic_header_falls_back_to_form(self) -> None:
        """Basic 头非法（非 Base64）→ 回落表单凭据，缺参按 80103。"""
        memo = MemoryIdpStateStore()

        response = await self._token(memo, {"grant_type": "authorization_code"}, basic="Basic ***")

        assert response.status_code == 400
        assert _body(response)["error"] == "invalid_grant"

    async def test_missing_grant_type(self) -> None:
        """缺 `grant_type` → 80105（标准错误 JSON）。"""
        memo = MemoryIdpStateStore()

        response = await self._token(memo, {"client_id": "x"})

        assert response.status_code == 400
        assert _body(response)["error"] == "unsupported_grant_type"

    async def test_invalid_client_returns_401(self) -> None:
        """客户端未知 → 401 + `WWW-Authenticate`（80102）。"""
        memo = MemoryIdpStateStore()

        response = await self._token(
            memo,
            {
                "grant_type": "authorization_code",
                "code": "any",
                "redirect_uri": _CALLBACK,
                "client_id": self.key("absent"),
            },
        )

        assert response.status_code == 401
        assert _body(response)["error"] == "invalid_client"
        assert response.headers["www-authenticate"].startswith("Basic")

    async def test_unknown_code_wrapped_as_json(self) -> None:
        """授权码缺失（占位存储恒 None）→ 80103 标准 JSON。"""
        memo = MemoryIdpStateStore()
        client = await self.client_row(suffix="nocode")

        response = await self._token(
            memo,
            {
                "grant_type": "authorization_code",
                "code": "never-issued",
                "redirect_uri": _CALLBACK,
                "client_id": client.client_id,
                "client_secret": _SECRET,
            },
        )

        assert response.status_code == 400
        assert _body(response)["error"] == "invalid_grant"


class TestUserInfo(_Case):
    """用户信息端点。"""

    async def _access_token(self) -> str:
        """走一次换码取 access token。

        Returns:
            str: access token。
        """
        memo, client, code = await self.prepare(suffix="info")
        with app_scope(self.app):
            token = await self.service(memo=memo).token(
                tenant_id="1001",
                tenant_code="demo",
                client_id=client.client_id,
                client_secret=_SECRET,
                grant_type="authorization_code",
                code=code,
                redirect_uri=_CALLBACK,
                code_verifier="verifier-1",
            )
        return token.access_token

    async def test_success(self) -> None:
        """有效 Bearer → 标准 userinfo。"""
        access_token = await self._access_token()

        response = await self.http.get(
            f"{_BASE}/userinfo",
            params={"tenant": "demo"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        self.assert_no_error(response)
        body = response.json()
        assert body["sub"]
        assert body["preferred_username"] == self.ns.code("info-u")

    async def test_post_method_supported(self) -> None:
        """POST 与 GET 等价（同一处理函数）。"""
        access_token = await self._access_token()

        response = await self.http.post(
            f"{_BASE}/userinfo",
            params={"tenant": "demo"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        self.assert_no_error(response)

    async def test_missing_bearer(self) -> None:
        """缺 Bearer → 401 `invalid_token`。"""
        response = await self.http.get(f"{_BASE}/userinfo", params={"tenant": "demo"}, headers={"Authorization": ""})

        assert response.status_code == 401
        assert response.json()["error"] == "invalid_token"

    async def test_invalid_token(self) -> None:
        """令牌非法 → 401 `invalid_token` + `WWW-Authenticate`。"""
        response = await self.http.get(
            f"{_BASE}/userinfo", params={"tenant": "demo"}, headers={"Authorization": "Bearer not-a-jwt"}
        )

        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Bearer")


class TestDefensive(_Case):
    """租户解析 / 登录跳转 / Basic 解析三处防御分支。"""

    async def test_resolve_prefers_context(self) -> None:
        """无租户参数时用上下文租户。"""
        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        context = await get_tenant_source(self.request(path=f"{_BASE}/authorize")).by_code("demo")

        resolved = await oidc_api._resolve(None, context, get_tenant_source(self.request(path="/x")))

        assert resolved.code == "demo"

    async def test_resolve_uses_context_when_same_code(self) -> None:
        """参数与上下文一致时直接用上下文（不查租户源）。"""
        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        context = await get_tenant_source(self.request(path=f"{_BASE}/authorize")).by_code("demo")

        resolved = await oidc_api._resolve("demo", context, get_tenant_source(self.request(path="/x")))

        assert resolved.code == "demo"

    async def test_resolve_without_any_source(self) -> None:
        """无参数无上下文 → 404 系（`TenantNotFoundError`）。"""
        from bms_core.db.tenant import TenantNotFoundError
        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        with pytest.raises(TenantNotFoundError):
            await oidc_api._resolve(None, None, get_tenant_source(self.request(path="/x")))

    async def test_resolve_rejects_tenant_without_id(self) -> None:
        """租户缺主键 → 404 系（无法派生 issuer / 存储键）。"""
        from bms_core.db.keys import build_tenant_db_key
        from bms_core.db.tenant import TenantContext, TenantNotFoundError
        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(TenantNotFoundError):
            await oidc_api._resolve(None, context, get_tenant_source(self.request(path="/x")))

    async def test_login_redirect_when_configured(self) -> None:
        """配了登录页 → `302` 带 `return_to`。"""
        from types import SimpleNamespace

        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        settings = SimpleNamespace(oidc_provider=SimpleNamespace(login_url="https://web.test/login"))
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(settings=settings)), url="http://test/api/v1/oidc/authorize"
        )

        response = oidc_api._login_redirect(request)

        assert response.status_code == 302
        assert response.headers["location"].startswith("https://web.test/login?return_to=")

    async def test_basic_header_without_separator(self) -> None:
        """Basic 头里没有 `:` → 解析失败返 None（回落表单凭据）。"""
        from bms_identity.domains.identity_federation.api import oidc as oidc_api

        encoded = base64.b64encode(b"nocolon").decode()

        assert oidc_api._decode_basic(encoded) is None
