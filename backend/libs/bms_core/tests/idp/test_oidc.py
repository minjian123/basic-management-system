"""OIDC 客户端（Kiwi 2788）：发现 / 授权 URL / 换码 / userinfo / JWKS 验签 / 探测 / 工厂。

为什么钉住：这是平台接外部 IdP 的主链路。发现文档缓存写错会让每个请求都去拉元数据（外部依赖放大）；
授权 URL 少一个 state / PKCE 参数就是 CSRF 与授权码拦截口子；kid 未命中的强制刷新是密钥轮换后
「令牌全废」与「静默恢复」的分界；探测的 detail 若带原始报文就会把 issuer 与错误细节泄到管理面。
出站一律经 httpx 传输层替身（MockTransport），不打真实网络、不替换引擎 / 会话。
"""

# pyright: reportUnknownArgumentType=false, reportArgumentType=false

from __future__ import annotations

import time
from typing import Any, cast
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError, PluginError, ServiceUnavailableError
from bms_core.idp.oidc import OidcIdentityProvider, OidcIdentityProviderFactory
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2788)

_ISSUER = "https://idp.example.com/realms/bms"
_KID = "k1"
_DISCOVERY: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {
        "issuer": _ISSUER,
        "authorization_endpoint": f"{_ISSUER}/protocol/openid-connect/auth",
        "token_endpoint": f"{_ISSUER}/protocol/openid-connect/token",
        "userinfo_endpoint": f"{_ISSUER}/protocol/openid-connect/userinfo",
        "jwks_uri": f"{_ISSUER}/protocol/openid-connect/certs",
    }
)
_TOKEN: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {
        "access_token": "at-1",
        "token_type": "Bearer",
        "expires_in": 300,
        "id_token": "id-1",
        "refresh_token": "rt-1",
    }
)
_USERINFO: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {"sub": "user-1", "preferred_username": "zhangsan", "email": "zhangsan@example.com"}
)


def _jwks_document(kid: str) -> ConcurrentStableDict[str, object]:
    """按测试公钥构造 JWKS 文档（指定 kid）。"""
    _private_pem, public_pem = pem_pair("RS256")
    jwk: ConcurrentStableDict[str, object] = ConcurrentStableDict(RSAKey.import_key(public_pem).as_dict(private=False))
    jwk.set("kid", kid)
    jwk.set("alg", "RS256")
    jwk.set("use", "sig")
    return ConcurrentStableDict({"keys": [dict(jwk)]})


def _sign(claims: ConcurrentStableDict[str, object], *, kid: str = _KID) -> str:
    """用测试私钥签一枚紧凑 JWT。"""
    private_pem, _public = pem_pair("RS256")
    return jwt.encode({"alg": "RS256", "kid": kid}, dict(claims), RSAKey.import_key(private_pem))


def _transport(
    *,
    discovery: object = None,
    token: object = None,
    userinfo: object = None,
    jwks_documents: ConcurrentStableList[Any] | None = None,
    status: int = 200,
    as_json: bool = True,
    error: Exception | None = None,
    requests: ConcurrentStableList[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """构造端点作答器（按路径分派；记录出站请求供断言）。"""
    documents: ConcurrentStableList[Any] = (
        ConcurrentStableList([_jwks_document(_KID)]) if jwks_documents is None else jwks_documents
    )
    cursor: ConcurrentStableList[int] = ConcurrentStableList([0])

    def _handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if error is not None:
            raise error
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            payload: object = _DISCOVERY if discovery is None else discovery
        elif path.endswith("/token"):
            payload = _TOKEN if token is None else token
        elif path.endswith("/userinfo"):
            payload = _USERINFO if userinfo is None else userinfo
        else:
            index = min(cursor[0], len(documents) - 1)
            payload = documents[index]
            cursor[0] = index + 1
        body = dict(payload) if isinstance(payload, ConcurrentStableDict) else payload
        if not as_json:
            return httpx.Response(status, text=str(body))
        return httpx.Response(status, json=cast("Any", body))

    return httpx.MockTransport(_handler)


def _provider(transport: httpx.MockTransport | None = None, **overrides: object) -> OidcIdentityProvider:
    """构造 OIDC 客户端（默认最小合法配置）。"""
    options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "issuer": _ISSUER,
            "client_id": "bms-client",
            "client_secret": "s3cr3t",
            "redirect_uri": "https://bms.example.com/callback",
        }
    )
    for key, value in overrides.items():
        options.set(key, value)
    return OidcIdentityProvider(transport=transport, **cast("Any", dict(options)))


