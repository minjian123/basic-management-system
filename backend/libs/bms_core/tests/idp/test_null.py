"""身份源占位实现（Kiwi 2783）：占位授权 / 令牌 / 用户 / 声明固定返回，探测 fail-closed。

为什么钉住：占位身份源是「未接入真实 IdP」时装配唯一能拿到的实现，它必须**看起来能用但不越权**——
固定返回可断言、来源标识恒为 `null`（外部身份映射不会把它当真实来源），探测恒不可达（管理面不会把
未接入报成健康）。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.idp.null import NullIdentityProvider
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2783)


class TestNullIdentityProvider(UnitCase):
    """占位身份源：四步固定返回 + 探测不可达。"""

    def test_is_null_object(self) -> None:
        """占位实现走空对象轨（装配期按空对象识别，不参与真实能力判定）。"""
        assert isinstance(NullIdentityProvider(), BaseNullObject)

    async def test_authorize_returns_placeholder_url(self) -> None:
        """授权固定返回占位地址（参数全部忽略，不拼外部域名）。"""
        provider = NullIdentityProvider()

        assert await provider.authorize("st-1", nonce="n-1", code_challenge="c-1") == "https://null-idp/authorize"

    async def test_exchange_token_returns_placeholder_token(self) -> None:
        """换码固定返回占位令牌（无 id_token / 无身份回填）。"""
        token = await NullIdentityProvider().exchange_token("code-1", code_verifier="v-1")

        assert token.access_token == "null-idp-token"
        assert token.token_type == "Bearer"
        assert token.id_token is None
        assert token.identity is None

    async def test_userinfo_returns_placeholder_identity(self) -> None:
        """用户信息固定返回占位外部主体，来源标识恒为 null。"""
        user = await NullIdentityProvider().userinfo("at-1")

        assert (user.subject, user.username, user.idp_key) == ("null-idp-subject", "null-idp-user", "null")

    async def test_verify_token_returns_placeholder_claims(self) -> None:
        """票据校验不验签、固定占位声明（占位期不做可信判定）。"""
        claims = await NullIdentityProvider().verify_token("jwt", audience="api", nonce="n-1")

        assert claims.subject == "null-idp-subject"
        assert claims.idp_key == "null"
        assert dict(claims.payload) == {}

    async def test_probe_is_unreachable(self) -> None:
        """探测恒不可达（fail-closed：未接入不得报健康）。"""
        result = await NullIdentityProvider().probe()

        assert result.reachable is False
        assert result.protocol == "null"
        assert result.detail != ""
