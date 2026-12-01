"""角色契约（Kiwi 3152）：请求与响应模型的取值域、边界与默认值。

`schemas/role.py` 覆盖角色 CRUD、用户分配、三类授权（菜单 / 字段 / 数据）与保存编排。契约用例只
校验模型口径（不涉库）：取值域闭集、必填与长度边界、雪花主键字符串化、集合字段空默认值。
"""

from __future__ import annotations

from datetime import datetime
from typing import get_args

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.role.schemas.role import (
    AssignedUserItem,
    PermType,
    PolicyType,
    RoleAssignedUsers,
    RoleAssignmentProfile,
    RoleAssignmentsRequest,
    RoleAssignmentsResult,
    RoleAssignRequest,
    RoleCreateRequest,
    RoleDataScopeEntryItem,
    RoleDataScopeEntryRequest,
    RoleDataScopes,
    RoleDetail,
    RoleFieldEntryRequest,
    RoleFields,
    RoleItem,
    RolePermissionEntryRequest,
    RolePermissions,
    RoleStatus,
    RoleType,
    RoleUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3152)

_CREATED = datetime(2026, 2, 3, 4, 5, 6)


class TestRoleValueDomains(PlatformUnitCase):
    """四组取值域闭集。"""

    async def test_role_status_values(self) -> None:
        """状态只有启用 / 停用。"""
        assert set(get_args(RoleStatus)) == {"enabled", "disabled"}

    async def test_permission_type_values(self) -> None:
        """授权三类：菜单 / 表单 / 权限码。"""
        assert set(get_args(PermType)) == {"menu", "form", "permission"}

    async def test_policy_type_values(self) -> None:
        """数据权限四类策略。"""
        assert set(get_args(PolicyType)) == {"select", "region", "match", "extension"}

    async def test_role_type_values(self) -> None:
        """角色类型含自定义、三类内置管理员与平台超管。"""
        assert set(get_args(RoleType)) == {"custom", "system", "security", "audit", "platform_admin"}


class TestRoleWriteContracts(PlatformUnitCase):
    """新建 / 修改请求的边界。"""

    async def test_create_defaults_to_enabled(self) -> None:
        """新建状态缺省启用，角色码与名称必填。"""
        request = RoleCreateRequest(code="ns_role", name="角色")

        assert request.status == "enabled"
        with pytest.raises(ValidationError):
            RoleCreateRequest.model_validate({"name": "角色"})
        with pytest.raises(ValidationError):
            RoleCreateRequest.model_validate({"code": "ns_role"})

    async def test_create_rejects_blank_and_overlong(self) -> None:
        """空串与超长角色码 / 名称一律拒收。"""
        with pytest.raises(ValidationError):
            RoleCreateRequest.model_validate({"code": "", "name": "角色"})
        with pytest.raises(ValidationError):
            RoleCreateRequest.model_validate({"code": "x" * 65, "name": "角色"})
        with pytest.raises(ValidationError):
            RoleCreateRequest.model_validate({"code": "ns_role", "name": "名" * 129})

    async def test_update_requires_positive_version(self) -> None:
        """修改请求版本必填且 ≥ 1，角色码可空（表示不改）。"""
        request = RoleUpdateRequest(name="角色", version=1)

        assert request.code is None
        with pytest.raises(ValidationError):
            RoleUpdateRequest.model_validate({"name": "角色"})
        with pytest.raises(ValidationError):
            RoleUpdateRequest.model_validate({"name": "角色", "version": 0})


class TestRoleResponseContracts(PlatformUnitCase):
    """列表行 / 详情的字段口径。"""

    async def test_item_stringifies_snowflake_id(self) -> None:
        """雪花主键一律字符串化输出（避免前端精度丢失）。"""
        item = RoleItem(
            id=1234567890123456789,
            code="ns_role",
            name="角色",
            status="enabled",
            role_type="custom",
            builtin=False,
            subject_count=3,
        )

        assert item.id == 1234567890123456789
        assert item.subject_count == 3

    async def test_detail_keeps_audit_columns(self) -> None:
        """详情含版本与审计四列，创建人 / 更新人可空。"""
        detail = RoleDetail(
            id=1,
            code="ns_role",
            name="角色",
            status="enabled",
            role_type="custom",
            builtin=False,
            subject_count=0,
            version=2,
            created_at=_CREATED,
            created_by=None,
            updated_at=_CREATED,
            updated_by=None,
        )

        assert detail.version == 2
        assert detail.created_by is None
        assert str(detail.id) == "1"

    async def test_assigned_user_item_stringifies_id(self) -> None:
        """已分配用户行的用户主键字符串化。"""
        item = AssignedUserItem(user_id=42, username="ns-user", name="测试用户", status="enabled")

        assert item.user_id == 42


