"""帮助解析契约（Kiwi 3297）：四个模型的默认值与「命中 / 未命中」两态。

口径（08_02）：`matched` 与 `button_visible` 恒等（锚点已登记且有文章才为真），`anchor_found`
单独表达「元数据登记了锚点」——页面内帮助入口据它显隐，二者可分离（有锚点无文章）。
"""

# pyright: reportCallIssue=false
# 理由：负向契约用例故意省略必填字段（正文 / 来源 / 按钮显隐）来断言「缺了就拒」。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.menu_form.schemas.help import (
    HelpArticleItem,
    HelpArticleSummaryItem,
    HelpCategoryItem,
    HelpContextResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3297)


class TestHelpArticleContracts(PlatformUnitCase):
    """文章与分类模型。"""

    async def test_article_requires_body_and_source(self) -> None:
        """命中文章带正文与来源（页面内帮助一次请求即可弹窗）。"""
        article = HelpArticleItem(id=1, title="标题", content="<p>正文</p>", source="builtin")

        assert article.model_dump(mode="json")["id"] == "1"
        with pytest.raises(ValidationError):
            HelpArticleItem(id=1, title="标题", source="builtin")
        with pytest.raises(ValidationError):
            HelpArticleItem(id=1, title="标题", content="正文")

    async def test_article_summary_has_no_body(self) -> None:
        """摘要模型不含正文字段（「相关内容」列表用）。"""
        assert "content" not in HelpArticleSummaryItem.model_fields

    async def test_category_carries_path(self) -> None:
        """分类摘要带自根到本节点的路径。"""
        category = HelpCategoryItem(id=1, name="分类", path="根/子")

        assert category.path == "根/子"


class TestHelpContextResponse(PlatformUnitCase):
    """解析结果模型。"""

    async def test_missed_state_defaults(self) -> None:
        """未命中形态：可空字段默认 None、集合默认空、`anchor_found` 默认 False。"""
        response = HelpContextResponse(matched=False, button_visible=False)

        assert response.level is None
        assert response.help_key is None
        assert response.article is None
        assert list(response.related) == []
        assert list(response.categories) == []
        assert response.anchor_found is False

    async def test_collections_are_not_shared(self) -> None:
        """两个实例的集合字段互不共享。"""
        first = HelpContextResponse(matched=False, button_visible=False)
        second = HelpContextResponse(matched=False, button_visible=False)

        assert first.related is not second.related
        assert first.categories is not second.categories

    async def test_anchor_found_can_differ_from_matched(self) -> None:
        """有锚点无文章：`anchor_found=True` 而 `matched=False`（入口显示、弹窗提示暂无帮助）。"""
        response = HelpContextResponse(matched=False, anchor_found=True, button_visible=False)

        assert response.anchor_found is True
        assert response.button_visible is False

    async def test_categories_hold_missed_fallback_list(self) -> None:
        """未命中时分类列表供前端打开分类面板。"""
        response = HelpContextResponse(
            matched=False,
            button_visible=False,
            categories=ConcurrentStableList([HelpCategoryItem(id=1, name="分类", path="根")]),
        )

        assert next(iter(response.categories)).name == "分类"

    async def test_button_visible_is_required(self) -> None:
        """`button_visible` 必填（旧语义字段，不设默认值）。"""
        with pytest.raises(ValidationError):
            HelpContextResponse(matched=True)