def _query(url: str) -> ConcurrentStableDict[str, str]:
    """解析 URL 查询串为映射（便于逐项断言）。"""
    return ConcurrentStableDict(parse_qsl(urlsplit(url).query))


def _claims(nonce: str = "n-1") -> ConcurrentStableDict[str, object]:
    """拼一枚 iss 正确、未过期的声明。"""
    now = int(time.time())
    return ConcurrentStableDict(
        {"iss": _ISSUER, "sub": "user-1", "aud": "bms-client", "exp": now + 300, "nonce": nonce}
    )


class TestAuthorize(UnitCase):
    """授权入口 URL：参数齐全、可重复构造、可缓存发现文档。"""

    async def test_builds_url_with_required_parameters(self) -> None:
        """授权 URL 由发现文档端点拼出，五个基础参数齐备。"""
        provider = _provider(_transport())

        url = await provider.authorize("state-1")
        query = _query(url)

        assert url.split("?", 1)[0] == f"{_ISSUER}/protocol/openid-connect/auth"
        assert query["response_type"] == "code"
        assert query["client_id"] == "bms-client"
        assert query["redirect_uri"] == "https://bms.example.com/callback"
        assert query["scope"] == "openid profile email"
        assert query["state"] == "state-1"

    async def test_nonce_and_pkce_are_forwarded(self) -> None:
        """nonce 与 PKCE 参数写进授权请求，code_challenge_method 缺省 S256。"""
        provider = _provider(_transport())

        plain = _query(await provider.authorize("st", nonce="n-1", code_challenge="ch-1"))
        explicit = _query(await provider.authorize("st", code_challenge="ch-1", code_challenge_method="plain"))

        assert (plain["nonce"], plain["code_challenge"], plain["code_challenge_method"]) == ("n-1", "ch-1", "S256")
        assert explicit["code_challenge_method"] == "plain"

    async def test_existing_query_uses_ampersand(self) -> None:
        """端点自带查询串时用 & 拼接（避免把 IdP 的既有参数吃掉）。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.set("authorization_endpoint", f"{_ISSUER}/auth?tenant=bms")
        provider = _provider(_transport(discovery=discovery))

        url = await provider.authorize("st")

        assert "/auth?tenant=bms&" in url
        assert _query(url)["tenant"] == "bms"

    async def test_missing_authorization_endpoint_is_config_error(self) -> None:
        """发现文档缺授权端点即拒（40001），不拼半个 URL。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.get_and_remove("authorization_endpoint")

        with pytest.raises(ConfigError) as exc:
            await _provider(_transport(discovery=discovery)).authorize("st")

        self.assert_error(exc.value, code=40001, message="缺字段 authorization_endpoint")

    async def test_discovery_is_cached_between_calls(self) -> None:
        """同一实例内发现文档只拉一次（TTL 内命中）。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        provider = _provider(_transport(requests=requests))

        await provider.authorize("st-1")
        await provider.userinfo("at-1")

        discovery_hits = [item for item in requests if item.url.path.endswith("/.well-known/openid-configuration")]
        assert len(discovery_hits) == 1


class TestTokenExchange(UnitCase):
    """换码：表单字段、响应解析、失败分流。"""

    async def test_posts_form_and_parses_token(self) -> None:
        """换码用 POST 表单提交五要素（含 PKCE verifier），并解析出令牌 / 有效期 / 刷新令牌。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        provider = _provider(_transport(requests=requests))

        token = await provider.exchange_token("code-1", code_verifier="verifier-1")
        request = next(item for item in requests if item.url.path.endswith("/token"))
        form = ConcurrentStableDict(parse_qsl(request.content.decode()))

        assert request.method == "POST"
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "code-1"
        assert form["code_verifier"] == "verifier-1"
        assert form["client_id"] == "bms-client"
        assert form["client_secret"] == "s3cr3t"
        assert (token.access_token, token.token_type, token.expires_in) == ("at-1", "Bearer", 300)
        assert (token.id_token, token.refresh_token, token.identity) == ("id-1", "rt-1", None)

    async def test_missing_token_endpoint_is_config_error(self) -> None:
        """发现文档缺令牌端点即拒。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.get_and_remove("token_endpoint")

        with pytest.raises(ConfigError, match="缺字段 token_endpoint"):
            await _provider(_transport(discovery=discovery)).exchange_token("code-1")

    async def test_http_error_is_unavailable(self) -> None:
        """端点非 2xx 归下游不可用（10007）。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await _provider(_transport(status=500)).exchange_token("code-1")

        self.assert_error(exc.value, code=10007)

    async def test_network_error_is_unavailable(self) -> None:
        """网络异常同样归下游不可用。"""
        with pytest.raises(ServiceUnavailableError):
            await _provider(_transport(error=httpx.ConnectError("boom"))).exchange_token("code-1")

    async def test_non_object_response_is_config_error(self) -> None:
        """响应体不是 JSON 对象即配置错误（端点给错了 / 网关错误页）。"""
        with pytest.raises(ConfigError, match="响应非对象"):
            await _provider(_transport(token=["not", "object"])).exchange_token("code-1")


