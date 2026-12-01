"""帮助维护仓储（Kiwi 3131）：分类读写、文章列表与筛选、计数聚合、反馈、统计与包列表。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.help.values import (
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_ACTION,
)
from bms_core.models.platform.help import SysHelpArticle, SysHelpCategory
from bms_platform.domains.help.repositories.maintenance import (
    HelpArticleFilters,
    HelpArticleMaintenanceRepository,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3131)


class TestCategories(PlatformTenantDbCase):
    """分类读写与统计。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_create_get_and_find_category(self) -> None:
        """新建后可按键取回；同级同名可探测到，排除自身后探测不到。"""
        name = self.ns.code("dup")
        created = await self.repo().create_category(name=name, parent_id=0, sort=3, status="enabled")
        await self.session.commit()

        loaded = await self.repo().get_category(int(created.id))
        assert loaded is not None
        assert int(loaded.id) == int(created.id)
        assert await self.repo().find_category(parent_id=0, name=name) is not None
        assert await self.repo().find_category(parent_id=0, name=name, exclude_id=int(created.id)) is None
        assert await self.repo().get_category(9_000_000_000_000_000_001) is None

    async def test_save_category_persists_changes(self) -> None:
        """保存分类改动落库生效。"""
        row = await self.create_help_category(suffix="cat")

        row.sort = 42
        await self.repo().save_category(row)
        await self.session.commit()
        reloaded = await self.session.get(SysHelpCategory, int(row.id), populate_existing=True)

        assert reloaded is not None
        assert int(reloaded.sort) == 42

    async def test_count_articles_by_category_buckets_statuses(self) -> None:
        """按分类分桶统计总数与三种状态计数（软删不计）。"""
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(category_id=int(category.id), suffix="pub", status=ARTICLE_STATUS_PUBLISHED)
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)
        await self.create_help_article(category_id=int(category.id), suffix="off", status=ARTICLE_STATUS_OFFLINE)
        gone = await self.create_help_article(category_id=int(category.id), suffix="gone")
        gone.soft_delete()
        await self.session.commit()

        counts = await self.repo().count_articles_by_category()

        bucket = counts[int(category.id)]
        assert bucket["total"] == 3
        assert bucket["published"] == 1
        assert bucket["draft"] == 1
        assert bucket["offline"] == 1

    async def test_list_articles_in_categories(self) -> None:
        """空清单直接返回空；给定分类只取该分类下未软删文章。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        other = await self.create_help_category(suffix="other")
        await self.create_help_article(category_id=int(other.id), suffix="other-art")

        assert not await self.repo().list_articles_in_categories(ConcurrentStableList())
        rows = await self.repo().list_articles_in_categories(ConcurrentStableList((int(category.id),)))

        assert [int(item.id) for item in rows] == [int(article.id)]

    async def test_soft_delete_categories(self) -> None:
        """软删分类后不再出现在分类清单里。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))

        await self.repo().soft_delete_categories(ConcurrentStableList((root, child)))
        await self.session.commit()

        remaining = {int(item.id) for item in await self.repo().list_categories()}
        assert int(root.id) not in remaining
        assert int(child.id) not in remaining


