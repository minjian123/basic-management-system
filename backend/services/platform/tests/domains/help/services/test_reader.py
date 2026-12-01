"""帮助读者面服务（Kiwi 3133）：分类树、文章列表与详情、阅读计数去重、反馈改投。"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import HelpArticleNotFoundError, HelpFeedbackInvalidError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.help.values import (
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    TARGET_TYPE_GLOBAL,
)
from bms_core.models.platform.help import SysHelpArticle
from bms_platform.domains.help.schemas.feedback import HelpFeedbackRequest
from bms_platform.domains.help.services.reader import HelpReaderService, summary_of
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3133)

_MISSING_ID = 9_000_000_000_000_000_001


class BrokenCacheRegion(MemoryCacheRegion):
    """读写一律失败的缓存实现（验降级：按次计数并告警，不阻断页面）。"""

    async def aget(self, key: str) -> Any:
        """读取恒失败。

        Args:
            key: 缓存键。

        Raises:
            OSError: 恒抛（模拟缓存不可用）。
        """
        del key
        raise OSError("缓存不可用")

    async def aset(self, key: str, value: Any, ttl: int | None = None) -> None:
        """写入恒失败。

        Args:
            key: 缓存键。
            value: 值。
            ttl: 有效期。

        Raises:
            OSError: 恒抛（模拟缓存不可用）。
        """
        del key, value, ttl
        raise OSError("缓存不可用")


class _ReaderCase(PlatformTenantDbCase):
    """读者面用例共用装配（服务实例按用例参数现建）。"""

    def service(
        self,
        *,
        locale: str = "zh-CN",
        default_locale: str = "zh-CN",
        cache: MemoryCacheRegion | None = None,
    ) -> HelpReaderService:
        """构造读者面服务。

        Args:
            locale: 请求语言。
            default_locale: 租户默认语言。
            cache: 缓存 Region（None 取进程内实现）。

        Returns:
            HelpReaderService: 服务实例。
        """
        return HelpReaderService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            cache=cache or MemoryCacheRegion(),
            locale=locale,
            default_locale=default_locale,
        )


class TestCategoryTree(_ReaderCase):
    """读者面分类树。"""

    async def test_tree_counts_published_only(self) -> None:
        """树只统计已发布文章，子树计数含子孙；停用分类不出现。"""
        root = await self.create_help_category(suffix="root", sort=1)
        child = await self.create_help_category(suffix="child", sort=1, parent_id=int(root.id))
        hidden = await self.create_help_category(suffix="hidden", sort=0, status="disabled")
        await self.create_help_article(category_id=int(root.id), suffix="root-art")
        await self.create_help_article(category_id=int(child.id), suffix="child-art")
        await self.create_help_article(category_id=int(child.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)
        await self.create_help_article(category_id=int(hidden.id), suffix="hidden-art")

        tree = await self.service().list_categories()

        nodes = {str(node.name): node for node in tree.items}
        assert root.name in nodes
        assert hidden.name not in nodes
        root_node = nodes[root.name]
        assert root_node.published_count == 1
        assert root_node.subtree_published_count == 2
        assert [child_node.name for child_node in root_node.children] == [child.name]


class TestArticleList(_ReaderCase):
    """读者面文章列表。"""

    async def test_list_published_only_with_top_first(self) -> None:
        """只列已发布；置顶优先；摘要去标签并截断。"""
        category = await self.create_help_category(suffix="cat")
        plain = await self.create_help_article(
            category_id=int(category.id), suffix="plain", content="<p>" + "字" * 200 + "</p>"
        )
        top = await self.create_help_article(category_id=int(category.id), suffix="top", is_top=True)
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)
        await self.create_help_article(category_id=int(category.id), suffix="off", status=ARTICLE_STATUS_OFFLINE)

        page = await self.service().list_articles(category_id=int(category.id), page=1, size=10)

        ids = [item.id for item in page.list]
        assert ids == [int(top.id), int(plain.id)]
        assert page.list[1].summary.endswith("…")
        assert page.total == 2

    async def test_list_includes_subtree(self) -> None:
        """分类过滤含子孙分类。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        nested = await self.create_help_article(category_id=int(child.id))

        page = await self.service().list_articles(category_id=int(root.id), page=1, size=10)

        assert [item.id for item in page.list] == [int(nested.id)]

    async def test_list_with_unknown_category_returns_empty(self) -> None:
        """分类不在启用清单内（未知 / 停用）时结果为空。"""
        category = await self.create_help_category(suffix="cat", status="disabled")
        await self.create_help_article(category_id=int(category.id))

        page = await self.service().list_articles(category_id=int(category.id), page=1, size=10)

        assert not page.list
        assert page.total == 0

    async def test_list_without_category_filter(self) -> None:
        """不传分类时列出全部已发布（分类子树过滤分支不进入）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        page = await self.service().list_articles(category_id=None, page=1, size=200)

        assert int(article.id) in [item.id for item in page.list]
        assert page.total >= 1

    async def test_locale_fallback_to_default_then_snapshot(self) -> None:
        """请求语言缺行回退默认语言；两处都缺时用主表快照。"""
        category = await self.create_help_category(suffix="cat")
        english = await self.create_help_article(
            category_id=int(category.id),
            suffix="en",
            locales=ConcurrentStableFrozenList((("en-US", "English title", "<p>body</p>"),)),
        )
        bare = await self.create_help_article(
            category_id=int(category.id),
            suffix="bare",
            locales=ConcurrentStableFrozenList((("ja-JP", "日本語", "<p>y</p>"),)),
        )

        zh_page = await self.service(locale="zh-CN", default_locale="zh-CN").list_articles(
            category_id=int(category.id), page=1, size=10
        )
        default_en_page = await self.service(locale="zh-CN", default_locale="en-US").list_articles(
            category_id=int(category.id), page=1, size=10
        )

        titles = {item.id: item.title for item in zh_page.list}
        assert titles[int(english.id)] == english.title
        assert titles[int(bare.id)] == bare.title
        en_titles = {item.id: item.title for item in default_en_page.list}
        assert en_titles[int(english.id)] == "English title"

    async def test_locale_falls_back_to_main_snapshot(self) -> None:
        """请求语言与默认语言都缺行时用主表快照（三级回退最后一级）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(
            category_id=int(category.id),
            suffix="ja",
            locales=ConcurrentStableFrozenList((("ja-JP", "日本語タイトル", "<p>本文</p>"),)),
        )

        page = await self.service(locale="fr-FR", default_locale="de-DE").list_articles(
            category_id=int(category.id), page=1, size=10
        )

        titles = {item.id: item.title for item in page.list}
        assert titles[int(article.id)] == article.title
        assert article.title != "日本語タイトル"


