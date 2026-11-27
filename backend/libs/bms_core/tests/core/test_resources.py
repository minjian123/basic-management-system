"""异步资源登记表 `ResourceManager`（Kiwi 2558）：**逆序**释放与幂等。

顺序不是口味问题：后建资源可能依赖先建资源（连接池 → 客户端 → 外层封装），
按登记顺序释放会把「还被人用的底层」先关掉；故用记录型假资源把顺序钉住。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseAsyncResource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.resources import ResourceManager
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2558)


class _RecordingResource(BaseAsyncResource):
    """记录释放时机的假资源（只关心顺序，不持有真实句柄）。"""

    def __init__(self, name: str, events: ConcurrentStableList[str]) -> None:
        """保存名字与共享的事件清单。"""
        self._name = name
        self._events = events

    async def aclose(self) -> None:
        """记录一次释放。"""
        self._events.add(self._name)


class TestResourceManager(UnitCase):
    """登记、逆序释放、幂等。"""

    async def test_closes_in_reverse_registration_order(self) -> None:
        """按登记逆序释放：后登记的依赖先关（连接池最后关）。"""
        events: ConcurrentStableList[str] = ConcurrentStableList()
        manager = ResourceManager()
        for name in ("pool", "client", "wrapper"):
            manager.register(_RecordingResource(name, events))

        await manager.aclose()

        assert tuple(events) == ("wrapper", "client", "pool")

    async def test_aclose_is_idempotent(self) -> None:
        """重复释放不再触发（每个资源只关一次），避免关两次报「已关闭」。"""
        events: ConcurrentStableList[str] = ConcurrentStableList()
        manager = ResourceManager()
        manager.register(_RecordingResource("only", events))

        await manager.aclose()
        await manager.aclose()

        assert tuple(events) == ("only",)

    async def test_empty_manager_is_noop(self) -> None:
        """空表释放无副作用（应用启动失败时生命周期仍会调到这里）。"""
        await ResourceManager().aclose()
