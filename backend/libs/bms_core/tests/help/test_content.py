"""帮助内容侧端口与提供者（Kiwi 2916）。

为什么钉住：内容侧是「有锚点之后怎么拿到文章」的契约面，解析侧只认这里的端口，不认具体实现。
三处口径错了会让帮助按钮的显隐与内容脱节：
① `matched` 是**按钮显隐判据**（有文章才显示），不是「有没有锚点」——两者分开判定；
② 未命中不是错误：返回空结果（层级 / 锚点 / 文章均空、清单为空），由调用方据 `matched` 决定；
③ 提供者必须把能力域插件键、配置实现名与契约版本交给解析器，不能自己拼插件键（拼错即装配期缺实现）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.help import content as content_module
from bms_core.help.content import (
    HELP_CONTENT_PLUGIN_KEY,
    BaseHelpContentResolver,
    HelpAnchorCandidate,
    HelpArticle,
    HelpArticleSummary,
    HelpCategory,
    HelpContentQuery,
    HelpContentResult,
    HelpLevel,
    get_help_content_resolver,
)
from bms_core.help.null import NullHelpContentResolver
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2916)


def _request() -> Any:
    """构造只读装配配置的请求对象。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestValueObjects(UnitCase):
    """候选 / 文章 / 分类 / 查询 / 结果值对象。"""

    def test_candidate_carries_level_and_key(self) -> None:
        """候选带层级与锚点（全局级锚点为 None）。"""
        candidate = HelpAnchorCandidate(level=HelpLevel.GLOBAL, help_key=None)

        assert candidate.level is HelpLevel.GLOBAL
        assert candidate.help_key is None

    def test_query_defaults_optional_keys(self) -> None:
        """查询的模块 / 表单 / 动作码可缺省。"""
        query = HelpContentQuery(
            locale="zh-CN",
            candidates=ConcurrentStableFrozenList((HelpAnchorCandidate(level=HelpLevel.GLOBAL, help_key=None),)),
        )

        assert (query.module_key, query.form_key, query.action_code) == (None, None, None)
        assert len(query.candidates) == 1

    def test_result_matched_requires_article(self) -> None:
        """`matched` 只看有没有文章（有锚点无文章仍算未命中）。"""
        article = HelpArticle(article_id=1, title="标题", content="<p>正文</p>", source="tenant")

        assert HelpContentResult().matched is False
        assert HelpContentResult(level=HelpLevel.MODULE, help_key="platform:user:::").matched is False
        assert HelpContentResult(article=article).matched is True

    def test_result_defaults_empty_lists(self) -> None:
        """相关内容与分类清单缺省为空（未命中不是错误）。"""
        result = HelpContentResult()

        assert not result.related
        assert not result.categories
        assert (result.level, result.help_key, result.article) == (None, None, None)

    def test_result_carries_related_and_categories(self) -> None:
        """命中时可带同锚点其余文章摘要与分类清单。"""
        result = HelpContentResult(
            level=HelpLevel.FIELD,
            help_key="platform:user:form:name:",
            article=HelpArticle(article_id=2, title="字段帮助", content="<p>正文</p>", source="builtin"),
            related=ConcurrentStableFrozenList((HelpArticleSummary(article_id=3, title="其他", source="product"),)),
            categories=ConcurrentStableFrozenList((HelpCategory(category_id=1, name="基础", path="/基础"),)),
        )

        assert result.matched is True
        assert [item.article_id for item in result.related] == [3]
        assert [item.path for item in result.categories] == ["/基础"]


class TestResolverContract(UnitCase):
    """内容解析契约的键与版本。"""

    def test_contract_keys(self) -> None:
        """能力域键与缺省实现名固定。"""
        assert HELP_CONTENT_PLUGIN_KEY == "help_content"
        assert (BaseHelpContentResolver.key, BaseHelpContentResolver.plugin_key) == (
            "help_content",
            "help_content",
        )
        assert BaseHelpContentResolver.plugin_name == "null"
        assert BaseHelpContentResolver.contract_version

    def test_null_implementation_satisfies_contract(self) -> None:
        """缺省实现满足契约（内容表未落地时装配兜底）。"""
        assert isinstance(NullHelpContentResolver(), BaseHelpContentResolver)


class TestGetResolver(UnitCase):
    """依赖注入提供者：按配置选实现并校验契约版本。"""

    def test_passes_plugin_key_provider_and_version(self) -> None:
        """把能力域键、配置实现名与契约版本原样交给解析器。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        sentinel = NullHelpContentResolver()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(content_module, "resolve_plugin", _resolve)

        assert get_help_content_resolver(_request()) is sentinel
        assert list(calls) == [
            (HELP_CONTENT_PLUGIN_KEY, Settings().help_content.provider, BaseHelpContentResolver.contract_version)
        ]
