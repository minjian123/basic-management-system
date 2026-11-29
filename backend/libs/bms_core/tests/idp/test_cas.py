"""CAS 客户端（Kiwi 2789）：登录跳转 / serviceValidate 解析 / 属性映射 / 响应安全 / 探测 / 工厂。

为什么钉住：CAS 没有令牌、也没有独立 userinfo——**票据校验那一次响应就是身份全部来源**。三个点最危险：
① XML 不设防会让 `<!DOCTYPE` 实体膨胀与 XXE 打穿进程；② 响应无体积上限等于让 IdP 决定我们吃多少内存；
③ 属性映射候选序写错会把 `cn`（显示名）当用户名，建号后与外部系统对不上。
出站经 httpx 传输层替身，不替换引擎 / 会话。
"""

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError, ConfigError, PluginError, ServiceUnavailableError
from bms_core.idp.cas import CasIdentityProvider, CasIdentityProviderFactory, normalize_attribute_map
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2789)

_SERVER = "https://cas.example.com/cas"
_REDIRECT = "https://bms.example.com/callback"

_SUCCESS = """<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationSuccess>
    <cas:user>cas-user</cas:user>
    <cas:attributes>
      <cas:uid>uid-1</cas:uid>
      <cas:mail>u@example.com</cas:mail>
      <cas:cn>Zhang San</cas:cn>
    </cas:attributes>
  </cas:authenticationSuccess>
</cas:serviceResponse>"""

_FAILURE = """<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationFailure code="INVALID_TICKET">票据无效</cas:authenticationFailure>
</cas:serviceResponse>"""


def _transport(
    body: str = _SUCCESS,
    *,
    status: int = 200,
    error: Exception | None = None,
    requests: ConcurrentStableList[httpx.Request] | None = None,
) -> httpx.MockTransport:
    """构造 CAS 端点作答器（记录出站请求供断言）。"""

    def _handler(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        if error is not None:
            raise error
        return httpx.Response(status, text=body)

    return httpx.MockTransport(_handler)


def _provider(transport: httpx.MockTransport | None = None, **overrides: object) -> CasIdentityProvider:
    """构造 CAS 客户端（默认最小合法配置）。"""
    options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"server_url": _SERVER, "redirect_uri": _REDIRECT}
    )
    for key, value in overrides.items():
        options.set(key, value)
    return CasIdentityProvider(transport=transport, **cast("Any", dict(options)))


class TestAuthorize(UnitCase):
    """登录跳转：service 由上层统一生成，缺省回落回调地址。"""

    async def test_uses_given_service(self) -> None:
        """`service` 原样使用（含 state，保证授权与校验两处一致）。"""
        url = await _provider(_transport()).authorize("st-1", service=f"{_REDIRECT}?state=st-1")

        assert url == f"{_SERVER}/login?service=https%3A%2F%2Fbms.example.com%2Fcallback%3Fstate%3Dst-1"

    async def test_falls_back_to_redirect_uri(self) -> None:
        """未给 `service` 时用回调地址（state / nonce / PKCE 一律忽略）。"""
        url = await _provider(_transport()).authorize("st-1", nonce="n", code_challenge="c")

        assert url == f"{_SERVER}/login?service=https%3A%2F%2Fbms.example.com%2Fcallback"

    async def test_custom_login_path(self) -> None:
        """登录路径可配置（老版本 CAS 只有 `/login`，也有部署在 `/cas/login`）。"""
        url = await _provider(_transport(), login_path="/cas/login").authorize("st-1")

        assert url.startswith(f"{_SERVER}/cas/login?")


