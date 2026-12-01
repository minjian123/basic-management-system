"""帮助读者面端点（Kiwi 3139）：分类树 / 文章列表 / 详情 / 反馈，含可见性与鉴权链。"""

from __future__ import annotations

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.help.values import ARTICLE_STATUS_DRAFT, ARTICLE_STATUS_OFFLINE, TARGET_TYPE_GLOBAL
from bms_platform.domains.help.schemas.feedback import HelpFeedbackRequest
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3139)

_API = "/api/v1/help"
_MISSING_ID = 9_000_000_000_000_000_001


class TestReaderEndpoints(PlatformTenantSessionCase):
    """读者面四个端点（装配态应用真打）。"""

    async def test_categories_tree(self) -> None:
        """分类树返回启用分类与已发布计数（命名空间子树）。"""
        root = await self.create_help_category(suffix="root")
        await self.create_help_article(category_id=int(root.id))

        response = await self.http.get(f"{_API}/categories")

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        nodes = {str(node["name"]): node for node in body["data"]["items"]}
        assert root.name in nodes
        assert nodes[root.name]["published_count"] == 1

    async def test_articles_list_scoped_and_paged(self) -> None:
        """文章列表只含已发布、按分类子树过滤，分页字段回显。"""
        category = await self.create_help_category(suffix="cat")
        published = await self.create_help_article(category_id=int(category.id))
        await self.create_help_article(category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT)

        response = await self.http.get(
            f"{_API}/articles", params={"category_id": int(category.id), "page": 1, "size": 10}
        )

        data = response.json()["data"]
        assert [item["id"] for item in data["list"]] == [str(published.id)]
        assert data["total"] == 1
        assert data["page"] == 1
        assert data["size"] == 10

    async def test_article_detail_and_visibility(self) -> None:
        """详情返回正文与我的反馈；草稿 / 不存在一律 40016。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))
        draft = await self.create_help_article(
            category_id=int(category.id), suffix="draft", status=ARTICLE_STATUS_DRAFT
        )

        found = await self.http.get(f"{_API}/articles/{article.id}")
        hidden = await self.http.get(f"{_API}/articles/{draft.id}")
        absent = await self.http.get(f"{_API}/articles/{_MISSING_ID}")

        assert found.json()["data"]["id"] == str(article.id)
        assert found.json()["data"]["my_feedback"] is None
        assert found.json()["data"]["content"] == "<p>帮助正文</p>"
        assert hidden.status_code == 404
        assert hidden.json()["code"] == 40016
        assert absent.json()["code"] == 40016

    async def test_feedback_submit_and_switch(self) -> None:
        """反馈首次投递计 +1，改投把计数挪到另一侧；非法类型 40020。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        first = await self.http.post(f"{_API}/articles/{article.id}/feedback", json={"feedback": "helpful"})
        switched = await self.http.post(
            f"{_API}/articles/{article.id}/feedback", json={"feedback": "unhelpful", "comment": "不好用"}
        )
        invalid = await self.http.post(f"{_API}/articles/{article.id}/feedback", json={"feedback": "unknown"})

        assert first.json()["data"]["helpful_count"] == 1
        assert first.json()["data"]["changed"] is True
        assert switched.json()["data"]["helpful_count"] == 0
        assert switched.json()["data"]["unhelpful_count"] == 1
        assert switched.json()["data"]["comment"] == "不好用"
        assert invalid.status_code == 200
        assert invalid.json()["code"] == 40020

    async def test_feedback_on_hidden_article(self) -> None:
        """对不可见文章投票即 40016。"""
        category = await self.create_help_category(suffix="cat")
        offline = await self.create_help_article(category_id=int(category.id), status=ARTICLE_STATUS_OFFLINE)

        response = await self.http.post(f"{_API}/articles/{offline.id}/feedback", json={"feedback": "helpful"})

        assert response.status_code == 404
        assert response.json()["code"] == 40016

    async def test_requires_login(self) -> None:
        """不带认证头访问读者面端点即 401。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
            response = await anonymous.get(f"{_API}/categories")

        assert response.status_code == 401


class TestReaderSolutionShape(PlatformTenantSessionCase):
    """接口契约形状（字段名与字符串化主键）。"""

    async def test_detail_fields_are_stringified(self) -> None:
        """主键字段在响应里是字符串（JS 安全整数）。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(
            category_id=int(category.id),
            targets=ConcurrentStableFrozenList(((TARGET_TYPE_GLOBAL, ""),)),
        )

        response = await self.http.get(f"{_API}/articles/{article.id}")
        data = response.json()["data"]

        assert data["id"] == str(article.id)
        assert data["category_id"] == str(category.id)
        assert isinstance(data["view_count"], int)

    async def test_feedback_payload_rejects_oversized_comment(self) -> None:
        """评论超长由契约层拦下（422），不进服务。"""
        category = await self.create_help_category(suffix="cat")
        article = await self.create_help_article(category_id=int(category.id))

        response = await self.http.post(
            f"{_API}/articles/{article.id}/feedback",
            json={"feedback": "helpful", "comment": "字" * 501},
        )

        assert response.json()["code"] == 10001
        assert HelpFeedbackRequest(feedback="helpful").comment is None
