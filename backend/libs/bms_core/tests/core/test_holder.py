"""值容器 `ValueHolder`（Kiwi 2558）：`get_locked` 类上下文内可替换的值持有点。

为什么要有用例：它是「锁内读改写」的唯一载体——`value` 必须可读写、且走框架对象体系根，
否则上下文收尾时拿不到值（表现为静默丢写）。
"""

from __future__ import annotations

import pytest

from bms_core.core.holder import ValueHolder
from bms_core.core.roots import BaseFrameworkObject
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2558)


class TestValueHolder(UnitCase):
    """值容器：初始值、上下文内写回、框架对象归属。"""

    async def test_holds_and_updates_value(self) -> None:
        """初始值可读，上下文内可写回（`get_locked` 靠这一语义取回结果）。"""
        holder: ValueHolder[int] = ValueHolder(1)

        holder.value = 2

        assert holder.value == 2

    async def test_is_framework_object(self) -> None:
        """属框架对象体系（非数据对象）：统一 `object_kind`，不参与序列化输出。"""
        holder: ValueHolder[str] = ValueHolder("x")

        assert isinstance(holder, BaseFrameworkObject)
        assert holder.object_kind == "value_holder"
