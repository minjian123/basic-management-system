"""选项集注册表真实实现（Kiwi 2778）：内建清单空集、产品装载注入、来源标记与冲突。

为什么钉住：真实注册表在**装载期**一次性登记基座与产品清单，运行期只读——这里若允许产品覆盖基座
条目，产品发版就能悄悄改掉平台状态值的含义；来源标记丢了，「谁登记了这项」在排障时无从追溯。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import PluginError
from bms_core.optionset.base import OPTION_SET_ORIGIN_PLATFORM, OPTION_SET_ORIGIN_PRODUCT, BaseOptionSet, OptionItem
from bms_core.optionset.local import PLATFORM_OPTION_SETS, LocalOptionSetRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2778)


class _Set(BaseOptionSet):
    """最小选项集。"""

    auto_register = False

    def __init__(self, option_set_key: str, value: str = "a") -> None:
        self._key = option_set_key
        self._value = value

    @property
    def key(self) -> str:
        """选项集标识。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return self._key

    def items(self) -> ConcurrentStableList[OptionItem]:
        """单条条目。"""
        return ConcurrentStableList((OptionItem(value=self._value, label=self._value),))

    def get(self, value: str) -> OptionItem | None:
        """按值取条目。"""
        return next((item for item in self.items() if item.value == value), None)

    def validate_value(self, value: str) -> ConcurrentStableList[str]:
        """值域判定。"""
        return ConcurrentStableList() if self.get(value) is not None else ConcurrentStableList(["非法值"])


class TestLocalRegistry(UnitCase):
    """真实注册表：内建清单与注入项。"""

    async def test_platform_catalog_is_empty_by_design(self) -> None:
        """内建平台选项集本期为空（不臆造 value / label）。"""
        registry = LocalOptionSetRegistry()

        assert list(PLATFORM_OPTION_SETS) == []
        assert list(registry.keys()) == []

    async def test_builtin_and_injected_get_their_origins(self) -> None:
        """内建以基座来源登记、注入项以产品来源登记。"""
        registry = LocalOptionSetRegistry(
            builtin=ConcurrentStableList((_Set("bms.user.status"),)),
            injected=ConcurrentStableList((_Set("biz.order.state", "new"),)),
        )

        assert registry.origin_of("bms.user.status") == OPTION_SET_ORIGIN_PLATFORM
        assert registry.origin_of("biz.order.state") == OPTION_SET_ORIGIN_PRODUCT
        assert registry.resolve("biz.order.state").option_set_key == "biz.order.state"
        assert list(registry.validate("new", option_set_key="biz.order.state")) == []

    async def test_injected_platform_namespace_is_rejected(self) -> None:
        """注入项占用基座命名空间即拒绝（装载期致命）。"""
        with pytest.raises(PluginError, match="不得登记基座命名空间"):
            LocalOptionSetRegistry(injected=ConcurrentStableList((_Set("bms.user.status"),)))
