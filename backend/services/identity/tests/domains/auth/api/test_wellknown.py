"""JWKS 公开端点：免鉴权、不套统一响应、只发公钥。

只发公钥是硬约束（发私钥等于把签名能力公开）；`kid` 冲突时必须 503 而不是发一份有歧义的键集——
网关拿歧义键集验签会出现「同一 kid 两个公钥」，表现为随机 401。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import HTTPException

from bms_core.core.exceptions import ConfigError
from bms_identity.domains.auth.api import wellknown
from tests_support.service_cases import IdentityCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3458)


class TestJwksEndpoint(IdentityCase):
    """装配态端点行为。"""

    async def test_returns_public_keys_only(self) -> None:
        """文档只含 `keys`，每个键只带公钥字段（无私钥 `d`）。"""
        response = await self.http.get("/.well-known/jwks.json")

        assert response.status_code == 200
        document = response.json()
        assert list(document) == ["keys"]
        assert document["keys"]
        for key in document["keys"]:
            assert "d" not in key
            assert key["kty"] == "RSA"
            assert key["kid"].startswith(("svc-", "usr-"))

    async def test_keys_sorted_by_kid(self) -> None:
        """两类公钥合并后按 kid 排序（输出稳定，便于缓存与比对）。"""
        keys = (await self.http.get("/.well-known/jwks.json")).json()["keys"]

        kids = [key["kid"] for key in keys]
        assert kids == sorted(kids)

    async def test_not_wrapped_by_unified_response(self) -> None:
        """返回标准 JWKS 文档而非统一响应包体（网关按标准文档解析）。"""
        document = (await self.http.get("/.well-known/jwks.json")).json()

        assert "code" not in document
        assert "data" not in document


class TestMergeFailure(ServiceUnitCase):
    """`kid` 冲突 / 文档非法 → 503（fail-closed）。"""

    async def test_conflict_returns_503(self) -> None:
        """合并抛配置错误时端点转 503，不发有歧义的键集。"""

        def _raise(*_args: object, **_kwargs: object) -> object:
            raise ConfigError("kid 冲突")

        self.monkeypatch.setattr(wellknown, "merge_jwks", _raise)
        issuer = SimpleNamespace(jwks=lambda: {"keys": [{"kid": "svc-a"}]})
        request = cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(service_token=issuer))))

        with pytest.raises(HTTPException) as exc:
            await wellknown.get_jwks(request)

        assert exc.value.status_code == 503

    async def test_no_issuer_returns_empty_keys(self) -> None:
        """两类签发者都未装配时返回空键集（未启用的服务不因缺键而 500）。"""
        request = cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))

        document = await wellknown.get_jwks(request)

        assert document == {"keys": []}
