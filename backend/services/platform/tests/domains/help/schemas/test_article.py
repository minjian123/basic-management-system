"""帮助文章契约（Kiwi 3124）：列表行 / 分页 / 详情 / 新建 / 编辑 / 删除结果的字段口径。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.help.schemas.article import (
    HelpManageArticleCreate,
    HelpManageArticleDeleteResult,
    HelpManageArticleDetail,
    HelpManageArticleItem,
    HelpManageArticlePage,
    HelpManageArticleUpdate,
    HelpManageLocaleText,
    HelpManageTargetItem,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3124)

_SNOWFLAKE = 9_000_000_000_000_000_001


class TestArticleItemAndPage(PlatformUnitCase):
    """列表行与分页响应。"""

    def item(self) -> HelpManageArticleItem:
        """造一个最小列表行。

        Returns:
            HelpManageArticleItem: 列表行。
        """
        return HelpManageArticleItem(
            id=_SNOWFLAKE,
            title="快速开始",
            category_id=_SNOWFLAKE + 1,
            status="published",
            is_top=False,
            source="tenant",
            local_override=False,
            generated_by="manual",
            view_count=0,
            helpful_count=0,
            unhelpful_count=0,
        )

    async def test_item_defaults(self) -> None:
        """可选字段缺省：分类路径空串、审核人 / 发布时间 / 修改时间为空。"""
        item = self.item()

        assert item.category_path == ""
        assert item.reviewed_by is None
        assert item.publish_at is None
        assert item.updated_at is None

    async def test_item_serializes_ids_as_strings_in_json(self) -> None:
        """主键内部是整数、导出（含字典导出）一律字符串（JS 安全整数）。"""
        item = self.item()

        assert item.id == _SNOWFLAKE
        assert item.model_dump()["id"] == str(_SNOWFLAKE)
        assert '"id":"9000000000000000001"' in item.model_dump_json()

    async def test_item_rejects_negative_counters(self) -> None:
        """计数列不接受负数。"""
        with pytest.raises(ValidationError):
            HelpManageArticleItem(
                id=1,
                title="标题",
                category_id=2,
                status="published",
                is_top=False,
                source="tenant",
                local_override=False,
                generated_by="manual",
                view_count=-1,
                helpful_count=0,
                unhelpful_count=0,
            )

    async def test_page_defaults_and_bounds(self) -> None:
        """分页缺省为空清单，页码 / 每页条数从 1 起。"""
        page = HelpManageArticlePage(total=0, page=1, size=20)

        assert not page.list
        with pytest.raises(ValidationError):
            HelpManageArticlePage(total=0, page=0, size=20)
        with pytest.raises(ValidationError):
            HelpManageArticlePage(total=0, page=1, size=0)

    async def test_extra_field_forbidden(self) -> None:
        """契约禁止未知字段（防拼写错误被静默吞掉）。"""
        with pytest.raises(ValidationError):
            HelpManageArticlePage(total=0, page=1, size=1, extra_field=1)


class TestArticleDetail(PlatformUnitCase):
    """管理面详情（正文 + 全语言 + 目标 + 来源留痕）。"""

    async def test_detail_defaults(self) -> None:
        """多语言与目标缺省为空集合，来源留痕三列为空。"""
        detail = HelpManageArticleDetail(
            id=1,
            title="标题",
            category_id=2,
            status="draft",
            is_top=False,
            source="tenant",
            local_override=False,
            generated_by="manual",
            view_count=0,
            helpful_count=0,
            unhelpful_count=0,
            version=1,
        )

        assert detail.content == ""
        assert not detail.i18n
        assert not detail.targets
        assert detail.package_id is None
        assert detail.source_key is None
        assert detail.ai_model is None
        assert detail.author_id is None
        assert detail.created_at is None

    async def test_detail_carries_locales_and_targets(self) -> None:
        """多语言映射与目标清单按传入值保真。"""
        detail = HelpManageArticleDetail(
            id=1,
            title="标题",
            category_id=2,
            status="published",
            is_top=True,
            source="product",
            local_override=True,
            generated_by="ai",
            view_count=3,
            helpful_count=1,
            unhelpful_count=2,
            version=4,
            content="<p>正文</p>",
            i18n=ConcurrentStableDict({"zh-CN": HelpManageLocaleText(title="标题", content="<p>正文</p>")}),
            targets=ConcurrentStableList((HelpManageTargetItem(type="action", key="platform::::act"),)),
        )

        assert list(detail.i18n) == ["zh-CN"]
        assert detail.i18n["zh-CN"].content == "<p>正文</p>"
        assert detail.targets[0].key == "platform::::act"

    async def test_version_must_be_positive(self) -> None:
        """乐观锁版本至少为 1。"""
        with pytest.raises(ValidationError):
            HelpManageArticleDetail(
                id=1,
                title="标题",
                category_id=2,
                status="draft",
                is_top=False,
                source="tenant",
                local_override=False,
                generated_by="manual",
                view_count=0,
                helpful_count=0,
                unhelpful_count=0,
                version=0,
            )


class TestArticleRequests(PlatformUnitCase):
    """新建 / 编辑 / 删除结果请求模型。"""

    async def test_create_defaults(self) -> None:
        """新建缺省草稿、不置顶、无目标无多语言、人工撰写。"""
        payload = HelpManageArticleCreate(category_id=2, title="标题")

        assert payload.status == "draft"
        assert payload.is_top is False
        assert payload.content == ""
        assert not payload.targets
        assert not payload.i18n
        assert payload.generated_by == "manual"
        assert payload.ai_model is None
        assert payload.reviewed_by is None

    async def test_create_trims_and_rejects_blank_title(self) -> None:
        """标题去首尾空白；纯空白触发最小长度校验。"""
        assert HelpManageArticleCreate(category_id=2, title="  标题  ").title == "标题"
        with pytest.raises(ValidationError):
            HelpManageArticleCreate(category_id=2, title="   ")

    async def test_create_title_length_limit(self) -> None:
        """标题超过 256 字符即拒收（与列宽一致）。"""
        with pytest.raises(ValidationError):
            HelpManageArticleCreate(category_id=2, title="标" * 257)

    async def test_update_all_optional(self) -> None:
        """编辑请求全字段可空：`model_fields_set` 为空表示未提供任何字段。"""
        payload = HelpManageArticleUpdate()

        assert payload.category_id is None
        assert payload.title is None
        assert payload.content is None
        assert payload.status is None
        assert payload.is_top is None
        assert payload.targets is None
        assert payload.i18n is None
        assert payload.generated_by is None
        assert payload.ai_model is None
        assert payload.reviewed_by is None
        assert not payload.model_fields_set

    async def test_update_records_provided_fields(self) -> None:
        """显式传入空目标清单表示「清空」，与「未提供（None）」区分。"""
        payload = HelpManageArticleUpdate(targets=ConcurrentStableList())

        assert payload.model_fields_set == {"targets"}
        assert payload.targets is not None
        assert not payload.targets

    async def test_delete_result(self) -> None:
        """删除结果只表达是否删到既有文章。"""
        assert HelpManageArticleDeleteResult(applied=True).applied is True
        with pytest.raises(ValidationError):
            HelpManageArticleDeleteResult()


class TestLocaleAndTargetItems(PlatformUnitCase):
    """目标项与单语言文案。"""

    async def test_target_item_defaults(self) -> None:
        """目标键缺省为空串（`global` 目标不引用锚点）。"""
        item = HelpManageTargetItem(type="global")

        assert item.key == ""
        assert HelpManageTargetItem(type="action", key="  k  ").key == "k"

    async def test_target_type_required(self) -> None:
        """目标类型必填且长度受限。"""
        with pytest.raises(ValidationError):
            HelpManageTargetItem()
        with pytest.raises(ValidationError):
            HelpManageTargetItem(type="x" * 17)

    async def test_locale_text_defaults(self) -> None:
        """单语言正文可空、标题必填。"""
        text = HelpManageLocaleText(title="标题")

        assert text.content == ""
        with pytest.raises(ValidationError):
            HelpManageLocaleText()
