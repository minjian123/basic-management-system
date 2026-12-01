"""帮助管理面端点（Kiwi 3140）：分类增删改、文章全生命周期、统计两种分组。"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableSet
from bms_core.help.values import ARTICLE_STATUS_DRAFT, ARTICLE_STATUS_OFFLINE, ARTICLE_STATUS_PUBLISHED
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3140)

_API = "/api/v1/help/manage"
_MISSING_ID = 9_000_000_000_000_000_001


class TestCategoryEndpoints(PlatformDualSessionCase):
    """分类端点：增删改与结构约束。"""

    async def test_category_crud(self) -> None:
        """新建 → 列表可见 → 编辑 → 删除（空分类直接删）。"""
        root = await self.create_help_category(suffix="root")

        created = await self.http.post(
            _API + "/categories", json={"name": self.ns.code("new"), "parent_id": int(root.id), "sort": 2}
        )
        category_id = created.json()["data"]["id"]
        listed = await self.http.get(f"{_API}/categories")
        updated = await self.http.put(f"{_API}/categories/{category_id}", json={"name": self.ns.code("renamed")})
        deleted = await self.http.delete(f"{_API}/categories/{category_id}")

        assert created.json()["code"] == 0
        names = _walk(listed.json()["data"]["items"])
        assert self.ns.code("new") in names
        assert updated.json()["data"]["name"] == self.ns.code("renamed")
        assert deleted.json()["data"]["deleted_categories"] == 1

    async def test_category_duplicate_and_missing_parent(self) -> None:
        """同级同名 40023；父级不存在 40014。"""
        root = await self.create_help_category(suffix="root")
        await self.http.post(_API + "/categories", json={"name": self.ns.code("dup"), "parent_id": int(root.id)})

        duplicate = await self.http.post(
            _API + "/categories", json={"name": self.ns.code("dup"), "parent_id": int(root.id)}
        )
        orphan = await self.http.post(_API + "/categories", json={"name": self.ns.code("x"), "parent_id": _MISSING_ID})

        assert duplicate.json()["code"] == 40023
        assert orphan.status_code == 404
        assert orphan.json()["code"] == 40014

    async def test_delete_requires_cascade(self) -> None:
        """有子分类且未级联即 40015；级联后计数回带。"""
        root = await self.create_help_category(suffix="root")
        child = await self.create_help_category(suffix="child", parent_id=int(root.id))
        await self.create_help_article(category_id=int(child.id))

        refused = await self.http.delete(f"{_API}/categories/{root.id}")
        cascaded = await self.http.delete(f"{_API}/categories/{root.id}", params={"cascade": "true"})

        assert refused.json()["code"] == 40015
        assert cascaded.json()["data"]["deleted_categories"] == 2
        assert cascaded.json()["data"]["offlined_articles"] == 1

    async def test_category_status_invalid(self) -> None:
        """分类状态非法即 10001。"""
        response = await self.http.post(_API + "/categories", json={"name": self.ns.code("bad"), "status": "unknown"})

        assert response.json()["code"] == 10001


class TestArticleEndpoints(PlatformDualSessionCase):
    """文章端点：列表 / 详情 / 新建 / 编辑 / 发布 / 下架 / 删除。"""

    def payload(self, category_id: int, **overrides: object) -> Any:
        """构造新建请求体（返回普通字典，供 httpx 直接序列化）。

        Args:
            category_id: 分类主键。
            **overrides: 覆盖字段。

        Returns:
            Any: 请求体。
        """
        return {
            "category_id": category_id,
            "title": self.ns.code("art"),
            "content": "<p>正文</p>",
            **overrides,
        }

    async def test_create_list_detail(self) -> None:
        """新建草稿 → 列表按分类筛选 → 详情带多语言与版本。"""
        category = await self.create_help_category(suffix="cat")
        created = await self.http.post(_API + "/articles", json=self.payload(int(category.id)))
        article_id = created.json()["data"]["id"]

        listed = await self.http.get(
            f"{_API}/articles", params={"category_id": int(category.id), "status": ARTICLE_STATUS_DRAFT}
        )
        detail = await self.http.get(f"{_API}/articles/{article_id}")

        assert created.json()["code"] == 0
        assert created.json()["data"]["status"] == ARTICLE_STATUS_DRAFT
        assert [item["id"] for item in listed.json()["data"]["list"]] == [article_id]
        assert detail.json()["data"]["version"] >= 1
        assert list(detail.json()["data"]["i18n"]) == ["zh-CN"]

    async def test_create_with_anchor_target(self) -> None:
        """带锚点的目标经平台库校验通过（锚点由本用例自造）。"""
        category = await self.create_help_category(suffix="cat")
        key = await self.create_action_anchor()

        response = await self.http.post(
            _API + "/articles",
            json=self.payload(int(category.id), targets=[{"type": "action", "key": key}]),
        )

        assert response.json()["code"] == 0
        assert [item["key"] for item in response.json()["data"]["targets"]] == [key]

    async def test_create_rejects_unknown_anchor(self) -> None:
        """目标锚点不存在即 40008。"""
        category = await self.create_help_category(suffix="cat")

        response = await self.http.post(
            _API + "/articles",
            json=self.payload(
                int(category.id), targets=[{"type": "action", "key": f"platform::::{self.ns.prefix}absent"}]
            ),
        )

        assert response.json()["code"] == 40008

    async def test_create_rejects_ai_without_reviewer_when_published(self) -> None:
        """AI 文章未填审核人即 40018。"""
        category = await self.create_help_category(suffix="cat")

        response = await self.http.post(
            _API + "/articles",
            json=self.payload(int(category.id), status=ARTICLE_STATUS_PUBLISHED, generated_by="ai", ai_model="gpt"),
        )

        assert response.json()["code"] == 40018

    async def test_publish_and_offline_endpoints(self) -> None:
        """发布与下架端点各走一次状态迁移；非法迁移 40017。"""
        category = await self.create_help_category(suffix="cat")
        created = await self.http.post(_API + "/articles", json=self.payload(int(category.id)))
        article_id = created.json()["data"]["id"]

        published = await self.http.post(f"{_API}/articles/{article_id}/publish")
        again = await self.http.post(f"{_API}/articles/{article_id}/publish")
        offlined = await self.http.post(f"{_API}/articles/{article_id}/offline")

        assert published.json()["data"]["status"] == ARTICLE_STATUS_PUBLISHED
        assert published.json()["data"]["publish_at"] is not None
        assert again.json()["code"] == 40017
        assert offlined.json()["data"]["status"] == ARTICLE_STATUS_OFFLINE

    async def test_update_article_status_conflict(self) -> None:
        """草稿改下架即 40017；改标题生效。"""
        category = await self.create_help_category(suffix="cat")
        created = await self.http.post(_API + "/articles", json=self.payload(int(category.id)))
        article_id = created.json()["data"]["id"]

        renamed = await self.http.put(f"{_API}/articles/{article_id}", json={"title": self.ns.code("renamed")})
        refused = await self.http.put(f"{_API}/articles/{article_id}", json={"status": ARTICLE_STATUS_OFFLINE})

        assert renamed.json()["data"]["title"] == self.ns.code("renamed")
        assert refused.json()["code"] == 40017

    async def test_delete_article_guards(self) -> None:
        """租户自建可删（已删即 40016）；包来源文章拒删（40017）。"""
        category = await self.create_help_category(suffix="cat")
        tenant_article = await self.create_help_article(category_id=int(category.id))
        package = await self.create_help_package(suffix="pkg")
        packaged = await self.create_help_article(
            category_id=int(category.id),
            suffix="pkgart",
            source="product",
            package_id=int(package.id),
            source_key=self.ns.code("pkg").replace("-", "."),
        )

        deleted = await self.http.delete(f"{_API}/articles/{tenant_article.id}")
        again = await self.http.delete(f"{_API}/articles/{tenant_article.id}")
        refused = await self.http.delete(f"{_API}/articles/{packaged.id}")

        assert deleted.json()["data"]["applied"] is True
        assert again.status_code == 404
        assert again.json()["code"] == 40016
        assert refused.json()["code"] == 40017

    async def test_article_not_found(self) -> None:
        """文章不存在即 40016。"""
        response = await self.http.get(f"{_API}/articles/{_MISSING_ID}")

        assert response.status_code == 404
        assert response.json()["code"] == 40016


class TestStatisticsEndpoint(PlatformDualSessionCase):
    """统计端点两种分组与入参校验。"""

    async def test_article_and_category_grouping(self) -> None:
        """按文章分组给明细、按分类分组给分类明细（两者互斥非空）。"""
        category = await self.create_help_category(suffix="cat")
        await self.create_help_article(category_id=int(category.id), view_count=3)

        by_article = await self.http.get(f"{_API}/statistics", params={"group_by": "article", "size": 10})
        by_category = await self.http.get(f"{_API}/statistics", params={"group_by": "category", "size": 200})

        assert by_article.json()["data"]["group_by"] == "article"
        assert by_article.json()["data"]["summary"]["article_count"] >= 1
        assert not by_category.json()["data"]["articles"]
        assert {item["category_id"] for item in by_category.json()["data"]["categories"]} >= {str(category.id)}

    async def test_invalid_group_by(self) -> None:
        """分组维度非法即 10001。"""
        response = await self.http.get(f"{_API}/statistics", params={"group_by": "menu"})

        assert response.json()["code"] == 10001


def _walk(nodes: Any) -> ConcurrentStableSet[str]:
    """递归收集分类树里的节点名。

    Args:
        nodes: 节点列表。

    Returns:
        ConcurrentStableSet[str]: 名称集合。
    """
    names: ConcurrentStableSet[str] = ConcurrentStableSet()
    for raw in cast("list[Any]", nodes) if isinstance(nodes, list) else []:
        node = cast("dict[str, Any]", raw)
        names.add(str(node["name"]))
        for child_name in _walk(node.get("children")):
            names.add(child_name)
    return names
