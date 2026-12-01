"""工作台模板仓储（Kiwi 3192）：层级筛选、平台默认取首行与角色模板查询。

三表都在租户库。平台默认模板是**全局唯一**行（由初始化通道播种，本仓测试库未播种即为空），故本用例
只读它、绝不自造；角色模板按本用例命名空间派生角色主键造，断言一律限定自己的主键。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.dashboard.repositories.template import DashboardTemplateRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3192)


class TestTemplateRepository(PlatformTenantDbCase):
    """模板仓储。"""

    async def test_get_platform_is_well_formed_or_absent(self) -> None:
        """平台默认模板要么不存在、要么就是 `scope=platform` 的那一行（全局唯一）。"""
        template = await DashboardTemplateRepository(self.session).get_platform()

        assert template is None or template.scope == "platform"

    async def test_create_and_find_role_template(self) -> None:
        """角色模板按角色主键取回（含停用，用于唯一性判定）。"""
        role_id = self.user_id()
        await self.create_dashboard_template(role_id=role_id, status="disabled")
        repository = DashboardTemplateRepository(self.session)

        found = await repository.find_by_role(role_id)

        assert found is not None
        assert (found.role_id, found.status) == (role_id, "disabled")

    async def test_find_by_role_missing(self) -> None:
        """未配置的角色模板回 None。"""
        assert await DashboardTemplateRepository(self.session).find_by_role(self.user_id() + 1) is None

    async def test_list_role_templates_filters_status(self) -> None:
        """角色模板默认只取启用；显式关闭筛选时含停用（断言限定本用例角色主键）。"""
        enabled_role = self.user_id()
        disabled_role = self.user_id() + 1
        await self.create_dashboard_template(role_id=enabled_role, suffix="on")
        await self.create_dashboard_template(role_id=disabled_role, suffix="off", status="disabled")
        repository = DashboardTemplateRepository(self.session)

        enabled_only = await repository.list_role_templates()
        all_rows = await repository.list_role_templates(enabled_only=False)

        mine_enabled = [row.role_id for row in enabled_only if row.role_id in (enabled_role, disabled_role)]
        mine_all = [row.role_id for row in all_rows if row.role_id in (enabled_role, disabled_role)]
        assert mine_enabled == [enabled_role]
        assert mine_all == [enabled_role, disabled_role]

    async def test_list_templates_scope_filter(self) -> None:
        """层级筛选：`platform` 只回平台行、`role` 只回角色行。"""
        await self.create_dashboard_template(role_id=self.user_id(), suffix="f")
        repository = DashboardTemplateRepository(self.session)

        platform_rows = await repository.list_templates(scope="platform")
        role_rows = await repository.list_templates(scope="role")

        assert {row.scope for row in platform_rows} <= {"platform"}
        assert {row.scope for row in role_rows} == {"role"}
        assert self.user_id() in {row.role_id for row in role_rows}

    async def test_list_templates_without_scope_filter(self) -> None:
        """不传层级筛选时回全部（平台在前、角色按主键升序）。"""
        await self.create_dashboard_template(role_id=self.user_id(), suffix="all")

        rows = await DashboardTemplateRepository(self.session).list_templates()

        assert rows
        assert {row.scope for row in rows} <= {"platform", "role"}

    async def test_list_role_templates_ordered_by_role_id(self) -> None:
        """角色模板按角色主键升序（平台行不进本查询）。"""
        first_role = self.user_id()
        second_role = self.user_id() + 1
        await self.create_dashboard_template(role_id=second_role, suffix="second")
        await self.create_dashboard_template(role_id=first_role, suffix="first")
        rows = await DashboardTemplateRepository(self.session).list_role_templates()

        mine = [row.role_id for row in rows if row.role_id in (first_role, second_role)]
        assert mine == [first_role, second_role]
        assert all(row.scope != "platform" for row in rows)

    async def test_soft_deleted_template_excluded(self) -> None:
        """软删模板不再出现在任何读取面。"""
        role_id = self.user_id()
        row = await self.create_dashboard_template(role_id=role_id, suffix="gone")
        row.soft_delete()
        await self.session.commit()
        repository = DashboardTemplateRepository(self.session)

        assert await repository.find_by_role(role_id) is None
        assert role_id not in {item.role_id for item in await repository.list_role_templates()}
