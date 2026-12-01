"""角色仓储（Kiwi 3150）：五表取数、筛选分页与全量覆盖写。

`repositories/role.py` 覆盖 `sys_role` / `sys_user_role` / `sys_role_permission` / `sys_role_field` /
`sys_data_scope` 五表。共享租户库有历史行，故所有「全表口径」断言一律按主键集合或命名空间限定。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.platform.role import (
    PERM_TYPE_MENU,
    POLICY_TYPE_SELECT,
    SysDataScope,
    SysRole,
    SysRoleField,
    SysRolePermission,
    SysUserRole,
)
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.role.repositories.role import (
    DataScopeRepository,
    RoleFieldRepository,
    RolePermissionRepository,
    RoleRepository,
    UserRoleRepository,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3150)

_EXPLICIT_NOW = datetime(2026, 3, 4, 5, 6, 7)
"""显式给定的软删时刻（覆盖 `now` 入参分支，不依赖当前时间）。"""


def _page(*, page: int = 1, size: int = 10, order_by: str | None = None) -> BasePageQuery:
    """构造页码分页请求。

    Args:
        page: 页码（从 1 起）。
        size: 每页条数。
        order_by: 排序字段。

    Returns:
        BasePageQuery: 分页请求。
    """
    return BasePageQuery(page=page, size=size, order_by=order_by)


class TestRoleRepository(PlatformTenantDbCase):
    """`sys_role`：按码取数、筛选分页与导出分批。"""

    async def test_get_by_code_hit_and_miss(self) -> None:
        """按码命中返回行，未命中返回 None。"""
        await self.create_role(suffix="hit")
        repository = RoleRepository(self.session)

        assert (await repository.get_by_code(self.ns.code("hit"))) is not None
        assert await repository.get_by_code(self.ns.code("miss")) is None

    async def test_list_by_ids_empty_and_ordered(self) -> None:
        """空集合直接返回空；非空按主键升序。"""
        first = await self.create_role(suffix="i1")
        second = await self.create_role(suffix="i2")
        repository = RoleRepository(self.session)

        assert not await repository.list_by_ids(ConcurrentStableSet())
        rows = await repository.list_by_ids(ConcurrentStableSet({int(second.id), int(first.id)}))

        assert [row.id for row in rows] == sorted([int(first.id), int(second.id)])

    async def test_list_existing_codes(self) -> None:
        """空集合返回空集合；命中只含已存在码。"""
        await self.create_role(suffix="code")
        repository = RoleRepository(self.session)

        assert not await repository.list_existing_codes(ConcurrentStableList())
        found = await repository.list_existing_codes(
            ConcurrentStableList((self.ns.code("code"), self.ns.code("absent")))
        )

        assert list(found) == [self.ns.code("code")]

    async def test_list_enabled_excludes_disabled(self) -> None:
        """启用清单含启用的本用例角色、不含停用的。"""
        enabled = await self.create_role(suffix="on")
        disabled = await self.create_role(suffix="off", status="disabled")
        rows = await RoleRepository(self.session).list_enabled()
        ids = {int(row.id) for row in rows}

        assert int(enabled.id) in ids
        assert int(disabled.id) not in ids
        assert all(row.status == "enabled" for row in rows)

    async def test_list_filtered_keyword_is_case_insensitive(self) -> None:
        """关键字对角色码 / 名称大小写不敏感（名称按命名空间派生，避免共享库同名行挤占分页窗口）。"""
        marker = self.ns.code("mixedcase")
        created = await self.create_role(suffix="case", name=marker)
        repository = RoleRepository(self.session)

        by_name = await repository.list_filtered(_page(), keyword=marker.upper())
        by_code = await repository.list_filtered(_page(), keyword=self.ns.prefix.upper())

        assert int(created.id) in {int(row.id) for row in by_name}
        assert int(created.id) in {int(row.id) for row in by_code}

    async def test_list_filtered_status_and_ids(self) -> None:
        """状态精确、主键集合限定可叠加。"""
        keep = await self.create_role(suffix="keep")
        await self.create_role(suffix="drop")
        repository = RoleRepository(self.session)

        rows = await repository.list_filtered(_page(), status="enabled", ids=ConcurrentStableList((int(keep.id),)))

        assert [row.id for row in rows] == [int(keep.id)]

    async def test_list_filtered_sorts_by_whitelisted_field(self) -> None:
        """排序走白名单字段（按名称倒序）。"""
        await self.create_role(suffix="a", name=f"{self.ns.prefix}-A")
        await self.create_role(suffix="b", name=f"{self.ns.prefix}-B")
        rows = await RoleRepository(self.session).list_filtered(_page(order_by="name"), keyword=self.ns.prefix)

        assert [row.name for row in rows] == [f"{self.ns.prefix}-B", f"{self.ns.prefix}-A"]

    async def test_list_filtered_ignores_unknown_sort(self) -> None:
        """非白名单排序字段被忽略（回落主键升序，不报错）。"""
        await self.create_role(suffix="s1")
        await self.create_role(suffix="s2")
        rows = await RoleRepository(self.session).list_filtered(_page(order_by="not_a_column"), keyword=self.ns.prefix)

        assert len(rows) == 2

    async def test_count_filtered_matches_list(self) -> None:
        """计数与列表同口径（同一筛选条件）。"""
        await self.create_role(suffix="c1")
        await self.create_role(suffix="c2", status="disabled")
        repository = RoleRepository(self.session)

        assert await repository.count_filtered(keyword=self.ns.prefix) == 2
        assert await repository.count_filtered(keyword=self.ns.prefix, status="enabled") == 1

    async def test_list_export_chunk_without_order_and_with_offset(self) -> None:
        """导出分批：不传排序字段走无排序分支，offset / limit 生效。"""
        for suffix in ("e1", "e2", "e3"):
            await self.create_role(suffix=suffix)
        repository = RoleRepository(self.session)

        rows = await repository.list_export_chunk(keyword=self.ns.prefix, order_by=None, offset=1, limit=1)

        assert len(rows) == 1

    async def test_list_export_chunk_with_order(self) -> None:
        """导出分批传排序字段时按该字段排序（末尾主键升序稳定）。"""
        await self.create_role(suffix="o1", name=f"{self.ns.prefix}-1")
        await self.create_role(suffix="o2", name=f"{self.ns.prefix}-2")
        repository = RoleRepository(self.session)

        rows = await repository.list_export_chunk(
            keyword=self.ns.prefix, order_by="name", order="desc", offset=0, limit=10
        )

        assert [row.name for row in rows] == [f"{self.ns.prefix}-2", f"{self.ns.prefix}-1"]

    async def test_flush_persists_pending_change(self) -> None:
        """`flush` 把同事务内的属性改动落库（服务层直接改 ORM 后调用）。"""
        created = await self.create_role(suffix="flush")
        repository = RoleRepository(self.session)
        created.name = "改后名称"

        await repository.flush()

        reloaded = await self.session.get(SysRole, created.id, populate_existing=True)
        assert reloaded is not None
        assert reloaded.name == "改后名称"


class TestUserRoleRepository(PlatformTenantDbCase):
    """`sys_user_role`：分配读写、全量覆盖软删与恢复。"""

    async def test_reads_by_role_and_user(self) -> None:
        """按角色 / 用户两个方向读、计数与生效行查询。"""
        role = await self.create_role(suffix="ur")
        user = await self.create_user(suffix="ur")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        assert [row.user_id for row in await repository.list_by_role(int(role.id))] == [int(user.id)]
        assert await repository.list_user_ids_by_role(int(role.id)) == [int(user.id)]
        assert await repository.list_role_ids_by_user(int(user.id)) == [int(role.id)]
        assert await repository.count_by_role(int(role.id)) == 1
        assert await repository.count_by_user(int(user.id)) == 1
        assert len(await repository.list_by_user(int(user.id))) == 1
        assert (await repository.get_by_role_user(int(role.id), int(user.id))) is not None

    async def test_get_by_role_user_miss(self) -> None:
        """未分配返回 None。"""
        repository = UserRoleRepository(self.session)

        assert await repository.get_by_role_user(1, 2) is None

    async def test_soft_delete_by_user_except_keeps_selected(self) -> None:
        """全量覆盖先删：保留集合内的行不动、集合外软删（显式 `now`）。"""
        user = await self.create_user(suffix="keep")
        keep = await self.create_role(suffix="k")
        drop = await self.create_role(suffix="d")
        kept_row = await self.create_user_role(role_id=int(keep.id), user_id=int(user.id))
        dropped_row = await self.create_user_role(role_id=int(drop.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        await repository.soft_delete_by_user_except(
            int(user.id), ConcurrentStableSet({int(keep.id)}), now=_EXPLICIT_NOW
        )

        kept = await self.session.get(SysUserRole, kept_row.id, populate_existing=True)
        dropped = await self.session.get(SysUserRole, dropped_row.id, populate_existing=True)
        assert kept is not None and kept.deleted_at is None
        assert dropped is not None and dropped.deleted_at == _EXPLICIT_NOW

    async def test_soft_delete_by_user_except_empty_keep_deletes_all(self) -> None:
        """保留集合为空时全部软删（`keep_role_ids` 空集分支），时间缺省取当前 UTC。"""
        user = await self.create_user(suffix="all")
        role = await self.create_role(suffix="r")
        row = await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        await repository.soft_delete_by_user_except(int(user.id), ConcurrentStableSet())

        reloaded = await self.session.get(SysUserRole, row.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at is not None

    async def test_soft_delete_by_role_except(self) -> None:
        """按角色方向的全量覆盖软删（保留集合内不动）。"""
        role = await self.create_role(suffix="rb")
        keep_user = await self.create_user(suffix="ku")
        drop_user = await self.create_user(suffix="du")
        kept_row = await self.create_user_role(role_id=int(role.id), user_id=int(keep_user.id))
        dropped_row = await self.create_user_role(role_id=int(role.id), user_id=int(drop_user.id))
        repository = UserRoleRepository(self.session)

        await repository.soft_delete_by_role_except(int(role.id), ConcurrentStableSet({int(keep_user.id)}))

        kept = await self.session.get(SysUserRole, kept_row.id, populate_existing=True)
        dropped = await self.session.get(SysUserRole, dropped_row.id, populate_existing=True)
        assert kept is not None and kept.deleted_at is None
        assert dropped is not None and dropped.deleted_at is not None

    async def test_soft_delete_by_role_except_empty_keep(self) -> None:
        """保留集合为空时该角色分配全部软删。"""
        role = await self.create_role(suffix="rb2")
        user = await self.create_user(suffix="rb2u")
        row = await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        await repository.soft_delete_by_role_except(int(role.id), ConcurrentStableSet(), now=_EXPLICIT_NOW)

        reloaded = await self.session.get(SysUserRole, row.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at == _EXPLICIT_NOW

    async def test_delete_by_role_soft_deletes_all(self) -> None:
        """按角色批量软删全部分配行。"""
        role = await self.create_role(suffix="del")
        user = await self.create_user(suffix="del")
        row = await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        await repository.delete_by_role(int(role.id))

        reloaded = await self.session.get(SysUserRole, row.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at is not None

    async def test_soft_delete_by_role_user_and_restore(self) -> None:
        """单条解绑命中即软删，重复解绑返回假；软删行可恢复，恢复不存在的行返回假。"""
        role = await self.create_role(suffix="one")
        user = await self.create_user(suffix="one")
        row = await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        repository = UserRoleRepository(self.session)

        assert await repository.soft_delete_by_role_user(int(role.id), int(user.id)) is True
        assert await repository.soft_delete_by_role_user(int(role.id), int(user.id)) is False
        deleted = await repository.get_deleted_by_role_user(int(role.id), int(user.id))
        assert deleted is not None and int(deleted.id) == int(row.id)

        assert await repository.restore(int(row.id)) is True
        assert await repository.restore(int(row.id) + 1_000_000) is False
        restored = await self.session.get(SysUserRole, row.id, populate_existing=True)
        assert restored is not None and restored.deleted_at is None

    async def test_list_filtered_by_role_filters_user_fields(self) -> None:
        """按角色分页：用户账号 / 姓名关键字与状态经同库子查询过滤。"""
        role = await self.create_role(suffix="filt")
        matched = await self.create_user(suffix="match", name=f"{self.ns.prefix}-匹配")
        unmatched = await self.create_user(suffix="other", status="disabled")
        await self.create_user_role(role_id=int(role.id), user_id=int(matched.id))
        await self.create_user_role(role_id=int(role.id), user_id=int(unmatched.id))
        repository = UserRoleRepository(self.session)

        by_keyword = await repository.list_filtered_by_role(int(role.id), _page(), keyword=self.ns.code("match"))
        by_status = await repository.list_filtered_by_role(int(role.id), _page(), status="disabled")

        assert [int(row.user_id) for row in by_keyword] == [int(matched.id)]
        assert [int(row.user_id) for row in by_status] == [int(unmatched.id)]
        assert await repository.count_filtered_by_role(int(role.id), keyword=self.ns.code("match")) == 1
        assert await repository.count_filtered_by_role(int(role.id)) == 2

    async def test_list_filtered_by_role_without_filters(self) -> None:
        """不带关键字 / 状态时不走子查询（条件只有角色主键）。"""
        role = await self.create_role(suffix="plain")
        user = await self.create_user(suffix="plain")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        rows = await UserRoleRepository(self.session).list_filtered_by_role(int(role.id), _page())

        assert [int(row.user_id) for row in rows] == [int(user.id)]


class TestGrantRepositories(PlatformTenantDbCase):
    """授权 / 字段权限 / 数据权限三表的取数与批量软删。"""

    async def test_permission_repository(self) -> None:
        """按角色与按角色集合取授权行（空集合返回空），批量软删生效。"""
        role = await self.create_role(suffix="perm")
        created = await self.create_role_permission(role_id=int(role.id), target_id=101)
        repository = RolePermissionRepository(self.session)

        assert [int(row.id) for row in await repository.list_by_role(int(role.id))] == [int(created.id)]
        assert not await repository.list_by_roles(ConcurrentStableSet())
        assert [int(row.id) for row in await repository.list_by_roles(ConcurrentStableSet({int(role.id)}))] == [
            int(created.id)
        ]

        await repository.delete_by_role(int(role.id), now=_EXPLICIT_NOW)
        reloaded = await self.session.get(SysRolePermission, created.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at == _EXPLICIT_NOW
        assert not await repository.list_by_role(int(role.id))

    async def test_field_repository(self) -> None:
        """按角色与按角色集合取字段权限行，批量软删生效（缺省取当前 UTC）。"""
        role = await self.create_role(suffix="field")
        created = await self.create_role_field(role_id=int(role.id), form_id=11, field_id=22)
        repository = RoleFieldRepository(self.session)

        assert [int(row.id) for row in await repository.list_by_role(int(role.id))] == [int(created.id)]
        assert not await repository.list_by_roles(ConcurrentStableSet())
        assert len(await repository.list_by_roles(ConcurrentStableSet({int(role.id)}))) == 1

        await repository.delete_by_role(int(role.id))
        reloaded = await self.session.get(SysRoleField, created.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at is not None

    async def test_data_scope_repository_uses_mid(self) -> None:
        """数据权限按 `mid`（主表 = 角色）取数与软删。"""
        role = await self.create_role(suffix="scope")
        created = await self.create_data_scope(role_id=int(role.id), data_source_key="dept")
        repository = DataScopeRepository(self.session)

        assert [int(row.id) for row in await repository.list_by_role(int(role.id))] == [int(created.id)]
        assert not await repository.list_by_roles(ConcurrentStableSet())
        assert len(await repository.list_by_roles(ConcurrentStableSet({int(role.id)}))) == 1

        await repository.delete_by_role(int(role.id), now=_EXPLICIT_NOW)
        reloaded = await self.session.get(SysDataScope, created.id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at == _EXPLICIT_NOW

    async def test_data_scope_policy_type_roundtrip(self) -> None:
        """策略类型与配置按原值落库回读。"""
        role = await self.create_role(suffix="scope2")
        created = await self.create_data_scope(
            role_id=int(role.id), data_source_key="role", policy_type=POLICY_TYPE_SELECT
        )

        reloaded = await self.session.get(SysDataScope, created.id, populate_existing=True)

        assert reloaded is not None
        assert reloaded.policy_type == POLICY_TYPE_SELECT
        assert reloaded.data_source_key == "role"

    async def test_permission_rows_keep_perm_type(self) -> None:
        """授权行保留授权类型与来源菜单。"""
        role = await self.create_role(suffix="perm2")
        created = await self.create_role_permission(
            role_id=int(role.id), target_id=7, perm_type=PERM_TYPE_MENU, source_menu_id=0
        )

        reloaded = await self.session.get(SysRolePermission, created.id, populate_existing=True)

        assert reloaded is not None
        assert (reloaded.perm_type, reloaded.target_id, reloaded.source_menu_id) == (PERM_TYPE_MENU, 7, 0)
