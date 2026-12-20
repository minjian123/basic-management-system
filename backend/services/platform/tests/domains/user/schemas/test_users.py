"""用户契约（Kiwi 3100）：形态校验 / 雪花主键字符串化 / 脱敏标记 / 分配分段默认值。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.user.schemas.users import (
    InternalUserItem,
    InternalUserQueryRequest,
    UserAdminCreateRequest,
    UserAssignmentPosts,
    UserAssignmentProfile,
    UserAssignmentsRequest,
    UserDetail,
    UserItem,
    UserResetTargetResult,
    UserUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3100)

_SNOWFLAKE = 1234567890123456789


class TestUserContract(PlatformUnitCase):
    """管理面 / 内部契约的字段口径。"""

    async def test_item_serializes_id_as_string(self) -> None:
        """列表行主键按十进制字符串输出（避免前端精度丢失），未登录时间为空。"""
        item = UserItem(id=_SNOWFLAKE, username="u1", name="张三", status="enabled")

        payload = item.model_dump(mode="json")

        assert payload["id"] == str(_SNOWFLAKE)
        assert payload["last_login_at"] is None

    async def test_query_request_defaults_and_bounds(self) -> None:
        """内部查询默认不限定集合与分页边界；页码 / 每页越界即拒。"""
        request = InternalUserQueryRequest()

        assert not request.ids
        assert request.page == 1
        assert request.size == 20
        assert request.role_id is None
        with pytest.raises(ValidationError):
            InternalUserQueryRequest(page=0)
        with pytest.raises(ValidationError):
            InternalUserQueryRequest(size=201)
        with pytest.raises(ValidationError):
            InternalUserQueryRequest(role_id=0)
        assert InternalUserQueryRequest(role_id=9).role_id == 9
        assert list(InternalUserQueryRequest(ids=ConcurrentStableList((1, 2))).ids) == [1, 2]

    async def test_admin_create_username_and_contact_patterns(self) -> None:
        """账号形态（首字符字母数字）与联系方式形态在契约层先拒。"""
        created = UserAdminCreateRequest(username="ab_1.c-d", name="张三")

        assert created.status == "enabled"
        assert created.pwd_reset_required is True
        with pytest.raises(ValidationError):
            UserAdminCreateRequest(username="-bad", name="张三")
        with pytest.raises(ValidationError):
            UserAdminCreateRequest(username="ok", name="张三", email="not-an-email")
        with pytest.raises(ValidationError):
            UserAdminCreateRequest(username="ok", name="张三", phone="abc")

    async def test_detail_declares_masked_contact_fields(self) -> None:
        """详情把手机号与邮箱登记为脱敏字段（`data:plain` 权限见明文）。"""
        assert sorted(UserDetail.masked_fields) == ["email", "phone"]

    async def test_assignments_segments_distinguish_none_and_empty(self) -> None:
        """分段语义：未出现为 None（不改），显式空集才是清空。"""
        request = UserAssignmentsRequest()

        assert request.profile is None
        assert request.role_ids is None
        assert request.user_posts is None
        assert request.user_depts is None
        cleared = UserAssignmentsRequest(role_ids=ConcurrentStableList())
        assert cleared.role_ids is not None
        assert not cleared.role_ids
        profile = UserAssignmentProfile(version=1)
        assert profile.status is None
        assert profile.name is None
        posts = UserAssignmentPosts()
        assert not posts.post_ids
        assert posts.primary_post_id is None

    async def test_update_request_version_required(self) -> None:
        """修改请求必须带乐观锁版本，版本低于 1 即拒。"""
        with pytest.raises(ValidationError):
            UserUpdateRequest(version=0)
        assert UserUpdateRequest(version=3).name is None

    async def test_reset_target_defaults(self) -> None:
        """重置目标未命中时各字段回落空值（调用侧据此统一防枚举）。"""
        result = UserResetTargetResult()

        assert result.found is False
        assert result.account == ""
        assert result.channel == ""
        assert result.target == ""
        assert result.deliverable is False
        assert result.user_id is None

    async def test_internal_item_returns_contact_raw(self) -> None:
        """服务间只读行原样返回联系方式，且不含口令与锁定字段。"""
        item = InternalUserItem(
            id=_SNOWFLAKE,
            username="u",
            name="n",
            status="enabled",
            phone="13800000000",
            email="u@example.com",
            locale="zh-CN",
        )

        payload = item.model_dump(mode="json")

        assert payload["phone"] == "13800000000"
        assert payload["email"] == "u@example.com"
        assert payload["locale"] == "zh-CN"
        assert "password_hash" not in payload
        assert "locked_until" not in payload