class TestArticleList(PlatformTenantDbCase):
    """管理面文章列表与筛选（断言一律限定到本用例分类）。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_filters_by_category_status_source_and_keyword(self) -> None:
        """四类筛选逐一命中：分类 / 状态 / 来源 / 标题关键字。"""
        category = await self.create_help_category(suffix="cat")
        published = await self.create_help_article(
            category_id=int(category.id), suffix="pub", status=ARTICLE_STATUS_PUBLISHED, title=self.ns.code("pub-title")
        )
        draft = await self.create_help_article(
            category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT, title=self.ns.code("draft-title")
        )
        product = await self.create_help_article(
            category_id=int(category.id), suffix="prod", source="product", title=self.ns.code("prod-title")
        )

        by_category, total = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id)), offset=0, limit=50
        )
        by_status, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id), status=ARTICLE_STATUS_DRAFT), offset=0, limit=50
        )
        by_source, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id), source="product"), offset=0, limit=50
        )
        by_keyword, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id), keyword=self.ns.code("pub-title")), offset=0, limit=50
        )

        assert total == 3
        assert {int(item.id) for item in by_category} == {int(published.id), int(draft.id), int(product.id)}
        assert [int(item.id) for item in by_status] == [int(draft.id)]
        assert [int(item.id) for item in by_source] == [int(product.id)]
        assert [int(item.id) for item in by_keyword] == [int(published.id)]

    async def test_keyword_wildcards_are_escaped(self) -> None:
        """关键字里的通配符被转义（`%` 与 `_` 不当作任意匹配）。"""
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(category_id=int(category.id), suffix="pct", title=f"{self.ns.prefix}-100%done")

        hit, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id), keyword="100%"), offset=0, limit=50
        )
        miss, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id), keyword="100_done"), offset=0, limit=50
        )

        assert len(hit) == 1
        assert not miss

    async def test_pagination_and_order(self) -> None:
        """固定序（更新时间倒序 → 主键倒序）下分页不重不漏：同刻落库按主键倒序。"""
        category = await self.create_help_category(suffix="cat")
        older = await self.create_help_article(category_id=int(category.id), suffix="older", title=self.ns.code("a"))
        newer = await self.create_help_article(category_id=int(category.id), suffix="newer", title=self.ns.code("b"))

        first_page, total = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id)), offset=0, limit=1
        )
        second_page, _ = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id)), offset=1, limit=1
        )

        assert total == 2
        assert [int(item.id) for item in first_page] == [int(newer.id)]
        assert [int(item.id) for item in second_page] == [int(older.id)]

    async def test_list_without_any_filter(self) -> None:
        """不给任何筛选时也能列表（三个筛选分支全走「未提供」）。"""
        category = await self.create_help_category(suffix="cat")
        created = await self.create_help_article(category_id=int(category.id))

        rows, total = await self.repo().list_articles(HelpArticleFilters(), offset=0, limit=200)

        assert int(created.id) in {int(item.id) for item in rows}
        assert total >= 1

    async def test_soft_deleted_article_not_listed(self) -> None:
        """软删文章不再出现在列表里。"""
        category = await self.create_help_category(suffix="cat")
        row = await self.create_help_article(category_id=int(category.id))

        await self.repo().soft_delete_article(row)
        await self.session.commit()
        rows, total = await self.repo().list_articles(
            HelpArticleFilters(category_id=int(category.id)), offset=0, limit=50
        )

        assert total == 0
        assert not rows
        assert await self.repo().get_article(int(row.id)) is None


class TestArticleWrite(PlatformTenantDbCase):
    """文章创建、保存、目标占用判定。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_create_article_without_publish(self) -> None:
        """草稿不写发布时间；发布时写。"""
        category = await self.create_help_category(suffix="cat")

        draft = await self.repo().create_article(
            category_id=int(category.id),
            title="草稿",
            content="<p>正文</p>",
            status=ARTICLE_STATUS_DRAFT,
            is_top=False,
            author_id=None,
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
            publish_now=False,
        )
        published = await self.repo().create_article(
            category_id=int(category.id),
            title="发布",
            content="<p>正文</p>",
            status=ARTICLE_STATUS_PUBLISHED,
            is_top=False,
            author_id=None,
            generated_by="manual",
            ai_model=None,
            reviewed_by=None,
            publish_now=True,
        )
        await self.session.commit()

        assert draft.publish_at is None
        assert str(draft.source) == "tenant"
        assert published.publish_at is not None

    async def test_save_article_persists(self) -> None:
        """保存文章改动落库生效。"""
        category = await self.create_help_category(suffix="cat")
        row = await self.create_help_article(category_id=int(category.id))

        row.title = "改过的标题"
        await self.repo().save_article(row)
        await self.session.commit()
        reloaded = await self.session.get(SysHelpArticle, int(row.id), populate_existing=True)

        assert reloaded is not None
        assert str(reloaded.title) == "改过的标题"

    async def test_soft_delete_article_cascades_children(self) -> None:
        """软删文章连带软删多语言与目标行。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}del"
        row = await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
            locales=ConcurrentStableFrozenList((("zh-CN", "标题", "<p>正文</p>"),)),
        )

        await self.repo().soft_delete_article(row)
        await self.session.commit()

        assert not await self.repo().content.load_article_targets(ConcurrentStableList((int(row.id),)))
        assert not await self.repo().content.load_article_i18n(ConcurrentStableList((int(row.id),)))

    async def test_count_published_tenant_on_target(self) -> None:
        """同目标已发布租户文章计数：排除指定文章、只算租户自建。"""
        category = await self.create_help_category(suffix="cat")
        key = f"platform::::{self.ns.prefix}occ"
        first = await self.create_help_article(
            category_id=int(category.id),
            suffix="first",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        second = await self.create_help_article(
            category_id=int(category.id),
            suffix="second",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        await self.create_help_article(
            category_id=int(category.id),
            suffix="product",
            source="product",
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )
        await self.create_help_article(
            category_id=int(category.id),
            suffix="draft",
            status=ARTICLE_STATUS_DRAFT,
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_ACTION, key),)),
        )

        all_published = await self.repo().count_published_tenant_on_target(
            target_type=TARGET_TYPE_ACTION, target_key=key, exclude_article_id=0
        )
        others = await self.repo().count_published_tenant_on_target(
            target_type=TARGET_TYPE_ACTION, target_key=key, exclude_article_id=int(first.id)
        )

        assert all_published == 2
        assert others == 1
        assert int(second.id) != int(first.id)


class TestReaderSide(PlatformTenantDbCase):
    """读者面取数：已发布清单、启用分类与已发布计数。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_list_published_orders_top_first(self) -> None:
        """置顶优先，其次按发布时间倒序；分类范围为空清单即返回空。"""
        category = await self.create_help_category(suffix="cat")
        normal = await self.create_help_article(
            category_id=int(category.id), suffix="normal", publish_at=datetime(2026, 5, 1)
        )
        top = await self.create_help_article(category_id=int(category.id), suffix="top", is_top=True)
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        rows, total = await self.repo().list_published(category_ids=None, offset=0, limit=50)
        empty, empty_total = await self.repo().list_published(category_ids=ConcurrentStableList(), offset=0, limit=50)
        scoped, scoped_total = await self.repo().list_published(
            category_ids=ConcurrentStableList((int(category.id),)), offset=0, limit=50
        )

        ids = [int(item.id) for item in scoped]
        assert int(top.id) in ids
        assert int(normal.id) in ids
        assert ids[0] == int(top.id)
        assert scoped_total == 2
        assert total >= 2
        assert not empty
        assert empty_total == 0
        assert all(item.id is not None for item in rows)

    async def test_list_published_requires_enabled_category(self) -> None:
        """分类停用后其文章不出现在读者面清单。"""
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(category_id=int(category.id))
        category.status = "disabled"
        await self.session.commit()

        rows, total = await self.repo().list_published(
            category_ids=ConcurrentStableList((int(category.id),)), offset=0, limit=50
        )

        assert not rows
        assert total == 0

    async def test_enabled_categories_and_published_counts(self) -> None:
        """启用分类按排序返回；已发布计数只算未软删已发布文章。"""
        first = await self.create_help_category(suffix="a", sort=1)
        second = await self.create_help_category(suffix="b", sort=2)
        disabled = await self.create_help_category(suffix="c", sort=0, status="disabled")
        await self.create_help_article(category_id=int(first.id))
        await self.create_help_article(category_id=int(first.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        rows = await self.repo().list_enabled_categories()
        counts = await self.repo().count_published_by_category()

        ids = [int(item.id) for item in rows]
        assert int(first.id) in ids
        assert int(second.id) in ids
        assert int(disabled.id) not in ids
        assert counts[int(first.id)] == 1

    async def test_get_published_article_excludes_unpublished(self) -> None:
        """读者面只认已发布文章。"""
        category = await self.create_help_category(suffix="cat")
        published = await self.create_help_article(category_id=int(category.id))
        draft = await self.create_help_article(
            category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT
        )

        assert await self.repo().get_published_article(int(published.id)) is not None
        assert await self.repo().get_published_article(int(draft.id)) is None


class TestFeedbackAndCounters(PlatformTenantDbCase):
    """反馈读写与计数自增。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_upsert_feedback_creates_then_updates(self) -> None:
        """首次写入返回 `previous=None`，改投返回原值并覆盖评论。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        created, previous = await self.repo().upsert_feedback(
            article_id=int(article.id), user_id=self.user_id(), feedback="helpful", comment=None
        )
        await self.session.commit()
        updated, before = await self.repo().upsert_feedback(
            article_id=int(article.id), user_id=self.user_id(), feedback="unhelpful", comment="没用"
        )
        await self.session.commit()

        assert previous is None
        assert before == "helpful"
        assert str(updated.feedback) == "unhelpful"
        assert updated.comment == "没用"
        assert int(updated.id) == int(created.id)
        got = await self.repo().get_feedback(article_id=int(article.id), user_id=self.user_id())
        assert got is not None
        assert str(got.feedback) == "unhelpful"

    async def test_get_feedback_absent_returns_none(self) -> None:
        """未投票返回 None。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        assert await self.repo().get_feedback(article_id=int(article.id), user_id=self.user_id()) is None

    async def test_bump_counters_accumulates(self) -> None:
        """三类计数按增量累加；全零调用不落库也不报错。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        await self.repo().bump_counters(int(article.id), view=2, helpful=1, unhelpful=0)
        await self.repo().bump_counters(int(article.id), helpful=-1, unhelpful=3)
        await self.repo().bump_counters(int(article.id))
        await self.session.commit()
        reloaded = await self.session.get(SysHelpArticle, int(article.id), populate_existing=True)

        assert reloaded is not None
        assert int(reloaded.view_count) == 2
        assert int(reloaded.helpful_count) == 0
        assert int(reloaded.unhelpful_count) == 3


class TestStatisticsQueries(PlatformTenantDbCase):
    """统计三类聚合与包列表。"""

    def repo(self) -> HelpArticleMaintenanceRepository:
        """取仓储实例。

        Returns:
            HelpArticleMaintenanceRepository: 仓储。
        """
        return HelpArticleMaintenanceRepository(self.session)

    async def test_article_stats_filters_and_order(self) -> None:
        """文章统计按阅读量倒序；分类与关键字筛选生效；总数与分页一致。"""
        category = await self.create_help_category(suffix="cat")
        low = await self.create_help_article(
            category_id=int(category.id), suffix="low", view_count=1, title=self.ns.code("low")
        )
        high = await self.create_help_article(
            category_id=int(category.id), suffix="high", view_count=9, title=self.ns.code("high")
        )

        rows, total = await self.repo().article_stats(
            HelpArticleFilters(category_id=int(category.id)), offset=0, limit=10
        )
        filtered, filtered_total = await self.repo().article_stats(
            HelpArticleFilters(category_id=int(category.id), keyword=self.ns.code("low")), offset=0, limit=10
        )

        assert total == 2
        assert [item.article_id for item in rows] == [int(high.id), int(low.id)]
        assert rows[0].view_count == 9
        assert [item.article_id for item in filtered] == [int(low.id)]
        assert filtered_total == 1

    async def test_category_and_status_aggregates(self) -> None:
        """分类聚合给四类计数；状态汇总按状态分桶。"""
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(
            category_id=int(category.id),
            suffix="pub",
            status=ARTICLE_STATUS_PUBLISHED,
            view_count=4,
            helpful_count=2,
            unhelpful_count=1,
        )
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        by_category = {item.category_id: item for item in await self.repo().category_stats()}
        by_status = {item.status: item for item in await self.repo().status_summary()}

        bucket = by_category[int(category.id)]
        assert bucket.article_count == 2
        assert bucket.published_count == 1
        assert bucket.view_count == 4
        assert bucket.helpful_count == 2
        assert int(by_status[ARTICLE_STATUS_DRAFT].article_count) >= 1
        assert int(by_status[ARTICLE_STATUS_PUBLISHED].view_count) >= 4

    async def test_list_packages_filters_and_order(self) -> None:
        """包登记列表按装载时间倒序；产品键与状态筛选生效。"""
        older = await self.create_help_package(suffix="pkg", version="1.0.0", status="loaded")
        newer = await self.create_help_package(suffix="pkg", version="2.0.0", status="unloaded")
        newer.loaded_at = datetime(2026, 9, 1)
        older.loaded_at = datetime(2026, 1, 1)
        await self.session.commit()

        scoped, total = await self.repo().list_packages(
            product_key=self.ns.code("pkg"), status=None, offset=0, limit=10
        )
        only_unloaded, only_total = await self.repo().list_packages(
            product_key=self.ns.code("pkg"), status="unloaded", offset=0, limit=10
        )

        assert total == 2
        assert [int(item.id) for item in scoped] == [int(newer.id), int(older.id)]
        assert [int(item.id) for item in only_unloaded] == [int(newer.id)]
        assert only_total == 1

    async def test_list_packages_all_products(self) -> None:
        """不传筛选时返回全部产品的包登记（用包含性断言，不依赖全表条数）。"""
        created = await self.create_help_package(suffix="pkg")

        rows, total = await self.repo().list_packages(product_key=None, status=None, offset=0, limit=1000)

        assert int(created.id) in {int(item.id) for item in rows}
        assert total >= 1
