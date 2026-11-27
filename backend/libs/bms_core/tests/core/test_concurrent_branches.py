"""并发集合的分支补齐（Kiwi 2559）：非分段策略全公共面与内部助手未命中路径。

为什么单列一个文件：主文件按「对外契约」组织，本文件按**实现分支**组织——
`RW` / `SNAPSHOT` 策略走的是另一条写路径（`_write_data`），私有助手也有「目标不存在」的返回，
它们不影响契约但必须被执行，否则「并行档换策略」时这段代码是黑的。
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Iterator

import pytest

from bms_core.core.concurrent import (
    BaseImmutable,
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.locking import LockStrategy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2559)

_NON_SHARDED: ConcurrentStableList[LockStrategy] = ConcurrentStableList([LockStrategy.RW, LockStrategy.SNAPSHOT])


class _ImmutableProbe(BaseImmutable[int]):
    """最小不可变探针：不覆写 `_mutable_spawn`（覆盖基类默认实现与 `__copy__`）。"""

    def __init__(self, items: Iterable[int] = ()) -> None:
        super().__init__(strategy=LockStrategy.RW)
        self._items: ConcurrentStableList[int] = ConcurrentStableList(items)

    def _copy_data(self) -> list[int]:  # bare-collections:allow - 覆写基类数据形态（DataT）
        return list(self._items)

    def _hash_content(self) -> object:
        return tuple(self._items)

    def to_list(self) -> list[int]:  # bare-collections:allow - 覆写基类契约（BaseSorted.to_list 声明即内置 list）
        return list(self._items)

    def __iter__(self) -> Iterator[int]:
        return iter(list(self._items))

    def _json_data(self) -> object:
        return list(self._items)


class TestNonShardedFullSurface(UnitCase):
    """非分段策略下把三种集合的公共面走一遍。"""

    async def test_list_surface(self) -> None:
        """列表：增删改查、复制、排序、拼接、切片、冻结。"""
        for strategy in _NON_SHARDED:
            stable: ConcurrentStableList[int] = ConcurrentStableList([2, 1], strategy=strategy)

            stable.add(3)
            stable.update([4])
            stable.discard(1)
            stable.remove(2)
            assert stable.to_list() == [3, 4], strategy

            stable[0] = 9
            del stable[1]
            assert stable.to_list() == [9], strategy

            assert stable.copy().to_list() == [9], strategy
            assert (stable + [10]).to_list() == [9, 10], strategy  # noqa: RUF005 - 被测行为即「+ 返回新实例」
            assert stable.sorted().to_list() == [9], strategy
            assert stable.merge([1]).to_list() == [9, 1], strategy
            assert stable[0:1].to_list() == [9], strategy
            assert stable.index(9) == 0, strategy
            assert stable.count(9) == 1, strategy
            assert list(reversed(stable)) == [9], strategy
            assert 9 in stable, strategy

            stable.discard(99)  # 非分段路径的「不存在」分支
            with pytest.raises(ValueError, match="not in"):
                stable.remove(99)
            assert stable.pop() == 9, strategy

            frozen = stable.freeze()
            assert frozen.to_list() == [], strategy

    async def test_set_surface(self) -> None:
        """集合：去重、原子增删、集合运算、原地更新、弹首元素、清空。"""
        for strategy in _NON_SHARDED:
            stable: ConcurrentStableSet[int] = ConcurrentStableSet([1], strategy=strategy)

            stable.add(1)  # 已存在：覆盖 `if item not in data` 的假分支
            stable.add(2)
            assert stable.add_if_absent(3) is True, strategy
            assert stable.add_if_absent(3) is False, strategy
            assert stable.remove_atomic(2) is True, strategy
            assert stable.remove_atomic(2) is False, strategy
            stable.remove(3)  # 成功路径（失败路径在下方 `remove(9)`）
            stable.discard(9)

            assert stable.union([4]).to_list() == [1, 4], strategy
            assert stable.intersection([3]).to_list() == [], strategy
            assert stable.difference([1]).to_list() == [], strategy
            assert stable.symmetric_difference([1, 5]).to_list() == [5], strategy
            assert (stable & {1}).to_list() == [1], strategy
            assert (stable | {6}).to_list() == [1, 6], strategy
            assert (stable - {1}).to_list() == [], strategy
            assert (stable ^ {1, 7}).to_list() == [7], strategy

            stable.update([4, 5])
            stable.intersection_update([1, 4])  # 5 被交集排除 → 走 `discard` 分支
            assert stable.to_list() == [1, 4], strategy
            stable.difference_update([4])
            stable.symmetric_difference_update([1, 8])
            assert stable.to_list() == [8], strategy

            assert stable.to_json() == "[8]", strategy
            assert stable.pop() == 8, strategy
            with pytest.raises(KeyError, match="为空"):
                stable.pop()
            with pytest.raises(KeyError):
                stable.remove(9)

            stable.clear()
            assert len(stable) == 0, strategy

    async def test_dict_surface(self) -> None:
        """映射：读写、原子助手、锁内读改写、视图、弹末条、清空。"""
        for strategy in _NON_SHARDED:
            stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("a", 1)], strategy=strategy)

            stable.set("b", 2)
            stable.update({"c": 3})
            assert stable.get("a") == 1, strategy
            assert stable.get("x", 0) == 0, strategy
            assert stable["b"] == 2, strategy
            assert "c" in stable, strategy
            assert "x" not in stable, strategy

            assert stable.put_if_absent("a", 9) == 1, strategy
            assert stable.put_if_absent("d", 4) is None, strategy
            assert stable.setdefault("a", 9) == 1, strategy
            assert stable.setdefault("e", 5) == 5, strategy
            assert stable.update_atomic("e", lambda value: value + 1) == 6, strategy
            assert stable.replace_if_equal("e", 6, 7) is True, strategy
            assert stable.replace_if_equal("e", 6, 8) is False, strategy
            assert stable.get_and_remove("d") == 4, strategy
            assert stable.get_and_remove("d") is None, strategy

            with stable.get_locked("e") as holder:
                holder.value = 9
            assert stable["e"] == 9, strategy
            with pytest.raises(KeyError), stable.get_locked("missing"):
                pytest.fail("不应进入上下文")

            assert stable.copy().to_list() == [
                ("a", 1),
                ("b", 2),
                ("c", 3),
                ("e", 9),
            ], strategy
            assert (stable | {"f": 6}).to_dict()["f"] == 6, strategy
            assert stable.popitem() == ("e", 9), strategy
            stable.delete("c")
            del stable["b"]
            assert stable.to_list() == [("a", 1)], strategy

            stable.popitem()
            with pytest.raises(KeyError, match="为空"):
                stable.popitem()

            stable.clear()
            assert len(stable) == 0, strategy


class TestPrivateHelpers(UnitCase):
    """内部助手的「目标不存在」返回值（白盒）。"""

    async def test_list_seq_helpers_report_miss(self) -> None:
        """按序号删除 / 替换命中不到时返回 False（并发下目标可能已被他人删除）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1])

        assert stable._delete_seq(999) is False  # pyright: ignore[reportPrivateUsage]
        assert stable._replace_seq(999, 2) is False  # pyright: ignore[reportPrivateUsage]

    async def test_base_immutable_default_mutable_spawn(self) -> None:
        """未覆写 `_mutable_spawn` 的形态：显式报错（不能静默返回可变副本）。"""
        probe = _ImmutableProbe([1])

        with pytest.raises(NotImplementedError, match="未实现 _mutable_spawn"):
            probe._mutable_spawn()  # pyright: ignore[reportPrivateUsage]

    async def test_base_immutable_copy(self) -> None:
        """`copy.copy` 按内容重建同类实例（锁不共享）。"""
        probe = _ImmutableProbe([1, 2])

        clone = copy.copy(probe)

        assert isinstance(clone, _ImmutableProbe)
        assert clone.to_list() == [1, 2]


