"""工作台卡片注册表占位实现（Kiwi 3057）。

为什么钉住：未接入真实卡片时占位注册表必须「空卡片集、不报错」——若占位对未登记卡片抛 404，
首页工作台在缺省配置下会整页报错。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import ConflictError
from bms_core.dashboard.base import BaseDashboardCardProvider
from bms_core.dashboard.null import NullDashboardCardRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3057)


class _Card(BaseDashboardCardProvider):
    """最小卡片提供者（占位注册表登记用）。"""

    def __init__(self, card_key: str) -> None:
        """初始化。

        Args:
            card_key: 卡片标识。
        """
        self._key = card_key

    @property
    def key(self) -> str:
        """卡片标识。

        Returns:
            str: 卡片标识。
        """
        return self._key

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 描述。
        """
        return f"卡片 {self._key}"

    def metadata(self) -> ConcurrentStableDict[str, object]:
        """元数据（占位注册表不调用）。

        Returns:
            ConcurrentStableDict[str, object]: 空映射。
        """
        return ConcurrentStableDict()

    async def fetch(self, params: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
        """取数（占位注册表不调用）。

        Args:
            params: 取数参数。

        Returns:
            ConcurrentStableDict[str, object]: 空映射。
        """
        del params
        return ConcurrentStableDict()


class TestNullDashboardCardRegistry(UnitCase):
    """占位注册表：空卡片集。"""

    def test_metadata_is_empty_for_any_card(self) -> None:
        """元数据恒为空映射（未登记卡片也不抛 404）。"""
        registry = NullDashboardCardRegistry()

        assert not registry.metadata("todo")
        assert not registry.metadata("missing")

    async def test_fetch_is_empty_for_any_card(self) -> None:
        """取数恒为空映射。"""
        registry = NullDashboardCardRegistry()

        assert not await registry.fetch("todo", ConcurrentStableDict({"days": 7}))
        assert not await registry.fetch("missing", ConcurrentStableDict())

    def test_registration_uniqueness_is_inherited(self) -> None:
        """登记唯一性继承公共实现：重复标识拒重。"""
        registry = NullDashboardCardRegistry()
        registry.register(_Card("todo"))

        assert registry.get("todo") is not None
        with pytest.raises(ConflictError):
            registry.register(_Card("todo"))

    def test_plugin_identity(self) -> None:
        """占位实现登记名固定为 `null`。"""
        registry = NullDashboardCardRegistry()

        assert registry.plugin_key == "dashboard_card_registry"
        assert registry.plugin_name == "null"