class TestArticleDetail(_ReaderCase):
    """文章详情与阅读计数去重。"""

    async def test_detail_counts_view_once_per_window(self) -> None:
        """同一用户同文章在去重窗口内只计一次（计数落库一次，二次读不再自增）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id), view_count=1)
        service = self.service()

        first = await service.get_article(int(article.id), user_id=self.user_id())
        refreshed = await self.session.get(SysHelpArticle, int(article.id), populate_existing=True)
        second = await service.get_article(int(article.id), user_id=self.user_id())

        assert first.view_count == 2
        assert refreshed is not None
        assert int(refreshed.view_count) == 2
        assert second.view_count == 2

    async def test_detail_without_cache_counts_every_time(self) -> None:
        """缓存不可用时降级为按次计数（不阻断页面）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id), view_count=0)
        service = self.service(cache=BrokenCacheRegion())

        first = await service.get_article(int(article.id), user_id=self.user_id())
        await self.session.get(SysHelpArticle, int(article.id), populate_existing=True)
        second = await service.get_article(int(article.id), user_id=self.user_id())

        assert first.view_count == 1
        assert second.view_count == 2

    async def test_detail_reports_my_feedback_and_path(self) -> None:
        """详情回带我的反馈与分类路径；分类停用不影响旧链接。"""
        root = await self.create_help_category(suffix="root")
        leaf = await self.create_help_category(suffix="leaf", parent_id=int(root.id))
        article = await self.create_help_article(
            category_id=int(leaf.id),
            helpful_count=1,
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_GLOBAL, ""),)),
        )
        service = self.service()
        await service.submit_feedback(
            int(article.id),
            user_id=self.user_id(),
            payload=HelpFeedbackRequest(feedback="helpful"),
        )
        await self.session.get(SysHelpArticle, int(article.id), populate_existing=True)

        detail = await service.get_article(int(article.id), user_id=self.user_id())

        assert detail.my_feedback == "helpful"
        assert detail.category_path == f"{root.name}/{leaf.name}"
        assert detail.helpful_count == 2

    async def test_detail_survives_disabled_category(self) -> None:
        """分类停用后旧链接仍可打开（读者面详情不校验分类状态）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        category.status = "disabled"
        await self.session.commit()

        detail = await self.service().get_article(int(article.id), user_id=self.user_id())

        assert int(detail.id) == int(article.id)
        assert detail.category_path == ""

    async def test_detail_hides_unpublished(self) -> None:
        """草稿 / 不存在一律 40016（不暴露存在性）。"""
        category = await self.create_help_category(suffix="cat")
        draft = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_DRAFT)
        service = self.service()

        with pytest.raises(HelpArticleNotFoundError):
            await service.get_article(int(draft.id), user_id=self.user_id())
        with pytest.raises(HelpArticleNotFoundError):
            await service.get_article(_MISSING_ID, user_id=self.user_id())


class TestFeedback(_ReaderCase):
    """反馈提交与改投。"""

    async def test_feedback_first_then_switch(self) -> None:
        """首次投递计数 +1；改投把计数从一侧挪到另一侧；同值重投不算改变。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        service = self.service()

        first = await service.submit_feedback(
            int(article.id), user_id=self.user_id(), payload=HelpFeedbackRequest(feedback="helpful", comment="好用")
        )
        switched = await service.submit_feedback(
            int(article.id), user_id=self.user_id(), payload=HelpFeedbackRequest(feedback="unhelpful", comment="不好用")
        )
        repeated = await service.submit_feedback(
            int(article.id), user_id=self.user_id(), payload=HelpFeedbackRequest(feedback="unhelpful")
        )

        assert first.changed is True
        assert first.helpful_count == 1
        assert first.unhelpful_count == 0
        assert switched.changed is True
        assert switched.helpful_count == 0
        assert switched.unhelpful_count == 1
        assert switched.comment == "不好用"
        assert repeated.changed is False
        assert repeated.comment is None

    async def test_feedback_rejects_unknown_type(self) -> None:
        """反馈类型不在值域内即 40020。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        with pytest.raises(HelpFeedbackInvalidError):
            await self.service().submit_feedback(
                int(article.id), user_id=self.user_id(), payload=HelpFeedbackRequest(feedback="unknown")
            )

    async def test_feedback_on_unpublished_article(self) -> None:
        """对不可见文章投票即 40016。"""
        category = await self.create_help_category(suffix="cat")
        draft = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_DRAFT)

        with pytest.raises(HelpArticleNotFoundError):
            await self.service().submit_feedback(
                int(draft.id), user_id=self.user_id(), payload=HelpFeedbackRequest(feedback="helpful")
            )


class TestSummary(PlatformTenantDbCase):
    """列表摘要纯函数（去标签 / 空白归一 / 截断）。"""

    async def test_empty_and_plain_text(self) -> None:
        """空正文给空串；纯文本原样保留并压缩空白。"""
        assert summary_of("") == ""
        assert summary_of("<p>a   b</p>") == "a b"

    async def test_truncates_long_text(self) -> None:
        """超长正文截断并补省略号。"""
        assert summary_of("字" * 200).endswith("…")
        assert len(summary_of("字" * 200)) == 121
