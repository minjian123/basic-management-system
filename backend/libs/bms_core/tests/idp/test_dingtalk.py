"""钉钉客户端（Kiwi 2791）：新版 OAuth2 授权 / 用户令牌换取 / 用户信息 / 探测 / 工厂。

为什么钉住：钉钉把「授权失败」与「服务异常」放在同一 HTTP 通道里区分——4xx 是 code / 令牌无效（用户侧，
不该当成平台故障），5xx 与非法 JSON 是下游不可用（该重试）。这条分类一旦混，告警会把用户输错码刷成
平台故障；unionId 优先回落 openId 则是外部身份映射键的稳定性来源（openId 按应用不同）。
"""

# pyright: reportUnknownArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from typing import Any, cast
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import DingtalkAuthError, DingtalkUnavailableError, PluginError
from bms_core.idp.dingtalk import DingtalkIdentityProvider, DingtalkIdentityProviderFactory
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2791)

_CLIENT_ID = "ding-client"
_REDIRECT = "https://bms.example.com/callback"
_API = "https://api.dingtalk.com"

_TOKEN_OK: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {"accessToken": "user-token", "expireIn": 7200, "refreshToken": "rt-1"}
)
_ME_OK: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {"unionId": "union-1", "openId": "open-1", "nick": "张三", "email": "zhangsan@example.com"}
)


def _transport(
    *,
    token: object = None,
    me: object = None,
    status: int = 200,
    body: str | None = None,
    error: Exception | None = None,
    requests: ConcurrentStableList[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """构造钉钉接口作答器（按路径分派并记录出站请求）。"""

    def _handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if error is not None:
            raise error
        is_token = request.url.path.endswith("/v1.0/oauth2/userAccessToken")
        payload: object = _TOKEN_OK if is_token else _ME_OK
        if is_token and token is not None:
            payload = token
        if not is_token and me is not None:
            payload = me
        if body is not None:
            return httpx.Response(status, text=body)
        content = dict(payload) if isinstance(payload, ConcurrentStableDict) else payload
        return httpx.Response(status, json=cast("Any", content))

    return httpx.MockTransport(_handler)


def _provider(transport: httpx.MockTransport | None = None, **overrides: object) -> DingtalkIdentityProvider:
    """构造钉钉客户端（默认最小合法配置）。"""
    options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"client_id": _CLIENT_ID, "client_secret": "s3cr3t", "redirect_uri": _REDIRECT}
    )
    for key, value in overrides.items():
        options.set(key, value)
    return DingtalkIdentityProvider(transport=transport, **cast("Any", dict(options)))


def _query(url: str) -> ConcurrentStableDict[str, str]:
    """解析 URL 查询串为映射。"""
    return ConcurrentStableDict(parse_qsl(urlsplit(url).query))


class TestAuthorize(UnitCase):
    """授权入口：新版 OAuth2 参数齐备。"""

    async def test_builds_oauth2_authorize_url(self) -> None:
        """授权 URL 带 client_id / redirect_uri / scope / state / prompt 六个参数。"""
        url = await _provider(_transport()).authorize("st-1")
        query = _query(url)

        assert url.startswith("https://login.dingtalk.com/oauth2/auth?")
        assert query["client_id"] == _CLIENT_ID
        assert query["redirect_uri"] == _REDIRECT
        assert (query["response_type"], query["scope"], query["state"], query["prompt"]) == (
            "code",
            "openid",
            "st-1",
            "consent",
        )

    async def test_custom_scope_and_prompt(self) -> None:
        """scope / prompt 可由行配置覆盖（openid corpid 形态需要空格）。"""
        url = await _provider(_transport(), scope="openid corpid", prompt="none").authorize("st")

        query = _query(url)

        assert query["scope"] == "openid corpid"
        assert query["prompt"] == "none"


