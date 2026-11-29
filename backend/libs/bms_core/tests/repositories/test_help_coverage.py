"""帮助覆盖率台账快照（Kiwi 2757）：元数据链投影与缺链跳过。

为什么钉住：覆盖率引擎只吃这一份快照，投影错一处就得出错误的「帮助覆盖率」结论（漏算或虚高）：
① 动作行 = 按钮 → 权限码（业务码:动作码）→ 表单 → 菜单路径（多条路径去重排序）；
② 菜单行按 `sys_menu_form` 归集业务码，菜单缺链不影响其它菜单；
③ 缺归属的中间行（表单无业务、按钮无权限、模块缺业务码 / 产品键）一律跳过，不臆造；
④ 锚点复用跨五表的 `list_help_anchors`，与覆盖面同源。
"""

from __future__ import annotations

import hashlib

import pytest

from bms_core.models.platform.catalog import SysModule
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu, SysMenuForm
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.repositories.help_coverage import load_help_coverage_snapshot
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2757)


class _CoverageCase(DbCase):
    """公共前置：命名空间化的完整元数据链（含一条模块登记）。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """造链并记录主键与业务码。"""
        await super().setup_layer()
        suffix = "c" + hashlib.sha1(self.ns.prefix.encode("utf-8")).hexdigest()[:8]
        self.suffix = suffix
        self.business_code = f"biz_{suffix}"
        self.action_code = f"act_{suffix}"
        self.business = SysBusiness(form_key=f"biz_{suffix}", code=self.business_code, name="业务")
        self.action = SysAction(
            form_key=f"act_{suffix}", code=self.action_code, name="动作", help_key=f"platform::{self.action_code}::"
        )
        self.db.add_all([self.business, self.action])
        await self.db.flush()
        self.permission = SysPermission(business_id=self.business.id, action_id=self.action.id)
        self.form = SysForm(business_id=self.business.id, component=f"form_{suffix}", help_key="f")
        self.menu = SysMenu(name="菜单", path=f"/{suffix}", help_key="m")
        self.module = SysModule(
            module_key=self.suffix,
            name="模块",
            table_prefix=f"{suffix}_",
            event_domain=self.suffix,
            business_code=self.business_code,
            product_key="demo",
        )
        self.db.add_all([self.permission, self.form, self.menu, self.module])
        await self.db.flush()
        self.menu_form = SysMenuForm(menu_id=self.menu.id, form_id=self.form.id)
        self.button = SysButton(
            form_id=self.form.id, permission_id=self.permission.id, name="按钮", type="primary", help_key="b"
        )
        self.field = SysField(form_id=self.form.id, field_key="name", name="名称", type="string", help_key="d")
        self.db.add_all([self.menu_form, self.button, self.field])
        await self.db.flush()

    async def cleanup_layer(self) -> None:
        """软删本用例造的行。"""
        rows = [
            (SysBusiness, self.business.id),
            (SysAction, self.action.id),
            (SysPermission, self.permission.id),
            (SysForm, self.form.id),
            (SysMenu, self.menu.id),
            (SysMenuForm, self.menu_form.id),
            (SysButton, self.button.id),
            (SysField, self.field.id),
            (SysModule, self.module.id),
        ]
        for model, item_id in rows:
            row = await self.db.get(model, item_id)
            if row is not None and row.deleted_at is None:
                row.soft_delete()
        await self.db.flush()
        await super().cleanup_layer()


class TestSnapshot(_CoverageCase):
    """快照投影：动作 / 菜单 / 模块 / 参考行 / 锚点。"""

    async def test_action_row_carries_permission_and_path(self) -> None:
        """动作行带业务码、动作码、菜单路径与动作码兜底锚点。"""
        snapshot = await load_help_coverage_snapshot(self.db)
        mine = [row for row in snapshot.actions if row.model_id == self.button.id]

        assert len(mine) == 1
        assert (mine[0].business_code, mine[0].action_code) == (self.business_code, self.action_code)
        assert list(mine[0].menu_paths) == [self.menu.path]
        assert mine[0].fallback_help_key == f"platform::{self.action_code}::"

    async def test_menu_row_aggregates_business_codes(self) -> None:
        """菜单行按关联表单归集业务码（去重排序）。"""
        snapshot = await load_help_coverage_snapshot(self.db)
        mine = [row for row in snapshot.menus if row.model_id == self.menu.id]

        assert len(mine) == 1
        assert list(mine[0].business_codes) == [self.business_code]

    async def test_module_row_requires_business_and_product(self) -> None:
        """模块行带业务码 / 产品键 / 模块键，并标已登记。"""
        snapshot = await load_help_coverage_snapshot(self.db)
        mine = [row for row in snapshot.modules if row.module_key == self.suffix]

        assert len(mine) == 1
        assert (mine[0].business_code, mine[0].product_key, mine[0].registered) == (self.business_code, "demo", True)

    async def test_reference_rows_cover_form_and_field(self) -> None:
        """参考行含表单与字段两类锚点。"""
        snapshot = await load_help_coverage_snapshot(self.db)
        mine = [row for row in snapshot.reference_rows if row.business_code == self.business_code]

        assert {row.kind for row in mine} == {"form", "field"}

    async def test_anchors_and_business_codes_with_permission(self) -> None:
        """锚点与「已配权限的业务码」两个派生清单都产出。"""
        snapshot = await load_help_coverage_snapshot(self.db)

        assert any(row.help_key == "m" for row in snapshot.anchors)
        assert self.business_code in snapshot.business_codes_with_permission
        assert any(row.action_code == self.action_code for row in snapshot.action_fallbacks)


class TestSkippedRows(_CoverageCase):
    """缺链行跳过：不臆造动作 / 菜单 / 模块 / 参考行。"""

    async def test_button_without_permission_is_skipped(self) -> None:
        """按钮指向不存在的权限即跳过（无权限码不构成动作行）。"""
        orphan = SysButton(form_id=self.form.id, permission_id=999999999, name="孤儿按钮", type="primary", help_key="x")
        self.db.add(orphan)
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)

            assert all(row.model_id != orphan.id for row in snapshot.actions)
        finally:
            orphan.soft_delete()
            await self.db.flush()

    async def test_form_without_business_is_skipped(self) -> None:
        """表单缺业务归属即跳过（既不进参考行也不参与菜单归集）。"""
        orphan_form = SysForm(business_id=999999999, component=f"orphan_{self.suffix}", help_key="y")
        self.db.add(orphan_form)
        await self.db.flush()
        orphan_link = SysMenuForm(menu_id=self.menu.id, form_id=orphan_form.id)
        self.db.add(orphan_link)
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)
            menu_row = next(row for row in snapshot.menus if row.model_id == self.menu.id)

            assert list(menu_row.business_codes) == [self.business_code]
            assert all(row.help_key != "y" for row in snapshot.reference_rows)
        finally:
            orphan_link.soft_delete()
            orphan_form.soft_delete()
            await self.db.flush()

    async def test_menu_link_to_missing_menu_is_skipped(self) -> None:
        """菜单关联指向不存在的菜单时跳过该关联（不产生空路径）。"""
        orphan_link = SysMenuForm(menu_id=999999999, form_id=self.form.id)
        self.db.add(orphan_link)
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)
            mine = [row for row in snapshot.actions if row.model_id == self.button.id]

            assert list(mine[0].menu_paths) == [self.menu.path]
        finally:
            orphan_link.soft_delete()
            await self.db.flush()

    async def test_module_without_business_or_product_is_skipped(self) -> None:
        """模块缺业务码或产品键即跳过（无法归属到覆盖率分组）。"""
        orphan_module = SysModule(
            module_key=f"o_{self.suffix}",
            name="孤儿模块",
            table_prefix="o_",
            event_domain="o",
        )
        self.db.add(orphan_module)
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)

            assert all(row.module_key != orphan_module.module_key for row in snapshot.modules)
        finally:
            orphan_module.soft_delete()
            await self.db.flush()


class TestBranchEdges(_CoverageCase):
    """分支边角：重复业务码、缺动作的权限、孤儿表单下的按钮 / 字段、一表多菜单。"""

    async def test_duplicate_business_and_missing_action(self) -> None:
        """同一业务码的第二个权限不重复计入；缺动作的权限被跳过。"""
        duplicate = SysPermission(business_id=self.business.id, action_id=self.action.id)
        orphan_action = SysPermission(business_id=self.business.id, action_id=999999999)
        self.db.add_all([duplicate, orphan_action])
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)

            assert list(snapshot.business_codes_with_permission).count(self.business_code) == 1
        finally:
            duplicate.soft_delete()
            orphan_action.soft_delete()
            await self.db.flush()

    async def test_orphan_form_children_are_skipped(self) -> None:
        """孤儿表单下的按钮 / 字段都不产行动作行与参考行。"""
        orphan_form = SysForm(business_id=999999999, component=f"orphan2_{self.suffix}", help_key="z")
        self.db.add(orphan_form)
        await self.db.flush()
        orphan_button = SysButton(
            form_id=orphan_form.id, permission_id=self.permission.id, name="孤儿按钮", type="primary", help_key="z1"
        )
        orphan_field = SysField(form_id=orphan_form.id, field_key="k", name="孤儿字段", type="string", help_key="z2")
        self.db.add_all([orphan_button, orphan_field])
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)

            assert all(row.model_id != orphan_button.id for row in snapshot.actions)
            assert all(row.help_key != "z2" for row in snapshot.reference_rows)
        finally:
            for row in (orphan_button, orphan_field, orphan_form):
                row.soft_delete()
            await self.db.flush()

    async def test_form_linked_to_two_menus_and_menu_with_two_forms(self) -> None:
        """同一表单挂两个菜单、同一菜单挂两个同业务表单（路径与业务码都去重）。"""
        second_menu = SysMenu(name="第二菜单", path=f"/{self.suffix}-2", help_key="m2")
        second_form = SysForm(business_id=self.business.id, component=f"form2_{self.suffix}", help_key="f2")
        self.db.add_all([second_menu, second_form])
        await self.db.flush()
        links = [
            SysMenuForm(menu_id=second_menu.id, form_id=self.form.id),
            SysMenuForm(menu_id=self.menu.id, form_id=second_form.id),
        ]
        self.db.add_all(links)
        await self.db.flush()
        try:
            snapshot = await load_help_coverage_snapshot(self.db)
            action_row = next(row for row in snapshot.actions if row.model_id == self.button.id)
            menu_row = next(row for row in snapshot.menus if row.model_id == self.menu.id)

            assert list(action_row.menu_paths) == sorted([self.menu.path, second_menu.path])
            assert list(menu_row.business_codes) == [self.business_code]
        finally:
            for row in (*links, second_menu, second_form):
                row.soft_delete()
            await self.db.flush()
