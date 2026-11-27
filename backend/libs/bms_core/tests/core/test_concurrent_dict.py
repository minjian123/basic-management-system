"""插入序并发映射与不可变形态（Kiwi 2559）：原子复合操作、CAS、锁内读改写、内容哈希。

为什么把 `get_locked` 单列：它是唯一允许「读 → 算 → 写」跨多条语句的入口，
用错（在锁外改）不会报错、只会静默丢更新——用例必须钉住「holder 写回生效」。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
    hash_payload,
)
from bms_core.core.locking import LockStrategy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2559)

_STRATEGIES: ConcurrentStableList[LockStrategy] = ConcurrentStableList(
    [LockStrategy.SHARDED, LockStrategy.RW, LockStrategy.SNAPSHOT]
)


class TestStableDict(UnitCase):
    """插入序映射：写入保位次、原子操作、视图。"""

    async def test_update_accepts_mapping_pairs_and_kwargs(self) -> None:
        """`update` 三种入参可叠加：映射走 `.items()`、键值对可迭代、关键字参数。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict()

        stable.update({"a": 1})
        stable.update([("b", 2)])
        stable.update(c=3)

        assert stable.to_dict() == {"a": 1, "b": 2, "c": 3}

    async def test_set_keeps_original_position(self) -> None:
        """同键重写保持原插入位次（序列化顺序稳定）。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("a", 1), ("b", 2)])

        stable["a"] = 9

        assert stable.to_list() == [("a", 9), ("b", 2)]

    async def test_get_with_and_without_default(self) -> None:
        """缺失时返回 default（缺省 None），不抛错。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict({"a": 1})

        assert stable.get("a") == 1
        assert stable.get("x") is None
        assert stable.get("x", 0) == 0

    async def test_delete_paths(self) -> None:
        """`del` 与 `delete` 同义；缺失抛 KeyError。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict({"a": 1, "b": 2})

        del stable["a"]
        stable.delete("b")

        assert len(stable) == 0
        with pytest.raises(KeyError):
            stable.delete("x")

    async def test_pop_with_and_without_default(self) -> None:
        """`pop` 有默认返回默认、无默认抛 KeyError（用哨兵区分「缺失」与「值为 None」）。"""
        stable: ConcurrentStableDict[str, int | None] = ConcurrentStableDict({"a": None})

        assert stable.pop("a") is None
        assert stable.pop("x", 7) == 7
        with pytest.raises(KeyError):
            stable.pop("x")

    async def test_popitem_is_lifo(self) -> None:
        """`popitem` 取最后插入者；空表抛 KeyError。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("a", 1), ("b", 2)])

        assert stable.popitem() == ("b", 2)

        stable.popitem()
        with pytest.raises(KeyError, match="为空"):
            stable.popitem()

    async def test_setdefault(self) -> None:
        """存在返回既有值（含既有值为 None）；不存在原子写入并返回默认值。"""
        stable: ConcurrentStableDict[str, int | None] = ConcurrentStableDict({"a": None})

        assert stable.setdefault("a", 1) is None
        assert stable.setdefault("b", 2) == 2
        assert stable["b"] == 2

    async def test_fromkeys_builds_same_type(self) -> None:
        """由键序列构造同类字典，值统一。"""
        built = ConcurrentStableDict.fromkeys(["a", "b"], 1)  # pyright: ignore[reportUnknownMemberType,reportUnknownVariableType]

        assert isinstance(built, ConcurrentStableDict)
        assert built.to_dict() == {"a": 1, "b": 1}

    async def test_copy_and_or_merge(self) -> None:
        """`copy` 独立；`|` 返回新实例（同键覆盖但位次不变）；`|=` 原地合并。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("a", 1), ("b", 2)])

        merged = stable | {"a": 9, "c": 3}
        stable |= {"d": 4}

        assert merged.to_list() == [("a", 9), ("b", 2), ("c", 3)]
        assert stable.to_list() == [("a", 1), ("b", 2), ("d", 4)]

    async def test_sorted_views_are_builtin_lists(self) -> None:
        """`sorted_items` / `sorted_keys` 返回内置 list（不经集合类，便于直接 JSON 化）。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("b", 2), ("a", 1)])

        assert stable.sorted_items() == [("a", 1), ("b", 2)]
        assert stable.sorted_items(key=lambda item: item[1], reverse=True) == [("b", 2), ("a", 1)]
        assert stable.sorted_keys() == ["a", "b"]
        assert stable.sorted_keys(reverse=True) == ["b", "a"]

    async def test_atomic_helpers(self) -> None:
        """原子助手：`put_if_absent` / `update_atomic` / `remove_atomic` / `replace_if_equal` / `get_and_remove`。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict({"a": 1})

        assert stable.put_if_absent("b", 2) is None
        assert stable.put_if_absent("a", 9) == 1
        assert stable.update_atomic("a", lambda value: value + 1) == 2
        assert stable.replace_if_equal("a", 2, 3) is True
        assert stable.replace_if_equal("a", 2, 4) is False
        assert stable.replace_if_equal("x", 0, 1) is False
        assert stable.remove_atomic("b") == 2
        assert stable.get_and_remove("a") == 3
        assert stable.get_and_remove("a") is None
        with pytest.raises(KeyError):
            stable.update_atomic("missing", lambda value: value)
        with pytest.raises(KeyError):
            stable.remove_atomic("missing")

    async def test_get_locked_writes_back(self) -> None:
        """锁内读改写：`holder.value` 的修改必须写回（否则静默丢更新）。"""
        stable: ConcurrentStableDict[str, ConcurrentStableList[int]] = ConcurrentStableDict(
            {"a": ConcurrentStableList([1])}
        )

        with stable.get_locked("a") as holder:
            holder.value.add(2)

        assert stable["a"].to_list() == [1, 2]

    async def test_get_locked_missing_key_raises(self) -> None:
        """键不存在即抛 KeyError（不静默建键）。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict()

        with pytest.raises(KeyError), stable.get_locked("x"):
            pytest.fail("不应进入上下文")

    async def test_views_and_serialization(self) -> None:
        """视图与序列化：键 / 值 / 键值对、`to_list`、`to_dict`、`to_json`。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("b", 2), ("a", 1)])

        assert list(stable.keys()) == ["b", "a"]
        assert list(stable.values()) == [2, 1]
        assert list(stable.items()) == [("b", 2), ("a", 1)]
        assert list(iter(stable)) == ["b", "a"]
        assert stable.to_list() == [("b", 2), ("a", 1)]
        assert stable.to_dict() == {"b": 2, "a": 1}
        assert stable.to_json() == '{"a": 1, "b": 2}'

    async def test_equality_ignores_order(self) -> None:
        """与 `dict` / 同类按键值比较（忽略顺序）；非映射返回 NotImplemented。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict([("a", 1), ("b", 2)])

        assert stable == {"b": 2, "a": 1}
        assert stable == ConcurrentStableDict([("b", 2), ("a", 1)])
        assert stable != 1

    async def test_indexing_and_containment(self) -> None:
        """索引取值、包含判定、长度与清空。"""
        stable: ConcurrentStableDict[str, int] = ConcurrentStableDict({"a": 1})

        assert stable["a"] == 1
        assert "a" in stable
        assert "x" not in stable
        assert len(stable) == 1

        stable.clear()
        assert len(stable) == 0
        with pytest.raises(KeyError):
            _ = stable["a"]

    async def test_all_strategies_share_semantics(self) -> None:
        """三种锁策略行为一致（覆盖非分段分支）。"""
        for strategy in _STRATEGIES:
            stable: ConcurrentStableDict[str, int] = ConcurrentStableDict(strategy=strategy)
            stable.set("a", 1)
            stable["b"] = 2
            assert stable.setdefault("a", 9) == 1, strategy
            assert stable.put_if_absent("c", 3) is None, strategy
            assert stable.update_atomic("b", lambda value: value + 1) == 3, strategy
            assert stable.replace_if_equal("b", 3, 4) is True, strategy
            assert stable.remove_atomic("c") == 3, strategy
            assert stable.get_and_remove("a") == 1, strategy
            assert stable.pop("b") == 4, strategy
            assert stable.pop("x", 0) == 0, strategy
            with pytest.raises(KeyError):
                stable.pop("x")
            with pytest.raises(KeyError):
                stable.popitem()
            stable.clear()
            assert len(stable) == 0, strategy