class TestRoleCollectionContracts(PlatformUnitCase):
    """集合字段的空默认值与内联声明。"""

    async def test_assign_request_defaults_empty(self) -> None:
        """分配请求的用户清单缺省为空集合（不是 None）。"""
        request = RoleAssignRequest()

        assert isinstance(request.user_ids, ConcurrentStableList)
        assert not request.user_ids

    async def test_assigned_users_defaults_empty(self) -> None:
        """分配结果的清单缺省为空。"""
        assert not RoleAssignedUsers().items

    async def test_permissions_and_fields_default_empty(self) -> None:
        """授权 / 字段 / 数据权限响应清单缺省为空。"""
        assert not RolePermissions().items
        assert not RoleFields().items
        assert not RoleDataScopes().items


class TestRoleGrantEntryContracts(PlatformUnitCase):
    """三类授权条目的边界。"""

    async def test_permission_entry_rejects_zero_target(self) -> None:
        """授权目标必须为正，来源菜单缺省 0。"""
        entry = RolePermissionEntryRequest(perm_type="menu", target_id=5)

        assert entry.source_menu_id == 0
        with pytest.raises(ValidationError):
            RolePermissionEntryRequest.model_validate({"perm_type": "menu", "target_id": 0})
        with pytest.raises(ValidationError):
            RolePermissionEntryRequest.model_validate({"perm_type": "unknown", "target_id": 5})

    async def test_field_entry_defaults_visible_editable(self) -> None:
        """字段权限缺省可见可编辑，表单 / 字段主键须为正。"""
        entry = RoleFieldEntryRequest(form_id=1, field_id=2)

        assert (entry.visible, entry.editable, entry.source_menu_id) == (True, True, 0)
        with pytest.raises(ValidationError):
            RoleFieldEntryRequest.model_validate({"form_id": 0, "field_id": 2})
        with pytest.raises(ValidationError):
            RoleFieldEntryRequest.model_validate({"form_id": 1, "field_id": 0})

    async def test_data_scope_entry_requires_source_key(self) -> None:
        """字典标识必填非空，配置缺省为空集合。"""
        entry = RoleDataScopeEntryRequest(data_source_key="dept", policy_type="select")

        assert not entry.config
        with pytest.raises(ValidationError):
            RoleDataScopeEntryRequest.model_validate({"data_source_key": "", "policy_type": "select"})
        with pytest.raises(ValidationError):
            RoleDataScopeEntryRequest.model_validate({"data_source_key": "dept", "policy_type": "nope"})

    async def test_data_scope_item_echoes_config(self) -> None:
        """数据权限响应把结构化配置原样回带（插入序）。"""
        item = RoleDataScopeEntryItem(
            id=1,
            data_source_key="dept",
            policy_type="select",
            config=ConcurrentStableList([ConcurrentStableDict({"item_code": "a"})]),
        )

        assert [dict(row) for row in item.config] == [{"item_code": "a"}]
        assert item.id == 1


class TestRoleAssignmentsContracts(PlatformUnitCase):
    """保存编排请求 / 结果的分段语义。"""

    async def test_request_segments_default_none(self) -> None:
        """四段缺省全为 None（表示不改该段）。"""
        request = RoleAssignmentsRequest()

        assert request.role is None
        assert request.user_ids is None
        assert request.role_posts is None
        assert request.role_depts is None

    async def test_profile_version_required(self) -> None:
        """角色本体分段版本必填 ≥ 1，其余字段可空。"""
        profile = RoleAssignmentProfile(version=3)

        assert (profile.code, profile.name, profile.status) == (None, None, None)
        with pytest.raises(ValidationError):
            RoleAssignmentProfile.model_validate({})
        with pytest.raises(ValidationError):
            RoleAssignmentProfile.model_validate({"version": 0})

    async def test_result_requires_role_and_users(self) -> None:
        """结果必带生效后角色与用户清单，参与分段名缺省为空。"""
        detail = RoleDetail(
            id=1,
            code="ns_role",
            name="角色",
            status="enabled",
            role_type="custom",
            builtin=False,
            subject_count=0,
            version=1,
            created_at=_CREATED,
            created_by=None,
            updated_at=_CREATED,
            updated_by=None,
        )
        result = RoleAssignmentsResult(role=detail, users=RoleAssignedUsers())

        assert list(result.applied) == []
        with pytest.raises(ValidationError):
            RoleAssignmentsResult.model_validate({"users": {"items": []}})
