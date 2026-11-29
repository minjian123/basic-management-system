"""内存基线仓储（Kiwi 2751）：自增 ID、字典存储与作用域过滤。

为什么钉住：内存基线是契约行为的**参照实现**——数据库实现的分页、排序、作用域过滤都以它为准。
三处易错：① 自增 ID 单调且不复用（删了不回收）；② 作用域过滤对读与写一致（不在范围的条目
`get` / `update` / `delete` 一律当不存在）；③ 排序交给公共排序实现（NULL 恒末位），本层不许另写一套。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.repositories.base_memory_repository import BaseMemoryRepository
from bms_core.schemas.sorting import BaseSortQuery, SortDirection, SortSpec
from bms_core.scope.base import ScopeCondition
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2751)


@dataclass(frozen=True)
class _Item:
    """内存实体（用例用）。"""

    id: int
    name: str
    dept_id: int | None = None


class _Repo(BaseMemoryRepository[_Item]):
    """内存仓储（只实现构造与更新）。"""

    def _build(self, item_id: int, values: ConcurrentStableDict[str, object]) -> _Item:
        """构造实体。

        Args:
            item_id: 分配的主键。
            values: 字段值。

        Returns:
            _Item: 实体。
        """
        return _Item(id=item_id, name=str(values.get("name", "")), dept_id=cast("int | None", values.get("dept_id")))

    def _apply(self, item: _Item, values: ConcurrentStableDict[str, object]) -> _Item:
        """生成更新后的实体。

        Args:
            item: 原实体。
            values: 字段值。

        Returns:
            _Item: 更新后的实体。
        """
        return replace(item, name=str(values.get("name", item.name)))


class _Scope:
    """数据范围替身（只提供读条件）。"""

    def __init__(self, predicate: object) -> None:
        """初始化。

        Args:
            predicate: 读过滤条件。
        """
        self._predicate = predicate

    def read_predicate(self) -> object:
        """读过滤条件。

        Returns:
            object: 条件。
        """
        return self._predicate

    def allow_write(self, values: ConcurrentStableDict[str, object], *, scope_columns: Any = None) -> bool:
        """写校验（用例不使用）。

        Args:
            values: 待写值。
            scope_columns: 列映射。

        Returns:
            bool: 恒允许。
        """
        del values, scope_columns
        return True


class TestCrud(UnitCase):
    """增删改查与自增 ID。"""

    async def test_create_assigns_increasing_ids(self) -> None:
        """自增 ID 单调递增。"""
        repo = _Repo()

        first = await repo.create(name="a")
        second = await repo.create(name="b")

        assert (first.id, second.id) == (1, 2)
        assert await repo.count() == 2

    async def test_ids_are_not_reused_after_delete(self) -> None:
        """删除不回收 ID（避免旧引用指向新实体）。"""
        repo = _Repo()
        created = await repo.create(name="a")
        assert await repo.delete(created.id) is True

        again = await repo.create(name="b")

        assert again.id == 2

    async def test_get_and_missing(self) -> None:
        """按 ID 取实体；不存在返回 None。"""
        repo = _Repo()
        created = await repo.create(name="a", dept_id=7)

        assert (await repo.get(created.id)) == created
        assert await repo.get(999) is None

    async def test_list_is_id_ascending(self) -> None:
        """不传排序时按 ID 升序（基线默认顺序）。"""
        repo = _Repo()
        for index in range(3):
            await repo.create(name=f"n{index}")

        assert [item.id for item in await repo.list()] == [1, 2, 3]

    async def test_list_honours_sort(self) -> None:
        """传排序时按规格排序（NULL 恒末位由公共实现保证）。"""
        repo = _Repo()
        await repo.create(name="b", dept_id=2)
        await repo.create(name="a", dept_id=None)

        sorted_items = await repo.list(sort=ConcurrentStableList([SortSpec(field="name", direction=SortDirection.ASC)]))

        assert [item.name for item in sorted_items] == ["a", "b"]

    async def test_update_existing_and_missing(self) -> None:
        """更新既有实体生效；不存在返回 None。"""
        repo = _Repo()
        created = await repo.create(name="a")

        updated = await repo.update(created.id, name="b")

        assert updated is not None and updated.name == "b"
        assert await repo.update(999, name="c") is None

    async def test_delete_existing_and_missing(self) -> None:
        """删除既有实体；不存在返回 False。"""
        repo = _Repo()
        created = await repo.create(name="a")

        assert await repo.delete(created.id) is True
        assert await repo.delete(created.id) is False


class TestScope(UnitCase):
    """作用域过滤：读与写一致。"""

    async def _repo(self) -> _Repo:
        """构造只允许 `dept_id = 7` 的仓储。

        Returns:
            _Repo: 已注入数据范围的仓储。
        """
        repo = _Repo()
        repo._apply_data_scope(cast("Any", _Scope(ScopeCondition("dept_id", "eq", 7))))  # pyright: ignore[reportPrivateUsage]
        return repo

    async def test_reads_are_filtered(self) -> None:
        """列表 / 计数 / 详情只含范围内条目。"""
        repo = await self._repo()
        visible = await repo.create(name="a", dept_id=7)
        hidden = await repo.create(name="b", dept_id=8)

        assert [item.id for item in await repo.list()] == [visible.id]
        assert await repo.count() == 1
        assert await repo.get(visible.id) == visible
        assert await repo.get(hidden.id) is None

    async def test_writes_are_filtered(self) -> None:
        """范围外条目按「不存在」处理（更新 / 删除均不生效）。"""
        repo = await self._repo()
        hidden = await repo.create(name="b", dept_id=8)

        assert await repo.update(hidden.id, name="c") is None
        assert await repo.delete(hidden.id) is False


class TestDeleteSemantics(UnitCase):
    """软删 / 硬删默认委托。"""

    async def test_soft_and_hard_delete_delegate(self) -> None:
        """内存基线无软删字段，两个出口都落 `delete`。"""
        repo = _Repo()
        first = await repo.create(name="a")
        second = await repo.create(name="b")

        assert await repo.soft_delete(first.id) is True
        assert await repo.hard_delete(second.id) is True
        assert await repo.count() == 0


class TestSortingHook(UnitCase):
    """排序与游标派生（继承契约基类）。"""

    async def test_effective_sort_uses_whitelist(self) -> None:
        """白名单校验走契约层（内存基线不另写）。"""

        class _SortedRepo(_Repo):
            sortable_fields = ConcurrentStableSet({"name"})

        repo = _SortedRepo()
        await repo.create(name="b")
        await repo.create(name="a")

        specs = repo.effective_sort(BaseSortQuery(order_by="name"))

        assert [spec.field for spec in specs] == ["name"]

    async def test_pytest_marker_present(self) -> None:
        """用例文件带平台编号标记（登记后由脚本回填）。"""
        assert pytestmark.name == "kiwi_id"
