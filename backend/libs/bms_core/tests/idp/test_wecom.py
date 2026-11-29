"""企业微信客户端（Kiwi 2790）：两种授权入口 / 应用令牌缓存 / 成员身份解析 / 探测 / 工厂。

为什么钉住：企微是「扫码 + 内嵌 H5」两种入口共用一条换身份接口的协议，两处入口参数不同（login_type 与
scope / wechat_redirect 锚点），写错会导致扫码进入后回跳失败；应用令牌（gettoken）有调用频次限制，
缓存与 120 秒提前量写错会让整批登录在临界时刻拿到已失效令牌；errcode 分类错会把「凭据配错」当成
「用户未授权」，现场排查直接被误导。
"""

# pyright: reportUnknownArgumentType=false

from __future__ import annotations

from typing import Any, cast
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, PluginError, WecomAuthError, WecomConfigError, WecomUnavailableError
from bms_core.idp.wecom import WecomIdentityProvider, WecomIdentityProviderFactory
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2790)

_CORP = "corp-1"
_AGENT = "agent-1"
_REDIRECT = "https://bms.example.com/callback"
_API = "https://qyapi.weixin.qq.com"

_TOKEN_OK: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {"errcode": 0, "access_token": "app-token", "expires_in": 7200}
)
_USER_OK: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 0, "userid": "zhangsan"})


def _transport(
    *,
    token: object = None,
    user: object = None,
    status: int = 200,
    as_json: bool = True,
    error: Exception | None = None,
    requests: ConcurrentStableList[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """构造企微接口作答器（按路径分派并记录出站请求）。"""

    def _handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if error is not None:
            raise error
        is_token = request.url.path.endswith("/cgi-bin/gettoken")
        payload: object = _TOKEN_OK if is_token else _USER_OK
        if is_token and token is not None:
            payload = token
        if not is_token and user is not None:
            payload = user
        body = dict(payload) if isinstance(payload, ConcurrentStableDict) else payload
        if not as_json:
            return httpx.Response(status, text=str(body))
        return httpx.Response(status, json=cast("Any", body))

    return httpx.MockTransport(_handler)


def _provider(transport: httpx.MockTransport | None = None, **overrides: object) -> WecomIdentityProvider:
    """构造企微客户端（默认最小合法配置）。"""
    options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"corp_id": _CORP, "agent_id": _AGENT, "secret": "s3cr3t", "redirect_uri": _REDIRECT}
    )
    for key, value in overrides.items():
        options.set(key, value)
    return WecomIdentityProvider(transport=transport, **cast("Any", dict(options)))


def _query(url: str) -> ConcurrentStableDict[str, str]:
    """解析 URL 查询串为映射。"""
    return ConcurrentStableDict(parse_qsl(urlsplit(url).query))


class TestAuthorize(UnitCase):
    """两种授权入口：扫码与内嵌 H5。"""

    async def test_qr_mode_uses_login_entry(self) -> None:
        """扫码模式走 login.work.weixin.qq.com，带 login_type 与 agentid。"""
        url = await _provider(_transport()).authorize("st-1")
        query = _query(url)

        assert url.startswith("https://login.work.weixin.qq.com/wwlogin/sso/login?")
        assert (query["login_type"], query["appid"], query["agentid"], query["state"]) == (
            "CorpApp",
            _CORP,
            _AGENT,
            "st-1",
        )
        assert query["redirect_uri"] == _REDIRECT

    async def test_oauth_mode_uses_webview_entry(self) -> None:
        """网页授权模式走 open.weixin.qq.com，带 response_type / scope 与微信锚点。"""
        url = await _provider(_transport(), mode="oauth").authorize("st-1")
        query = _query(url)

        assert url.startswith("https://open.weixin.qq.com/connect/oauth2/authorize?")
        assert url.endswith("#wechat_redirect")
        assert (query["appid"], query["agentid"], query["response_type"], query["scope"]) == (
            _CORP,
            _AGENT,
            "code",
            "snsapi_base",
        )

    async def test_custom_endpoints_and_scope(self) -> None:
        """入口地址 / scope 均可由行配置覆盖（私有化或代开发场景）。"""
        provider = _provider(
            _transport(),
            mode="oauth",
            oauth_url="https://open.example.com/oauth2/authorize",
            scope="snsapi_userinfo",
        )

        url = await provider.authorize("st")

        assert url.startswith("https://open.example.com/oauth2/authorize?")
        assert _query(url)["scope"] == "snsapi_userinfo"


