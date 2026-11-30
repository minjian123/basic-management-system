"""demo 业务服务（Kiwi 3080）：内存仓储上的增删改查与未命中。

demo 是五层样板（路由 → 服务 → 仓储 → 模型 → 契约），本文件只测服务层对基类通用 CRUD 的转发。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import NotFoundError
from bms_platform.repositories.demo_repository import DemoRepository
from bms_platform.services.demo_service import DemoService
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3080)


class TestDemoService(PlatformUnitCase):
    """服务层 CRUD（每个用例一个独立内存仓储）。"""

    def _service(self) -> DemoService:
        """构造独立服务实例（仓储为实例级，互不共享）。

        Returns:
            DemoService: 服务实例。
        """
        return DemoService(DemoRepository())

    async def test_create_and_list(self) -> None:
        """新增后列表能看到本用例造的两条记录（按主键升序）。"""
        service = self._service()
        first = await service.create_demo(self.ns.code("demo-a"))
        second = await service.create_demo(self.ns.code("demo-b"))

        listed = await service.list_demos()

        assert [item.id for item in listed] == [first.id, second.id]
        assert [item.name for item in listed] == [first.name, second.name]

    async def test_get_and_update(self) -> None:
        """按主键取详情；更新换值后仍是同一条。"""
        service = self._service()
        created = await service.create_demo(self.ns.code("demo"))

        fetched = await service.get_demo(created.id)
        updated = await service.update_demo(created.id, self.ns.code("demo-new"))

        assert fetched.id == created.id
        assert updated.id == created.id
        assert updated.name == self.ns.code("demo-new")
        assert (await service.get_demo(created.id)).name == self.ns.code("demo-new")

    async def test_delete_then_missing(self) -> None:
        """删除后同主键取详情抛未找到（服务层不自造空对象）。"""
        service = self._service()
        created = await service.create_demo(self.ns.code("demo"))

        await service.delete_demo(created.id)

        with pytest.raises(NotFoundError):
            await service.get_demo(created.id)
        assert not await service.list_demos()

    async def test_missing_id_rejected(self) -> None:
        """未命中的更新 / 删除同样抛未找到。"""
        service = self._service()

        with pytest.raises(NotFoundError):
            await service.update_demo(9_999_999, "x")
        with pytest.raises(NotFoundError):
            await service.delete_demo(9_999_999)