class TestExchangeToken(UnitCase):
    """换码：JSON 体字段与三类失败分流。"""

    async def test_posts_json_and_parses_token(self) -> None:
        """换码用 POST JSON 提交四字段，解析出用户令牌 / 有效期 / 刷新令牌。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        token = await _provider(_transport(requests=requests)).exchange_token("code-1")
        request = next(item for item in requests if item.url.path.endswith("/userAccessToken"))
        payload = ConcurrentStableDict(cast("Any", json.loads(request.content.decode())))

        assert request.method == "POST"
        assert (payload["clientId"], payload["clientSecret"], payload["code"]) == (_CLIENT_ID, "s3cr3t", "code-1")
        assert payload["grantType"] == "authorization_code"
        assert (token.access_token, token.token_type, token.expires_in) == ("user-token", "Bearer", 7200)
        assert token.refresh_token == "rt-1"

    async def test_missing_access_token_is_auth_error(self) -> None:
        """响应没给令牌即授权失败 20061（不当成下游故障）。"""
        token: ConcurrentStableDict[str, object] = ConcurrentStableDict({"expireIn": 7200})

        with pytest.raises(DingtalkAuthError) as exc:
            await _provider(_transport(token=token)).exchange_token("code-1")

        self.assert_error(exc.value, code=20061, message="未返回访问令牌")

    async def test_client_error_is_auth_error(self) -> None:
        """4xx 归授权失败（code 无效 / 用户未授权）。"""
        with pytest.raises(DingtalkAuthError) as exc:
            await _provider(_transport(status=400)).exchange_token("code-1")

        self.assert_error(exc.value, code=20061, message="拒绝请求")

    async def test_server_error_is_unavailable(self) -> None:
        """5xx 归下游不可用（可重试）。"""
        with pytest.raises(DingtalkUnavailableError) as exc:
            await _provider(_transport(status=500)).exchange_token("code-1")

        self.assert_error(exc.value, code=20062, message="服务异常")

    async def test_invalid_json_is_unavailable(self) -> None:
        """响应不是合法 JSON 即下游不可用。"""
        with pytest.raises(DingtalkUnavailableError, match="非合法 JSON"):
            await _provider(_transport(body="<html>502</html>")).exchange_token("code-1")

    async def test_non_object_response_is_unavailable(self) -> None:
        """响应不是对象即下游不可用。"""
        with pytest.raises(DingtalkUnavailableError, match="响应非对象"):
            await _provider(_transport(token=["x"])).exchange_token("code-1")

    async def test_network_error_is_unavailable(self) -> None:
        """网络异常归下游不可用。"""
        with pytest.raises(DingtalkUnavailableError):
            await _provider(_transport(error=httpx.ConnectError("boom"))).exchange_token("code-1")


class TestUserInfo(UnitCase):
    """用户信息：unionId 优先、身份标识缺失即拒。"""

    async def test_prefers_union_id(self) -> None:
        """unionId 优先作为外部主体（跨应用稳定），并带用户令牌头。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        user = await _provider(_transport(requests=requests)).userinfo("user-token")

        assert (user.subject, user.username, user.name, user.email, user.idp_key) == (
            "union-1",
            "张三",
            "张三",
            "zhangsan@example.com",
            _CLIENT_ID,
        )
        assert requests[-1].headers["x-acs-dingtalk-access-token"] == "user-token"

    async def test_falls_back_to_open_id_and_nick(self) -> None:
        """缺 unionId 回落 openId；缺 nick 用主体充当显示名。"""
        me: ConcurrentStableDict[str, object] = ConcurrentStableDict({"openId": "open-9"})

        user = await _provider(_transport(me=me)).userinfo("user-token")

        assert (user.subject, user.username, user.name, user.email) == ("open-9", "open-9", "open-9", None)

    async def test_missing_identity_is_auth_error(self) -> None:
        """既无 unionId 也无 openId 即授权失败。"""
        with pytest.raises(DingtalkAuthError) as exc:
            await _provider(_transport(me=ConcurrentStableDict({"nick": "x"}))).userinfo("user-token")

        self.assert_error(exc.value, code=20061, message="未返回用户身份标识")

    async def test_client_error_on_userinfo_is_auth_error(self) -> None:
        """userinfo 的 4xx 同样是授权失败（令牌无效）。"""
        with pytest.raises(DingtalkAuthError):
            await _provider(_transport(status=401)).userinfo("bad-token")


class TestProbeAndFactory(UnitCase):
    """探测与工厂。"""

    async def test_probe_treats_client_error_as_reachable(self) -> None:
        """占位 code 必然被拒（4xx），端点可达即记为可达；5xx 与网络异常记为不可达。"""
        reachable = await _provider(_transport(status=400)).probe()
        broken = await _provider(_transport(status=502)).probe()
        network = await _provider(_transport(error=httpx.ConnectError("boom"))).probe()

        assert (reachable.reachable, reachable.status, reachable.protocol) == (True, 400, "dingtalk")
        assert broken.reachable is False
        assert "服务异常" in broken.detail
        assert network.reachable is False

    def test_factory_requires_credentials(self) -> None:
        """工厂缺 client_id / client_secret 拒启（40002）；齐备即构造。"""
        with pytest.raises(PluginError) as exc:
            DingtalkIdentityProviderFactory(Settings()).create()
        self.assert_error(exc.value, code=40002, message="配置缺失")

        settings = Settings.model_validate(
            {
                "identity_provider": {
                    "dingtalk_client_id": _CLIENT_ID,
                    "dingtalk_client_secret": "s3cr3t",
                    "redirect_uri": _REDIRECT,
                }
            }
        )
        provider = DingtalkIdentityProviderFactory(settings).create()

        assert isinstance(provider, DingtalkIdentityProvider)
        assert provider.plugin_name == "dingtalk"

    async def test_custom_api_base_url_is_trimmed(self) -> None:
        """接口基址尾斜杠去除（否则拼出双斜杠路径被钉钉判非法）。"""
        provider = _provider(_transport(), api_base_url=f"{_API}/")

        await provider.exchange_token("code-1")

        assert cast("Any", provider)._api_base_url == _API