class TestFrozenList(UnitCase):
    """不可变列表：构造即冻结、内容哈希、`+` 产出新实例。"""

    async def test_construction_freezes_and_hashes(self) -> None:
        """构造后即冻结（写抛 TypeError），内容相同则哈希相同。"""
        frozen = ConcurrentStableFrozenList([1, 2])

        assert hash(frozen) == hash(ConcurrentStableFrozenList([1, 2]))
        assert frozen == ConcurrentStableList([1, 2])
        with pytest.raises(TypeError, match="只读快照"):
            frozen.add(3)

    async def test_order_sensitive_hash(self) -> None:
        """列表哈希**按序**（与 `__eq__` 序敏感对齐）。"""
        assert hash(ConcurrentStableFrozenList([1, 2])) != hash(ConcurrentStableFrozenList([2, 1]))

    async def test_add_returns_new_frozen_instance(self) -> None:
        """`+` 产出同类不可变新实例；`+=` 恒抛（会写自身）。"""
        frozen = ConcurrentStableFrozenList([1])

        merged = frozen + [2]  # noqa: RUF005 - 被测行为即「+ 返回新实例」

        assert isinstance(merged, ConcurrentStableFrozenList)
        assert merged.to_list() == [1, 2]
        with pytest.raises(TypeError, match="不可变形态"):
            frozen += [2]

    async def test_freeze_returns_self(self) -> None:
        """对已冻结实例调 `freeze()` 返回自身（不重复构造）。"""
        frozen = ConcurrentStableFrozenList([1])

        assert frozen.freeze() is frozen

    async def test_copy_variants_stay_frozen(self) -> None:
        """`copy` / `deepcopy` 仍是冻结实例（类型不退化）。"""
        frozen = ConcurrentStableFrozenList([1])

        assert isinstance(frozen.copy(), ConcurrentStableFrozenList)
        assert isinstance(__import__("copy").deepcopy(frozen), ConcurrentStableFrozenList)

    async def test_non_sharded_strategy(self) -> None:
        """非分段策略同样构造即冻结（覆盖 `_mutable_spawn` 的非分段分支）。"""
        frozen = ConcurrentStableFrozenList([1], strategy=LockStrategy.RW)

        assert frozen.to_list() == [1]
        with pytest.raises(TypeError):
            frozen.add(2)


