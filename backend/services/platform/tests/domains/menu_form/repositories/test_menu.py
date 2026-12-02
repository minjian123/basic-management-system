"""菜单表单五仓储（Kiwi 3295）：排序、软删过滤、多语言附表与批量软删。

隔离口径：库是共享平台库，`list_all()` 是全局口径——一律「主键集合限定 + 相对顺序」断言，
不断言整表条数；造数只写本用例命名空间派生的行，不删不改他人行。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.menu_form.repositories.menu import (
    ButtonRepository,
    FieldRepository,
    FormRepository,
    MenuFormRepository,
    MenuRepository,
)
from tests_support.cases import PlatformDbCase
from tests_support.menu_form import (
    attach_menu_form,
    seed_button,
    seed_field,
    seed_field_i18n,
    seed_form,
    seed_menu,
    seed_menu_i18n,
)
from tests_support.role import ensure_action, ensure_business, seed_permission

pytestmark = pytest.mark.kiwi_id(3295)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _RepositoryCase(PlatformDbCase):
    """五仓储用例的公共构造。"""

    def menus(self) -> MenuRepository:
        """菜单仓储。"""
        return MenuRepository(self.session)

    def forms(self) -> FormRepository:
        """表单仓储。"""
        return FormRepository(self.session)

    def links(self) -> MenuFormRepository:
        """菜单表单关联仓储。"""
        return MenuFormRepository(self.session)

    def buttons(self) -> ButtonRepository:
        """按钮仓储。"""
        return ButtonRepository(self.session)

    def fields(self) -> FieldRepository:
        """字段仓储。"""
        return FieldRepository(self.session)


class TestMenuRepository(_RepositoryCase):
    """菜单仓储。"""

    async def test_list_all_orders_by_sort_then_id(self) -> None:
        """同级按排序升序、主键兜底；停用行同样出现在维护视图。"""
        late = await seed_menu(self.session, path=f"/{self.ns.code('late')}", name="后", sort=9)
        early = await seed_menu(self.session, path=f"/{self.ns.code('early')}", name="前", sort=1, status="disabled")

        rows = await self.menus().list_all()
        mine = [int(row.id) for row in rows if int(row.id) in {int(early.id), int(late.id)}]

        assert mine == [int(early.id), int(late.id)]
        assert next(row for row in rows if int(row.id) == int(early.id)).status == "disabled"

    async def test_get_by_path_ignores_soft_deleted(self) -> None:
        """按路径探测：软删后探测不到，未删的可探测。"""
        alive = await seed_menu(self.session, path=f"/{self.ns.code('alive')}", name="活")
        gone = await seed_menu(self.session, path=f"/{self.ns.code('gone')}", name="删")
        await self.menus().soft_delete(int(gone.id))

        assert await self.menus().get_by_path(str(alive.path)) is not None
        assert await self.menus().get_by_path(str(gone.path)) is None

    async def test_list_i18n_falls_back_to_default_locale(self) -> None:
        """请求语言无行时回退系统默认语言；两者都有时取请求语言。"""
        row = await seed_menu(self.session, path=f"/{self.ns.code('i18n')}", name="主表名")
        other = self.locale_code("a")
        await seed_menu_i18n(
            self.session, menu_id=int(row.id), names=ConcurrentStableDict({"zh-CN": "默认名", other: "请求名"})
        )

        hit = await self.menus().list_i18n(ConcurrentStableList([int(row.id)]), other)
        fallback = await self.menus().list_i18n(ConcurrentStableList([int(row.id)]), self.locale_code("b"))

        assert hit[int(row.id)] == "请求名"
        assert fallback[int(row.id)] == "默认名"

    async def test_list_i18n_all_returns_every_language(self) -> None:
        """维护视图取全部语言。"""
        row = await seed_menu(self.session, path=f"/{self.ns.code('all')}", name="主表名")
        other = self.locale_code("c")
        await seed_menu_i18n(
            self.session, menu_id=int(row.id), names=ConcurrentStableDict({"zh-CN": "默认名", other: "另一种"})
        )

        loaded = await self.menus().list_i18n_all(ConcurrentStableList([int(row.id)]))

        assert dict(loaded[int(row.id)]) == {"zh-CN": "默认名", other: "另一种"}

    async def test_replace_i18n_drops_removed_languages(self) -> None:
        """整份替换：未提交的语言被软删，只留新提交的语言。"""
        row = await seed_menu(self.session, path=f"/{self.ns.code('rep')}", name="主表名")
        other = self.locale_code("d")
        await seed_menu_i18n(
            self.session, menu_id=int(row.id), names=ConcurrentStableDict({"zh-CN": "旧默认", other: "旧语言"})
        )

        await self.menus().replace_i18n(int(row.id), ConcurrentStableDict({"zh-CN": "新默认"}))
        loaded = await self.menus().list_i18n_all(ConcurrentStableList([int(row.id)]))

        assert dict(loaded[int(row.id)]) == {"zh-CN": "新默认"}

    async def test_soft_delete_i18n_clears_all_languages(self) -> None:
        """连带软删：多语言行全部消失（主表删除时同生命周期）。"""
        row = await seed_menu(self.session, path=f"/{self.ns.code('soft')}", name="主表名")
        await seed_menu_i18n(self.session, menu_id=int(row.id), names=ConcurrentStableDict({"zh-CN": "默认名"}))

        await self.menus().soft_delete_i18n(int(row.id))
        loaded = await self.menus().list_i18n_all(ConcurrentStableList([int(row.id)]))

        assert int(row.id) not in loaded


class TestFormRepository(_RepositoryCase):
    """表单仓储。"""

    async def test_list_all_and_get_by_business(self) -> None:
        """全量按主键升序；按业务码探测命中本用例表单，软删后探测不到。"""
        business_id = await ensure_business(self.session, code=self.slug("biz"))
        first = await seed_form(self.session, business_id=business_id)
        second = await seed_form(self.session, business_id=await ensure_business(self.session, code=self.slug("biz2")))

        rows = await self.forms().list_all()
        mine = [int(row.id) for row in rows if int(row.id) in {int(first.id), int(second.id)}]

        assert mine == [int(first.id), int(second.id)]
        assert await self.forms().get_by_business(business_id) is not None

        await self.forms().soft_delete(int(first.id))
        assert await self.forms().get_by_business(business_id) is None


class TestMenuFormRepository(_RepositoryCase):
    """菜单表单关联仓储。"""

    async def test_list_by_menu_and_form(self) -> None:
        """按菜单 / 按表单两个方向列示关联（主键升序）。"""
        business_id = await ensure_business(self.session, code=self.slug("link-biz"))
        menu = await seed_menu(self.session, path=f"/{self.ns.code('link')}", name="入口")
        form = await seed_form(self.session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)]))

        by_menu = await self.links().list_by_menu(int(menu.id))
        by_form = await self.links().list_by_form(int(form.id))
        form_ids = await self.links().list_form_ids_by_menu(int(menu.id))

        assert [int(link.form_id) for link in by_menu] == [int(form.id)]
        assert [int(link.menu_id) for link in by_form] == [int(menu.id)]
        assert list(form_ids) == [int(form.id)]

    async def test_get_by_menu_form_hits_existing_pair(self) -> None:
        """「菜单 + 表单」探测命中既有生效关联。"""
        business_id = await ensure_business(self.session, code=self.slug("pair-biz"))
        menu = await seed_menu(self.session, path=f"/{self.ns.code('pair')}", name="入口")
        form = await seed_form(self.session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)]))

        found = await self.links().get_by_menu_form(int(menu.id), int(form.id))

        assert found is not None
        assert int(found.id) > 0

    async def test_delete_by_form_and_menu_soft_delete_links(self) -> None:
        """两个方向的批量软删都只动自己那几行。"""
        business_id = await ensure_business(self.session, code=self.slug("del-biz"))
        menu = await seed_menu(self.session, path=f"/{self.ns.code('del')}", name="入口")
        keep_menu = await seed_menu(self.session, path=f"/{self.ns.code('keep')}", name="保留")
        form = await seed_form(self.session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)]))
        kept = await seed_form(
            self.session,
            business_id=await ensure_business(self.session, code=self.slug("del-biz2")),
            menu_ids=ConcurrentStableList([int(keep_menu.id)]),
        )

        await self.links().delete_by_form(int(form.id), now=_NOW)
        assert [int(link.form_id) for link in await self.links().list_by_menu(int(menu.id))] == []
        assert [int(link.form_id) for link in await self.links().list_by_menu(int(keep_menu.id))] == [int(kept.id)]

        await self.links().delete_by_menu(int(keep_menu.id), now=_NOW)
        assert [int(link.menu_id) for link in await self.links().list_by_form(int(kept.id))] == []


class TestButtonAndFieldRepositories(_RepositoryCase):
    """按钮与字段仓储。"""

    async def test_buttons_list_by_form_sorted(self) -> None:
        """按表单列示按钮：排序升序、主键兜底；停用行也在（维护视图）。"""
        business_id = await ensure_business(self.session, code=self.slug("btn-biz"))
        form = await seed_form(self.session, business_id=business_id)
        permission_id = await self._permission(business_id)
        late = await seed_button(self.session, form_id=int(form.id), permission_id=permission_id, sort=5)
        early = await seed_button(
            self.session, form_id=int(form.id), permission_id=permission_id, sort=1, status="disabled"
        )

        rows = await self.buttons().list_by_form(int(form.id))

        assert [int(row.id) for row in rows] == [int(early.id), int(late.id)]

    async def test_button_probes(self) -> None:
        """按权限码列示与「表单 + 权限码」探测。"""
        business_id = await ensure_business(self.session, code=self.slug("btn2-biz"))
        form = await seed_form(self.session, business_id=business_id)
        permission_id = await self._permission(business_id)
        button = await seed_button(self.session, form_id=int(form.id), permission_id=permission_id)

        by_permission = await self.buttons().list_by_permission(permission_id)
        found = await self.buttons().get_by_form_permission(int(form.id), permission_id)

        assert [int(row.id) for row in by_permission] == [int(button.id)]
        assert found is not None
        assert await self.buttons().get_by_form_permission(int(form.id), permission_id + 1) is None

    async def test_fields_probes_and_i18n(self) -> None:
        """字段键探测、多语言两级回退与整份替换、连带软删。"""
        business_id = await ensure_business(self.session, code=self.slug("fld-biz"))
        form = await seed_form(self.session, business_id=business_id)
        other = self.locale_code("e")
        field = await seed_field(self.session, form_id=int(form.id), field_key=self.slug("fkey"))
        await seed_field_i18n(
            self.session, field_id=int(field.id), names=ConcurrentStableDict({"zh-CN": "默认字段", other: "请求字段"})
        )

        found = await self.fields().get_by_form_key(int(form.id), str(field.field_key))
        hit = await self.fields().list_i18n(ConcurrentStableList([int(field.id)]), other)
        fallback = await self.fields().list_i18n(ConcurrentStableList([int(field.id)]), self.locale_code("f"))
        listed = await self.fields().list_by_form(int(form.id))

        assert found is not None
        assert hit[int(field.id)] == "请求字段"
        assert fallback[int(field.id)] == "默认字段"
        assert [int(row.id) for row in listed] == [int(field.id)]

        await self.fields().replace_i18n(int(field.id), ConcurrentStableDict({"zh-CN": "新字段"}))
        await self.fields().soft_delete_i18n(int(field.id))
        assert int(field.id) not in await self.fields().list_i18n_all(ConcurrentStableList([int(field.id)]))

    async def _permission(self, business_id: int) -> int:
        """造一个本用例业务码下的权限码（按钮挂接用）。"""
        action_id = await ensure_action(self.session, code=self.slug("act"))
        row = await seed_permission(self.session, business_id=business_id, action_id=action_id)
        return int(row.id)


class TestAttachHelper(_RepositoryCase):
    """关联助手（多入口挂同一表单）。"""

    async def test_attach_second_menu_to_same_form(self) -> None:
        """同一表单可挂多个入口。"""
        business_id = await ensure_business(self.session, code=self.slug("multi-biz"))
        first = await seed_menu(self.session, path=f"/{self.ns.code('m1')}", name="入口一")
        second = await seed_menu(self.session, path=f"/{self.ns.code('m2')}", name="入口二")
        form = await seed_form(self.session, business_id=business_id, menu_ids=ConcurrentStableList([int(first.id)]))

        await attach_menu_form(self.session, menu_id=int(second.id), form_id=int(form.id))

        assert [int(link.menu_id) for link in await self.links().list_by_form(int(form.id))] == [
            int(first.id),
            int(second.id),
        ]
