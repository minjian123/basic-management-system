"""JWT 密钥工具（Kiwi 2797）：算法白名单 / 公私钥导入 / 公钥 JWKS / 多份合并 / 密钥集。

为什么钉住：这里决定「什么算法能用」和「JWKS 里放什么」。算法白名单放宽到对称算法即可伪造签名；
`build_jwks` 若把私钥参数一并导出，公钥端点就变成了私钥泄露点；`merge_jwks` 不拦 `kid` 冲突会让
服务令牌与用户令牌在同一个公钥端点里互相顶掉（验签随机失败）。密钥材料由测试助手在进程内生成。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import ConfigError
from bms_core.oauth.keys import ALLOWED_ALGORITHMS, JWK_USE_SIGNATURE, TokenKey, build_jwks, merge_jwks, to_key_set
from bms_core.testing.case import UnitCase
from tests_support.jwt_keys import pem_pair

pytestmark = pytest.mark.kiwi_id(2797)


def _key(kid: str = "usr-a", *, algorithm: str = "RS256", with_private: bool = True) -> TokenKey:
    """按测试密钥对构造 `TokenKey`。"""
    private_pem, public_pem = pem_pair(algorithm)
    return TokenKey(
        kid=kid,
        algorithm=algorithm,
        public_key=public_pem,
        private_key=private_pem if with_private else "",
    )


class TestTokenKey(UnitCase):
    """单把密钥：白名单 / 材料齐备 / 导入 / 导出。"""

    def test_whitelist_and_signature_use(self) -> None:
        """只允许 RS256 / ES256；JWK `use` 固定 sig。"""
        assert list(ALLOWED_ALGORITHMS) == ["RS256", "ES256"]
        assert JWK_USE_SIGNATURE == "sig"

    def test_rejects_algorithm_outside_whitelist(self) -> None:
        """对称 / 未登记算法即拒（40001）。"""
        with pytest.raises(ConfigError) as exc:
            TokenKey(kid="usr-a", algorithm="HS256", public_key="x")

        self.assert_error(exc.value, code=40001, message="不在白名单")

    def test_requires_some_key_material(self) -> None:
        """公私钥都缺即拒（空密钥无法签也无法验）。"""
        with pytest.raises(ConfigError) as exc:
            TokenKey(kid="usr-a")

        self.assert_error(exc.value, code=40001, message="缺少公钥 / 私钥")

    def test_can_sign_only_with_private_key(self) -> None:
        """只有带私钥的密钥可签发。"""
        assert _key().can_sign is True
        assert _key(with_private=False).can_sign is False

    def test_signing_requires_private_key(self) -> None:
        """只有公钥时导入私钥报错（验签侧不得误签）。"""
        with pytest.raises(ConfigError) as exc:
            _key(with_private=False).signing_key()

        self.assert_error(exc.value, code=40001, message="未配置私钥")

    def test_verify_requires_public_key(self) -> None:
        """缺公钥时导入验签密钥报错。"""
        key = TokenKey(kid="usr-a", private_key=pem_pair("RS256")[0])

        with pytest.raises(ConfigError) as exc:
            key.verify_key()

        self.assert_error(exc.value, code=40001, message="未配置公钥")

    def test_imports_rsa_and_ec_keys(self) -> None:
        """RSA 与 EC 两族都能导入（算法族由 `algorithm` 前缀决定）。"""
        assert _key("usr-rs").signing_key().key_type == "RSA"
        assert _key("usr-ec", algorithm="ES256").signing_key().key_type == "EC"

    def test_invalid_pem_is_config_error(self) -> None:
        """PEM 非法 / 族不匹配即拒（不把异常抛给调用方）。"""
        key = TokenKey(kid="usr-a", algorithm="RS256", public_key="-----BEGIN PUBLIC KEY-----\nbad\n")

        with pytest.raises(ConfigError) as exc:
            key.verify_key()

        self.assert_error(exc.value, code=40001, message="PEM 非法")

    def test_public_jwk_contains_only_public_parameters(self) -> None:
        """导出的公钥 JWK 带 kid / alg / use，且不含私钥参数 `d`。"""
        jwk = _key("usr-a").public_jwk()

        assert (jwk.get("kid"), jwk.get("alg"), jwk.get("use")) == ("usr-a", "RS256", "sig")
        assert jwk.get("kty") == "RSA"
        assert "d" not in jwk


class TestJwksDocuments(UnitCase):
    """JWKS 文档构建与合并。"""

    def test_build_sorts_by_kid_and_uses_public_only(self) -> None:
        """公钥文档按 kid 排序且只含公钥。"""
        document = build_jwks([_key("usr-b"), _key("usr-a")])
        keys = cast("Any", document.get("keys"))

        assert [entry["kid"] for entry in keys] == ["usr-a", "usr-b"]
        assert all("d" not in entry for entry in keys)

    def test_merge_orders_and_detects_conflict(self) -> None:
        """两份文档合并且按 kid 排序；kid 冲突即拒（40001）。"""
        service = build_jwks([_key("svc-a")])
        user = build_jwks([_key("usr-a")])

        merged = merge_jwks(service, user)
        assert [entry["kid"] for entry in cast("Any", merged.get("keys"))] == ["svc-a", "usr-a"]

        with pytest.raises(ConfigError) as exc:
            merge_jwks(service, build_jwks([_key("svc-a")]))
        self.assert_error(exc.value, code=40001, message="kid 冲突")

    def test_merge_rejects_bad_documents(self) -> None:
        """缺 keys 数组 / 条目非对象 / 条目缺 kid 一律拒。"""
        with pytest.raises(ConfigError, match="缺少 keys 数组"):
            merge_jwks(ConcurrentStableDict({"keys": "not-a-list"}))
        with pytest.raises(ConfigError, match="条目非法"):
            merge_jwks(ConcurrentStableDict({"keys": ["entry"]}))
        with pytest.raises(ConfigError, match="缺少 kid"):
            merge_jwks(ConcurrentStableDict({"keys": [{"kty": "RSA"}]}))

    def test_to_key_set_indexes_by_kid(self) -> None:
        """密钥集按 kid 可命中（本地验签按 `kid` 选键）。"""
        key_set = to_key_set([_key("usr-a"), _key("usr-b", algorithm="ES256")])

        assert key_set.get_by_kid("usr-a") is not None
        assert key_set.get_by_kid("usr-b") is not None

    def test_to_key_set_requires_public_keys(self) -> None:
        """任一密钥缺公钥即拒（不得构造半个密钥集）。"""
        with pytest.raises(ConfigError) as exc:
            to_key_set([TokenKey(kid="usr-a", private_key=pem_pair("RS256")[0])])

        self.assert_error(exc.value, code=40001, message="未配置公钥")
