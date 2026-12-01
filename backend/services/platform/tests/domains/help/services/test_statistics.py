"""帮助统计服务（Kiwi 3137）：分组维度校验、汇总头、按文章 / 分类明细与分页。"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ParamError
from bms_core.help.values import ARTICLE_STATUS_DRAFT
from bms_platform.domains.help.constants import MAX_STAT_PAGE_SIZE
from bms_platform.domains.help.services.statistics import HelpStatisticsService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3137)


class TestValidation(PlatformTenantDbCase):
    """入参校验（分组维度 / 分页上限）。"""

    def service(self) -> HelpStatisticsService:
        """构造统计服务。

        Returns:
            HelpStatisticsService: 服务实例。
        """
        return HelpStatisticsService(session=self.session)

    async def test_rejects_unknown_group_by(self) -> None:
        """分组维度不在值域内即 10001。"""
        with pytest.raises(ParamError):
            await self.service().load(group_by="menu", category_id=None, keyword=None, page=1, size=10)

    async def test_rejects_oversized_page(self) -> None:
        """每页条数超出上限即 10001。"""
        with pytest.raises(ParamError):
            await self.service().load(
                group_by="article", category_id=None, keyword=None, page=1, size=MAX_STAT_PAGE_SIZE + 1
            )


class TestArticleGrouping(PlatformTenantDbCase):
    """按文章分组：明细筛选、固定序、分页与汇总头。"""

    def service(self) -> HelpStatisticsService:
        """构造统计服务。

        Returns:
            HelpStatisticsService: 服务实例。
        """
        return HelpStatisticsService(session=self.session)

    async def test_detail_scoped_by_category_and_ordered_by_views(self) -> None:
        """明细按分类筛选并阅读量倒序；计数与比率按行内数据派生。"""
        category = await self.create_help_category(suffix="cat")
        low = await self.create_help_article(
            category_id=int(category.id), suffix="low", view_count=1, helpful_count=1, unhelpful_count=1
        )
        high = await self.create_help_article(
            category_id=int(category.id), suffix="high", view_count=7, helpful_count=2, unhelpful_count=0
        )
        draft = await self.create_help_article(
            category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT
        )

        view = await self.service().load(
            group_by="article", category_id=int(category.id), keyword=None, page=1, size=10
        )

        rows = {item.article_id: item for item in view.articles}
        assert set(rows) == {int(low.id), int(high.id), int(draft.id)}
        assert [item.article_id for item in view.articles] == [int(high.id), int(low.id), int(draft.id)]
        assert view.total == 3
        assert not view.categories
        assert rows[int(high.id)].helpful_rate == 1.0
        assert rows[int(high.id)].feedback_rate == round(2 / 7, 4)
        assert rows[int(low.id)].category_path == category.name
        assert rows[int(low.id)].feedback_count == 2
        assert rows[int(draft.id)].status == ARTICLE_STATUS_DRAFT

    async def test_rates_are_none_without_feedback_or_views(self) -> None:
        """无反馈时帮助率为空、无阅读时反馈率为空（不是 0）。"""
        category = await self.create_help_category(suffix="quiet")
        article = await self.create_help_article(category_id=int(category.id), view_count=0)

        view = await self.service().load(
            group_by="article", category_id=int(category.id), keyword=None, page=1, size=10
        )

        row = next(item for item in view.articles if item.article_id == int(article.id))
        assert row.helpful_rate is None
        assert row.feedback_rate is None

    async def test_keyword_filter_and_pagination(self) -> None:
        """关键字筛选命中单篇；分页切片与总数一致。"""
        category = await self.create_help_category(suffix="pager")
        await self.create_help_article(
            category_id=int(category.id), suffix="one", view_count=3, title=self.ns.code("one")
        )
        await self.create_help_article(
            category_id=int(category.id), suffix="two", view_count=2, title=self.ns.code("two")
        )
        await self.create_help_article(
            category_id=int(category.id), suffix="three", view_count=1, title=self.ns.code("three")
        )

        filtered = await self.service().load(
            group_by="article", category_id=int(category.id), keyword=self.ns.code("one"), page=1, size=10
        )
        second_page = await self.service().load(
            group_by="article", category_id=int(category.id), keyword=None, page=2, size=2
        )

        assert filtered.total == 1
        assert len(second_page.articles) == 1
        assert second_page.total == 3
        assert second_page.page == 2
        assert second_page.size == 2

    async def test_summary_is_whole_table_and_consistent(self) -> None:
        """汇总头是全量口径（不受明细分页与筛选影响），且各计数彼此自洽。"""
        category = await self.create_help_category(suffix="sum")
        await self.create_help_article(
            category_id=int(category.id), suffix="pub", view_count=4, helpful_count=3, unhelpful_count=1
        )
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        narrow = await self.service().load(
            group_by="article", category_id=int(category.id), keyword=category.name, page=1, size=1
        )

        summary = narrow.summary
        assert summary.article_count >= 2
        assert summary.published_count + summary.draft_count + summary.offline_count == summary.article_count
        assert summary.feedback_count == summary.helpful_count + summary.unhelpful_count
        assert (summary.helpful_rate is None) == (summary.feedback_count == 0)
        assert (summary.feedback_rate is None) == (summary.total_views == 0)


class TestCategoryGrouping(PlatformTenantDbCase):
    """按分类分组：明细按阅读量倒序、名称与路径回填、分页。"""

    def service(self) -> HelpStatisticsService:
        """构造统计服务。

        Returns:
            HelpStatisticsService: 服务实例。
        """
        return HelpStatisticsService(session=self.session)

    async def test_category_rows_carry_names_counts_and_order(self) -> None:
        """分类明细带名称与路径，按阅读量倒序（同量按主键升序），文章明细为空。"""
        root = await self.create_help_category(suffix="root")
        quiet = await self.create_help_category(suffix="quiet", parent_id=int(root.id))
        busy = await self.create_help_category(suffix="busy", parent_id=int(root.id))
        await self.create_help_article(category_id=int(quiet.id), suffix="q", view_count=1)
        await self.create_help_article(category_id=int(busy.id), suffix="b1", view_count=5)
        await self.create_help_article(category_id=int(busy.id), suffix="b2", status=ARTICLE_STATUS_DRAFT)

        view = await self.service().load(group_by="category", category_id=None, keyword=None, page=1, size=200)

        rows = {item.category_id: item for item in view.categories}
        assert not view.articles
        assert rows[int(busy.id)].name == busy.name
        assert rows[int(busy.id)].path == f"{root.name}/{busy.name}"
        assert rows[int(busy.id)].article_count == 2
        assert rows[int(busy.id)].published_count == 1
        assert rows[int(busy.id)].view_count == 5
        views = [item.view_count for item in view.categories]
        assert views == sorted(views, reverse=True)

    async def test_category_pagination(self) -> None:
        """分类明细分页：总数与切片一致。"""
        category = await self.create_help_category(suffix="paged")
        await self.create_help_article(category_id=int(category.id), view_count=2)

        first = await self.service().load(group_by="category", category_id=None, keyword=None, page=1, size=1)
        second = await self.service().load(group_by="category", category_id=None, keyword=None, page=2, size=1)

        assert first.total >= 1
        assert len(first.categories) == 1
        assert [item.category_id for item in first.categories] != [item.category_id for item in second.categories]
