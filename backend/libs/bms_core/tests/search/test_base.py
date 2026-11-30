"""检索索引契约与提供者（Kiwi 2963）。

为什么钉住：统一索引端口是全文检索阶段的唯一写读入口，契约面决定「租户隔离不可绕过」：
① 索引名 / 默认条数 / 占位命中是跨服务共用常量；
② 查询契约**不显式传租户**——租户与数据范围由实现从上下文注入，调用方不得传参绕过；
③ 文档 / 查询 / 命中 / 结果是不可变数据对象，检索只返回 id + 分数 + 高亮（详情回查库）；
④ 提供者按 `[search_index].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.search import base as search_base
from bms_core.search.base import (
    DEFAULT_SEARCH_SIZE,
    NULL_SEARCH_HIT_ID,
    SEARCH_INDEX_PREFIX,
    BaseSearchIndex,
    SearchDocument,
    SearchHit,
    SearchQuery,
    SearchResult,
    get_search_index,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2963)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestSearchConstants(UnitCase):
    """索引前缀与口径常量。"""

    def test_index_prefix_and_default_size(self) -> None:
        """索引前缀与默认条数是跨服务共用常量。"""
        assert SEARCH_INDEX_PREFIX == "bms-"
        assert DEFAULT_SEARCH_SIZE == 20
        assert NULL_SEARCH_HIT_ID == "null-search-hit"


class TestSearchContractsData(UnitCase):
    """数据契约的缺省值与不可变语义。"""

    def test_document_carries_index_and_fields(self) -> None:
        """待索引文档带索引名、业务 id 与字段映射。"""
        document = SearchDocument(
            index="bms-main",
            doc_id="u1",
            fields=ConcurrentStableFrozenDict({"name": "张三"}),
        )

        assert document.index == "bms-main"
        assert document.doc_id == "u1"
        assert dict(document.fields) == {"name": "张三"}

    def test_query_defaults_to_first_page(self) -> None:
        """检索请求缺省无过滤、偏移 0、条数 20。"""
        query = SearchQuery(index="bms-main", text="张三")

        assert query.filters is None
        assert query.offset == 0
        assert query.size == DEFAULT_SEARCH_SIZE

    def test_query_accepts_business_filters(self) -> None:
        """业务过滤条件可显式给出（租户与数据范围不在契约内传）。"""
        query = SearchQuery(
            index="bms-main",
            text="张三",
            filters=ConcurrentStableFrozenDict({"status": "active"}),
            offset=20,
            size=10,
        )

        assert query.filters is not None
        assert dict(query.filters) == {"status": "active"}
        assert query.offset == 20
        assert query.size == 10

    def test_hit_defaults_to_no_highlight(self) -> None:
        """命中项缺省无高亮（只承载 id 与分数）。"""
        hit = SearchHit(id="u1", score=1.5)

        assert hit.highlight is None

    def test_result_defaults_to_empty(self) -> None:
        """结果缺省无命中、总数 0。"""
        result = SearchResult(hits=ConcurrentStableFrozenList())

        assert not result.hits
        assert result.total == 0

    def test_documents_and_queries_are_frozen(self) -> None:
        """数据契约不可变（并发读同一对象不得被改写）。"""
        query = SearchQuery(index="bms-main", text="张三")

        with pytest.raises(FrozenInstanceError):
            query.text = "李四"  # type: ignore[misc]

    def test_query_does_not_declare_tenant_parameter(self) -> None:
        """查询契约不显式声明租户参数——租户隔离由实现强制注入。"""
        parameters = set(inspect.signature(SearchQuery).parameters)

        assert not {name for name in parameters if "tenant" in name}

    def test_hit_highlight_keeps_pairs(self) -> None:
        """高亮片段按字段对保留。"""
        hit = SearchHit(
            id="u1",
            score=0.9,
            highlight=ConcurrentStableFrozenDict({"name": "<em>张三</em>"}),
        )

        assert dict(hit.highlight or {}) == {"name": "<em>张三</em>"}


class TestSearchIndexContract(UnitCase):
    """插件端口的键、版本与抽象性。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseSearchIndex.key == "search_index"
        assert BaseSearchIndex.plugin_key == "search_index"
        assert BaseSearchIndex.plugin_name == "null"
        assert BaseSearchIndex.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化。"""
        with pytest.raises(TypeError):
            BaseSearchIndex()

    def test_search_signature_takes_query_object(self) -> None:
        """检索只收一个查询契约（参数形态固定，便于实现强制注入租户）。"""
        parameters = inspect.signature(BaseSearchIndex.search).parameters

        assert list(parameters) == ["self", "query"]


class TestSearchProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[search_index].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "index"

        self.monkeypatch.setattr(search_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"search_index": {"provider": "es"}})

        assert get_search_index(_request(settings)) == "index"
        assert list(calls) == [("search_index", "es", BaseSearchIndex.contract_version)]


class TestSearchResultOrdering(UnitCase):
    """结果顺序与总量。"""

    def test_result_keeps_hit_order_and_total(self) -> None:
        """命中按实现给出的顺序保留（分页与排序归实现）。"""
        result = SearchResult(
            hits=ConcurrentStableFrozenList((SearchHit(id="u1", score=0.9), SearchHit(id="u2", score=0.5))),
            total=2,
        )

        assert [hit.id for hit in result.hits] == ["u1", "u2"]
        assert result.total == 2
