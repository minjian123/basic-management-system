"""用户扩展契约（Kiwi 3105）：新增与更新的长度边界 / 列表容器。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.user.schemas.user_extension import (
    UserExtensionCreateRequest,
    UserExtensionItem,
    UserExtensionList,
    UserExtensionUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3105)

_SNOWFLAKE = 1234567890123456789


class TestUserExtensionContract(PlatformUnitCase):
    """用户扩展信息契约。"""

    async def test_create_request_user_id_must_be_positive(self) -> None:
        """用户主键必须为正（雪花 id）。"""
        request = UserExtensionCreateRequest(user_id=_SNOWFLAKE, label="vip")

        assert request.remark is None
        with pytest.raises(ValidationError):
            UserExtensionCreateRequest(user_id=0, label="vip")

    async def test_label_length_bounds(self) -> None:
        """标签 1~64 字符，空与超长都拒。"""
        with pytest.raises(ValidationError):
            UserExtensionCreateRequest(user_id=1, label="")
        with pytest.raises(ValidationError):
            UserExtensionCreateRequest(user_id=1, label="x" * 65)
        with pytest.raises(ValidationError):
            UserExtensionUpdateRequest(label="")
        assert UserExtensionUpdateRequest(label="ok").remark is None

    async def test_item_serializes_ids_and_time(self) -> None:
        """行契约的 id / user_id 按字符串输出，时间为必填。"""
        now = datetime.now(UTC).replace(tzinfo=None)
        item = UserExtensionItem(
            id=_SNOWFLAKE,
            user_id=_SNOWFLAKE + 1,
            label="vip",
            remark=None,
            created_at=now,
            updated_at=now,
        )

        payload = item.model_dump(mode="json")

        assert payload["id"] == str(_SNOWFLAKE)
        assert payload["user_id"] == str(_SNOWFLAKE + 1)
        assert payload["remark"] is None

    async def test_list_holds_items_in_order(self) -> None:
        """列表容器保序。"""
        now = datetime.now(UTC).replace(tzinfo=None)
        first = UserExtensionItem(id=1, user_id=2, label="a", remark=None, created_at=now, updated_at=now)
        second = UserExtensionItem(id=3, user_id=2, label="b", remark=None, created_at=now, updated_at=now)

        payload = UserExtensionList(items=ConcurrentStableList((first, second))).model_dump(mode="json")

        assert [item["label"] for item in payload["items"]] == ["a", "b"]