class TestServiceValidate(UnitCase):
    """票据校验：一次取回主体与属性。"""

    async def test_parses_principal_and_attributes(self) -> None:
        """主体取 `cas:user`，用户名按默认候选序命中 `uid`，邮箱命中 `mail`。"""
        requests: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        token = await _provider(_transport(requests=requests)).exchange_token("ST-1", service=_REDIRECT)

        assert token.access_token == ""
        identity = token.identity
        assert identity is not None
        assert (identity.subject, identity.username, identity.email, identity.idp_key) == (
            "cas-user",
            "uid-1",
            "u@example.com",
            _SERVER,
        )
        params = ConcurrentStableDict(parse_qsl(str(requests[-1].url.query.decode())))
        assert (params["service"], params["ticket"]) == (_REDIRECT, "ST-1")

    async def test_attribute_value_takes_first_token(self) -> None:
        """多值属性（空格分隔）只取首个 token（CAS 3.0 常见形态）。"""
        identity = await _provider(_transport()).exchange_token("ST-1")
        assert identity.identity is not None
        assert identity.identity.name == "Zhang"

    async def test_attribute_element_form(self) -> None:
        """`<cas:attribute name= value=>` 形态同样解析（部分 CAS 服务端只给这种）。"""
        body = """<cas:serviceResponse xmlns:cas="http://www.yale.edu/tp/cas">
  <cas:authenticationSuccess>
    <cas:user>cas-user</cas:user>
    <cas:attributes>
      <cas:attribute name="account" value="acct-9"/>
      <cas:attribute name="email">mail-9@example.com</cas:attribute>
    </cas:attributes>
  </cas:authenticationSuccess>
</cas:serviceResponse>"""

        identity = await _provider(_transport(body)).exchange_token("ST-1")

        assert identity.identity is not None
        assert (identity.identity.username, identity.identity.email) == ("acct-9", "mail-9@example.com")

    async def test_attribute_map_override_changes_candidates(self) -> None:
        """行配置覆盖候选序后按覆盖取值（默认会取 uid，覆盖后取 account）；非法字段被忽略。"""
        body = """<serviceResponse><authenticationSuccess><user>cas-user</user><attributes>
  <uid>uid-1</uid><account>acct-9</account></attributes></authenticationSuccess></serviceResponse>"""
        overrides: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict(
            {
                "username": ConcurrentStableList(["account"]),
                "unknown": ConcurrentStableList(["x"]),
            }
        )

        identity = await _provider(_transport(body), attribute_map=overrides).exchange_token("ST-1")

        assert identity.identity is not None
        assert identity.identity.username == "acct-9"

    async def test_success_without_attributes_container(self) -> None:
        """成功响应无 attributes 容器时只回主体（用户名回落 principal）。"""
        body = "<serviceResponse><authenticationSuccess><user>cas-user</user></authenticationSuccess></serviceResponse>"

        identity = await _provider(_transport(body)).exchange_token("ST-1")

        assert identity.identity is not None
        assert (identity.identity.username, identity.identity.name, identity.identity.email) == (
            "cas-user",
            None,
            None,
        )

    async def test_blank_attribute_name_and_value_are_skipped(self) -> None:
        """属性名为空即跳过；属性值为空串归一为空（首个 token 为空）。"""
        body = """<serviceResponse><authenticationSuccess><user>cas-user</user><attributes>
  <attribute name="" value="x"/><note></note><uid>uid-1</uid></attributes></authenticationSuccess></serviceResponse>"""

        identity = await _provider(_transport(body)).exchange_token("ST-1")

        assert identity.identity is not None
        assert identity.identity.username == "uid-1"

    async def test_failure_response_is_auth_error(self) -> None:
        """`authenticationFailure` 即认证失败（20001，消息带 IdP 错误码）。"""
        with pytest.raises(AuthError) as exc:
            await _provider(_transport(_FAILURE)).exchange_token("ST-1")

        self.assert_error(exc.value, code=20001, message="INVALID_TICKET")

    async def test_failure_without_code_is_auth_error(self) -> None:
        """失败响应缺 `code` 属性时仍拒绝（不静默放过）。"""
        body = """<serviceResponse><authenticationFailure>失败</authenticationFailure></serviceResponse>"""

        with pytest.raises(AuthError, match="unknown"):
            await _provider(_transport(body)).exchange_token("ST-1")

    async def test_missing_success_node_is_unavailable(self) -> None:
        """响应既无成功也无失败节点 → 下游响应非法（10007）。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await _provider(_transport("<serviceResponse/>")).exchange_token("ST-1")

        self.assert_error(exc.value, code=10007, message="缺 authenticationSuccess")

    async def test_missing_principal_is_unavailable(self) -> None:
        """成功节点缺 `user` 节点 / 主体为空白 → 响应非法。"""
        missing = "<serviceResponse><authenticationSuccess></authenticationSuccess></serviceResponse>"
        blank = "<serviceResponse><authenticationSuccess><user> </user></authenticationSuccess></serviceResponse>"

        for body in (missing, blank):
            with pytest.raises(ServiceUnavailableError) as exc:
                await _provider(_transport(body)).exchange_token("ST-1")
            self.assert_error(exc.value, code=10007, message="缺 principal")

    async def test_http_error_is_unavailable(self) -> None:
        """端点非 2xx 归下游不可用。"""
        with pytest.raises(ServiceUnavailableError):
            await _provider(_transport(status=500)).exchange_token("ST-1")

    async def test_network_error_is_unavailable(self) -> None:
        """网络异常归下游不可用。"""
        with pytest.raises(ServiceUnavailableError):
            await _provider(_transport(error=httpx.ConnectError("boom"))).exchange_token("ST-1")


class TestResponseSafety(UnitCase):
    """响应安全：非法 XML / DTD / 实体 / 体积。"""

    async def test_invalid_xml_is_unavailable(self) -> None:
        """非合法 XML 即拒（不尝试宽松解析）。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await _provider(_transport("<not-xml")).exchange_token("ST-1")

        self.assert_error(exc.value, code=10007, message="非合法 XML")

    async def test_doctype_is_rejected(self) -> None:
        """含 `<!DOCTYPE` 即拒（防 XXE）。"""
        body = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><cas:serviceResponse/>'

        with pytest.raises(ServiceUnavailableError) as exc:
            await _provider(_transport(body)).exchange_token("ST-1")

        self.assert_error(exc.value, code=10007, message="禁止的 DTD")

    async def test_entity_declaration_is_rejected(self) -> None:
        """含 `<!ENTITY` 即拒（即使没有 DOCTYPE 也拦，防实体膨胀变体）。"""
        with pytest.raises(ServiceUnavailableError, match="禁止的 DTD"):
            await _provider(_transport("<!ENTITY x 'y'><cas:serviceResponse/>")).exchange_token("ST-1")

    async def test_oversized_response_is_rejected(self) -> None:
        """响应体超 256KB 即拒（不让对端决定我们吃多少内存）。"""
        body = f"<cas:serviceResponse>{'x' * (300 * 1024)}</cas:serviceResponse>"

        with pytest.raises(ServiceUnavailableError) as exc:
            await _provider(_transport(body)).exchange_token("ST-1")

        self.assert_error(exc.value, code=10007, message="响应体超限")


