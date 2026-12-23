"""平台跨产品能力名常量（Kiwi 3064）：十一条能力名的取值、形态与导出面。

能力名是**契约级标识**（`{产品}.{业务域}.{能力}`），与提供方声明的 `name` 同名同值，不是服务地址；
本文件只守常量本身（取值 / 唯一性 / 导出面），声明对账由协作域用例负责。
"""

from __future__ import annotations

import pytest

from bms_platform import capabilities
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3064)


class TestPlatformCapabilities(PlatformUnitCase):
    """能力名常量（平台作为提供方与消费方两侧）。"""

    def test_names_are_three_segment_and_unique(self) -> None:
        """每条能力名为三段式且全局不重复（重复即两方声明无法区分）。"""
        values = [getattr(capabilities, name) for name in capabilities.__all__]

        assert len(values) == 11
        assert len(set(values)) == 11
        for value in values:
            segments = value.split(".")
            assert len(segments) >= 3
            assert all(segments)
            assert value == value.strip().lower()
            assert " " not in value

    def test_provider_and_consumer_families(self) -> None:
        """提供方六条以 `platform.` 起头，消费方五条以 `mdm.` 起头。"""
        provider = [name for name in capabilities.__all__ if name.startswith("CAPABILITY_PLATFORM_")]
        consumer = [name for name in capabilities.__all__ if name.startswith("CAPABILITY_MDM_")]

        assert len(provider) == 6
        assert len(consumer) == 5
        for name in provider:
            assert getattr(capabilities, name).startswith("platform.")
        for name in consumer:
            assert getattr(capabilities, name).startswith("mdm.")

    def test_all_matches_module_attributes(self) -> None:
        """`__all__` 与模块内 `CAPABILITY_` 常量一一对应（多一个少一个都算导出面漂移）。"""
        declared = {name for name in vars(capabilities) if name.startswith("CAPABILITY_")}

        assert set(capabilities.__all__) == declared
