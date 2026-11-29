"""占位分布式锁（Kiwi 2814）：恒定获取成功，不写任何存储。

为什么钉住：占位实现是「单进程 / 测试环境」的缺省口径——它必须**恒定成功且不落任何状态**，
这样没有 Redis 时业务照常跑通，同时也不会把「以为有跨实例互斥」的假象带进多副本部署
（多副本要互斥就必须换成 `redis` 实现，占位实现从不假装自己做到了）。
"""

from __future__ import annotations

import pytest

from bms_core.lock.null import NullDistributedLock
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2814)


class TestNullLock(UnitCase):
    """占位实现的行为面。"""

    async def test_acquire_always_succeeds_with_unique_tokens(self) -> None:
        """每次都拿到新令牌（同一键也不互斥，占位不区分键）。"""
        lock = NullDistributedLock()

        first = await lock.acquire("k")
        second = await lock.acquire("k")

        assert first and second
        assert first != second

    async def test_release_and_extend_always_succeed(self) -> None:
        """释放 / 续租恒成功（不校验令牌，无副作用）。"""
        lock = NullDistributedLock()
        token = await lock.acquire("k")

        assert await lock.release("k", token or "") is True
        assert await lock.extend("k", token or "", ttl=5) is True

    async def test_placeholder_metadata(self) -> None:
        """占位标记与实现名就位。"""
        lock = NullDistributedLock()

        assert lock.placeholder is True
        assert lock.plugin_name == "null"
        assert "占位" in lock.describe()
