"""帮助读者面契约（Kiwi 3128）：分类树、文章列表行、分页与详情。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.help.schemas.reader import (
    HelpReaderArticleDetail,
    HelpReaderArticleItem,
    HelpReaderArticlePage,
    HelpReaderCategoryNode,
    HelpReaderCategoryTree,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3128)


class TestReaderCategoryTree(PlatformUnitCase):
    """读者面分类节点与分类树。"""

    def node(
        self, category_id: int = 20, *, children: ConcurrentStableList[HelpReaderCategoryNode] | None = None
    ) -> HelpReaderCategoryNode:
        """造一个读者面分类节点。

        Args:
            category_id: 分类主键。
            children: 子节点清单。

        Returns:
            HelpReaderCategoryNode: 分类节点。
        """
        return HelpReaderCategoryNode(
            id=category_id,
            name="指南",
            sort=1,
            published_count=2,
            subtree_published_count=3,
            children=children or ConcurrentStableList(),
        )

    async def test_node_defaults_and_nesting(self) -> None:
        """子节点缺省为空清单；嵌套后子树计数保真。"""
        leaf = self.node(21)
        parent = self.node(20, children=ConcurrentStableList((leaf,)))

        assert not leaf.children
        assert int(parent.children[0].id) == 21
        assert parent.subtree_published_count == 3

    async def test_node_counts_reject_negative(self) -> None:
        """已发布计数不接受负数。"""
        with pytest.raises(ValidationError):
            HelpReaderCategoryNode(id=1, name="指南", sort=0, published_count=-1, subtree_published_count=0)

    async def test_tree_carries_empty_categories(self) -> None:
        """空分类也出现在树里（读者面保留分类骨架）。"""
        tree = HelpReaderCategoryTree(items=ConcurrentStableList((self.node(),)), total=1)

        assert tree.total == 1
        assert not tree.items[0].children


class TestReaderArticles(PlatformUnitCase):
    """读者面文章列表行、分页与详情。"""

    def item(self) -> HelpReaderArticleItem:
        """造一条读者面列表行。

        Returns:
            HelpReaderArticleItem: 列表行。
        """
        return HelpReaderArticleItem(
            id=9_000_000_000_000_000_001,
            title="快速开始",
            summary="正文摘要",
            category_id=9_000_000_000_000_000_002,
            category_path="指南",
            is_top=False,
            view_count=1,
            helpful_count=2,
            unhelpful_count=3,
        )

    async def test_item_defaults(self) -> None:
        """发布时间可空（未发布过的历史数据）。"""
        assert self.item().publish_at is None

    async def test_item_serializes_ids_as_strings(self) -> None:
        """主键内部整数、JSON 字符串。"""
        item = self.item()

        assert item.id == 9_000_000_000_000_000_001
        assert '"category_id":"9000000000000000002"' in item.model_dump_json()

    async def test_page_defaults(self) -> None:
        """分页缺省为空清单。"""
        page = HelpReaderArticlePage(total=0, page=1, size=20)

        assert not page.list

    async def test_detail_my_feedback_optional(self) -> None:
        """详情默认无我的反馈（未投递）。"""
        detail = HelpReaderArticleDetail(
            id=1,
            title="标题",
            content="<p>正文</p>",
            category_id=2,
            category_path="指南",
            view_count=1,
            helpful_count=0,
            unhelpful_count=0,
        )

        assert detail.my_feedback is None
        assert detail.publish_at is None

    async def test_detail_accepts_feedback_value(self) -> None:
        """详情回带我的反馈取值。"""
        detail = HelpReaderArticleDetail(
            id=1,
            title="标题",
            content="<p>正文</p>",
            category_id=2,
            category_path="指南",
            view_count=1,
            helpful_count=1,
            unhelpful_count=0,
            my_feedback="helpful",
        )

        assert detail.my_feedback == "helpful"

    async def test_detail_requires_content(self) -> None:
        """详情正文必填（读者面详情一定带正文）。"""
        with pytest.raises(ValidationError):
            HelpReaderArticleDetail(
                id=1,
                title="标题",
                category_id=2,
                category_path="指南",
                view_count=0,
                helpful_count=0,
                unhelpful_count=0,
            )
