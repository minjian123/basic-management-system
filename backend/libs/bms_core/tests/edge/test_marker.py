"""网关标记头信任实现（Kiwi 2873）。

为什么钉住：这是过渡期的「来自可信边缘」判定——标记头命中即信任并解析身份，未命中必须**显式不信任**
（不能「没标记就当成内网直连放行」）；头名大小写不敏感，否则代理改写大小写就能绕过。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.edge.headers import GATEWAY_IDENTITY_HEADER, GATEWAY_IDENTITY_VALUE
from bms_core.edge.marker import MarkerEdgeTrust
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2873)


def _trust() -> MarkerEdgeTrust:
    """构造标记头信任实现（期望值取平台常量）。

    Returns:
        MarkerEdgeTrust: 信任实现。
    """
    return MarkerEdgeTrust(expected=GATEWAY_IDENTITY_VALUE)


class TestMarkerEdgeTrust(UnitCase):
    """标记头：命中即信任、未命中即拒绝。"""

    def test_marker_hit_is_trusted(self) -> None:
        """标记头命中期望值：信任并按身份头解析身份。"""
        decision = _trust().evaluate(
            ConcurrentStableDict({GATEWAY_IDENTITY_HEADER: GATEWAY_IDENTITY_VALUE, "X-User-Id": "42"})
        )

        assert decision.allowed is True
        assert decision.identity is not None
        assert decision.identity.user_id == 42

    def test_header_name_is_case_insensitive(self) -> None:
        """头名大小写不敏感（代理改写不失效）。"""
        decision = _trust().evaluate(ConcurrentStableDict({GATEWAY_IDENTITY_HEADER.lower(): GATEWAY_IDENTITY_VALUE}))

        assert decision.allowed is True

    def test_missing_marker_is_untrusted(self) -> None:
        """无标记头即不信任（内网直连不等于可信边缘）。"""
        decision = _trust().evaluate(ConcurrentStableDict({"X-User-Id": "42"}))

        assert decision.allowed is False
        assert decision.identity is None
        assert decision.reason == "missing gateway identity marker"

    def test_wrong_marker_value_is_untrusted(self) -> None:
        """标记头值不符即不信任（客户端自带标记头无效）。"""
        decision = _trust().evaluate(ConcurrentStableDict({GATEWAY_IDENTITY_HEADER: "forged"}))

        assert decision.allowed is False

    def test_custom_expected_value(self) -> None:
        """期望值可配置（不同网关实例可各用各的标记值）。"""
        assert (
            MarkerEdgeTrust(expected="custom-edge")
            .evaluate(ConcurrentStableDict({GATEWAY_IDENTITY_HEADER: "custom-edge"}))
            .allowed
        )
