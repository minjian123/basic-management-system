"""插入序并发集合——列表与集合（Kiwi 2565）：插入序、去重、原子复合操作、锁策略分支。

为什么按「策略矩阵」写：每个方法都有 `SHARDED`（分段锁）与「非分段」两条实现路径，
只跑默认策略会让另一条整片未覆盖——而那正是 `RW` / `SNAPSHOT` 使用者走的路径。

为什么用行为断言而非结构断言：段数、轮转下标属于实现细节；用例只钉「插入序不变、
去重、原子返回值、异常类型」这些对外契约。
"""

from __future__ import annotations

import copy

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.locking import LockStrategy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2565)

_STRATEGIES: ConcurrentStableList[LockStrategy] = ConcurrentStableList(
    [LockStrategy.SHARDED, LockStrategy.RW, LockStrategy.SNAPSHOT]
)
"""三种写路径：分段锁 / 读写锁 / 快照替换（覆盖各方法的双分支）。"""


class TestStableList(UnitCase):
    """插入序列表：写糖、按位置读写、快照、冻结。"""

    async def test_keeps_insertion_order_and_allows_duplicates(self) -> None:
        """保插入序且**不去重**（列表语义）：同值多次插入即多条。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList()

        stable.add(3)
        stable.add(1)
        stable.add(3)

        assert stable.to_list() == [3, 1, 3]

    async def test_write_sugar_equals_atomic_methods(self) -> None:
        """`append` / `extend` / `+=` 与 `add` / `update` 同义；`+` 返回新实例（原实例不变）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1])
        stable.append(2)
        stable.extend([3])
        stable += [4]

        merged = stable + [5]  # noqa: RUF005 - 被测行为即「+ 返回新实例」

        assert stable.to_list() == [1, 2, 3, 4]
        assert merged.to_list() == [1, 2, 3, 4, 5]
        assert isinstance(merged, ConcurrentStableList)

    async def test_update_appends_in_given_order(self) -> None:
        """批量追加按给定顺序（生成器也可）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList()

        stable.update(item for item in (2, 1))

        assert stable.to_list() == [2, 1]

    async def test_discard_is_silent_and_remove_raises(self) -> None:
        """`discard` 缺失不报错；`remove` 缺失抛 `ValueError`（与内置 list 一致）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 1])

        stable.discard(9)
        stable.remove(1)

        assert stable.to_list() == [1]
        with pytest.raises(ValueError, match="not in ConcurrentStableList"):
            stable.remove(9)

    async def test_clear_empties(self) -> None:
        """清空后长度为 0 且不可再取元素。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2])

        stable.clear()

        assert len(stable) == 0
        assert stable.to_list() == []

    async def test_pop_positions(self) -> None:
        """`pop` 支持负数与末位缺省；越界抛 `IndexError`。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2, 3])

        assert stable.pop() == 3
        assert stable.pop(0) == 1
        assert stable.pop(-1) == 2
        with pytest.raises(IndexError):
            stable.pop()

    async def test_index_assignment_keeps_position(self) -> None:
        """按位置替换保留原插入位置（不是「删了再追加」）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2, 3])

        stable[1] = 9

        assert stable.to_list() == [1, 9, 3]

    async def test_slice_assignment_and_deletion_rejected(self) -> None:
        """切片赋值 / 删除一律拒绝：须全表重编号，要求调用方重建集合。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2])

        with pytest.raises(TypeError, match="不支持切片赋值"):
            stable[0:1] = 9  # type: ignore[index]
        with pytest.raises(TypeError, match="不支持切片删除"):
            del stable[0:1]

    async def test_delete_by_index(self) -> None:
        """按位置删除（含负数）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2, 3])

        del stable[0]
        del stable[-1]

        assert stable.to_list() == [2]

    async def test_sorted_returns_new_instance(self) -> None:
        """`sorted` 返回同类新实例（原实例插入序不变）；支持 key / reverse。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([3, 1, 2])

        ascending = stable.sorted()
        descending = stable.sorted(key=lambda item: item, reverse=True)

        assert ascending.to_list() == [1, 2, 3]
        assert descending.to_list() == [3, 2, 1]
        assert stable.to_list() == [3, 1, 2]

    async def test_merge_concatenates(self) -> None:
        """插入序形态的 `merge` 是拼接（不比较元素）。"""
        merged = ConcurrentStableList([1, 3]).merge([2])

        assert merged.to_list() == [1, 3, 2]

    async def test_sequence_protocol(self) -> None:
        """序列协议：包含、长度、遍历、索引、切片、`index`、`count`、`reversed`。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2, 2, 3])

        assert 2 in stable
        assert 9 not in stable
        assert len(stable) == 4
        assert list(iter(stable)) == [1, 2, 2, 3]
        assert stable[1] == 2
        assert stable[-1] == 3
        assert isinstance(stable[1:3], ConcurrentStableList)
        assert stable[1:3].to_list() == [2, 2]
        assert stable.index(2) == 1
        assert stable.count(2) == 2
        assert list(reversed(stable)) == [3, 2, 2, 1]

    async def test_equality_by_ordered_elements(self) -> None:
        """与 `list` / `tuple` / 同类按**元素顺序**比较；异类返回 NotImplemented（结果为 False）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2])

        assert stable == [1, 2]
        assert stable == (1, 2)
        assert stable == ConcurrentStableList([1, 2])
        assert stable != [2, 1]
        assert stable != 1

    async def test_copy_variants(self) -> None:
        """浅复制 / `copy.copy` / `copy.deepcopy` 都是独立实例（锁不共享、内容快照）。"""
        stable: ConcurrentStableList[ConcurrentStableList[int]] = ConcurrentStableList([ConcurrentStableList([1])])

        shallow = stable.copy()
        via_copy = copy.copy(stable)
        deep = copy.deepcopy(stable)
        stable.add(ConcurrentStableList([2]))

        assert len(shallow) == 1
        assert len(via_copy) == 1
        assert len(deep) == 1
        assert deep[0] is not stable[0]

    async def test_freeze_returns_readonly_snapshot(self) -> None:
        """冻结副本：原实例继续可写、副本写操作抛错、内容互不影响。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1])
        frozen = stable.freeze()

        stable.add(2)

        assert frozen.to_list() == [1]
        with pytest.raises(TypeError, match="只读快照"):
            frozen.add(3)

    async def test_rejects_bad_shard_count(self) -> None:
        """段数必须 ≥ 1：`0` 会在分片取模时除零，提前报错。"""
        with pytest.raises(ValueError, match="shard_count"):
            ConcurrentStableList([], shard_count=0)

    async def test_all_strategies_share_semantics(self) -> None:
        """三种锁策略行为一致：这条用例把非分段分支（RW / SNAPSHOT）也跑到。"""
        for strategy in _STRATEGIES:
            stable: ConcurrentStableList[int] = ConcurrentStableList(strategy=strategy)
            stable.add(2)
            stable.add(1)
            stable.update([2])
            stable[0] = 3
            del stable[1]
            popped = stable.pop()

            assert stable.to_list() == [3], strategy
            assert popped == 2, strategy
            assert len(stable) == 1, strategy
            assert 3 in stable, strategy

            stable.clear()
            assert len(stable) == 0, strategy


class TestStableSet(UnitCase):
    """插入序集合：去重、原子增删、集合运算。"""

    async def test_add_dedupes_and_keeps_order(self) -> None:
        """重复插入保持原插入位置（不改变顺序）。"""
        stable: ConcurrentStableSet[str] = ConcurrentStableSet(["b", "a", "b"])

        stable.add("a")

        assert stable.to_list() == ["b", "a"]

    async def test_add_if_absent_reports_novelty(self) -> None:
        """新增返回 True、已存在返回 False（原子判据，供「首次写入才触发副作用」使用）。"""
        stable: ConcurrentStableSet[str] = ConcurrentStableSet(["a"])

        assert stable.add_if_absent("b") is True
        assert stable.add_if_absent("a") is False

    async def test_removals(self) -> None:
        """`discard` 静默 / `remove_atomic` 返回是否删除 / `remove` 缺失抛 KeyError。"""
        stable: ConcurrentStableSet[str] = ConcurrentStableSet(["a", "b"])

        stable.discard("x")
        assert stable.remove_atomic("a") is True
        assert stable.remove_atomic("a") is False
        with pytest.raises(KeyError):
            stable.remove("x")

    async def test_pop_returns_first_inserted(self) -> None:
        """`pop` 取**首个插入**元素；空集抛 KeyError。"""
        stable: ConcurrentStableSet[str] = ConcurrentStableSet(["first", "second"])

        assert stable.pop() == "first"

        stable.pop()
        with pytest.raises(KeyError, match="为空"):
            stable.pop()

    async def test_set_operations_return_same_type(self) -> None:
        """并 / 交 / 差 / 对称差返回同类实例并保插入序。"""
        base: ConcurrentStableSet[int] = ConcurrentStableSet([1, 2, 3])

        assert base.union([3, 4]).to_list() == [1, 2, 3, 4]
        assert base.intersection([2, 3, 4]).to_list() == [2, 3]
        assert base.difference([2]).to_list() == [1, 3]
        assert base.symmetric_difference([3, 4]).to_list() == [1, 2, 4]
        assert isinstance(base.union([4]), ConcurrentStableSet)

    async def test_inplace_updates(self) -> None:
        """原地并 / 交 / 差 / 对称差：结果与派生运算一致。"""
        stable: ConcurrentStableSet[int] = ConcurrentStableSet([1, 2, 3])

        stable.update([4], [2])
        stable.difference_update([1])
        stable.intersection_update([2, 3, 4])
        stable.symmetric_difference_update([4, 5])

        assert stable.to_list() == [2, 3, 5]

    async def test_operators(self) -> None:
        """`&` / `|` / `-` / `^` 与对应方法同义（先本实例、再对方新增）。"""
        base: ConcurrentStableSet[int] = ConcurrentStableSet([1, 2])

        assert (base & {2, 3}).to_list() == [2]
        assert (base | {2, 3}).to_list() == [1, 2, 3]
        assert (base - {1}).to_list() == [2]
        assert (base ^ {2, 3}).to_list() == [1, 3]

    async def test_equality_ignores_order(self) -> None:
        """与内置集合 / 同类按元素比较（忽略顺序）；非集合返回 NotImplemented。"""
        stable: ConcurrentStableSet[int] = ConcurrentStableSet([1, 2])

        assert stable == {2, 1}
        assert stable == frozenset({1, 2})
        assert stable == ConcurrentStableSet([2, 1])
        assert stable != 1

    async def test_all_strategies_share_semantics(self) -> None:
        """三种锁策略行为一致（覆盖非分段分支）。"""
        for strategy in _STRATEGIES:
            stable: ConcurrentStableSet[int] = ConcurrentStableSet(strategy=strategy)
            assert stable.add_if_absent(1) is True
            assert stable.add_if_absent(1) is False
            stable.add(2)

            assert stable.to_list() == [1, 2], strategy
            assert 1 in stable, strategy
            assert stable.remove_atomic(1) is True, strategy
            assert len(stable) == 1, strategy

            stable.clear()
            assert len(stable) == 0, strategy

    async def test_negative_shard_count_rejected(self) -> None:
        """段数非法同样在构造期拒绝。"""
        with pytest.raises(ValueError, match="shard_count"):
            ConcurrentStableSet([], shard_count=0)