class TestUserInfo(UnitCase):
    """userinfo：身份映射与端点缺失。"""

    async def test_maps_identity_and_sets_idp_key(self) -> None:
        """身份映射取 preferred_username，来源标识固定为 issuer（外部身份映射键）。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        user = await _provider(_transport(requests=requests)).userinfo("at-1")

        assert (user.subject, user.username, user.email, user.idp_key) == (
            "user-1",
            "zhangsan",
            "zhangsan@example.com",
            _ISSUER,
        )
        assert requests[-1].headers["Authorization"] == "Bearer at-1"

    async def test_username_falls_back_to_name_then_email(self) -> None:
        """缺 preferred_username 时回落 name，再回落 email。"""
        by_name = ConcurrentStableDict({"sub": "s-1", "name": "张三"})
        by_email = ConcurrentStableDict({"sub": "s-1", "email": "a@example.com"})

        named = await _provider(_transport(userinfo=by_name)).userinfo("at-1")
        mailed = await _provider(_transport(userinfo=by_email)).userinfo("at-1")

        assert named.username == "张三"
        assert mailed.username == "a@example.com"

    async def test_missing_userinfo_endpoint_is_config_error(self) -> None:
        """发现文档缺 userinfo 端点即拒。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.get_and_remove("userinfo_endpoint")

        with pytest.raises(ConfigError, match="缺字段 userinfo_endpoint"):
            await _provider(_transport(discovery=discovery)).userinfo("at-1")


