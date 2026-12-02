"""能力分配授权契约（Kiwi 3317）：雪花两态、长度边界、集合形态与 extra 拒收。

契约用例只校验模型口径（不涉库）。三条值得记住：
- **雪花主键**：入参接受字符串、模型内是整型、JSON 导出又是字符串；
- **集合声明**：`grants` 是插入序并发集合（`ConcurrentStableList`），不是裸 `list`；
- **临时授权成对**：`expire_at` 与 `note` 的「成对」是服务层校验，契约层只约束长度。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用字符串化雪花主键、非法取值与未声明字段构造入参，静态类型拒绝这些形态，
# 而它们正是运行期校验要拦的边界（口径同第 71 批契约用例）。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.platform_registry.schemas.capability_grant import (
    CapabilityGrantCreateRequest,
    CapabilityGrantResponse,
    CapabilityGrantViewItem,
    CapabilityGrantViewResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3317)

_NOW = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC)


class TestCapabilityGrantResponse(PlatformUnitCase):
    """授权记录响应。"""

    def test_snowflake_fields_serialize_as_str(self) -> None:
        """主键 / 操作人按字符串导出（模型内保留整型）。"""
        model = CapabilityGrantResponse(
            id=1800000000000000001,
            capability_name="platform.user.query",
            consumer_key="identity",
            source="manual",
            status="enabled",
            expire_at=_NOW,
            granted_by=1001,
            granted_at=_NOW,
            revoked_at=None,
            note="排障",
        )

        payload = model.model_dump(mode="json")
        assert payload["id"] == "1800000000000000001"
        assert payload["granted_by"] == "1001"
        assert model.id == 1800000000000000001

    def test_none_optional_fields_allowed(self) -> None:
        """可选字段（有效期 / 操作人 / 撤销时间 / 理由）可为空。"""
        model = CapabilityGrantResponse(
            id="1800000000000000002",
            capability_name="notification.send",
            consumer_key="platform",
            source="declared",
            status="disabled",
            expire_at=None,
            granted_by=None,
            granted_at=None,
            revoked_at=None,
            note=None,
        )

        assert model.expire_at is None
        assert model.model_dump(mode="json")["id"] == "1800000000000000002"


class TestCapabilityGrantCreateRequest(PlatformUnitCase):
    """人工授予请求。"""

    def test_length_bounds(self) -> None:
        """能力名 1~128、消费方 1~64、理由 ≤255；越界即拒。"""
        CapabilityGrantCreateRequest(capability_name="a" * 128, consumer_key="c" * 64, note="n" * 255)
        with pytest.raises(ValidationError):
            CapabilityGrantCreateRequest(capability_name="", consumer_key="c")
        with pytest.raises(ValidationError):
            CapabilityGrantCreateRequest(capability_name="a" * 129, consumer_key="c")
        with pytest.raises(ValidationError):
            CapabilityGrantCreateRequest(capability_name="a", consumer_key="c" * 65)
        with pytest.raises(ValidationError):
            CapabilityGrantCreateRequest(capability_name="a", consumer_key="c", note="n" * 256)

    def test_defaults(self) -> None:
        """有效期缺省为空（长期有效）、理由缺省空串。"""
        request = CapabilityGrantCreateRequest(capability_name="platform.user.query", consumer_key="identity")

        assert request.expire_at is None
        assert request.note == ""

    def test_extra_forbidden(self) -> None:
        """契约模型拒收未声明字段。"""
        with pytest.raises(ValidationError):
            CapabilityGrantCreateRequest(capability_name="a", consumer_key="c", unknown=1)


class TestCapabilityGrantView(PlatformUnitCase):
    """内部授权视图。"""

    def test_grants_is_insertion_order_collection(self) -> None:
        """`grants` 落插入序并发集合，导出为 JSON 数组。"""
        item = CapabilityGrantViewItem(
            capability_name="platform.user.query",
            consumer_key="identity",
            domain="user",
            kind="read",
            expire_at=None,
        )
        view = CapabilityGrantViewResponse(provider="user", consumer=None, grants=[item, item])

        assert isinstance(view.grants, ConcurrentStableList)
        payload = view.model_dump(mode="json")
        assert len(payload["grants"]) == 2
        assert payload["grants"][0]["domain"] == "user"

    def test_extra_forbidden(self) -> None:
        """视图项拒收未声明字段（暴露面固定）。"""
        with pytest.raises(ValidationError):
            CapabilityGrantViewItem(
                capability_name="a",
                consumer_key="b",
                domain="user",
                kind="read",
                expire_at=None,
                note="不可见字段",
            )
