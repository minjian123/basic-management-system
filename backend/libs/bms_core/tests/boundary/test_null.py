"""守卫占位实现（Kiwi 2728）：恒定无越界、计数恒零。

为什么钉住：未配置真实守卫时装配的是它——「不检测」是显式缺省（不装 SQLAlchemy 监听、不引入开销），
但它仍必须是一个合法的守卫端口实例：一旦它开始返回越界，所有未接守卫的服务都会在执行 SQL 时被拦下。
"""

from __future__ import annotations

import pytest

from bms_core.boundary.base import BaseDataOwnershipGuard, OwnershipStats
from bms_core.boundary.null import NullDataOwnershipGuard
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2728)


class TestNullGuard(UnitCase):
    """占位守卫的三项行为。"""

    async def test_assess_is_always_empty(self) -> None:
        """恒定无越界（含写操作与跨服务表）。"""
        guard = NullDataOwnershipGuard()

        assert isinstance(guard, BaseDataOwnershipGuard)
        assert len(guard.assess("delete from sys_user", service="txn")) == 0

    async def test_snapshot_is_zero(self) -> None:
        """计数恒零（占位不安装监听，不会累加）。"""
        stats = NullDataOwnershipGuard().snapshot()

        assert isinstance(stats, OwnershipStats)
        assert (stats.statements, stats.violations, stats.blocked) == (0, 0, 0)

    async def test_describe_marks_placeholder(self) -> None:
        """元信息标明占位实现（排障时能看出守卫未启用）。"""
        assert "占位实现" in NullDataOwnershipGuard().describe()
