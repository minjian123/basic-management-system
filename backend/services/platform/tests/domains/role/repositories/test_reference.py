"""角色授权引用探测（Kiwi 3151）：菜单 / 表单 / 权限码 / 字段四类引用计数。

`repositories/reference.py` 只做只读计数，供养护侧删除 / 停用前置校验（`40206`）使用。探测对象
（`sys_role_permission` / `sys_role_field`）在租户库；目标主键一律取命名空间派生的大整数，避免与
共享库他人的授权行相撞。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.role.repositories.reference import MetadataReferenceRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3151)


class TestMetadataReferenceRepository(PlatformTenantDbCase):
    """四类引用计数与软删排除。"""

    async def test_count_menu_refs_by_target_and_source(self) -> None:
        """菜单授权目标与「来源菜单」两条路径都计入。"""
        role = await self.create_role(suffix="mref")
        menu_id = self.user_id()
        await self.create_role_permission(role_id=int(role.id), target_id=menu_id, perm_type="menu")
        await self.create_role_permission(
            role_id=int(role.id), target_id=self.user_id() + 1, perm_type="form", source_menu_id=menu_id
        )
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_menu_refs(menu_id) == 2

    async def test_count_menu_refs_excludes_other_types(self) -> None:
        """只有 `perm_type=menu` 或来源匹配才算，权限码授权不计。"""
        role = await self.create_role(suffix="mref2")
        menu_id = self.user_id() + 2
        await self.create_role_permission(
            role_id=int(role.id), target_id=menu_id, perm_type="permission", source_menu_id=0
        )
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_menu_refs(menu_id) == 0

    async def test_count_form_refs(self) -> None:
        """表单授权目标与来源菜单指向该表单入口都计入。"""
        role = await self.create_role(suffix="fref")
        form_id = self.user_id() + 3
        await self.create_role_permission(role_id=int(role.id), target_id=form_id, perm_type="form")
        await self.create_role_permission(
            role_id=int(role.id), target_id=self.user_id() + 4, perm_type="form", source_menu_id=form_id
        )
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_form_refs(form_id) == 2

    async def test_count_permission_refs(self) -> None:
        """权限码授权只按目标计数（来源菜单不参与）。"""
        role = await self.create_role(suffix="pref")
        permission_id = self.user_id() + 5
        await self.create_role_permission(role_id=int(role.id), target_id=permission_id, perm_type="permission")
        await self.create_role_permission(
            role_id=int(role.id), target_id=self.user_id() + 6, perm_type="permission", source_menu_id=permission_id
        )
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_permission_refs(permission_id) == 1

    async def test_soft_deleted_rows_are_excluded(self) -> None:
        """软删行不计入（四类方法都以 `deleted_at IS NULL` 过滤）。"""
        role = await self.create_role(suffix="soft")
        target = self.user_id() + 7
        created = await self.create_role_permission(role_id=int(role.id), target_id=target, perm_type="menu")
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_menu_refs(target) == 1

        created.soft_delete()
        await self.session.commit()

        assert await repository.count_menu_refs(target) == 0

    async def test_count_field_refs_by_form(self) -> None:
        """按表单计数（`field_id` 缺省不在条件里）。"""
        role = await self.create_role(suffix="ff1")
        form_id = self.user_id() + 8
        await self.create_role_field(role_id=int(role.id), form_id=form_id, field_id=self.user_id() + 9)
        await self.create_role_field(role_id=int(role.id), form_id=form_id, field_id=self.user_id() + 10)
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_field_refs(form_id=form_id) == 2

    async def test_count_field_refs_by_field(self) -> None:
        """按字段计数（`form_id` 缺省不在条件里）。"""
        role = await self.create_role(suffix="ff2")
        field_id = self.user_id() + 11
        await self.create_role_field(role_id=int(role.id), form_id=self.user_id() + 12, field_id=field_id)
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_field_refs(field_id=field_id) == 1

    async def test_count_field_refs_by_both(self) -> None:
        """表单 + 字段同时限定（两条件都进 WHERE）。"""
        role = await self.create_role(suffix="ff3")
        form_id = self.user_id() + 13
        field_id = self.user_id() + 14
        await self.create_role_field(role_id=int(role.id), form_id=form_id, field_id=field_id)
        await self.create_role_field(role_id=int(role.id), form_id=form_id, field_id=self.user_id() + 15)
        repository = MetadataReferenceRepository(self.session)

        assert await repository.count_field_refs(form_id=form_id, field_id=field_id) == 1
