"""字典占位实现（Kiwi 2771）：固定两条条目、版本一致返空、原样翻译与空缓存。

为什么钉住：占位实现是未接入真实数据源时的默认提供者，它同时承担「前端契约联调」与
「级联 / 过滤 / 截断 / 版本比对」的语义示范——这里若把 `items=None` 与 `()` 混同，
前端在占位期就会写成「永远重新拉取」或「永远空」的错逻辑。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.dict.base import NULL_DICT_VERSION, DictBatchQuery, DictQuery, DictTranslateQuery
from bms_core.dict.null import NullDictCacheRegion, NullDictSource, NullDictTranslator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2771)


class TestNullSource(UnitCase):
    """占位取数：固定两条、版本一致返空、四类过滤与截断。"""

    async def test_returns_two_placeholder_items(self) -> None:
        """非版本一致时返回两条固定条目（顶层 + 子级）。"""
        result = await NullDictSource().by_type(DictQuery(data_source_key="role"))

        assert result.version == NULL_DICT_VERSION
        assert result.items is not None
        assert [(item.id, item.value, item.parent_id) for item in result.items] == [
            (1, "role-1", None),
            (2, "role-2", 1),
        ]
        assert result.has_more is False
        assert result.total == 2

    async def test_same_version_returns_none_items(self) -> None:
        """客户端版本一致时 `items=None`（省流量）。"""
        result = await NullDictSource().by_type(DictQuery(data_source_key="role", version=NULL_DICT_VERSION))

        assert result.items is None
        assert result.total == 0

    async def test_filters_by_ids_keyword_and_parent(self) -> None:
        """按条目 id 子集 / 关键字 / 上级条目 ID 过滤（0 表示顶层）。"""
        source = NullDictSource()

        by_ids = await source.by_type(DictQuery(data_source_key="role", ids=ConcurrentStableList((2,))))
        assert [item.id for item in by_ids.items or ()] == [2]

        by_label = await source.by_type(DictQuery(data_source_key="role", keyword="role-2"))
        assert [item.id for item in by_label.items or ()] == [2]

        by_value = await source.by_type(DictQuery(data_source_key="role", keyword="占位role1"))
        assert [item.id for item in by_value.items or ()] == [1]

        top = await source.by_type(DictQuery(data_source_key="role", parent_id=0))
        assert [item.id for item in top.items or ()] == [1]

        children = await source.by_type(DictQuery(data_source_key="role", parent_id=1))
        assert [item.id for item in children.items or ()] == [2]

    async def test_limit_truncates_and_flags_more(self) -> None:
        """超过上限即截断并置 `has_more`，总数仍为命中数。"""
        result = await NullDictSource().by_type(DictQuery(data_source_key="role", limit=1))

        assert [item.id for item in result.items or ()] == [1]
        assert (result.has_more, result.total) == (True, 2)

    async def test_batch_returns_none_per_type_on_same_version(self) -> None:
        """批量版本一致时各类型均为 `None`；否则逐类型返回两条。"""
        source = NullDictSource()

        same = await source.batch(
            DictBatchQuery(types=ConcurrentStableList(("role", "dept")), version=NULL_DICT_VERSION)
        )
        assert dict(same.items) == {"role": None, "dept": None}

        fresh = await source.batch(DictBatchQuery(types=ConcurrentStableList(("role", "dept"))))
        assert fresh.version == NULL_DICT_VERSION
        for key in ("role", "dept"):
            result = fresh.items[key]
            assert result is not None
            assert result.total == 2


class TestNullTranslator(UnitCase):
    """占位翻译：按 id 生成固定标签。"""

    async def test_translate_builds_placeholder_labels(self) -> None:
        """条目 id → `占位{类型}:{id}`。"""
        translated = await NullDictTranslator().translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )

        assert dict(translated) == {1: "占位role:1", 2: "占位role:2"}


class TestNullCacheRegion(UnitCase):
    """占位缓存域：恒未命中、空写、版本恒 0。"""

    async def test_reads_miss_and_writes_are_dropped(self) -> None:
        """写与删不生效；类型读与子集读都未命中。"""
        region = NullDictCacheRegion()

        await region.aset_type(None, "zh-CN", "role", {"items": []}, 30)
        await region.aset_id_subset(None, "zh-CN", "role", {"1": "甲"})  # pyright: ignore[reportArgumentType]

        assert await region.aget_type(None, "zh-CN", "role") is None
        assert dict(await region.aid_subset(None, "zh-CN", "role", ConcurrentStableList((1,)))) == {}
        assert region.get("any") is None
        assert region.delete("any") is False
        assert region.get_global_version() == 0
        assert region.domain == "dict"
