"""检索索引占位实现（Kiwi 2964）。

为什么钉住：未接入全文检索阶段时索引端口走占位，占位行为即线上行为：
① 写入与删除是**空操作**（不连 ES，也不假装写成功之外的事情）；
② 检索固定返回单条占位命中、总数 1——前端据此仍能走通「结果列表」分支，
   不会因为占位返回空而使页面停在空态；
③ 命中 id 是固定常量，便于端到端断言链路是否打到占位实现。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.search.base import SearchDocument, SearchQuery
from bms_core.search.null import NullSearchIndex
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2964)


class TestNullSearchIndex(UnitCase):
    """占位索引：空写、固定单条命中。"""

    async def test_index_is_noop(self) -> None:
        """写入空操作（不产生索引数据）。"""
        document = SearchDocument(
            index="bms-main",
            doc_id="u1",
            fields=ConcurrentStableFrozenDict({"name": "张三"}),
        )

        assert await NullSearchIndex().index(document) is None

    async def test_delete_is_noop(self) -> None:
        """删除空操作（不存在也不报错）。"""
        assert await NullSearchIndex().delete("bms-main", "u1") is None

    async def test_search_returns_single_placeholder_hit(self) -> None:
        """检索固定返回单条占位命中且总数为 1。"""
        result = await NullSearchIndex().search(SearchQuery(index="bms-main", text="张三"))

        assert len(result.hits) == 1
        assert result.hits[0].id == "null-search-hit"
        assert result.hits[0].score == 0.0
        assert result.hits[0].highlight is None
        assert result.total == 1

    def test_null_index_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullSearchIndex().plugin_name == "null"
