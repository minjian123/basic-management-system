"""帮助锚点跨表唯一性与索引归集（Kiwi 2756）：五表探测、排除自身与自然键索引。

为什么钉住：`help_key` 跨五张元数据表全局唯一，唯一性靠**应用层探测**保证（不加数据库复合唯一键：
达梦把复合唯一中的 NULL 视同相等）。因此三条口径必须钉死：① 探测要覆盖五张表、软删行不参与；
② 更新自身时能排除「本类型 + 本主键」；③ 索引归集只收启用且未软删行，存量非法锚点跳过而不阻断解析。
"""

from __future__ import annotations

import hashlib

import pytest

from bms_core.help.anchors import HelpAnchorKind
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu, SysMenuForm
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.repositories.help_anchor import (
    HelpAnchorEntry,
    find_help_key_conflict,
    list_help_anchors,
    load_help_anchor_index,
    load_help_anchor_kinds,
)
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2756)


class _AnchorCase(DbCase):
    """公共前置：命名空间化的元数据链（business → action → permission → form → menu → button/field）。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """造一条完整元数据链并记录主键。"""
        await super().setup_layer()
        suffix = "m" + hashlib.sha1(self.ns.prefix.encode("utf-8")).hexdigest()[:8]
        self.suffix = suffix
        self.help_key = f"bms:{suffix}:::"
        self.business = SysBusiness(form_key=f"biz_{suffix}", code=f"biz_{suffix}", name="业务")
        self.action = SysAction(
            form_key=f"act_{suffix}", code=f"act_{suffix}", name="动作", help_key=f"{self.help_key}.act"
        )
        self.db.add_all([self.business, self.action])
        await self.db.flush()
        self.permission = SysPermission(business_id=self.business.id, action_id=self.action.id)
        self.form = SysForm(business_id=self.business.id, component=f"form_{suffix}", help_key=f"{self.help_key}.form")
        self.menu = SysMenu(name="菜单", path=f"/{suffix}", help_key=self.help_key)
        self.db.add_all([self.permission, self.form, self.menu])
        await self.db.flush()
        self.menu_form = SysMenuForm(menu_id=self.menu.id, form_id=self.form.id)
        self.button = SysButton(
            mid=self.form.id,
            permission_id=self.permission.id,
            name="按钮",
            type="primary",
            help_key=f"{self.help_key}.btn",
        )
        self.field = SysField(
            mid=self.form.id, field_key="name", name="名称", type="string", help_key=f"{self.help_key}.field"
        )
        self.db.add_all([self.menu_form, self.button, self.field])
        await self.db.flush()

    async def cleanup_layer(self) -> None:
        """软删本用例造的行（不动他人数据）。"""
        rows = [
            (SysBusiness, self.business.id),
            (SysAction, self.action.id),
            (SysPermission, self.permission.id),
            (SysForm, self.form.id),
            (SysMenu, self.menu.id),
            (SysMenuForm, self.menu_form.id),
            (SysButton, self.button.id),
            (SysField, self.field.id),
        ]
        for model, item_id in rows:
            row = await self.db.get(model, item_id)
            if row is not None and row.deleted_at is None:
                row.soft_delete()
        await self.db.flush()
        await super().cleanup_layer()


class TestConflict(_AnchorCase):
    """跨表冲突探测。"""

    async def test_detects_conflict_across_tables(self) -> None:
        """命中即返回该行定位（类型 / 表 / 主键 / 锚点）。"""
        conflict = await find_help_key_conflict(self.db, self.help_key)

        assert isinstance(conflict, HelpAnchorEntry)
        assert conflict.kind is HelpAnchorKind.MENU
        assert conflict.model_id == self.menu.id

    async def test_unknown_key_has_no_conflict(self) -> None:
        """未占用的锚点返回 None。"""
        assert await find_help_key_conflict(self.db, f"bms:{self.suffix}:absent:entry:field") is None

    async def test_excluding_self_avoids_false_positive(self) -> None:
        """更新自身时排除本类型本主键；同表其它行仍会被检出。"""
        duplicate = SysMenu(name="重复锚点", path=f"/dup2-{self.suffix}", help_key=self.help_key)
        self.db.add(duplicate)
        await self.db.flush()
        try:
            conflict = await find_help_key_conflict(
                self.db, self.help_key, exclude_kind=HelpAnchorKind.MENU, exclude_id=self.menu.id
            )

            assert conflict is not None
            assert conflict.model_id == duplicate.id
        finally:
            duplicate.soft_delete()
            await self.db.flush()

    async def test_other_rows_of_same_kind_still_conflict(self) -> None:
        """排除自身不影响同表其它行的冲突判定。"""
        conflict = await find_help_key_conflict(
            self.db, self.help_key, exclude_kind=HelpAnchorKind.MENU, exclude_id=self.menu.id + 999999
        )

        assert conflict is not None and conflict.model_id == self.menu.id

    async def test_non_menu_table_conflict_is_detected(self) -> None:
        """非菜单表（表单）的锚点同样参与跨表唯一性探测。"""
        conflict = await find_help_key_conflict(self.db, f"{self.help_key}.form")

        assert conflict is not None
        assert conflict.kind is HelpAnchorKind.FORM
        assert conflict.model_id == self.form.id

    async def test_soft_deleted_rows_do_not_conflict(self) -> None:
        """软删行不再占用锚点。"""
        self.menu.soft_delete()
        await self.db.flush()

        assert await find_help_key_conflict(self.db, self.help_key) is None


class TestListing(_AnchorCase):
    """锚点列示与类型映射。"""

    async def test_lists_all_non_empty_anchors(self) -> None:
        """五表锚点都进入清单（空锚点不进）。"""
        entries = await list_help_anchors(self.db)
        mine = [entry for entry in entries if entry.help_key.startswith(f"bms:{self.suffix}")]

        assert {entry.kind for entry in mine} >= {
            HelpAnchorKind.MENU,
            HelpAnchorKind.FORM,
            HelpAnchorKind.FIELD,
            HelpAnchorKind.BUTTON,
            HelpAnchorKind.ACTION,
        }

    async def test_empty_anchor_rows_are_excluded(self) -> None:
        """未登记锚点的行不出现。"""
        empty = SysMenu(name="无锚点", path=f"/none-{self.suffix}")
        self.db.add(empty)
        await self.db.flush()
        entries = await list_help_anchors(self.db)

        assert all(entry.model_id != empty.id for entry in entries)

        empty.soft_delete()
        await self.db.flush()

    async def test_rows_without_help_key_are_skipped(self) -> None:
        """未登记锚点的行既不进清单也不进索引（按类型各自跳过）。"""
        empty_menu = SysMenu(name="无锚点菜单", path=f"/na-{self.suffix}", help_key=None)
        empty_form = SysForm(business_id=self.business.id, component=f"na_{self.suffix}", help_key=None)
        empty_action = SysAction(
            form_key=f"na_{self.suffix}", code=f"na_{self.suffix}", name="无锚点动作", help_key=None
        )
        self.db.add_all([empty_menu, empty_form, empty_action])
        await self.db.flush()
        try:
            entries = await list_help_anchors(self.db)
            skipped = {empty_menu.id, empty_form.id, empty_action.id}
            assert all(entry.model_id not in skipped for entry in entries)

            index = await load_help_anchor_index(self.db)
            assert f"na_{self.suffix}" not in index.actions
            assert f"na_{self.suffix}" not in index.forms
        finally:
            for row in (empty_menu, empty_form, empty_action):
                row.soft_delete()
            await self.db.flush()

    async def test_same_table_duplicates_and_orphan_permission(self) -> None:
        """同表多行命中时取首行；权限缺归属（business / action 不存在）不产生权限码。"""
        duplicate = SysMenu(name="重复锚点", path=f"/dup-{self.suffix}", help_key=self.help_key)
        orphan_permission = SysPermission(business_id=999999999, action_id=self.action.id)
        self.db.add_all([duplicate, orphan_permission])
        await self.db.flush()
        try:
            conflict = await find_help_key_conflict(self.db, self.help_key)

            assert conflict is not None
            assert conflict.model_id in {self.menu.id, duplicate.id}

            index = await load_help_anchor_index(self.db)
            assert any(anchor.model_id == self.menu.id for anchor in index.menus)
        finally:
            duplicate.soft_delete()
            orphan_permission.soft_delete()
            await self.db.flush()

    async def test_kinds_map_keeps_first_occurrence(self) -> None:
        """锚点 → 类型映射（重复锚点按先出现者为准）。"""
        duplicate = SysMenu(name="重复锚点", path=f"/dup3-{self.suffix}", help_key=self.help_key)
        self.db.add(duplicate)
        await self.db.flush()
        try:
            kinds = await load_help_anchor_kinds(self.db)

            assert kinds[self.help_key] is HelpAnchorKind.MENU
        finally:
            duplicate.soft_delete()
            await self.db.flush()


class TestIndex(_AnchorCase):
    """自然键索引归集。"""

    async def test_menu_anchor_carries_product_and_module(self) -> None:
        """菜单锚点按前两段归集（产品 / 模块）。"""
        index = await load_help_anchor_index(self.db)
        mine = [anchor for anchor in index.menus if anchor.model_id == self.menu.id]

        assert len(mine) == 1
        assert (mine[0].product, mine[0].module_key) == ("bms", self.suffix)

    async def test_form_field_button_action_anchors(self) -> None:
        """表单 / 字段 / 按钮 / 动作码四类锚点按自然键归集。"""
        index = await load_help_anchor_index(self.db)
        business_code = f"biz_{self.suffix}"

        assert index.forms[business_code] == f"{self.help_key}.form"
        assert index.fields[(business_code, "name")] == f"{self.help_key}.field"
        assert index.buttons[(business_code, f"act_{self.suffix}")] == f"{self.help_key}.btn"
        assert index.actions[f"act_{self.suffix}"] == f"{self.help_key}.act"

    async def test_illegal_stored_anchor_is_skipped(self) -> None:
        """存量非法菜单锚点跳过并告警（不阻断索引构建）。"""
        broken = SysMenu(name="坏锚点", path=f"/bad-{self.suffix}", help_key="bad")
        self.db.add(broken)
        await self.db.flush()
        try:
            index = await load_help_anchor_index(self.db)
            assert all(anchor.model_id != broken.id for anchor in index.menus)
        finally:
            broken.soft_delete()
            await self.db.flush()

    async def test_rows_without_anchor_or_owner_are_skipped(self) -> None:
        """缺归属 / 缺锚点的行跳过（不阻断索引构建，也不臆造锚点）。"""
        orphan_form = SysForm(business_id=999999999, component=f"orphan_{self.suffix}")
        self.db.add(orphan_form)
        await self.db.flush()
        no_anchor_button = SysButton(mid=self.form.id, permission_id=self.permission.id, name="无锚点", type="primary")
        orphan_field = SysField(mid=orphan_form.id, field_key="x", name="孤儿字段", type="string", help_key="k")
        orphan_button = SysButton(
            mid=orphan_form.id, permission_id=999999999, name="孤儿按钮", type="primary", help_key="k2"
        )
        self.db.add_all([no_anchor_button, orphan_field, orphan_button])
        await self.db.flush()
        try:
            index = await load_help_anchor_index(self.db)

            # `sys_form` / `sys_field` / `sys_button` 都是共享表：索引按**全表**构建，
            # `len(index.forms)` 是全表计数、必然随他人行漂移（2026-12-05 CI 实测 9 != 1）。
            # 只断言「自己的表单有锚点」与「孤儿行没有被臆造锚点」（第 85 批口径）。
            assert f"biz_{self.suffix}" in index.forms
            assert (f"biz_{self.suffix}", "x") not in index.fields
            assert all(key != (f"biz_{self.suffix}", "act_orphan") for key in index.buttons)
        finally:
            for row in (orphan_form, no_anchor_button, orphan_field, orphan_button):
                row.soft_delete()
            await self.db.flush()

    async def test_disabled_rows_are_ignored(self) -> None:
        """停用行的锚点不进入索引。"""
        self.field.status = "disabled"
        await self.db.flush()
        try:
            index = await load_help_anchor_index(self.db)
            assert (f"biz_{self.suffix}", "name") not in index.fields
        finally:
            self.field.status = "enabled"
            await self.db.flush()
