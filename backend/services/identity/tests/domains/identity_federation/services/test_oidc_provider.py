"""OIDC Provider 编排：Discovery / 授权码 / 换码发令牌 / userinfo。

BMS 兼作 IdP 的四个端点共用一条链：客户端校验 → 一次性授权码（`idp_state_store` `oidccode` 命名空间）
→ 换码时客户端认证与 PKCE 二次校验 → 真自签 JWT（受众分 `client_id` 与 `userinfo` 两档）。
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import OidcProviderSettings
from bms_core.core.exceptions import (
    AuthError,
    OidcInvalidClientError,
    OidcInvalidGrantError,
    OidcInvalidRequestError,
    OidcUnsupportedGrantError,
)
from bms_core.idp.jwks import verify_jwt
from bms_core.oauth.keys import to_key_set
from bms_core.oauth.oidc_jwt import JwtOidcProvider
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_identity.domains.identity_federation.services.oidc_provider import (
    OidcProviderService,
    clean_scope,
    code_from_payload,
    load_list,
    redirect_error,
    verify_pkce,
    with_query,
)
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import MemoryIdpStateStore, ScriptedServiceClient
from tests_support.jwt_keys import token_key
from tests_support.service_cases import IdentityDbCase

# 授权 / 换码入参由关键字字典展开（`**kwargs`），静态无法逐项核对。
# pyright: reportArgumentType=false

pytestmark = pytest.mark.kiwi_id(3483)

_ISSUER = "https://idp.bms.test/oidc"
_CLIENT_SECRET = "case-client-secret"
_KID = "usr-test"


def _pkce(verifier: str) -> str:
    """按 S256 计算挑战值。

    Args:
        verifier: code_verifier 原文。

    Returns:
        str: code_challenge。
    """
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class _Case(IdentityDbCase):
    """本文件共用：服务构造与合法客户端 / 授权入参。"""

    def hasher(self) -> Pbkdf2PasswordHasher:
        """口令哈希（迭代取下限，用例只验编排）。

        Returns:
            Pbkdf2PasswordHasher: 哈希实现。
        """
        return Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS)

    def settings(self, *, issuer: str = _ISSUER) -> OidcProviderSettings:
        """OIDC Provider 配置。

        Args:
            issuer: 签发方（可含 `{tenant}` 占位）。

        Returns:
            OidcProviderSettings: 配置。
        """
        return OidcProviderSettings(issuer=issuer)

    def service(
        self,
        *,
        platform: ScriptedServiceClient | None = None,
        state: MemoryIdpStateStore | None = None,
        settings: OidcProviderSettings | None = None,
    ) -> OidcProviderService:
        """构造 OIDC Provider 编排服务。

        Args:
            platform: 平台客户端替身（缺省按「用户存在且启用」应答）。
            state: 流程状态存储（缺省内存实现）。
            settings: 配置（缺省 `_ISSUER`）。

        Returns:
            OidcProviderService: 服务实例。
        """
        client = platform if platform is not None else self.platform_client()
        return OidcProviderService(
            session=self.session,
            provider=JwtOidcProvider(keys=[cast("Any", token_key(_KID))], active_kid=_KID),
            state_store=state or MemoryIdpStateStore(),
            platform_client=PlatformCredentialClient(client),
            password_hasher=self.hasher(),
            settings=settings or self.settings(),
        )

    def platform_client(self, *, found: bool = True, status: str = "enabled") -> ScriptedServiceClient:
        """造平台概要客户端替身。

        Args:
            found: 用户是否存在。
            status: 账号状态。

        Returns:
            ScriptedServiceClient: 客户端替身。
        """
        client = ScriptedServiceClient()
        user = {"id": self.user_id(), "username": "oidc-user", "name": "OIDC 用户", "status": status}
        client.respond(
            "/api/v1/platform/internal/users/profile",
            body={"code": 0, "data": {"found": found, "user": user if found else None}},
        )
        return client

    async def client_row(
        self,
        *,
        suffix: str = "cli",
        public: bool = False,
        status: str = "enabled",
        redirect: str = "https://app.test/cb",
    ) -> Any:
        """造一个 OIDC 客户端行。

        Args:
            suffix: 命名空间内后缀。
            public: 是否公共客户端（无密钥）。
            status: 状态。
            redirect: 已登记回调地址。

        Returns:
            Any: 客户端行。
        """
        return await self.create_client(
            suffix=suffix,
            secret_hash=None if public else self.hasher().hash(_CLIENT_SECRET),
            redirect_uris=(redirect,),
            status=status,
        )

    def authorize_kwargs(self, *, client_id: str, **overrides: Any) -> Any:
        """授权端点入参（合法基线）。

        Args:
            client_id: 客户端标识。
            **overrides: 字段覆盖。

        Returns:
            dict[str, Any]: 关键字参数。
        """
        values = {
            "tenant_id": "1001",
            "tenant_code": "demo",
            "client_id": client_id,
            "redirect_uri": "https://app.test/cb",
            "response_type": "code",
            "scope": "openid profile",
            "state": "state-1",
            "nonce": "nonce-1",
            "code_challenge": _pkce("verifier-1"),
            "code_challenge_method": "S256",
            "subject": str(self.user_id()),
            "auth_time": 1_700_000_000,
        }
        values.update(overrides)
        return values


class TestIssuerAndDiscovery(_Case):
    """issuer 派生与 Discovery 文档。"""

    async def test_tenant_placeholder_substituted(self) -> None:
        """`{tenant}` 占位按租户编码派生（生产子域形态）。"""
        service = self.service(settings=self.settings(issuer="https://{tenant}.bms.test/oidc"))

        assert service.issuer_for("demo") == "https://demo.bms.test/oidc"

    async def test_template_without_placeholder(self) -> None:
        """无占位时原样返回。"""
        service = self.service()

        assert service.issuer_for("demo") == _ISSUER

    async def test_broken_template_returns_raw(self) -> None:
        """非法模板（`{` 未闭合）回落原串（不抛 500）。"""
        service = self.service(settings=self.settings(issuer="https://idp.test/{broken"))

        assert service.issuer_for("demo") == "https://idp.test/{broken"

    async def test_discovery_document(self) -> None:
        """四个端点按 issuer 派生。"""
        service = self.service()

        document = await service.discovery("demo")

        assert document["issuer"] == _ISSUER
        assert document["authorization_endpoint"] == f"{_ISSUER}/authorize"
        assert document["token_endpoint"] == f"{_ISSUER}/token"
        assert document["userinfo_endpoint"] == f"{_ISSUER}/userinfo"
        assert document["jwks_uri"] == f"{_ISSUER}/jwks"


class TestAuthorize(_Case):
    """授权端点。"""

    async def test_success_returns_code_and_state(self) -> None:
        """成功签发一次性授权码并回跳（带 `code` 与透传 `state`）。"""
        client = await self.client_row()
        state = MemoryIdpStateStore()
        service = self.service(state=state)

        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id))

        assert result.redirect_url.startswith("https://app.test/cb?")
        assert f"code={result.code}" in result.redirect_url
        assert "state=state-1" in result.redirect_url
        assert list(state.saved) == [result.code]

    async def test_authorization_code_payload(self) -> None:
        """授权码载荷保真（换码据此校验归属 / PKCE / nonce）。"""
        client = await self.client_row()
        state = MemoryIdpStateStore()
        service = self.service(state=state)

        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id))
        payload = await state.consume(result.code, tenant="1001", namespace="oidccode")

        assert payload is not None
        assert payload["client_id"] == client.client_id
        assert payload["scope"] == "openid profile"
        assert payload["nonce"] == "nonce-1"
        assert payload["subject"] == str(self.user_id())

    async def test_missing_required_parameters(self) -> None:
        """缺 client_id / redirect_uri / response_type → 80101（不回跳）。"""
        service = self.service()
        base = self.authorize_kwargs(client_id="any")

        with pytest.raises(OidcInvalidRequestError) as exc:
            await service.authorize(**{**base, "client_id": None})

        self.assert_error(exc.value, code=80101)

    async def test_unknown_client(self) -> None:
        """未知客户端 → 80101。"""
        service = self.service()

        with pytest.raises(OidcInvalidRequestError):
            await service.authorize(**self.authorize_kwargs(client_id=self.key("absent")))

    async def test_disabled_client(self) -> None:
        """停用客户端 → 80101。"""
        client = await self.client_row(status="disabled")
        service = self.service()

        with pytest.raises(OidcInvalidRequestError):
            await service.authorize(**self.authorize_kwargs(client_id=client.client_id))

    async def test_unregistered_redirect(self) -> None:
        """`redirect_uri` 未登记 → 80101（防开放重定向）。"""
        client = await self.client_row()
        service = self.service()

        with pytest.raises(OidcInvalidRequestError) as exc:
            await service.authorize(
                **self.authorize_kwargs(client_id=client.client_id, redirect_uri="https://evil.test/cb")
            )

        self.assert_error(exc.value, code=80101)

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"response_type": "token"}, "unsupported_response_type"),
            ({"scope": "profile"}, "invalid_scope"),
            ({"scope": "openid unknown:read"}, "invalid_scope"),
            ({"code_challenge_method": "plain"}, "invalid_request"),
        ],
    )
    async def test_recoverable_failures_redirect_with_error(self, overrides: Any, error: str) -> None:
        """可回跳的失败按 OAuth2 语义带 `error` 回跳（不回 500）。"""
        client = await self.client_row()
        service = self.service()

        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id, **overrides))

        assert result.code == ""
        assert f"error={error}" in result.redirect_url

    async def test_client_without_authorization_grant(self) -> None:
        """客户端未登记授权码流程 → `unauthorized_client` 回跳。"""
        client = await self.create_client(
            suffix="svc",
            grant_types=("client_credentials",),
            redirect_uris=("https://app.test/cb",),
            scopes=("openid",),
        )
        service = self.service()

        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id))

        assert "error=unauthorized_client" in result.redirect_url

    async def test_confidential_client_without_pkce_allowed(self) -> None:
        """机密客户端不强制 PKCE（challenge 缺省即跳过）。"""
        client = await self.client_row()
        service = self.service()

        result = await service.authorize(
            **self.authorize_kwargs(client_id=client.client_id, code_challenge=None, code_challenge_method=None)
        )

        assert result.code != ""

    async def test_public_client_requires_pkce(self) -> None:
        """公共客户端无 PKCE → `invalid_request` 回跳。"""
        client = await self.client_row(public=True)
        service = self.service()

        result = await service.authorize(
            **self.authorize_kwargs(client_id=client.client_id, code_challenge=None, code_challenge_method=None)
        )

        assert "error=invalid_request" in result.redirect_url


class TestToken(_Case):
    """换码端点。"""

    async def _issue_code(self, service: OidcProviderService, client_id: str, **overrides: Any) -> str:
        """走一次授权端点取授权码。

        Args:
            service: 服务实例。
            client_id: 客户端标识。
            **overrides: 授权入参覆盖。

        Returns:
            str: 授权码。
        """
        result = await service.authorize(**self.authorize_kwargs(client_id=client_id, **overrides))
        return result.code

    def token_kwargs(self, code: str, *, client_id: str, **overrides: Any) -> Any:
        """换码入参（合法基线）。

        Args:
            code: 授权码。
            client_id: 客户端标识。
            **overrides: 字段覆盖。

        Returns:
            dict[str, Any]: 关键字参数。
        """
        values = {
            "tenant_id": "1001",
            "tenant_code": "demo",
            "client_id": client_id,
            "client_secret": _CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://app.test/cb",
            "code_verifier": "verifier-1",
        }
        values.update(overrides)
        return values

    async def test_success_issues_verifiable_tokens(self) -> None:
        """换码签发 ID Token（`aud=client_id`）与 access token（真验签通过）。"""
        client = await self.client_row()
        service = self.service()
        code = await self._issue_code(service, client.client_id)

        result = await service.token(**self.token_kwargs(code, client_id=client.client_id))

        assert result.token_type == "Bearer"
        assert result.expires_in == 300
        assert result.scope == "openid profile"
        claims = verify_jwt(
            result.id_token, to_key_set([cast("Any", token_key(_KID))]), issuer=_ISSUER, audience=client.client_id
        )
        assert claims.subject == str(self.user_id())
        assert claims.payload["nonce"] == "nonce-1"
        assert claims.payload["preferred_username"] == "oidc-user"

    async def test_code_is_one_time(self) -> None:
        """授权码一次性（二次换码 → 80103）。"""
        client = await self.client_row()
        service = self.service()
        kwargs = self.token_kwargs("unused", client_id=client.client_id)
        code = await self._issue_code(service, client.client_id)
        await service.token(**{**kwargs, "code": code})

        with pytest.raises(OidcInvalidGrantError) as exc:
            await service.token(**{**kwargs, "code": code})

        self.assert_error(exc.value, code=80103)

    async def test_unsupported_grant(self) -> None:
        """非授权码流程 → 80105。"""
        client = await self.client_row()
        service = self.service()

        with pytest.raises(OidcUnsupportedGrantError) as exc:
            await service.token(**self.token_kwargs("code", client_id=client.client_id, grant_type="password"))

        self.assert_error(exc.value, code=80105)

    async def test_missing_parameters(self) -> None:
        """缺 code / redirect_uri → 80103。"""
        client = await self.client_row()
        service = self.service()

        with pytest.raises(OidcInvalidGrantError):
            await service.token(**self.token_kwargs("", client_id=client.client_id))

    async def test_unknown_client(self) -> None:
        """客户端未知 → 80102（换码侧按 invalid_client 语义）。"""
        service = self.service()

        with pytest.raises(OidcInvalidClientError) as exc:
            await service.token(**self.token_kwargs("code", client_id=self.key("absent")))

        self.assert_error(exc.value, code=80102)

    async def test_public_client_rejects_secret(self) -> None:
        """公共客户端不接受密钥 → 80102。"""
        client = await self.client_row(public=True)
        service = self.service()
        code = await self._issue_code(service, client.client_id)

        with pytest.raises(OidcInvalidClientError):
            await service.token(**self.token_kwargs(code, client_id=client.client_id))

    async def test_wrong_secret(self) -> None:
        """密钥错误 → 80102。"""
        client = await self.client_row()
        service = self.service()
        code = await self._issue_code(service, client.client_id)

        with pytest.raises(OidcInvalidClientError):
            await service.token(**self.token_kwargs(code, client_id=client.client_id, client_secret="wrong"))

    async def test_unknown_code(self) -> None:
        """授权码缺失（未签发 / 已使用）→ 80103。"""
        client = await self.client_row()
        service = self.service()

        with pytest.raises(OidcInvalidGrantError) as exc:
            await service.token(**self.token_kwargs("never-issued", client_id=client.client_id))

        self.assert_error(exc.value, code=80103)

    async def test_redirect_mismatch(self) -> None:
        """换码 `redirect_uri` 与授权时不一致 → 80103。"""
        client = await self.client_row()
        service = self.service()
        code = await self._issue_code(service, client.client_id)

        with pytest.raises(OidcInvalidGrantError):
            await service.token(
                **self.token_kwargs(code, client_id=client.client_id, redirect_uri="https://app.test/other")
            )

    async def test_pkce_mismatch(self) -> None:
        """PKCE 校验失败 → 80103。"""
        client = await self.client_row()
        service = self.service()
        code = await self._issue_code(service, client.client_id)

        with pytest.raises(OidcInvalidGrantError) as exc:
            await service.token(**self.token_kwargs(code, client_id=client.client_id, code_verifier="wrong"))

        self.assert_error(exc.value, code=80103)

    @pytest.mark.parametrize(("found", "status"), [(False, "enabled"), (True, "disabled")])
    async def test_user_unavailable(self, found: bool, status: str) -> None:
        """用户不存在 / 停用 → 80103。"""
        client = await self.client_row()
        service = self.service(platform=self.platform_client(found=found, status=status))
        code = await self._issue_code(service, client.client_id)

        with pytest.raises(OidcInvalidGrantError):
            await service.token(**self.token_kwargs(code, client_id=client.client_id))


class TestUserInfo(_Case):
    """用户信息端点。"""

    async def _access_token(self, service: OidcProviderService) -> tuple[str, str]:
        """取一枚 access token 与其客户端标识。

        Args:
            service: 服务实例。

        Returns:
            tuple[str, str]: （access token, 客户端标识）。
        """
        client = await self.client_row()
        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id))
        token = await service.token(
            tenant_id="1001",
            tenant_code="demo",
            client_id=client.client_id,
            client_secret=_CLIENT_SECRET,
            grant_type="authorization_code",
            code=result.code,
            redirect_uri="https://app.test/cb",
            code_verifier="verifier-1",
        )
        return token.access_token, client.client_id

    async def test_success(self) -> None:
        """有效 access token → 标准 userinfo。"""
        service = self.service()
        access_token, _ = await self._access_token(service)

        info = await service.userinfo(tenant_id="1001", tenant_code="demo", access_token=access_token)

        assert info.subject == str(self.user_id())
        assert info.preferred_username == "oidc-user"
        assert info.name == "OIDC 用户"

    async def test_invalid_token(self) -> None:
        """非法令牌 → 20001。"""
        service = self.service()

        with pytest.raises(AuthError) as exc:
            await service.userinfo(tenant_id="1001", tenant_code="demo", access_token="not-a-jwt")

        self.assert_error(exc.value, code=20001)

    async def test_tenant_mismatch(self) -> None:
        """令牌租户与请求租户不符 → 20001（跨租户复用被拒）。"""
        service = self.service()
        access_token, _ = await self._access_token(service)

        with pytest.raises(AuthError) as exc:
            await service.userinfo(tenant_id="2002", tenant_code="acme", access_token=access_token)

        self.assert_error(exc.value, code=20001)

    @pytest.mark.parametrize(("found", "status"), [(False, "enabled"), (True, "disabled")])
    async def test_user_unavailable(self, found: bool, status: str) -> None:
        """用户不存在 / 停用 → 20001（令牌合法但主体不可用）。"""
        access_token, _ = await self._access_token(self.service())

        with pytest.raises(AuthError) as exc:
            await self.service(platform=self.platform_client(found=found, status=status)).userinfo(
                tenant_id="1001", tenant_code="demo", access_token=access_token
            )

        self.assert_error(exc.value, code=20001)


class TestHelpers(_Case):
    """纯函数：scope 归一、回跳拼装、PKCE、列解析、授权码解析。"""

    async def test_clean_scope(self) -> None:
        """去空白、去重、保序、空格连接。"""
        assert clean_scope(None) == ""
        assert clean_scope("openid  profile openid ") == "openid profile"
        assert clean_scope("   ") == ""

    async def test_redirect_error_appends_query(self) -> None:
        """回跳地址已带查询串时用 `&` 追加。"""
        url = redirect_error("https://app.test/cb?x=1", "invalid_scope", "s")

        assert url.startswith("https://app.test/cb?x=1&")
        assert "error=invalid_scope" in url
        assert "state=s" in url

    async def test_redirect_error_without_state(self) -> None:
        """无状态时不写 `state` 参数。"""
        assert "state=" not in redirect_error("https://app.test/cb", "invalid_scope", None)

    async def test_with_query(self) -> None:
        """两种目标形态的拼接符。"""
        assert with_query("https://a.test/cb", "k=1") == "https://a.test/cb?k=1"
        assert with_query("https://a.test/cb?x=1", "k=1") == "https://a.test/cb?x=1&k=1"

    async def test_verify_pkce(self) -> None:
        """S256 比对（缺 verifier / 不匹配皆为 False）。"""
        challenge = _pkce("verifier")

        assert verify_pkce(challenge, "verifier") is True
        assert verify_pkce(challenge, "other") is False
        assert verify_pkce(challenge, None) is False

    async def test_load_list(self) -> None:
        """列字段解析容错（非法 / 非数组 → 空集）。"""
        assert list(load_list(None)) == []
        assert list(load_list("{bad")) == []
        assert list(load_list('{"a": 1}')) == []
        assert list(load_list('["openid", "profile"]')) == ["openid", "profile"]

    async def test_code_from_payload(self) -> None:
        """缺字段 / 空载荷 → 80103；完整载荷原样解析。"""
        with pytest.raises(OidcInvalidGrantError):
            code_from_payload(None)
        with pytest.raises(OidcInvalidGrantError):
            code_from_payload(ConcurrentStableDict({"client_id": "c"}))

        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "client_id": "c",
                "redirect_uri": "https://app.test/cb",
                "subject": "1",
                "tenant_id": "1001",
                "tenant_code": "demo",
                "nonce": "n",
                "code_challenge": "ch",
                "code_challenge_method": "S256",
                "scope": "openid",
                "auth_time": "1700000000",
            }
        )

        code = code_from_payload(payload)
        assert code.auth_time == 1_700_000_000
        assert code.scope == "openid"
        assert code.code_challenge_method == "S256"


class TestPublicClientToken(_Case):
    """公共客户端无密钥换码（`_authenticate` 的两条公共分支）。"""

    async def test_public_client_without_secret_succeeds(self) -> None:
        """公共客户端不带密钥 → 认证通过、照常签发。"""
        client = await self.client_row(public=True)
        service = self.service()
        result = await service.authorize(**self.authorize_kwargs(client_id=client.client_id))
        token = await service.token(
            tenant_id="1001",
            tenant_code="demo",
            client_id=client.client_id,
            client_secret=None,
            grant_type="authorization_code",
            code=result.code,
            redirect_uri="https://app.test/cb",
            code_verifier="verifier-1",
        )

        assert token.access_token
