"""查询方案占位存储（Kiwi 2736）：列表空、详情 None、保存原样、删除失败、默认 None。

为什么钉住：未接入查询方案持久化时装配的是它。四项语义必须与真实实现**方向一致**：保存不报错（界面
能暂存）、删不掉（没有既有方案可删）、解析不到默认（前端回落到缺省筛选）。任一项变成抛错，装配期
第一张列表页就打不开；变成「假成功」，用户会以为方案已保存。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.listing.base import QueryScheme, QuerySchemeTarget
from bms_core.listing.null import NullQuerySchemeStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2736)


class TestNullStore(UnitCase):
    """占位存储的五项行为。"""

    async def test_list_is_empty(self) -> None:
        """列表恒空（带不带表单维度都一样）。"""
        store = NullQuerySchemeStore()

        assert len(await store.list(QuerySchemeTarget.BUSINESS)) == 0
        assert isinstance(await store.list(QuerySchemeTarget.ITEMS, field_key="bms.user"), ConcurrentStableList)

    async def test_get_returns_none(self) -> None:
        """详情恒未命中。"""
        assert await NullQuerySchemeStore().get(1) is None

    async def test_save_returns_input(self) -> None:
        """保存原样返回（界面仍能拿到「已保存」的方案对象）。"""
        scheme = QueryScheme(name="常用", target=QuerySchemeTarget.BUSINESS)

        assert await NullQuerySchemeStore().save(scheme) is scheme

    async def test_delete_returns_false(self) -> None:
        """删除恒无既有方案。"""
        assert await NullQuerySchemeStore().delete(1) is False

    async def test_resolve_default_is_none(self) -> None:
        """默认方案恒解析不到（前端回落缺省筛选）。"""
        assert await NullQuerySchemeStore().resolve_default(QuerySchemeTarget.BUSINESS, field_key="bms.user") is None
