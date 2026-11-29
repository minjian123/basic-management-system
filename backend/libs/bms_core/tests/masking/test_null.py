"""脱敏占位实现（Kiwi 2866）。

为什么钉住：未接入真实规则时脱敏器仍要被装配进序列化链，占位必须「原样返回、零副作用」——若占位顺手
做了掩码，接真实实现前的联调数据会莫名其妙变成掩码值；若占位抛错，整篇响应直接失败。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.masking.null import NullMasker
from bms_core.permission.null import NullPermissionChecker
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2866)


def _masker() -> NullMasker:
    """构造占位脱敏器。

    Returns:
        NullMasker: 占位脱敏器。
    """
    return NullMasker(checker=NullPermissionChecker())


class TestNullMasker(UnitCase):
    """占位脱敏：字段值与策略一律原样返回。"""

    def test_mask_returns_value_untouched(self) -> None:
        """任意字段 / 任意策略都返回传入值本身。"""
        masker = _masker()

        assert masker.mask("phone", "13812345678") == "13812345678"
        assert masker.mask("phone", "13812345678", "phone") == "13812345678"
        assert masker.mask("unknown", None) is None
        assert masker.mask("unknown", 42) == 42

    def test_reveal_returns_value_untouched(self) -> None:
        """明文揭示同样原样返回（占位不解密）。"""
        masker = _masker()

        assert masker.reveal("phone", "13812345678") == "13812345678"
        assert masker.reveal("phone", 42, "custom") == 42

    def test_registration_still_works(self) -> None:
        """占位仍可登记字段（装配链路统一，不因占位跳过登记）。"""
        masker = _masker()

        masker.register("phone", "phone")

        assert set(masker.masked_fields) == {"phone"}
        assert masker.mask("phone", "13812345678") == "13812345678"

    def test_is_placeholder(self) -> None:
        """标记为占位实现，且实现名为 null。"""
        masker = _masker()

        assert isinstance(masker, BaseNullObject)
        assert masker.plugin_name == "null"
