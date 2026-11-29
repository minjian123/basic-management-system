"""JWKS 缓存与 JWT 验签（Kiwi 2786）：拉取 / 缓存 / 强刷 / 失败分流 / 声明校验。

为什么钉住：`idp/jwks.py` 是所有 JWT 型身份来源的唯一验签内核（OIDC ID Token、服务 JWT、用户双 token、
OIDC Provider 的 access token 全走它）。缓存键与 TTL 写错会让密钥轮换后整批令牌失效；算法白名单放宽会让
对称算法签名绕过（CVE-2016-10555 类）；`iss` / `aud` / `exp` 少验一项就是把别人的令牌当自己的。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

import time
from typing import Any, cast

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import AuthError, ServiceUnavailableError
from bms_core.idp.jwks import (
    DEFAULT_ALGORITHMS,
    DEFAULT_JWKS_TTL,
    DEFAULT_LEEWAY,
    JwksCache,
    verify_jwt,
)
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2786)

_JWKS_URI = "https://idp.example.com/realms/bms/protocol/openid-connect/certs"
_ISSUER = "https://idp.example.com/realms/bms"
_KID = "k1"


def _jwk(kid: str = _KID) -> ConcurrentStableDict[str, object]:
    """把测试公钥导出为带 kid / alg / use 的 JWK。"""
    _private_pem, public_pem = pem_pair("RS256")
    jwk: ConcurrentStableDict[str, object] = ConcurrentStableDict(RSAKey.import_key(public_pem).as_dict(private=False))
    jwk.set("kid", kid)
    jwk.set("alg", "RS256")
    jwk.set("use", "sig")
    return jwk


def _jwks_document(kid: str = _KID) -> ConcurrentStableDict[str, object]:
    """按测试公钥构造标准 JWKS 文档。"""
    return ConcurrentStableDict({"keys": [dict(_jwk(kid))]})


def _key_set(kid: str = _KID) -> KeySet:
    """把测试公钥导入 joserfc 密钥集。"""
    return KeySet.import_key_set(cast("Any", dict(_jwks_document(kid))))


def _sign(claims: ConcurrentStableDict[str, object], *, kid: str = _KID) -> str:
    """用测试私钥签一枚紧凑 JWT（header 带 kid 供验签选键）。"""
    private_pem, _public = pem_pair("RS256")
    return jwt.encode({"alg": "RS256", "kid": kid}, dict(claims), RSAKey.import_key(private_pem))


def _base_claims(**overrides: object) -> ConcurrentStableDict[str, object]:
    """拼一枚未过期、iss / aud 正确的声明，按需覆盖。"""
    now = int(time.time())
    claims: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"iss": _ISSUER, "sub": "user-1", "aud": "bms-client", "iat": now, "exp": now + 300}
    )
    for key, value in overrides.items():
        claims.set(key, value)
    return claims


class _CountingTransport(httpx.MockTransport):
    """计数测试传输：记录出站次数，按预设响应或异常作答（出站替身只到传输层）。"""

    def __init__(self, *, document: object = None, status: int = 200, error: Exception | None = None) -> None:
        self.hits = 0
        self._document = _jwks_document() if document is None else document
        self._status = status
        self._error = error

        def _handler(request: httpx.Request) -> httpx.Response:
            del request
            self.hits += 1
            if self._error is not None:
                raise self._error
            payload = dict(self._document) if isinstance(self._document, ConcurrentStableDict) else self._document
            return httpx.Response(self._status, json=cast("Any", payload))

        super().__init__(_handler)


class TestJwksCache(UnitCase):
    """JWKS 拉取与缓存：TTL 命中 / 强刷 / 失败分流。"""

    async def test_fetches_once_then_hits_cache(self) -> None:
        """首次拉取后 TTL 内命中缓存（不重复出站）。"""
        transport = _CountingTransport()
        cache = JwksCache(ttl=DEFAULT_JWKS_TTL, transport=transport)

        first = await cache.get(_JWKS_URI)
        second = await cache.get(_JWKS_URI)

        assert transport.hits == 1
        assert first is second
        assert first.get_by_kid(_KID) is not None

    async def test_force_refreshes_even_within_ttl(self) -> None:
        """force 跳缓存（密钥轮换后 kid 未命中的重试用它）。"""
        transport = _CountingTransport()
        cache = JwksCache(transport=transport)
        await cache.get(_JWKS_URI)

        await cache.get(_JWKS_URI, force=True)

        assert transport.hits == 2

    async def test_expired_entry_refetches(self) -> None:
        """TTL 归零后视为过期，重新出站（避免密钥轮换后长期用旧公钥）。"""
        transport = _CountingTransport()
        cache = JwksCache(ttl=0, transport=transport)

        await cache.get(_JWKS_URI)
        await cache.get(_JWKS_URI)

        assert transport.hits == 2

    async def test_non_success_is_unavailable(self) -> None:
        """非 2xx 视为下游不可用（10007），不当作验签失败。"""
        cache = JwksCache(transport=_CountingTransport(status=500))

        with pytest.raises(ServiceUnavailableError) as exc:
            await cache.get(_JWKS_URI)

        self.assert_error(exc.value, code=10007)

    async def test_network_error_is_unavailable(self) -> None:
        """网络异常同样归下游不可用（调用方可重试，不是令牌问题）。"""
        cache = JwksCache(transport=_CountingTransport(error=httpx.ConnectError("boom")))

        with pytest.raises(ServiceUnavailableError):
            await cache.get(_JWKS_URI)

    async def test_non_object_payload_is_auth_error(self) -> None:
        """响应不是 JSON 对象即令牌校验失败（20001）。"""
        cache = JwksCache(transport=_CountingTransport(document=["not", "an", "object"]))

        with pytest.raises(AuthError) as exc:
            await cache.get(_JWKS_URI)

        self.assert_error(exc.value, code=20001, message="非对象")

    async def test_unparsable_key_set_is_auth_error(self) -> None:
        """文档结构非法（无法导入密钥集）即令牌校验失败。"""
        cache = JwksCache(transport=_CountingTransport(document={"keys": [{"kty": "unknown"}]}))

        with pytest.raises(AuthError) as exc:
            await cache.get(_JWKS_URI)

        self.assert_error(exc.value, code=20001, message="JWKS 解析失败")


class TestVerifyJwt(UnitCase):
    """验签与声明校验：命中即返回身份声明，任一不符即拒。"""

    def test_returns_identity_claims(self) -> None:
        """签验成功时回填主体 / 签发方 / 受众 / 时间与完整载荷。"""
        claims = verify_jwt(_sign(_base_claims()), _key_set(), issuer=_ISSUER, audience="bms-client")

        assert claims.subject == "user-1"
        assert claims.issuer == _ISSUER
        assert list(claims.audience) == ["bms-client"]
        assert claims.expires_at > claims.issued_at > 0
        assert dict(claims.payload)["iss"] == _ISSUER

    def test_audience_list_and_missing_forms(self) -> None:
        """aud 支持字符串与数组两种形态；缺失时受众为空集（不报错）。"""
        multi = verify_jwt(_sign(_base_claims(aud=["bms-client", "other"])), _key_set(), issuer=_ISSUER)
        assert list(multi.audience) == ["bms-client", "other"]

        claims = _base_claims()
        claims.get_and_remove("aud")
        unnamed = verify_jwt(_sign(claims), _key_set(), issuer=_ISSUER)
        assert list(unnamed.audience) == []

    def test_missing_issue_time_becomes_zero(self) -> None:
        """缺 iat 时归一为 0（exp 仍必填，签发时间缺失不算验签失败）。"""
        claims = _base_claims()
        claims.get_and_remove("iat")

        verified = verify_jwt(_sign(claims), _key_set(), issuer=_ISSUER)

        assert verified.issued_at == 0
        assert verified.expires_at > 0

    def test_rejects_wrong_issuer(self) -> None:
        """iss 不符即拒（防跨租户 / 跨环境令牌串用）。"""
        with pytest.raises(AuthError) as exc:
            verify_jwt(_sign(_base_claims()), _key_set(), issuer="https://other.example.com")

        self.assert_error(exc.value, code=20001, message="声明校验失败")

    def test_rejects_expired_token(self) -> None:
        """过期令牌拒（容差内的时钟偏差由 leeway 承担，这里超出容差）。"""
        expired = _base_claims(exp=int(time.time()) - DEFAULT_LEEWAY - 60)

        with pytest.raises(AuthError):
            verify_jwt(_sign(expired), _key_set(), issuer=_ISSUER)

    def test_rejects_wrong_audience(self) -> None:
        """期望受众不符即拒（用户令牌不能当服务令牌用）。"""
        with pytest.raises(AuthError):
            verify_jwt(_sign(_base_claims()), _key_set(), issuer=_ISSUER, audience="service")

    def test_rejects_unlisted_algorithm(self) -> None:
        """算法白名单之外即拒（只有非对称算法可用）。"""
        with pytest.raises(AuthError) as exc:
            verify_jwt(
                _sign(_base_claims()),
                _key_set(),
                issuer=_ISSUER,
                algorithms=ConcurrentStableList(["ES256"]),
            )

        self.assert_error(exc.value, code=20001, message="票据验签失败")

    def test_rejects_unknown_kid(self) -> None:
        """kid 不在密钥集内即拒（不尝试遍历其他公钥）。"""
        with pytest.raises(AuthError):
            verify_jwt(_sign(_base_claims(), kid="unknown"), _key_set(), issuer=_ISSUER)

    def test_defaults_are_asymmetric_only(self) -> None:
        """默认白名单只含 RS256 / ES256，容差与缓存 TTL 为登记值。"""
        assert list(DEFAULT_ALGORITHMS) == ["RS256", "ES256"]
        assert DEFAULT_JWKS_TTL == 300.0
        assert DEFAULT_LEEWAY == 30
