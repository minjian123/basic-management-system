"""帮助统计契约（Kiwi 3129）：汇总头、两类明细行与统计视图。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.help.schemas.statistics import (
    HelpStatisticArticleItem,
    HelpStatisticCategoryItem,
    HelpStatistics,
    HelpStatisticSummary,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3129)


class TestStatisticSummary(PlatformUnitCase):
    """统计汇总头（全量口径）。"""

    async def test_rates_optional(self) -> None:
        """无反馈 / 无阅读时比率为空（前端显示「—」，不是 0）。"""
        summary = HelpStatisticSummary(
            article_count=0,
            published_count=0,
            draft_count=0,
            offline_count=0,
            total_views=0,
            feedback_count=0,
            helpful_count=0,
            unhelpful_count=0,
        )

        assert summary.helpful_rate is None
        assert summary.feedback_rate is None

    async def test_rates_carry_values(self) -> None:
        """有数据时比率按传入值保真。"""
        summary = HelpStatisticSummary(
            article_count=2,
            published_count=1,
            draft_count=1,
            offline_count=0,
            total_views=10,
            feedback_count=4,
            helpful_count=3,
            unhelpful_count=1,
            helpful_rate=0.75,
            feedback_rate=0.4,
        )

        assert summary.helpful_rate == 0.75
        assert summary.feedback_rate == 0.4

    async def test_counts_reject_negative(self) -> None:
        """计数列不接受负数。"""
        with pytest.raises(ValidationError):
            HelpStatisticSummary(
                article_count=-1,
                published_count=0,
                draft_count=0,
                offline_count=0,
                total_views=0,
                feedback_count=0,
                helpful_count=0,
                unhelpful_count=0,
            )


class TestStatisticItems(PlatformUnitCase):
    """按文章 / 按分类的明细行。"""

    async def test_article_item_defaults(self) -> None:
        """分类路径可空、比率为空。"""
        item = HelpStatisticArticleItem(
            article_id=1,
            title="标题",
            category_id=2,
            status="published",
            view_count=0,
            feedback_count=0,
            helpful_count=0,
            unhelpful_count=0,
        )

        assert item.category_path == ""
        assert item.helpful_rate is None
        assert item.feedback_rate is None

    async def test_category_item_fields(self) -> None:
        """分类明细给名称 / 路径 / 四项计数与两个比率。"""
        item = HelpStatisticCategoryItem(
            category_id=2,
            name="指南",
            path="指南",
            article_count=2,
            published_count=1,
            view_count=5,
            feedback_count=1,
            helpful_count=1,
            unhelpful_count=0,
            helpful_rate=1.0,
            feedback_rate=0.2,
        )

        assert item.name == "指南"
        assert item.helpful_rate == 1.0

    async def test_category_item_requires_name(self) -> None:
        """分类名必填。"""
        with pytest.raises(ValidationError):
            HelpStatisticCategoryItem(
                category_id=2,
                article_count=0,
                published_count=0,
                view_count=0,
                feedback_count=0,
                helpful_count=0,
                unhelpful_count=0,
            )


class TestStatisticsView(PlatformUnitCase):
    """统计视图（分组维度决定哪个明细清单非空）。"""

    async def test_article_grouping_leaves_categories_empty(self) -> None:
        """按文章分组时分类明细为空清单。"""
        view = HelpStatistics(
            group_by="article",
            summary=_summary(),
            articles=ConcurrentStableList((_article_item(),)),
            total=1,
            page=1,
            size=20,
        )

        assert not view.categories
        assert view.total == 1

    async def test_category_grouping_leaves_articles_empty(self) -> None:
        """按分类分组时文章明细为空清单。"""
        view = HelpStatistics(
            group_by="category",
            summary=_summary(),
            categories=ConcurrentStableList((_category_item(),)),
            total=1,
            page=1,
            size=20,
        )

        assert not view.articles

    async def test_group_by_required(self) -> None:
        """分组维度必填。"""
        with pytest.raises(ValidationError):
            HelpStatistics(summary=_summary(), total=0, page=1, size=20)


def _summary() -> HelpStatisticSummary:
    """造一个汇总头。

    Returns:
        HelpStatisticSummary: 汇总头。
    """
    return HelpStatisticSummary(
        article_count=0,
        published_count=0,
        draft_count=0,
        offline_count=0,
        total_views=0,
        feedback_count=0,
        helpful_count=0,
        unhelpful_count=0,
    )


def _article_item() -> HelpStatisticArticleItem:
    """造一条文章明细。

    Returns:
        HelpStatisticArticleItem: 文章明细行。
    """
    return HelpStatisticArticleItem(
        article_id=1,
        title="标题",
        category_id=2,
        status="published",
        view_count=0,
        feedback_count=0,
        helpful_count=0,
        unhelpful_count=0,
    )


def _category_item() -> HelpStatisticCategoryItem:
    """造一条分类明细。

    Returns:
        HelpStatisticCategoryItem: 分类明细行。
    """
    return HelpStatisticCategoryItem(
        category_id=2,
        name="指南",
        article_count=0,
        published_count=0,
        view_count=0,
        feedback_count=0,
        helpful_count=0,
        unhelpful_count=0,
    )
