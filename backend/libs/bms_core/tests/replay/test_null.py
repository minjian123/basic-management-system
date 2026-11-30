"""防重放缺省实现（Kiwi 2945）。

为什么钉住：占位守卫只放宽**nonce 去重**（不连 Redis＝不拦截重复 nonce），时间窗与签名仍必须真实校验。
若把时间窗也一起放宽，未接入 Redis 的阶段会变成「任何过期请求都放行」，等于开放接口没有防重放。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.security import SignatureCodec
from bms_core.replay.base import REPLAY_WINDOW, ReplayReason
from bms_core.replay.null import NullReplayGuard
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2945)

_SECRET = "s3cr3t"
_NOW = 1_767_000_000


def _signature(timestamp: int, nonce: str) -> str:
    """按契约串料计算签名。

    Args:
        timestamp: 请求时间戳。
        nonce: 随机串。

    Returns:
        str: hex 小写签名。
    """
    return SignatureCodec().sign(secret=_SECRET, method="GET", path="/open/v1/ping", timestamp=timestamp, nonce=nonce)


class TestNullReplayGuard(UnitCase):
    """占位防重放：nonce 恒定通过，时间窗与签名照常校验。"""

    async def test_duplicate_nonce_still_passes(self) -> None:
        """同一 nonce 连续两次都放行（未接 Redis 不拦截重复）。"""
        guard = NullReplayGuard()
        signature = _signature(_NOW, "nonce-1")

        first = await guard.verify(
            method="GET",
            path="/open/v1/ping",
            timestamp=_NOW,
            nonce="nonce-1",
            signature=signature,
            secret=_SECRET,
            now=_NOW,
        )
        second = await guard.verify(
            method="GET",
            path="/open/v1/ping",
            timestamp=_NOW,
            nonce="nonce-1",
            signature=signature,
            secret=_SECRET,
            now=_NOW,
        )

        assert first.allowed is True
        assert second.allowed is True
        assert await guard.claim_nonce("nonce-1", ttl=REPLAY_WINDOW) is True

    async def test_expired_request_is_still_rejected(self) -> None:
        """时间窗仍真实校验（占位不等于全放行）。"""
        guard = NullReplayGuard()
        timestamp = _NOW - REPLAY_WINDOW - 1

        decision = await guard.verify(
            method="GET",
            path="/open/v1/ping",
            timestamp=timestamp,
            nonce="nonce-2",
            signature=_signature(timestamp, "nonce-2"),
            secret=_SECRET,
            now=_NOW,
        )

        assert decision.reason == ReplayReason.EXPIRED

    async def test_bad_signature_is_still_rejected(self) -> None:
        """签名仍真实校验。"""
        guard = NullReplayGuard()

        decision = await guard.verify(
            method="GET",
            path="/open/v1/ping",
            timestamp=_NOW,
            nonce="nonce-3",
            signature="bad",
            secret=_SECRET,
            now=_NOW,
        )

        assert decision.reason == ReplayReason.BAD_SIGNATURE

    def test_is_null_object(self) -> None:
        """占位实现继承缺省对象标识。"""
        assert isinstance(NullReplayGuard(), BaseNullObject)
