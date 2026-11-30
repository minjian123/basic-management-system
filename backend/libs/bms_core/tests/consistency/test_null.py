"""一致性屏障占位实现（Kiwi 2996）。

为什么钉住：缺省 `null` 屏障的语义是「不使用屏障」——等待必须立即返回、版本恒 0、推进空操作。
一旦占位实现开始抛错或等待，未启用屏障的部署会在每个写路径上凭空失败。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.consistency.null import NullConsistencyBarrier
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2996)


class TestNullConsistencyBarrier(UnitCase):
    """占位屏障：即返回、版本恒 0、推进空操作。"""

    async def test_await_applied_returns_immediately(self) -> None:
        """等待立即返回（不拦业务，也不抛超时）。"""
        barrier = NullConsistencyBarrier()

        await barrier.await_applied(scope="perm", target_version=99, tenant="1", timeout_ms=1, poll_ms=1)

    async def test_version_is_always_zero(self) -> None:
        """已应用版本恒 0（占位无版本记录）。"""
        assert await NullConsistencyBarrier().applied_version(scope="perm") == 0

    async def test_mark_applied_is_noop(self) -> None:
        """推进标记空操作：标记后再读仍为 0。"""
        barrier = NullConsistencyBarrier()

        await barrier.mark_applied(scope="perm", version=5)

        assert await barrier.applied_version(scope="perm", tenant="2") == 0
