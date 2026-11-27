"""请求签名原语（Kiwi 2600）：串料顺序、HMAC 摘要、恒定时间校验的容错与拒绝。

为什么逐段钉住串料：签名是跨系统对接契约（开放接口 / Webhook），行序、大小写与换行
任一处理漂移，调用方算出的签名就会与平台不一致，且表现为「偶发 401」难以定位。
"""

from __future__ import annotations

import hashlib
import hmac

import pytest

from bms_core.core.security import SIGNATURE_ALGORITHM, SIGNATURE_HEADER, SignatureCodec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2600)

_SECRET = "s3cr3t"
_TIMESTAMP = 1_700_000_000
_NONCE = "n-0001"


class TestSignatureHeaderConstants(UnitCase):
    """头部与算法常量：对外契约的一部分。"""

    async def test_constants(self) -> None:
        """签名头与算法名固定（调用方按此计算与放置）。"""
        assert SIGNATURE_HEADER == "X-Signature"
        assert SIGNATURE_ALGORITHM == "sha256"


class TestBuildPayload(UnitCase):
    """待签串料：method 大写 + 五段换行拼接。"""

    async def test_joins_segments_with_newlines(self) -> None:
        """固定行序 `method / path / timestamp / nonce / body`。"""
        payload = SignatureCodec().build_payload(
            method="post", path="/api/v1/orders", timestamp=_TIMESTAMP, nonce=_NONCE, body='{"a":1}'
        )

        assert payload == 'POST\n/api/v1/orders\n1700000000\nn-0001\n{"a":1}'

    async def test_body_defaults_to_empty_segment(self) -> None:
        """无体：body 段为空串（仍占一行，不省略分隔符）。"""
        payload = SignatureCodec().build_payload(method="GET", path="/healthz", timestamp=_TIMESTAMP, nonce=_NONCE)

        assert payload == "GET\n/healthz\n1700000000\nn-0001\n"
        assert payload.endswith("\n")


class TestSign(UnitCase):
    """签名：标准 HMAC-SHA256，hex 小写。"""

    async def test_matches_standard_hmac(self) -> None:
        """与标准库独立计算一致（确认算法与编码口径）。"""
        codec = SignatureCodec()
        expected = hmac.new(
            _SECRET.encode(), f"POST\n/api\n{_TIMESTAMP}\n{_NONCE}\nbody".encode(), hashlib.sha256
        ).hexdigest()

        signature = codec.sign(
            secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE, body="body"
        )

        assert signature == expected
        assert signature == signature.lower()
        assert len(signature) == 64

    async def test_same_input_is_stable(self) -> None:
        """同输入同输出（可重放校验依赖确定性）。"""
        codec = SignatureCodec()
        first = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE)
        second = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE)

        assert first == second

    async def test_sensitive_to_every_segment(self) -> None:
        """密钥 / 路径 / 时间戳 / 随机串 / 体任一变化都改变签名（防拼接歧义）。"""
        codec = SignatureCodec()
        baseline = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE, body="x")

        assert (
            codec.sign(secret="other", method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE, body="x")
            != baseline
        )
        assert (
            codec.sign(secret=_SECRET, method="POST", path="/api2", timestamp=_TIMESTAMP, nonce=_NONCE, body="x")
            != baseline
        )
        assert (
            codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP + 1, nonce=_NONCE, body="x")
            != baseline
        )
        assert (
            codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce="n-0002", body="x")
            != baseline
        )
        assert (
            codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE, body="y")
            != baseline
        )


class TestVerify(UnitCase):
    """校验：恒定时间比对 + 大小写 / 空白容错，篡改即拒。"""

    async def test_accepts_matching_signature(self) -> None:
        """正确签名通过。"""
        codec = SignatureCodec()
        signature = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE)

        assert codec.verify(
            secret=_SECRET,
            signature=signature,
            method="POST",
            path="/api",
            timestamp=_TIMESTAMP,
            nonce=_NONCE,
        )

    async def test_tolerates_case_and_surrounding_space(self) -> None:
        """头部大小写与首尾空白不影响校验（`strip().lower()` 口径）。"""
        codec = SignatureCodec()
        signature = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE)

        assert codec.verify(
            secret=_SECRET,
            signature=f"  {signature.upper()}  ",
            method="POST",
            path="/api",
            timestamp=_TIMESTAMP,
            nonce=_NONCE,
        )

    async def test_rejects_tampered_or_wrong_secret(self) -> None:
        """签名被改 / 密钥不对 / 请求被改：一律拒绝。"""
        codec = SignatureCodec()
        signature = codec.sign(secret=_SECRET, method="POST", path="/api", timestamp=_TIMESTAMP, nonce=_NONCE)

        assert not codec.verify(
            secret=_SECRET,
            signature=signature[:-1] + ("0" if signature[-1] != "0" else "1"),
            method="POST",
            path="/api",
            timestamp=_TIMESTAMP,
            nonce=_NONCE,
        )
        assert not codec.verify(
            secret="other",
            signature=signature,
            method="POST",
            path="/api",
            timestamp=_TIMESTAMP,
            nonce=_NONCE,
        )
        assert not codec.verify(
            secret=_SECRET,
            signature=signature,
            method="POST",
            path="/api2",
            timestamp=_TIMESTAMP,
            nonce=_NONCE,
        )