class TestVerifyToken(UnitCase):
    """票据校验：JWKS 验签 + kid 未命中强刷 + nonce。"""

    async def test_verifies_and_backfills_idp_key(self) -> None:
        """验签成功回填身份声明与来源标识；nonce 一致时通过。"""
        token = _sign(_claims())

        claims = await _provider(_transport()).verify_token(token, audience="bms-client", nonce="n-1")

        assert claims.subject == "user-1"
        assert claims.idp_key == _ISSUER

    async def test_nonce_mismatch_is_auth_error(self) -> None:
        """nonce 不一致即拒（ID Token 重放防护）。"""
        token = _sign(_claims("other"))

        with pytest.raises(AuthError) as exc:
            await _provider(_transport()).verify_token(token, nonce="n-1")

        self.assert_error(exc.value, code=20001, message="nonce 校验失败")

    async def test_nonce_check_skipped_when_not_expected(self) -> None:
        """不给期望 nonce 时不校验声明（无 nonce 场景复用同一入口）。"""
        token = _sign(_claims("whatever"))

        claims = await _provider(_transport()).verify_token(token)

        assert claims.subject == "user-1"

    async def test_refreshes_jwks_once_when_kid_missing(self) -> None:
        """首次验签失败（kid 未命中）时强制刷新一次 JWKS 再试——密钥轮换后的恢复路径。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        documents: ConcurrentStableList[Any] = ConcurrentStableList([_jwks_document("old-kid"), _jwks_document(_KID)])
        provider = _provider(_transport(jwks_documents=documents, requests=requests))

        claims = await provider.verify_token(_sign(_claims()))

        jwks_hits = [item for item in requests if item.url.path.endswith("/certs")]
        assert len(jwks_hits) == 2
        assert claims.subject == "user-1"

    async def test_missing_jwks_uri_is_config_error(self) -> None:
        """发现文档缺 JWKS 端点即拒。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.get_and_remove("jwks_uri")

        with pytest.raises(ConfigError, match="缺字段 jwks_uri"):
            await _provider(_transport(discovery=discovery)).verify_token(_sign(_claims()))


class TestProbe(UnitCase):
    """连通性探测：只回摘要，四类失败各有一句诊断。"""

    async def test_success_is_reachable(self) -> None:
        """发现文档齐备即可达。"""
        result = await _provider(_transport()).probe()

        assert (result.reachable, result.status, result.detail) == (True, 200, "Discovery 正常")

    async def test_non_success_status_is_unreachable(self) -> None:
        """非 2xx 不可达，诊断带状态码。"""
        result = await _provider(_transport(status=503)).probe()

        assert result.reachable is False
        assert result.status == 503
        assert "非 2xx" in result.detail

    async def test_invalid_json_is_unreachable(self) -> None:
        """响应不是合法 JSON 时不可达（不抛错，交管理面展示）。"""
        result = await _provider(_transport(as_json=False)).probe()

        assert result.reachable is False
        assert "非合法 JSON" in result.detail

    async def test_non_object_is_unreachable(self) -> None:
        """响应不是对象时不可达。"""
        result = await _provider(_transport(discovery=["x"])).probe()

        assert result.reachable is False
        assert "非对象" in result.detail

    async def test_missing_required_fields_is_unreachable(self) -> None:
        """缺关键字段（issuer / 授权 / 令牌端点）时不可达。"""
        discovery = ConcurrentStableDict(_DISCOVERY)
        discovery.get_and_remove("token_endpoint")

        result = await _provider(_transport(discovery=discovery)).probe()

        assert result.reachable is False
        assert "缺关键字段" in result.detail

    async def test_network_error_is_unreachable(self) -> None:
        """网络不可达时不可达。"""
        result = await _provider(_transport(error=httpx.ConnectError("boom"))).probe()

        assert result.reachable is False
        assert "不可达" in result.detail


class TestFactory(UnitCase):
    """工厂：配置不全拒启，齐备即构造。"""

    def test_requires_issuer_client_and_secret(self) -> None:
        """缺 issuer / client_id / client_secret 时抛插件错误 40002（启动期拒启）。"""
        with pytest.raises(PluginError) as exc:
            OidcIdentityProviderFactory(Settings()).create()

        self.assert_error(exc.value, code=40002, message="配置缺失")

    def test_builds_from_settings(self) -> None:
        """配置齐备时按 [identity_provider] 构造（scope / TTL 一并带过去）。"""
        settings = Settings.model_validate(
            {
                "identity_provider": {
                    "issuer": _ISSUER,
                    "client_id": "bms-client",
                    "client_secret": "s3cr3t",
                    "redirect_uri": "https://bms.example.com/callback",
                    "scopes": ["openid"],
                }
            }
        )

        provider = OidcIdentityProviderFactory(settings).create()

        assert isinstance(provider, OidcIdentityProvider)
        assert provider.plugin_name == "oidc"
        assert list(cast("Any", provider)._scopes) == ["openid"]
