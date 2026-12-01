"""角色域值对象（Kiwi 3145）：六类 DTO 的模型转换、内置判定与冻结语义。

`dto.py` 的 `from_model` 是**唯一**的模型 → DTO 转换入口，只做字段拷贝（不查询、不遍历关系）；
本用例直接构造未落库的 ORM 实例喂进去，验证逐字段映射与「不可变」承诺。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.role import (
    PERM_TYPE_FORM,
    POLICY_TYPE_MATCH,
    ROLE_TYPE_CUSTOM,
    ROLE_TYPE_SYSTEM,
    SysDataScope,
    SysRole,
    SysRoleField,
    SysRolePermission,
)
from bms_platform.domains.role.dto import (
    AssignedUser,
    RoleDataScopeEntry,
    RoleDetailSnapshot,
    RoleFieldGrant,
    RolePermissionEntry,
    RoleSummary,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3145)

_CREATED = datetime(2026, 1, 2, 3, 4, 5)
"""固定创建时刻（显式给定，不依赖当前时间）。"""

_UPDATED = datetime(2026, 1, 3, 4, 5, 6)
"""固定更新时刻。"""


def _role(
    *,
    role_type: str = ROLE_TYPE_CUSTOM,
    role_id: int = 7,
    version: int = 3,
) -> SysRole:
    """构造未落库的角色实例（字段显式给定，便于逐字段比对）。

    Args:
        role_type: 角色类型。
        role_id: 角色主键。
        version: 乐观锁版本。

    Returns:
        SysRole: 角色实例（未 add / 未 flush）。
    """
    role = SysRole(code="ns-role", name="角色名", status="enabled", role_type=role_type)
    role.id = role_id
    role.version = version
    role.created_at = _CREATED
    role.created_by = 101
    role.updated_at = _UPDATED
    role.updated_by = 102
    return role


class TestRoleSummary(PlatformUnitCase):
    """角色摘要。"""

    async def test_from_model_copies_fields(self) -> None:
        """六个字段逐项拷贝、主键与名称原样。"""
        summary = RoleSummary.from_model(_role())

        assert (summary.id, summary.code, summary.name, summary.status) == (7, "ns-role", "角色名", "enabled")
        assert summary.role_type == ROLE_TYPE_CUSTOM

    async def test_custom_role_is_not_builtin(self) -> None:
        """自定义角色 `builtin` 为假。"""
        assert RoleSummary.from_model(_role()).builtin is False

    async def test_non_custom_role_is_builtin(self) -> None:
        """非 `custom` 一律视为内置（系统 / 安全 / 审计 / 平台超管）。"""
        for role_type in (ROLE_TYPE_SYSTEM, "security", "audit", "platform_admin"):
            assert RoleSummary.from_model(_role(role_type=role_type)).builtin is True

    async def test_summary_is_frozen(self) -> None:
        """摘要不可变（`dataclass(frozen=True)`）。"""
        summary = RoleSummary.from_model(_role())

        with pytest.raises(FrozenInstanceError):
            summary.name = "改不了"  # type: ignore[misc]


class TestRoleDetailSnapshot(PlatformUnitCase):
    """角色详情快照。"""

    async def test_from_model_copies_version_and_audit(self) -> None:
        """在摘要之上补版本与审计四列。"""
        detail = RoleDetailSnapshot.from_model(_role(version=9))

        assert isinstance(detail, RoleSummary)
        assert detail.version == 9
        assert (detail.created_at, detail.created_by) == (_CREATED, 101)
        assert (detail.updated_at, detail.updated_by) == (_UPDATED, 102)

    async def test_builtin_follows_role_type(self) -> None:
        """详情的内置判定与摘要同口径。"""
        assert RoleDetailSnapshot.from_model(_role(role_type=ROLE_TYPE_SYSTEM)).builtin is True

    async def test_audit_ids_accept_none(self) -> None:
        """创建人 / 更新人可空（系统初始化写入的行）。"""
        role = _role()
        role.created_by = None
        role.updated_by = None

        detail = RoleDetailSnapshot.from_model(role)

        assert detail.created_by is None
        assert detail.updated_by is None


class TestRolePermissionEntry(PlatformUnitCase):
    """授权条目。"""

    async def test_from_model_copies_four_fields(self) -> None:
        """授权行四字段逐项拷贝。"""
        row = SysRolePermission(role_id=7, perm_type=PERM_TYPE_FORM, target_id=55, source_menu_id=66)
        row.id = 88

        entry = RolePermissionEntry.from_model(row)

        assert (entry.id, entry.perm_type, entry.target_id, entry.source_menu_id) == (88, PERM_TYPE_FORM, 55, 66)

    async def test_entry_is_frozen(self) -> None:
        """授权条目不可变。"""
        row = SysRolePermission(role_id=7, perm_type=PERM_TYPE_FORM, target_id=55, source_menu_id=66)
        row.id = 1
        entry = RolePermissionEntry.from_model(row)

        with pytest.raises(FrozenInstanceError):
            entry.target_id = 2  # type: ignore[misc]


class TestRoleFieldGrant(PlatformUnitCase):
    """字段权限条目。"""

    async def test_from_model_keeps_both_flags(self) -> None:
        """可见 / 可编辑两态都按原值保留（不做「不可见即不可编辑」的推导）。"""
        row = SysRoleField(role_id=7, form_id=11, field_id=22, visible=False, editable=False, source_menu_id=0)
        row.id = 33

        grant = RoleFieldGrant.from_model(row)

        assert (grant.id, grant.form_id, grant.field_id) == (33, 11, 22)
        assert (grant.visible, grant.editable, grant.source_menu_id) == (False, False, 0)


class TestRoleDataScopeEntry(PlatformUnitCase):
    """数据权限条目。"""

    async def test_from_model_copies_config_as_stable_list(self) -> None:
        """结构化配置拷贝为插入序集合（不与 ORM 共用同一个可变容器）。"""
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"item_code": "a"})]
        )
        row = SysDataScope(mid=7, data_source_key="dept", policy_type=POLICY_TYPE_MATCH, config=config)
        row.id = 44

        entry = RoleDataScopeEntry.from_model(row)

        assert (entry.id, entry.data_source_key, entry.policy_type) == (44, "dept", POLICY_TYPE_MATCH)
        assert isinstance(entry.config, ConcurrentStableList)
        assert [dict(item) for item in entry.config] == [{"item_code": "a"}]

    async def test_empty_config_stays_empty(self) -> None:
        """空配置转成空集合（不是 None）。"""
        row = SysDataScope(mid=7, data_source_key="dept", policy_type=POLICY_TYPE_MATCH, config=ConcurrentStableList())
        row.id = 1

        entry = RoleDataScopeEntry.from_model(row)

        assert not entry.config
        assert isinstance(entry.config, ConcurrentStableList)


class TestAssignedUser(PlatformUnitCase):
    """已分配用户行（用户域投影，无 `from_model`）。"""

    async def test_direct_construction_and_freeze(self) -> None:
        """四字段直接构造且不可变。"""
        user = AssignedUser(user_id=5, username="ns-user", name="测试用户", status="enabled")

        assert (user.user_id, user.username, user.name, user.status) == (5, "ns-user", "测试用户", "enabled")
        with pytest.raises(FrozenInstanceError):
            user.status = "disabled"  # type: ignore[misc]

    async def test_declares_all_six_dtos(self) -> None:
        """`dto.__all__` 覆盖六类值对象。"""
        from bms_platform.domains.role import dto

        assert sorted(dto.__all__) == sorted(
            (
                "AssignedUser",
                "RoleDataScopeEntry",
                "RoleDetailSnapshot",
                "RoleFieldGrant",
                "RolePermissionEntry",
                "RoleSummary",
            )
        )