class TestFrozenListMutableSpawn(UnitCase):
    """冻结列表的可变临时实例（派生运算契约位）。"""

    async def test_mutable_spawn_keeps_strategy(self) -> None:
        """分段与非分段两种策略都要保真（否则派生运算会换写路径）。"""
        sharded = ConcurrentStableFrozenList([1])
        plain = ConcurrentStableFrozenList([2], strategy=LockStrategy.RW)

        spawned_sharded = sharded._mutable_spawn()  # pyright: ignore[reportPrivateUsage]
        spawned_plain = plain._mutable_spawn()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(spawned_sharded, ConcurrentStableList)
        assert spawned_sharded.to_list() == [1]
        assert not spawned_sharded._frozen  # pyright: ignore[reportPrivateUsage]
        assert spawned_plain.to_list() == [2]

    async def test_dict_rejects_bad_shard_count(self) -> None:
        """映射的段数同样在构造期拒绝（`0` 会在取模时分母为零）。"""
        with pytest.raises(ValueError, match="shard_count"):
            ConcurrentStableDict([], shard_count=0)

    async def test_set_pop_skips_larger_sequences(self) -> None:
        """`pop` 取最小序号：遍历到后续更大序号时走「不替换」分支。"""
        # 段数 1：多个元素必落同一段，才能走到「后续元素序号更大 → 不替换」那条弧
        stable: ConcurrentStableSet[str] = ConcurrentStableSet(["a", "b", "c"], shard_count=1)

        assert stable.pop() == "a"
        assert stable.to_list() == ["b", "c"]

    async def test_list_remove_survives_concurrent_vanish(self) -> None:
        """并发下目标在 `_find` 之后被删：遍历未命中也不能崩（丢弃即可）。"""
        stable: ConcurrentStableList[int] = ConcurrentStableList([1, 2])

        def _miss(item: int) -> tuple[int, int]:
            del item
            return (999, 0)

        self.monkeypatch.setattr(stable, "_find", _miss)

        stable.discard(1)

        assert stable.to_list() == [1, 2]
