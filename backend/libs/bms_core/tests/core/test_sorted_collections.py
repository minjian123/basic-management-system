"""有序集合（Kiwi 2560）：升序形态与并发升序形态。

为什么单列有序形态：它是「排序契约」的落点——业务不得直接声明，但排序结果、
分页取前 N、按键求交都从这里出。用例钉三件事：**插入即有序**、**升序形态的 `reverse` 无效**
（底层结构决定，不是参数遗漏）、**SHARDED 自动降级 RW**（升序形态的分段没有意义）。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.locking import LockStrategy
from bms_core.core.sorted_collections import (
    ConcurrentSortedDict,
    ConcurrentSortedList,
    ConcurrentSortedSet,
    SortedDict,
    SortedList,
    SortedSet,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2560)


def _neg(item: int) -> int:
    """排序键：取负（验证 `sorted_by` 不改动自身）。"""
    return -item


def _inc(value: int) -> int:
    """原子更新：加一。"""
    return value + 1


def _identity(value: int) -> int:
    """原子更新：原样返回（缺失键路径用）。"""
    return value


def _by_value(item: tuple[str, int]) -> int:
    """排序键：按键值对的值。"""
    return item[1]


class TestSortedWrappers(UnitCase):
    """三个升序薄封装：插入即有序、序列化载荷、按键运算。"""

    async def test_list_and_set_keep_ascending_order(self) -> None:
        """列表按元素升序、集合去重且升序；`to_list` / `_json_data` 都是数组。"""
        items: Any = SortedList([3, 1, 2])
        members: Any = SortedSet([3, 1, 3])

        assert items.to_list() == [1, 2, 3]
        assert members.to_list() == [1, 3]
        assert items._json_data() == [1, 2, 3]  # pyright: ignore[reportPrivateUsage]
        assert members._json_data() == [1, 3]  # pyright: ignore[reportPrivateUsage]

    async def test_dict_keeps_key_order(self) -> None:
        """字典按键升序；`to_dict` 保键序、`_json_data` 是对象。"""
        mapping: Any = SortedDict([("b", 2), ("a", 1)])

        assert mapping.to_list() == [("a", 1), ("b", 2)]
        assert mapping.to_dict() == {"a": 1, "b": 2}
        assert mapping._json_data() == {"a": 1, "b": 2}  # pyright: ignore[reportPrivateUsage]

    async def test_dict_merge_and_key_operations(self) -> None:
        """多路归并（同键后者覆盖）、按键求交（保留本实例值）、按键求并（后者覆盖）。"""
        base: Any = SortedDict([("a", 1), ("b", 2)])

        merged = base.merge([("b", 9), ("c", 3)])
        intersection = base.keys_intersection(["b", "z"])
        union = base.keys_union({"b": 9, "c": 3})

        assert merged.to_list() == [("a", 1), ("b", 9), ("c", 3)]
        assert intersection.to_list() == [("b", 2)]
        assert union.to_list() == [("a", 1), ("b", 9), ("c", 3)]

    async def test_base_sorted_common_section(self) -> None:
        """有序公共段：`chunk` / `sorted_by` / 基类 `merge`（heapq 归并）/ `to_json` / 展示。"""
        items: Any = SortedList([1, 3])

        assert [list(batch) for batch in items.chunk(2)] == [[1, 3]]
        assert items.sorted_by(_neg) == [3, 1]
        assert items.merge([2]).to_list() == [1, 2, 3]
        assert items.to_json() == "[1, 3]"
        assert str(items) == "SortedList([1, 3])"


class TestConcurrentSortedList(UnitCase):
    """并发升序列表：写路径、按位置操作、跨形态比较。"""

    async def test_sharded_downgrades_to_rw(self) -> None:
        """升序形态不支持分段：`SHARDED` 自动降级为 `RW`（分段对有序插入无收益）。"""
        items: Any = ConcurrentSortedList([1], strategy=LockStrategy.SHARDED)

        assert items._strategy is LockStrategy.RW  # pyright: ignore[reportPrivateUsage]
        assert items.to_list() == [1]

    async def test_writes_keep_ascending_order(self) -> None:
        """插入 / 批量插入 / 写糖都按升序归位。"""
        items: Any = ConcurrentSortedList()

        items.add(3)
        items.append(1)
        items.update([2, 5])
        items.extend([4])
        items += [6]

        assert items.to_list() == [1, 2, 3, 4, 5, 6]
        assert (items + [0]).to_list() == [0, 1, 2, 3, 4, 5, 6]  # noqa: RUF005 - 被测行为即「+ 返回新实例」

    async def test_pop_and_position_operations(self) -> None:
        """`pop` 支持负数与末位缺省；按位替换后重新归位；按位删除。"""
        items: Any = ConcurrentSortedList([1, 2, 3])

        assert items.pop() == 3
        assert items.pop(0) == 1

        items[0] = 9
        assert items.to_list() == [9]

        del items[0]
        assert items.to_list() == []
        with pytest.raises(IndexError):
            items.pop()

    async def test_slice_operations_rejected(self) -> None:
        """切片赋值 / 删除一律拒绝（须全表重排）。"""
        items: Any = ConcurrentSortedList([1, 2])

        with pytest.raises(TypeError, match="不支持切片赋值"):
            items[0:1] = 9  # type: ignore[index]
        with pytest.raises(TypeError, match="不支持切片删除"):
            del items[0:1]

    async def test_sorted_ignores_reverse_for_sorted_form(self) -> None:
        """升序形态的 `sorted(reverse=True)` 仍返回升序（底层结构决定，非参数遗漏）。"""
        items: Any = ConcurrentSortedList([3, 1, 2])

        assert items.sorted(reverse=True).to_list() == [1, 2, 3]

    async def test_removals_and_clear(self) -> None:
        """`discard` 静默、`remove` 缺失抛 ValueError、`clear` 清空。"""
        items: Any = ConcurrentSortedList([1, 2])

        items.discard(9)
        items.remove(1)
        assert items.to_list() == [2]

        with pytest.raises(ValueError):
            items.remove(9)

        items.clear()
        assert items.to_list() == []

    async def test_sequence_protocol_and_equality(self) -> None:
        """序列协议、切片返回同类、与内置序列 / 同类 / 跨形态（插入序）比较。"""
        items: Any = ConcurrentSortedList([2, 1])

        assert 1 in items
        assert len(items) == 2
        assert list(iter(items)) == [1, 2]
        assert items[0] == 1
        assert isinstance(items[0:1], ConcurrentSortedList)
        assert items.index(2) == 1
        assert items.count(1) == 1
        assert list(reversed(items)) == [2, 1]
        assert items.copy().to_list() == [1, 2]

        assert items == [1, 2]
        assert items == (1, 2)
        assert items == ConcurrentSortedList([1, 2])
        assert items == ConcurrentStableList([1, 2])
        assert items != 1

    async def test_all_strategies(self) -> None:
        """三种锁策略行为一致（覆盖非 RW 写路径）。"""
        for strategy in (LockStrategy.RW, LockStrategy.RLCK, LockStrategy.SNAPSHOT):
            items: Any = ConcurrentSortedList(strategy=strategy)
            items.update([2, 1])
            items[0] = 3

            assert items.to_list() == [2, 3], strategy

            items.pop()
            items.discard(9)
            items.clear()
            assert len(items) == 0, strategy


class TestConcurrentSortedSet(UnitCase):
    """并发升序集合：去重升序、原子增删、集合运算。"""

    async def test_add_and_removals(self) -> None:
        """插入去重并升序；原子增删与 `remove` 失败路径。"""
        items: Any = ConcurrentSortedSet([2, 1])

        items.add(2)
        assert items.add_if_absent(3) is True
        assert items.add_if_absent(3) is False
        assert items.remove_atomic(1) is True
        assert items.remove_atomic(1) is False

        with pytest.raises(KeyError):
            items.remove(9)

        items.discard(9)
        assert items.to_list() == [2, 3]

    async def test_pop_returns_smallest(self) -> None:
        """`pop` 取最小元素；空集抛 KeyError。"""
        items: Any = ConcurrentSortedSet([2, 1])

        assert items.pop() == 1

        items.pop()
        with pytest.raises(KeyError, match="为空"):
            items.pop()

    async def test_set_operations_and_operators(self) -> None:
        """并 / 交 / 差 / 对称差与运算符，结果同类且升序。"""
        base: Any = ConcurrentSortedSet([1, 2])

        assert base.union([3]).to_list() == [1, 2, 3]
        assert base.intersection([2]).to_list() == [2]
        assert base.difference([1]).to_list() == [2]
        assert base.symmetric_difference([2, 3]).to_list() == [1, 3]
        assert (base & {1}).to_list() == [1]
        assert (base | {3}).to_list() == [1, 2, 3]
        assert (base - {1}).to_list() == [2]
        assert (base ^ {2, 3}).to_list() == [1, 3]

    async def test_inplace_updates_and_clear(self) -> None:
        """原地并 / 交 / 差 / 对称差与清空。"""
        items: Any = ConcurrentSortedSet([1, 2, 3])

        items.update([4])
        items.intersection_update([2, 3, 4])
        items.difference_update([4])
        items.symmetric_difference_update([3, 5])

        assert items.to_list() == [2, 5]

        items.clear()
        assert len(items) == 0

    async def test_sequence_and_equality(self) -> None:
        """包含 / 长度 / 遍历 / 序列化 / 与内置集合比较。"""
        items: Any = ConcurrentSortedSet([2, 1])

        assert 1 in items
        assert len(items) == 2
        assert list(iter(items)) == [1, 2]
        assert items.to_json() == "[1, 2]"
        assert items == {1, 2}
        assert items == ConcurrentSortedSet([2, 1])
        assert items != 1
        assert items.copy().to_list() == [1, 2]

    async def test_sharded_strategy_surface(self) -> None:
        """分段策略：段内有序、全局按元素升序归并；原子助手与集合运算同语义。"""
        items: Any = ConcurrentSortedSet([2, 1], strategy=LockStrategy.SHARDED, shard_count=1)

        items.add(2)
        assert items.add_if_absent(3) is True
        assert items.add_if_absent(3) is False
        assert items.remove_atomic(1) is True
        assert items.remove_atomic(1) is False
        items.discard(9)
        assert items.to_list() == [2, 3]

        assert items.union([4]).to_list() == [2, 3, 4]
        assert items.intersection([3]).to_list() == [3]
        assert items.difference([2]).to_list() == [3]
        assert items.symmetric_difference([3, 4]).to_list() == [2, 4]
        assert (items & {2}).to_list() == [2]
        assert (items | {4}).to_list() == [2, 3, 4]
        assert (items - {2}).to_list() == [3]
        assert (items ^ {2, 4}).to_list() == [3, 4]

        items.update([4])
        items.intersection_update([3, 4])
        items.difference_update([3])
        items.symmetric_difference_update([4, 5])
        assert items.to_list() == [5]

        assert 5 in items
        assert len(items) == 1
        assert items.copy().to_list() == [5]
        assert items.pop() == 5
        with pytest.raises(KeyError, match="为空"):
            items.pop()
        with pytest.raises(KeyError):
            items.remove(9)

        items.clear()
        assert len(items) == 0

    async def test_sharded_rejects_bad_shard_count(self) -> None:
        """分段策略下段数必须 ≥ 1。"""
        with pytest.raises(ValueError, match="shard_count"):
            ConcurrentSortedSet([], strategy=LockStrategy.SHARDED, shard_count=0)


class TestConcurrentSortedDict(UnitCase):
    """并发升序映射：写入保键序、原子助手、锁内读改写。"""

    async def test_writes_keep_key_order(self) -> None:
        """写入按键升序归位；同键重写不改变位次（键序由键决定）。"""
        items: Any = ConcurrentSortedDict[str, int]()

        items.set("b", 2)
        items["a"] = 1
        items.update({"c": 3})
        items["b"] = 9

        assert items.to_list() == [("a", 1), ("b", 9), ("c", 3)]

    async def test_reads_and_views(self) -> None:
        """取值、包含、视图、序列化。"""
        items: Any = ConcurrentSortedDict([("b", 2), ("a", 1)])

        assert items.get("a") == 1
        assert items.get("x", 0) == 0
        assert items["b"] == 2
        assert "a" in items
        assert "x" not in items
        assert list(items.keys()) == ["a", "b"]
        assert list(items.values()) == [1, 2]
        assert list(items.items()) == [("a", 1), ("b", 2)]
        assert list(iter(items)) == ["a", "b"]
        assert items.to_dict() == {"a": 1, "b": 2}
        assert items.to_json() == '{"a": 1, "b": 2}'
        assert len(items) == 2

    async def test_atomic_helpers(self) -> None:
        """原子助手全覆盖（与插入序映射同 API，排序由键承担）。"""
        items: Any = ConcurrentSortedDict({"a": 1})

        assert items.put_if_absent("b", 2) is None
        assert items.put_if_absent("a", 9) == 1
        assert items.update_atomic("a", _inc) == 2
        assert items.replace_if_equal("a", 2, 3) is True
        assert items.replace_if_equal("a", 2, 4) is False
        assert items.remove_atomic("b") == 2
        assert items.get_and_remove("a") == 3
        assert items.get_and_remove("a") is None
        with pytest.raises(KeyError):
            items.update_atomic("missing", _identity)
        with pytest.raises(KeyError):
            items.remove_atomic("missing")

    async def test_get_locked_writes_back(self) -> None:
        """锁内读改写写回；键不存在抛 KeyError。"""
        items: Any = ConcurrentSortedDict({"a": 1})

        with items.get_locked("a") as holder:
            holder.value = 5

        assert items["a"] == 5
        with pytest.raises(KeyError), items.get_locked("missing"):
            pytest.fail("不应进入上下文")

    async def test_removals_and_clear(self) -> None:
        """`del` / `delete` / `pop`（有默认与无默认）/ `popitem` / 清空。"""
        items: Any = ConcurrentSortedDict([("a", 1), ("b", 2)])

        del items["a"]
        items.delete("b")
        assert len(items) == 0
        with pytest.raises(KeyError):
            items.delete("x")

        items.update({"a": 1, "b": 2})
        assert items.pop("a") == 1
        assert items.pop("x", 7) == 7
        with pytest.raises(KeyError):
            items.pop("x")

        assert items.popitem() == ("b", 2)
        with pytest.raises(KeyError, match="为空"):
            items.popitem()

        items.update({"a": 1})
        items.clear()
        assert len(items) == 0

    async def test_sorted_views_and_setdefault(self) -> None:
        """排序视图、`setdefault`（存在 / 不存在）、`fromkeys`、`copy`、`|` / `|=`。"""
        items: Any = ConcurrentSortedDict([("b", 2), ("a", 1)])

        assert items.sorted_items() == [("a", 1), ("b", 2)]
        assert items.sorted_items(key=_by_value, reverse=True) == [("b", 2), ("a", 1)]
        assert items.sorted_keys() == ["a", "b"]
        assert items.sorted_keys(reverse=True) == ["b", "a"]

        assert items.setdefault("a", 9) == 1
        assert items.setdefault("c", 3) == 3
        assert items.copy().to_list() == [("a", 1), ("b", 2), ("c", 3)]
        assert (items | {"d": 4}).to_dict()["d"] == 4
        items |= {"e": 5}
        assert "e" in items

        built: Any = ConcurrentSortedDict.fromkeys(["b", "a"], 1)  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]
        assert built.to_list() == [("a", 1), ("b", 1)]

    async def test_equality(self) -> None:
        """与 `dict` / 同类按键值比较（忽略插入过程，键序由键决定）。"""
        items: Any = ConcurrentSortedDict([("b", 2), ("a", 1)])

        assert items == {"a": 1, "b": 2}
        assert items == ConcurrentSortedDict([("a", 1), ("b", 2)])
        assert items != 1

    async def test_sharded_strategy_surface(self) -> None:
        """分段策略：段内按键有序、全局按键归并；原子助手与视图同语义。"""
        items: Any = ConcurrentSortedDict([("b", 2)], strategy=LockStrategy.SHARDED, shard_count=1)

        items.set("a", 1)
        items["c"] = 3
        items.update({"d": 4})
        assert items.get("a") == 1
        assert items.get("x", 0) == 0
        assert items["b"] == 2
        assert "c" in items
        assert "x" not in items
        assert items.to_list() == [("a", 1), ("b", 2), ("c", 3), ("d", 4)]

        assert items.put_if_absent("a", 9) == 1
        assert items.put_if_absent("e", 5) is None
        assert items.setdefault("e", 9) == 5
        assert items.setdefault("f", 6) == 6
        assert items.update_atomic("f", _inc) == 7
        assert items.replace_if_equal("f", 7, 8) is True
        assert items.replace_if_equal("f", 7, 9) is False
        assert items.remove_atomic("e") == 5
        assert items.get_and_remove("d") == 4
        assert items.get_and_remove("d") is None

        with items.get_locked("f") as holder:
            holder.value = 10
        assert items["f"] == 10
        with pytest.raises(KeyError), items.get_locked("missing"):
            pytest.fail("不应进入上下文")

        assert items.sorted_keys() == ["a", "b", "c", "f"]
        assert items.pop("a") == 1
        assert items.pop("x", 0) == 0
        with pytest.raises(KeyError):
            items.pop("x")
        assert items.popitem() == ("f", 10)
        del items["b"]
        items.delete("c")
        with pytest.raises(KeyError):
            items.delete("c")

        items.update({"a": 1, "b": 2})
        items.clear()
        assert len(items) == 0
        with pytest.raises(KeyError):
            items.popitem()

    async def test_sharded_rejects_bad_shard_count(self) -> None:
        """分段策略下段数必须 ≥ 1。"""
        with pytest.raises(ValueError, match="shard_count"):
            ConcurrentSortedDict([], strategy=LockStrategy.SHARDED, shard_count=0)


class TestSortedBranchGaps(UnitCase):
    """剩余分支：快照策略的内部复制、分段下的 kwargs / 副本、成功删除与重复并集。"""

    async def test_snapshot_strategy_copies_internal_data(self) -> None:
        """SNAPSHOT 写路径会复制内部有序结构（`_copy_data` 两条形态）。"""
        members: Any = ConcurrentSortedSet([1], strategy=LockStrategy.SNAPSHOT)
        mapping: Any = ConcurrentSortedDict({"a": 1}, strategy=LockStrategy.SNAPSHOT)

        members.add(2)
        mapping.set("b", 2)

        assert members.to_list() == [1, 2]
        assert mapping.to_list() == [("a", 1), ("b", 2)]

    async def test_list_json_payload(self) -> None:
        """并发升序列表的 JSON 载荷是数组。"""
        assert ConcurrentSortedList([2, 1]).to_json() == "[1, 2]"

    async def test_sharded_dict_kwargs_copy_and_union_branch(self) -> None:
        """分段策略：`update(**kwargs)`、`copy()` 保策略与段数、并集去重分支。"""
        items: Any = ConcurrentSortedDict([("a", 1)], strategy=LockStrategy.SHARDED, shard_count=1)

        items.update(b=2)
        copied = items.copy()

        assert items.to_list() == [("a", 1), ("b", 2)]
        assert copied.to_list() == [("a", 1), ("b", 2)]
        assert copied._strategy is LockStrategy.SHARDED  # pyright: ignore[reportPrivateUsage]

        members: Any = ConcurrentSortedSet([1], strategy=LockStrategy.SHARDED, shard_count=1)
        merged = members | {1, 2}
        assert merged.to_list() == [1, 2]

        members.remove(1)
        assert members.to_list() == []
