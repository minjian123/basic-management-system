"""demo 内存仓储（Kiwi 3085）：实体构造与覆盖规则。

仓储只声明「值字典怎么变成实体」，通用存取由内存基类提供；本文件守这两处规则。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.models.platform.demo import Demo
from bms_platform.repositories.demo_repository import DemoRepository
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3085)


class TestDemoRepository(PlatformUnitCase):
    """内存仓储的构造与覆盖。"""

    def test_build_creates_entity_with_given_id(self) -> None:
        """构造规则：主键取传入值，名称取传入值（不复用旧对象）。"""
        repository = DemoRepository()

        demo = repository._build(7, ConcurrentStableDict({"name": "第一"}))

        assert isinstance(demo, Demo)
        assert demo.id == 7
        assert demo.name == "第一"

    def test_apply_returns_new_entity_with_same_id(self) -> None:
        """覆盖规则：保留主键、替换名称，返回新对象（不改原对象）。"""
        repository = DemoRepository()
        original = Demo(id=3, name="旧")

        replaced = repository._apply(original, ConcurrentStableDict({"name": "新"}))

        assert replaced is not original
        assert replaced.id == 3
        assert replaced.name == "新"
        assert original.name == "旧"

    async def test_generic_crud_uses_rules(self) -> None:
        """基类通用存取走上面两条规则：新增取号、更新换值、删除后未命中。"""
        repository = DemoRepository()

        created = await repository.create(name=self.ns.code("demo"))
        updated = await repository.update(created.id, name=self.ns.code("demo-new"))

        assert created.id != 0
        assert updated is not None
        assert updated.id == created.id
        assert updated.name == self.ns.code("demo-new")
        assert await repository.count() == 1
        assert await repository.delete(created.id) is True
        assert await repository.get(created.id) is None
        assert await repository.update(created.id, name="x") is None
        assert await repository.delete(created.id) is False