class TestFrozenSet(UnitCase):
    """不可变集合：派生运算仍不可变、哈希无序。"""

    async def test_operations_return_frozen_instances(self) -> None:
        """并 / 交 / 差 / 对称差 / 运算符一律返回同类不可变实例。"""
        frozen = ConcurrentStableFrozenSet(["a", "b"])

        for result in (
            frozen.union(["c"]),
            frozen.intersection(["a"]),
            frozen.difference(["a"]),
            frozen.symmetric_difference(["b", "c"]),
            frozen | {"c"},
            frozen & {"a"},
            frozen - {"a"},
            frozen ^ {"b", "c"},
        ):
            assert isinstance(result, ConcurrentStableFrozenSet)

        assert frozen.union(["c"]).to_list() == ["a", "b", "c"]

    async def test_hash_is_order_insensitive(self) -> None:
        """集合哈希与插入序无关（与 `__eq__` 序无关对齐）。"""
        assert hash(ConcurrentStableFrozenSet(["a", "b"])) == hash(ConcurrentStableFrozenSet(["b", "a"]))

    async def test_freeze_and_hash_cache(self) -> None:
        """`freeze()` 返回自身；哈希首次计算后复用缓存（两次取值一致）。"""
        frozen = ConcurrentStableFrozenSet(["a"])

        assert frozen.freeze() is frozen
        assert hash(frozen) == hash(frozen)

    async def test_non_sharded_strategy(self) -> None:
        """非分段策略：派生运算走可变临时实例再冻结。"""
        frozen = ConcurrentStableFrozenSet(["a"], strategy=LockStrategy.SNAPSHOT)

        assert isinstance(frozen.union(["b"]), ConcurrentStableFrozenSet)
        assert isinstance(frozen | {"b"}, ConcurrentStableFrozenSet)