class TestExchangeToken(UnitCase):
    """换身份：应用令牌 + 成员身份，一次取回。"""

    async def test_returns_member_identity_and_caches_app_token(self) -> None:
        """首次换取走两次接口，第二次复用缓存的应用令牌（不重复 gettoken）。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        provider = _provider(_transport(requests=requests))

        first = await provider.exchange_token("code-1")
        second = await provider.exchange_token("code-2")

        token_hits = [item for item in requests if item.url.path.endswith("/cgi-bin/gettoken")]
        user_hits = [item for item in requests if item.url.path.endswith("/cgi-bin/auth/getuserinfo")]
        assert len(token_hits) == 1
        assert len(user_hits) == 2
        assert first.identity is not None
        assert (first.identity.subject, first.identity.username, first.identity.idp_key) == (
            "zhangsan",
            "zhangsan",
            _CORP,
        )
        assert first.access_token == ""
        assert second.identity is not None
        assert ConcurrentStableDict(parse_qsl(str(user_hits[-1].url.query.decode())))["code"] == "code-2"

    async def test_falls_back_to_openid_for_non_member(self) -> None:
        """非企业成员（未返回 userid）回落 openid（访客身份仍可建映射）。"""
        user: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 0, "openid": "open-1"})

        token = await _provider(_transport(user=user)).exchange_token("code-1")

        assert token.identity is not None
        assert token.identity.subject == "open-1"

    async def test_missing_identity_is_auth_error(self) -> None:
        """既无 userid 也无 openid 即授权失败 20058。"""
        user: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 0})

        with pytest.raises(WecomAuthError) as exc:
            await _provider(_transport(user=user)).exchange_token("code-1")

        self.assert_error(exc.value, code=20058, message="未返回用户身份标识")

    async def test_userinfo_errcode_is_auth_error(self) -> None:
        """getuserinfo 返回 errcode 即授权失败（code 无效 / 用户未授权）。"""
        user: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 40029, "errmsg": "invalid code"})

        with pytest.raises(WecomAuthError) as exc:
            await _provider(_transport(user=user)).exchange_token("bad-code")

        self.assert_error(exc.value, code=20058, message="errcode=40029")

    async def test_token_errcode_is_config_error(self) -> None:
        """gettoken 返回 errcode 即配置错误（凭据错，不是用户问题）。"""
        token: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"errcode": 40001, "errmsg": "invalid credential"}
        )

        with pytest.raises(WecomConfigError) as exc:
            await _provider(_transport(token=token)).exchange_token("code-1")

        self.assert_error(exc.value, code=20057, message="errcode=40001")

    async def test_token_without_access_token_is_config_error(self) -> None:
        """gettoken 成功但没给令牌即配置错误。"""
        token: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 0, "expires_in": 7200})

        with pytest.raises(WecomConfigError) as exc:
            await _provider(_transport(token=token)).exchange_token("code-1")

        self.assert_error(exc.value, code=20057, message="未返回 access_token")

    async def test_short_token_ttl_is_cached_with_floor(self) -> None:
        """expires_in 很短时缓存下限 1 秒（不得因提前量算成负数而立刻过期）。"""
        token: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"errcode": 0, "access_token": "short", "expires_in": 60}
        )
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        provider = _provider(_transport(token=token, requests=requests))

        await provider.exchange_token("code-1")
        await provider.exchange_token("code-2")

        assert len([item for item in requests if item.url.path.endswith("/cgi-bin/gettoken")]) == 1

    async def test_missing_expires_in_falls_back_to_default(self) -> None:
        """expires_in 缺失时按缺省有效期缓存（走 else 分支，不误解为立即过期）。"""
        token: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 0, "access_token": "t"})
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
        provider = _provider(_transport(token=token, requests=requests))

        await provider.exchange_token("code-1")
        await provider.exchange_token("code-2")

        assert len([item for item in requests if item.url.path.endswith("/cgi-bin/gettoken")]) == 1

    async def test_http_error_is_unavailable(self) -> None:
        """接口非 2xx 归下游不可用 20059。"""
        with pytest.raises(WecomUnavailableError) as exc:
            await _provider(_transport(status=500)).exchange_token("code-1")

        self.assert_error(exc.value, code=20059)

    async def test_non_object_response_is_unavailable(self) -> None:
        """响应非 JSON 对象归下游不可用。"""
        with pytest.raises(WecomUnavailableError, match="响应非对象"):
            await _provider(_transport(token=["x"])).exchange_token("code-1")

    async def test_network_error_is_unavailable(self) -> None:
        """网络异常归下游不可用。"""
        with pytest.raises(WecomUnavailableError):
            await _provider(_transport(error=httpx.ConnectError("boom"))).exchange_token("code-1")


class TestProbeAndFactory(UnitCase):
    """探测、契约面与工厂。"""

    async def test_userinfo_is_not_supported(self) -> None:
        """企微无独立 userinfo 时序，显式报 40001。"""
        with pytest.raises(ConfigError) as exc:
            await _provider(_transport()).userinfo("at-1")

        self.assert_error(exc.value, code=40001, message="不支持独立 userinfo")

    async def test_probe_reports_credential_state(self) -> None:
        """凭据有效即可达；errcode 非零记不可达并带 errcode 数值。"""
        ok = await _provider(_transport()).probe()
        bad_token: ConcurrentStableDict[str, object] = ConcurrentStableDict({"errcode": 40013})
        bad = await _provider(_transport(token=bad_token)).probe()
        network = await _provider(_transport(error=httpx.ConnectError("boom"))).probe()
        unreachable_body = await _provider(_transport(as_json=False)).probe()
        non_object = await _provider(_transport(token=["x"])).probe()

        assert ok.reachable is True
        assert ok.detail == "gettoken 正常（凭据有效）"
        assert bad.reachable is False
        assert "errcode=40013" in bad.detail
        assert network.reachable is False
        assert unreachable_body.reachable is False
        assert non_object.reachable is False
        assert non_object.detail == "企业微信响应非对象"

    def test_factory_requires_credentials(self) -> None:
        """工厂缺 corp_id / agent_id / secret 拒启（40002）；齐备即构造。"""
        with pytest.raises(PluginError) as exc:
            WecomIdentityProviderFactory(Settings()).create()
        self.assert_error(exc.value, code=40002, message="配置缺失")

        settings = Settings.model_validate(
            {
                "identity_provider": {
                    "wecom_corp_id": _CORP,
                    "wecom_agent_id": _AGENT,
                    "wecom_secret": "s3cr3t",
                    "redirect_uri": _REDIRECT,
                }
            }
        )
        provider = WecomIdentityProviderFactory(settings).create()

        assert isinstance(provider, WecomIdentityProvider)
        assert provider.plugin_name == "wecom"

    async def test_custom_api_base_url_is_trimmed(self) -> None:
        """接口基址尾斜杠自动去除（否则拼出双斜杠路径）。"""
        provider = _provider(_transport(), api_base_url=f"{_API}/")

        await provider.exchange_token("code-1")

        assert cast("Any", provider)._api_base_url == _API
