"""边缘信任占位实现（Kiwi 2874）。

为什么钉住：占位边缘信任**恒定不信任**，与安全原语同向（fail-closed）——若占位改成「恒定信任」，未接入
真实实现时后端会把任意来源当成可信边缘，等于关掉整条入站鉴权；此处同时钉住「不引入假身份」。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.edge.null import NullEdgeTrust
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2874)


class TestNullEdgeTrust(UnitCase):
    """占位边缘信任：恒定不信任、不读头。"""

    def test_always_untrusted(self) -> None:
        """任何请求头都不放行，且不带身份。"""
        cases: ConcurrentStableList[ConcurrentStableDict[str, str]] = ConcurrentStableList(
            (
                ConcurrentStableDict(),
                ConcurrentStableDict({"X-User-Id": "42"}),
                ConcurrentStableDict({"X-Gateway-Identity": "bms-edge"}),
            )
        )

        for headers in cases:
            decision = NullEdgeTrust().evaluate(headers)

            assert decision.allowed is False
            assert decision.identity is None
            assert decision.reason == "edge trust placeholder"

    def test_is_placeholder(self) -> None:
        """标记为占位实现，实现名为 null。"""
        trust = NullEdgeTrust()

        assert isinstance(trust, BaseNullObject)
        assert trust.plugin_name == "null"