class TestFrozenDict(UnitCase):
    """不可变映射：`|` 产出新实例、`|=` 拒绝、哈希无序。"""

    async def test_merge_returns_frozen_instance(self) -> None:
        """`|` 返回同类不可变实例，同键覆盖但位次不变。"""
        frozen = ConcurrentStableFrozenDict([("a", 1), ("b", 2)])

        merged = frozen | {"a": 9, "c": 3}  # pyright: ignore[reportOperatorIssue,reportUnknownVariableType]  # 字面量键值推断为 Literal

        assert isinstance(merged, ConcurrentStableFrozenDict)
        assert merged.to_list() == [("a", 9), ("b", 2), ("c", 3)]
        assert frozen.to_list() == [("a", 1), ("b", 2)]

    async def test_inplace_merge_rejected(self) -> None:
        """`|=` 恒抛（不可变形态禁止原地写入）。"""
        frozen = ConcurrentStableFrozenDict({"a": 1})

        with pytest.raises(TypeError, match="不可变形态"):
            frozen |= {"b": 2}

    async def test_hash_is_order_insensitive(self) -> None:
        """映射哈希与插入序无关。"""
        left = ConcurrentStableFrozenDict([("a", 1), ("b", 2)])
        right = ConcurrentStableFrozenDict([("b", 2), ("a", 1)])

        assert hash(left) == hash(right)
        assert left == right

    async def test_freeze_and_write_rejected(self) -> None:
        """`freeze()` 返回自身；写操作抛 TypeError。"""
        frozen = ConcurrentStableFrozenDict({"a": 1})

        assert frozen.freeze() is frozen
        with pytest.raises(TypeError, match="只读快照"):
            frozen["b"] = 2

    async def test_non_sharded_strategy(self) -> None:
        """非分段策略：合并走可变临时实例再冻结。"""
        frozen = ConcurrentStableFrozenDict({"a": 1}, strategy=LockStrategy.RW)

        assert isinstance(frozen | {"b": 2}, ConcurrentStableFrozenDict)


class TestHashPayload(UnitCase):
    """`hash_payload`：映射 / 集合无序、序列按序、其余原样。"""

    async def test_forms(self) -> None:
        """四种形态的规范化口径。"""
        assert hash_payload({"a": 1}) == hash_payload({"a": 1})
        assert hash_payload({"a": 1}) != hash_payload({"a": 2})
        assert hash_payload({1, 2}) == hash_payload({2, 1})
        assert hash_payload([1, 2]) != hash_payload([2, 1])
        assert hash_payload("x") == "x"

    async def test_nested_collections(self) -> None:
        """嵌套逐层规范化：内嵌集合无序、内嵌序列按序。"""
        assert hash_payload({"k": {1, 2}}) == hash_payload({"k": {2, 1}})
        assert hash_payload({"k": [1, 2]}) != hash_payload({"k": [2, 1]})

    async def test_stable_collections_are_recognised(self) -> None:
        """基座集合类按「映射 / 集合 / 序列」正确归类（判定顺序不可调换）。"""
        assert hash_payload(ConcurrentStableDict([("a", 1)])) == hash_payload({"a": 1})
        assert hash_payload(ConcurrentStableSet(["a"])) == hash_payload({"a"})
        assert hash_payload(ConcurrentStableList([1])) == hash_payload([1])
