"""自定义图标路由契约（Kiwi 2702）：新增 / 更新请求、图标定义与清单、删除结果。

为什么钉住：图标契约里「更新全字段可选、`None` 表示不变」是关键语义——若把 `None` 当成「清空」，
一次只改名称的更新会把标签与多语言名称一起抹掉；`code` / `name` / `svg` 的长度与必填约束则决定
非法图标能否进库（进库后清单页整屏渲染失败）。`i18n` 用映射而非空串，是为区分「未翻译」与「翻译为空」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.icon import (
    IconCreateRequest,
    IconDeleteResponse,
    IconListResponse,
    IconResponse,
    IconUpdateRequest,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2702)


def _icon(**overrides: object) -> IconResponse:
    """构造一条图标定义响应。

    Args:
        **overrides: 覆盖项。

    Returns:
        IconResponse: 图标定义。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict[str, object](
        {
            "id": "custom:star",
            "code": "star",
            "name": "星标",
            "category": "basic",
            "tags": ConcurrentStableList[str](["常用"]),
            "svg": "<svg/>",
            "status": "active",
            "icon_key": "custom:star",
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return IconResponse.model_validate(dict(fields))


class TestCreate(UnitCase):
    """新增请求：必填与长度约束、集合缺省。"""

    async def test_defaults(self) -> None:
        """标签与多语言映射缺省为空集合（不是 `None`，前端可直接遍历）。"""
        request = IconCreateRequest(code="star", name="星标", category="basic", svg="<svg/>")

        assert isinstance(request.tags, ConcurrentStableList)
        assert len(request.tags) == 0
        assert isinstance(request.i18n, ConcurrentStableDict)
        assert len(request.i18n) == 0

    async def test_code_and_name_limits(self) -> None:
        """图标码 ≤ 64、名称 ≤ 128（超长会让清单列宽与存储字段同时溢出）。"""
        with pytest.raises(ValidationError):
            IconCreateRequest(code="a" * 65, name="星标", category="basic", svg="<svg/>")
        with pytest.raises(ValidationError):
            IconCreateRequest(code="star", name="星" * 129, category="basic", svg="<svg/>")

    async def test_svg_is_required(self) -> None:
        """SVG 内容必填（空图标在页面上是不可见占位，必须当场拒绝）。"""
        with pytest.raises(ValidationError):
            IconCreateRequest(code="star", name="星标", category="basic", svg="")


class TestUpdate(UnitCase):
    """更新请求：全字段可选，`None` 表示不变。"""

    async def test_all_fields_default_to_none(self) -> None:
        """未提供的字段一律 `None`（实现侧据此跳过，不覆盖既有值）。"""
        request = IconUpdateRequest()

        assert request.name is None
        assert request.category is None
        assert request.tags is None
        assert request.svg is None
        assert request.status is None
        assert request.i18n is None

    async def test_partial_update_is_allowed(self) -> None:
        """只改名称的局部更新合法（不必回传全部字段）。"""
        request = IconUpdateRequest(name="新星标")

        assert request.name == "新星标"
        assert request.tags is None


class TestResponses(UnitCase):
    """图标定义 / 清单 / 删除结果响应。"""

    async def test_reference_count_defaults_to_zero(self) -> None:
        """未被引用的图标计数为 0（引用计数由菜单 / 卡片回填）。"""
        assert _icon().reference_count == 0

    async def test_tags_and_i18n_are_collections(self) -> None:
        """标签与多语言映射落集合类，JSON 输出数组 / 对象。"""
        icon = _icon()

        assert isinstance(icon.tags, ConcurrentStableList)
        assert isinstance(icon.i18n, ConcurrentStableDict)
        assert '"tags":["常用"]' in icon.model_dump_json()

    async def test_list_and_delete_shapes(self) -> None:
        """清单为保序集合；删除结果只回「是否删掉了既有图标」。"""
        listed = IconListResponse(icons=[_icon()])

        assert isinstance(listed.icons, ConcurrentStableList)
        assert listed.icons[0].code == "star"
        assert IconDeleteResponse(deleted=True).deleted is True
