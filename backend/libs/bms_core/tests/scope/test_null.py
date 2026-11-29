"""数据范围占位实现（Kiwi 2719）：不过滤、恒定允许、可见为占位。

为什么钉住：未接入 RBAC 时装配的就是它——「不过滤 + 恒允许」是**显式缺省**，不是失败降级；
一旦它变成「拒绝一切」，未接入 RBAC 的部署会整体不可用；变成「过滤但恒真」又是另一种隐式语义。
占位实现还要能在元信息里被认出来（`describe` 带「占位实现」），否则排障时看不出是谁在放行。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.scope.null import NullDataScope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2719)


class TestNullScope(UnitCase):
    """占位数据范围的三项行为。"""

    async def test_read_predicate_is_none(self) -> None:
        """读侧不过滤（None 表示不注入条件，不是空条件列表）。"""
        assert NullDataScope().read_predicate() is None

    async def test_allow_write_is_always_true(self) -> None:
        """写侧恒定允许；传不传数据源映射都一样。"""
        scope = NullDataScope()

        assert scope.allow_write(ConcurrentStableDict({"dept_id": 1})) is True
        assert (
            scope.allow_write(ConcurrentStableDict(), scope_columns=ConcurrentStableDict({"bms.user": "user_id"}))
            is True
        )

    async def test_describe_marks_placeholder(self) -> None:
        """元信息标明占位实现（排障时能看出「谁在无条件放行」）。"""
        described = NullDataScope().describe()

        assert "占位实现" in described
        assert "data_scope" in described
