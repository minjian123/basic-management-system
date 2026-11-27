"""集合体系根与有序公共段（Kiwi 2564）：冻结机制、序列化、排序视图、分批、归并、展示。

为什么先测这一层：全仓所有集合都落在这条链上——`freeze()` 少置一个标记，
「只读快照」就只是口头约定；`chunk` 少判一次 `size<1`，就会在业务侧变成死循环或空批。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any, cast

import pytest

from bms_core.core.collections import MAX_INDEX, REPR_ITEM_LIMIT, BaseCollection, BaseSorted, render_payload
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2564)


class _Bare(BaseCollection[int]):
    """最小集合子类（只供测根层兜底展示与冻结守卫）。"""

    _frozen = False

    def _freeze_clone(self) -> _Bare:
        """构造空副本（内容不重要，只验机制）。"""
        return _Bare()


class TestRenderPayload(UnitCase):
    """展示文本：内置字面量 + 超限截断。"""

    async def test_short_payloads_print_verbatim(self) -> None:
        """未超限：直接 `repr`（与内置容器输出一致）。"""
        assert render_payload([1, 2]) == "[1, 2]"
        assert render_payload({"a": 1}) == "{'a': 1}"
        assert render_payload(7) == "7"

    async def test_long_sequence_is_truncated_with_total(self) -> None:
        """超过上限：保留前 N 项并提示总项数（日志里既看到形态又知道规模）。"""
        items = list(range(REPR_ITEM_LIMIT + 1))

        text = render_payload(items)

        assert text.endswith(f"… 共 {REPR_ITEM_LIMIT + 1} 项]")
        assert "0" in text

    async def test_long_mapping_is_truncated_with_total(self) -> None:
        """映射同样截断，且用花括号收尾。"""
        mapping = {index: index for index in range(REPR_ITEM_LIMIT + 1)}

        text = render_payload(mapping)

        assert text.endswith(f"… 共 {REPR_ITEM_LIMIT + 1} 项}}")


class TestFreeze(UnitCase):
    """冻结：内容独立副本 + 写操作抛错 + 展示带标记。"""

    async def test_frozen_clone_is_independent_snapshot(self) -> None:
        """冻结副本内容独立：原实例后续写入不影响快照。"""
        stable = ConcurrentStableList([1, 2])
        frozen = stable.freeze()

        stable.add(3)

        assert list(frozen) == [1, 2]

    async def test_write_after_freeze_raises(self) -> None:
        """冻结后写：抛 `TypeError` 且点明「只读快照」。"""
        frozen = ConcurrentStableDict({"a": 1}).freeze()

        with pytest.raises(TypeError, match="只读快照"):
            frozen["b"] = 2

    async def test_frozen_marker_in_text(self) -> None:
        """展示文本带「冻结」标记（排查时一眼看出是快照）。"""
        frozen = ConcurrentStableList([1]).freeze()

        assert "冻结" in str(frozen)


class TestSortedCommon(UnitCase):
    """有序公共段：序列化、排序视图、分批、归并。"""

    async def test_sequence_json_is_array(self) -> None:
        """序列类 JSON 是数组（不是对象）。"""
        assert ConcurrentStableList([1, 2]).to_json() == "[1, 2]"

    async def test_mapping_json_is_object(self) -> None:
        """映射类 JSON 是对象，且按键稳定序输出。"""
        assert ConcurrentStableDict({"b": 1, "a": 2}).to_json() == '{"a": 2, "b": 1}'

    async def test_sequence_to_dict_is_rejected(self) -> None:
        """序列类不提供内容映射：提示改用 `to_list()`，避免与根基类字段语义混淆。"""
        with pytest.raises(TypeError, match="不是映射类型"):
            ConcurrentStableList([1]).to_dict()

    async def test_sorted_by_returns_copy_and_keeps_original(self) -> None:
        """排序视图返回副本，不改动自身（插入序不变）。"""
        stable = ConcurrentStableList([3, 1, 2])

        assert stable.sorted_by(lambda item: item) == [1, 2, 3]
        assert list(stable) == [3, 1, 2]

    async def test_sorted_by_reverse(self) -> None:
        """倒序视图。"""
        assert ConcurrentStableList([1, 3, 2]).sorted_by(lambda item: item, reverse=True) == [3, 2, 1]

    async def test_chunk_splits_with_remainder(self) -> None:
        """分批：整除与余数两种形态都要有（余数被静默丢弃是常见事故）。"""
        assert list(ConcurrentStableList([1, 2, 3, 4]).chunk(2)) == [[1, 2], [3, 4]]
        assert list(ConcurrentStableList([1, 2, 3]).chunk(2)) == [[1, 2], [3]]
        assert list(ConcurrentStableList[int]([]).chunk(2)) == []

    async def test_chunk_rejects_non_positive_size(self) -> None:
        """`size < 1` 直接报错：否则 `chunk(0)` 永远凑不满、静默不产出。"""
        with pytest.raises(ValueError, match="必须 ≥ 1"):
            list(ConcurrentStableList([1]).chunk(0))

    async def test_merge_concatenates_for_insertion_order(self) -> None:
        """插入序形态的 `merge` 是**顺序拼接**（不比较元素），结果仍是同类实例。"""
        left = ConcurrentStableList([1, 3])
        merged = left.merge([2, 4])

        assert isinstance(merged, ConcurrentStableList)
        assert list(merged) == [1, 3, 2, 4]


class TestRootDisplay(UnitCase):
    """根层兜底展示与常量。"""

    async def test_root_display_uses_kind_marker(self) -> None:
        """未覆写展示的子类：输出类名 + 形态标记（恒不抛错）。"""
        item = _Bare()

        assert str(item) == "_Bare(<collection>)"
        assert repr(item) == str(item)

    async def test_default_kind_and_index_bound(self) -> None:
        """缺省形态标记为 `collection`；`index` 上界与内置序列一致。"""
        assert BaseCollection.collection_kind == "collection"
        assert BaseSorted.collection_kind == "sorted"
        assert MAX_INDEX == 9223372036854775807


class _SortedProbe(BaseSorted[int]):
    """有序探针：元素按升序保存（用于覆盖基类归并与冻结的序列分支）。"""

    collection_kind = "sorted_probe"

    def __init__(self, items: object = ()) -> None:
        self._items = sorted(cast("Iterable[int]", items))

    def to_list(self) -> list[int]:  # bare-collections:allow - 覆写基类契约（BaseSorted.to_list 声明即内置 list）
        return list(self._items)

    def __iter__(self) -> Iterator[int]:
        return iter(list(self._items))

    def _json_data(self) -> object:
        return list(self._items)

    def _freeze_clone(self) -> _SortedProbe:
        return _SortedProbe(self._items)


class _MappingProbe(BaseSorted[str]):
    """有序映射探针：`_json_data` 返回字典（覆盖冻结的映射分支）。"""

    collection_kind = "sorted_map_probe"

    def __init__(self, items: object = ()) -> None:
        self._pairs = sorted(dict(cast("Iterable[tuple[str, int]]", items)).items())

    def to_list(self) -> list[str]:  # bare-collections:allow - 覆写基类契约（BaseSorted.to_list 声明即内置 list）
        return [key for key, _ in self._pairs]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_list())

    def _json_data(self) -> object:
        return dict(self._pairs)

    def _freeze_clone(self) -> _MappingProbe:
        return _MappingProbe(self._pairs)


class TestSortedBaseBranches(UnitCase):
    """基类分支：多路归并（heapq）与冻结的序列 / 映射两条重建路径。"""

    async def test_base_merge_is_heapq_merge(self) -> None:
        """基类 `merge` 按归并语义（要求输入各自有序）：插入序子类才覆写为拼接。"""
        merged = _SortedProbe([1, 3]).merge([2, 4])

        assert isinstance(merged, _SortedProbe)
        assert merged.to_list() == [1, 2, 3, 4]

    async def test_freeze_clone_sequence_and_mapping(self) -> None:
        """冻结副本按内容重建：序列走元素列表、映射走键值对。"""
        sequence_copy = _SortedProbe([2, 1]).freeze()
        mapping_copy = _MappingProbe([("a", 1), ("b", 2)]).freeze()

        assert isinstance(sequence_copy, _SortedProbe)
        assert sequence_copy.to_list() == [1, 2]
        assert repr(sequence_copy) == str(sequence_copy)
        assert isinstance(mapping_copy, _MappingProbe)
        assert dict(cast("Any", mapping_copy._json_data())) == {"a": 1, "b": 2}  # pyright: ignore[reportPrivateUsage]
