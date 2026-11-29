"""选项集占位实现（Kiwi 2780）：登记真实（含冲突校验）、解析空集、校验恒通过。

为什么钉住：占位注册表用于「值域未装载」的运行形态——它必须让登记与冲突校验照常生效（否则装载期
问题在占位期被掩盖），同时解析返回 `version=0` 的空集、校验恒通过（不因未装载而阻断业务写入）。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import PluginError
from bms_core.optionset.base import BaseOptionSet, OptionItem
from bms_core.optionset.null import NullOptionSetRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2780)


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
        return ConcurrentStableList()


class TestNullRegistry(UnitCase):
    """占位注册表行为。"""

    async def test_register_still_validates_conflicts(self) -> None:
        """登记与冲突校验照常生效（占位期也能暴露装载问题）。"""
        registry = NullOptionSetRegistry()
        registry.register(_Set("bms.user.status"))

        with pytest.raises(PluginError, match="同标识异义"):
            registry.register(_Set("bms.user.status", "b"))

    async def test_resolve_returns_empty_snapshot(self) -> None:
        """解析恒定空集：条目空、名称空、版本 0、命名空间取标识首段。"""
        info = NullOptionSetRegistry().resolve("bms.user.status")

        assert (info.option_set_key, info.namespace, info.version) == ("bms.user.status", "bms", 0)
        assert info.name == ""
        assert list(info.items) == []

    async def test_validate_always_passes(self) -> None:
        """值域校验恒通过（不阻断业务写入）。"""
        assert list(NullOptionSetRegistry().validate("anything", option_set_key="bms.user.status")) == []