class TestContractSurface(UnitCase):
    """契约面：userinfo 不支持、探测、属性映射归一化、工厂。"""

    async def test_userinfo_is_not_supported(self) -> None:
        """CAS 无独立 userinfo 时序，显式报 40001（不返回空身份）。"""
        with pytest.raises(ConfigError) as exc:
            await _provider(_transport()).userinfo("at-1")

        self.assert_error(exc.value, code=40001, message="不支持独立 userinfo")

    async def test_probe_reports_reachability(self) -> None:
        """任意 HTTP 响应即视为端点可达（不校验票据）。"""
        reachable = await _provider(_transport("", status=400)).probe()
        unreachable = await _provider(_transport(error=httpx.ConnectError("boom"))).probe()

        assert (reachable.reachable, reachable.status, reachable.protocol) == (True, 400, "cas")
        assert unreachable.reachable is False
        assert "不可达" in unreachable.detail

    def test_normalize_attribute_map(self) -> None:
        """行配置属性映射：None 给空映射、非对象拒、只留合法字段、值去空白。"""
        assert dict(normalize_attribute_map(None)) == {}
        with pytest.raises(ConfigError, match="必须是对象"):
            normalize_attribute_map(["username"])
        with pytest.raises(ConfigError, match=r"attribute_map\.email 必须是字符串数组"):
            normalize_attribute_map({"email": "mail"})

        normalized = normalize_attribute_map({"username": [" uid ", ""], "unknown": ["x"]})

        assert list(normalized) == ["username"]
        assert list(cast("Any", normalized.get("username"))) == ["uid"]

    def test_factory_requires_server_url(self) -> None:
        """工厂缺 `cas_server_url` 拒启（40002）；齐备即构造。"""
        with pytest.raises(PluginError) as exc:
            CasIdentityProviderFactory(Settings()).create()
        self.assert_error(exc.value, code=40002, message="cas_server_url")

        settings = Settings.model_validate(
            {"identity_provider": {"cas_server_url": _SERVER, "redirect_uri": _REDIRECT}}
        )
        provider = CasIdentityProviderFactory(settings).create()

        assert isinstance(provider, CasIdentityProvider)
        assert provider.plugin_name == "cas"


def parse_qsl(text: str) -> ConcurrentStableList[tuple[str, str]]:
    """解析 query 串（局部辅助，保持导入面最小）。"""
    from urllib.parse import parse_qsl as _parse

    return ConcurrentStableList(_parse(text))
