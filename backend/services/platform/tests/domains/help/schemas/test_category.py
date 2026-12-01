"""帮助分类契约（Kiwi 3125）：节点（含递归子节点与四类计数）、树、增删改请求。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.help.schemas.category import (
    HelpManageCategoryCreate,
    HelpManageCategoryDeleteResult,
    HelpManageCategoryNode,
    HelpManageCategoryTree,
    HelpManageCategoryUpdate,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3125)


class TestCategoryNodeAndTree(PlatformUnitCase):
    """分类节点与分类树响应。"""

    def node(
        self, category_id: int = 10, *, children: ConcurrentStableList[HelpManageCategoryNode] | None = None
    ) -> HelpManageCategoryNode:
        """造一个分类节点。

        Args:
            category_id: 分类主键。
            children: 子节点清单。

        Returns:
            HelpManageCategoryNode: 分类节点。
        """
        return HelpManageCategoryNode(
            id=category_id,
            parent_id=0,
            name="指南",
            sort=1,
            status="enabled",
            article_count=3,
            subtree_article_count=5,
            published_count=2,
            draft_count=1,
            offline_count=0,
            children=children or ConcurrentStableList(),
        )

    async def test_node_defaults(self) -> None:
        """子节点缺省为空清单。"""
        node = self.node()

        assert not node.children

    async def test_node_nests_children(self) -> None:
        """子节点递归嵌套并在 JSON 中保序。"""
        parent = self.node(10, children=ConcurrentStableList((self.node(11),)))

        assert int(parent.children[0].id) == 11
        payload = parent.model_dump()
        assert payload["children"][0]["name"] == "指南"

    async def test_node_rejects_negative_counters(self) -> None:
        """计数列不接受负数。"""
        with pytest.raises(ValidationError):
            HelpManageCategoryNode(
                id=1,
                parent_id=0,
                name="指南",
                sort=0,
                status="enabled",
                article_count=-1,
                subtree_article_count=0,
                published_count=0,
                draft_count=0,
                offline_count=0,
            )

    async def test_tree_holds_roots_and_total(self) -> None:
        """分类树给根级节点与含子孙的总数。"""
        tree = HelpManageCategoryTree(items=ConcurrentStableList((self.node(),)), total=1)

        assert len(tree.items) == 1
        assert tree.total == 1
        assert not HelpManageCategoryTree(items=ConcurrentStableList(), total=0).items


class TestCategoryRequests(PlatformUnitCase):
    """新建 / 编辑 / 删除请求。"""

    async def test_create_defaults(self) -> None:
        """新建缺省根级、排序 0、启用。"""
        payload = HelpManageCategoryCreate(name="指南")

        assert int(payload.parent_id) == 0
        assert payload.sort == 0
        assert payload.status == "enabled"

    async def test_create_accepts_string_parent_id(self) -> None:
        """上级主键兼容前端传字符串（超过 JS 安全整数）。"""
        # 契约按 int 声明但 lax 校验接受数字字符串（前端超安全整数时传串），这里验证真实行为
        payload = HelpManageCategoryCreate(name="指南", parent_id="9000000000000000001")  # pyright: ignore[reportArgumentType]

        assert int(payload.parent_id) == 9_000_000_000_000_000_001

    async def test_create_name_bounds(self) -> None:
        """分类名去空白且长度受限（1~128）。"""
        assert HelpManageCategoryCreate(name="  指南  ").name == "指南"
        with pytest.raises(ValidationError):
            HelpManageCategoryCreate(name="   ")
        with pytest.raises(ValidationError):
            HelpManageCategoryCreate(name="名" * 129)

    async def test_update_all_optional(self) -> None:
        """编辑请求全字段可空（未提供即不修改）。"""
        payload = HelpManageCategoryUpdate()

        assert payload.name is None
        assert payload.parent_id is None
        assert payload.sort is None
        assert payload.status is None

    async def test_update_records_provided_fields(self) -> None:
        """显式传入的字段被记录在 `model_fields_set`。"""
        payload = HelpManageCategoryUpdate(sort=0, status="disabled")

        assert payload.model_fields_set == {"sort", "status"}

    async def test_delete_result_counts(self) -> None:
        """删除结果给软删分类数与级联下架文章数，且不接受负数。"""
        result = HelpManageCategoryDeleteResult(deleted_categories=2, offlined_articles=3)

        assert result.deleted_categories == 2
        assert result.offlined_articles == 3
        with pytest.raises(ValidationError):
            HelpManageCategoryDeleteResult(deleted_categories=-1, offlined_articles=0)

    async def test_extra_field_forbidden(self) -> None:
        """契约禁止未知字段。"""
        with pytest.raises(ValidationError):
            HelpManageCategoryCreate(name="指南", unknown=1)
