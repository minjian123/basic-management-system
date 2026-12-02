"""菜单表单维护端点（Kiwi 3294）：菜单 / 表单 / 按钮 / 字段四组端点 + 动态菜单。

本文件是本批**唯一跨域修复**的守护者：`_button_item` / `_field_item` 曾把明细归属列当
`form_id` 取（`row.form_id`），而 `sys_button` / `sys_field` 的归属列是 `mid`——库里一有按钮或
字段行，列表与创建四个端点就 `AttributeError` 500。四条断言（列表 + 创建，按钮 + 字段）覆盖
两处映射的全部调用点。

端点用平台库工作单元（`get_platform_uow`），删除类端点另注入租户库会话做角色授权引用探测，
故造数走双库（平台库会话 + 租户库会话）。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false
# 理由：① `_module_states` 是端点私有助手，其「无租户上下文早退」分支只能在请求外直调覆盖；
# ② 新增 / 更新请求体按「雪花主键字符串化」的真实口径构造（由契约层转 int）。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.menu_form import SysForm, SysMenu
from bms_core.models.platform.role import PERM_TYPE_FORM
from bms_platform.domains.menu_form.api import menu as menu_api
from tests_support.cases import PlatformDualSessionCase
from tests_support.menu_form import seed_button, seed_field, seed_form, seed_menu
from tests_support.role import (
    ensure_action,
    ensure_business,
    seed_permission,
    seed_role,
    seed_role_permission,
)

pytestmark = pytest.mark.kiwi_id(3294)

_MENUS = "/api/v1/menus"
_FORMS = "/api/v1/forms"
_BUTTONS = "/api/v1/buttons"
_FIELDS = "/api/v1/fields"
_ABSENT_ID = 9_000_000_000_000_000_001
_PAYLOAD_NAMES = {"zh-CN": "测试菜单"}
"""请求体里的多语言映射（httpx 的 `json=` 只接受内置容器，故此处用字面量）。"""


class TestMenuFormApi(PlatformDualSessionCase):
    """四组端点与动态菜单。"""

    async def _menu(self, *, suffix: str = "api", status: str = "enabled") -> SysMenu:
        """造一个本用例的菜单。"""
        return await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code(suffix)}",
            name=f"菜单-{suffix}",
            status=status,
        )

    async def _form(self, *, suffix: str = "api", menu_ids: ConcurrentStableList[int] | None = None) -> SysForm:
        """造一个本用例的表单。"""
        business_id = await ensure_business(self.platform_session, code=self.slug(suffix))
        return await seed_form(self.platform_session, business_id=business_id, menu_ids=menu_ids)

    async def _permission(self, *, business_id: int, suffix: str = "act") -> int:
        """造一个本用例的权限码。"""
        action_id = await ensure_action(self.platform_session, code=self.slug(suffix))
        row = await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        return int(row.id)

    def menu_payload(
        self, *, path: str | None = None, names: object | None = None
    ) -> dict[str, object]:  # bare-collections:allow（httpx 的 json= 只接受内置容器）
        """新增菜单请求体（`names=None` 取缺省多语言；传 `{}` 构造「缺必填语言」）。"""
        return {
            "parent_id": 0,
            "path": path if path is not None else f"/{self.ns.code('new')}",
            "component": None,
            "icon": None,
            "sort": 0,
            "hidden": False,
            "status": "enabled",
            "help_key": None,
            "i18n": names if names is not None else _PAYLOAD_NAMES,
        }

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_MENUS, headers={"Authorization": ""})

        assert response.status_code == 401

    # ------------------------------------------------------------------ 菜单

    async def test_menu_tree_contains_own_row(self) -> None:
        """维护视图菜单树：含本用例菜单（父节点为根）。"""
        menu = await self._menu(suffix="tree")

        response = await self.http.get(_MENUS)
        ids = [item["id"] for item in response.json()["data"]["items"]]

        assert str(menu.id) in ids

    async def test_create_menu_echoes_i18n(self) -> None:
        """新建菜单：回带多语言映射与派生默认名。"""
        path = f"/{self.ns.code('created')}"

        response = await self.http.post(_MENUS, json=self.menu_payload(path=path))
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["path"] == path
        assert data["name"] == "测试菜单"
        assert data["i18n"] == _PAYLOAD_NAMES

    async def test_create_menu_rejects_duplicate_path(self) -> None:
        """路径重复即拒（40203）。"""
        menu = await self._menu(suffix="dup")

        response = await self.http.post(_MENUS, json=self.menu_payload(path=str(menu.path)))

        assert response.json()["code"] == 40203

    async def test_create_menu_rejects_missing_locale_name(self) -> None:
        """缺必填语言文案即拒（40208）。"""
        response = await self.http.post(_MENUS, json=self.menu_payload(names={}))

        assert response.json()["code"] == 40208

    async def test_create_menu_rejects_invalid_anchor(self) -> None:
        """锚点格式非法即拒（40211）。"""
        body = self.menu_payload()
        body["help_key"] = "bad-anchor"

        response = await self.http.post(_MENUS, json=body)

        assert response.json()["code"] == 40211

    async def test_update_menu_and_missing(self) -> None:
        """更新菜单：成功改路径；不存在的菜单（40201）。"""
        menu = await self._menu(suffix="upd")
        new_path = f"/{self.ns.code('upd-new')}"
        body = self.menu_payload(path=new_path)

        updated = await self.http.put(f"{_MENUS}/{int(menu.id)}", json=body)
        missing = await self.http.put(f"{_MENUS}/{_ABSENT_ID}", json=body)

        assert updated.json()["data"]["path"] == new_path
        assert missing.json()["code"] == 40201

    async def test_delete_menu_rejects_linked_form_then_succeeds(self) -> None:
        """删除：已挂表单拒（40206）；解除挂接后成功。"""
        menu = await self._menu(suffix="del")
        form = await self._form(suffix="del-biz", menu_ids=ConcurrentStableList([int(menu.id)]))

        blocked = await self.http.delete(f"{_MENUS}/{int(menu.id)}")

        await self.http.put(
            f"{_FORMS}/{int(form.id)}",
            json={"menu_ids": [], "business_id": int(form.business_id), "component": None, "status": "enabled"},
        )
        deleted = await self.http.delete(f"{_MENUS}/{int(menu.id)}")

        assert blocked.json()["code"] == 40206
        assert deleted.json()["code"] == 0

    async def test_delete_menu_rejects_role_grant(self) -> None:
        """删除：已被角色授权拒（40206，引用探测走租户库）。"""
        menu = await self._menu(suffix="grant")
        role = await seed_role(self.session, code=self.slug("grant-role"))
        await seed_role_permission(self.session, role_id=int(role.id), target_id=int(menu.id), perm_type="menu")

        response = await self.http.delete(f"{_MENUS}/{int(menu.id)}")

        assert response.json()["code"] == 40206

    # ------------------------------------------------------------------ 表单

    async def test_list_forms_filters_by_menu(self) -> None:
        """表单清单：`menu_id` 过滤只回该入口的表单，并回带全部入口主键。"""
        menu = await self._menu(suffix="lf")
        form = await self._form(suffix="lf-biz", menu_ids=ConcurrentStableList([int(menu.id)]))

        response = await self.http.get(_FORMS, params={"menu_id": int(menu.id)})
        items = response.json()["data"]["items"]

        assert [item["id"] for item in items] == [str(form.id)]
        assert items[0]["menu_ids"] == [str(menu.id)]

    async def test_create_and_update_form(self) -> None:
        """新建表单（挂两个入口）→ 更新为全量替换（只留一个）。"""
        first = await self._menu(suffix="cf-1")
        second = await self._menu(suffix="cf-2")
        business_id = await ensure_business(self.platform_session, code=self.slug("cf-biz"))

        created = await self.http.post(
            _FORMS,
            json={
                "menu_ids": [str(first.id), str(second.id)],
                "business_id": str(business_id),
                "component": "demo/index",
                "status": "enabled",
                "help_key": None,
            },
        )
        form_id = created.json()["data"]["id"]
        updated = await self.http.put(
            f"{_FORMS}/{form_id}",
            json={
                "menu_ids": [str(second.id)],
                "business_id": str(business_id),
                "component": None,
                "status": "disabled",
                "help_key": None,
            },
        )

        assert created.json()["data"]["menu_ids"] == [str(first.id), str(second.id)]
        assert updated.json()["data"]["menu_ids"] == [str(second.id)]
        assert updated.json()["data"]["status"] == "disabled"

    async def test_delete_form_rejects_children_and_grants(self) -> None:
        """删除表单：有按钮拒、角色表单授权拒、不存在拒。"""
        business_id = await ensure_business(self.platform_session, code=self.slug("df-biz"))
        form = await seed_form(self.platform_session, business_id=business_id)
        permission_id = await self._permission(business_id=business_id, suffix="df-act")
        await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)

        blocked = await self.http.delete(f"{_FORMS}/{int(form.id)}")

        granted_business = await ensure_business(self.platform_session, code=self.slug("df-grant"))
        granted = await seed_form(self.platform_session, business_id=granted_business)
        role = await seed_role(self.session, code=self.slug("df-role"))
        await seed_role_permission(
            self.session, role_id=int(role.id), target_id=int(granted.id), perm_type=PERM_TYPE_FORM
        )
        granted_blocked = await self.http.delete(f"{_FORMS}/{int(granted.id)}")
        missing = await self.http.delete(f"{_FORMS}/{_ABSENT_ID}")

        assert blocked.json()["code"] == 40206
        assert granted_blocked.json()["code"] == 40206
        assert missing.json()["code"] == 40201

    async def test_delete_form_succeeds_without_references(self) -> None:
        """无引用的表单可删（软删后清单为空）。"""
        menu = await self._menu(suffix="df-ok")
        form = await self._form(suffix="df-ok-biz", menu_ids=ConcurrentStableList([int(menu.id)]))

        deleted = await self.http.delete(f"{_FORMS}/{int(form.id)}")
        listed = await self.http.get(_FORMS, params={"menu_id": int(menu.id)})

        assert deleted.json()["code"] == 0
        assert listed.json()["data"]["items"] == []  # premise: own-data 按本用例独造菜单主键筛选

    # ------------------------------------------------------------------ 按钮（修复点）

    async def test_button_list_carries_owner_form_id(self) -> None:
        """按钮列表回带所属表单主键（本批修复：归属列是 `mid`，不是 `form_id`）。"""
        form = await self._form(suffix="btn-list")
        permission_id = await self._permission(business_id=int(form.business_id), suffix="btn-list-act")
        button = await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)

        response = await self.http.get(_BUTTONS, params={"form_id": int(form.id)})
        items = response.json()["data"]["items"]

        assert response.json()["code"] == 0
        assert [item["id"] for item in items] == [str(button.id)]
        assert items[0]["form_id"] == str(form.id)

    async def test_create_button_carries_owner_form_id(self) -> None:
        """创建按钮的响应同样回带所属表单主键（修复点）。"""
        form = await self._form(suffix="btn-create")
        permission_id = await self._permission(business_id=int(form.business_id), suffix="btn-create-act")

        response = await self.http.post(
            _BUTTONS,
            json={
                "form_id": str(form.id),
                "permission_id": str(permission_id),
                "name": "保存",
                "type": "toolbar",
                "sort": 1,
                "status": "enabled",
                "help_key": None,
            },
        )
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["form_id"] == str(form.id)
        assert data["name"] == "保存"

    async def test_button_create_rejects_business_mismatch(self) -> None:
        """权限码业务与表单业务不一致即拒（10003 冲突）。"""
        form = await self._form(suffix="btn-mis")
        other_business = await ensure_business(self.platform_session, code=self.slug("btn-mis-other"))
        other_permission = await self._permission(business_id=other_business, suffix="btn-mis-act")

        response = await self.http.post(
            _BUTTONS,
            json={
                "form_id": str(form.id),
                "permission_id": str(other_permission),
                "name": "保存",
                "type": "toolbar",
                "sort": 0,
                "status": "enabled",
                "help_key": None,
            },
        )

        assert response.json()["code"] != 0

    async def test_update_and_delete_button(self) -> None:
        """更新按钮（改名 / 改形态）→ 删除；不存在的按钮（40201）。"""
        form = await self._form(suffix="btn-upd")
        permission_id = await self._permission(business_id=int(form.business_id), suffix="btn-upd-act")
        button = await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)

        updated = await self.http.put(
            f"{_BUTTONS}/{int(button.id)}",
            json={
                "permission_id": str(permission_id),
                "name": "改名",
                "type": "interface",
                "sort": 2,
                "status": "disabled",
                "help_key": None,
            },
        )
        deleted = await self.http.delete(f"{_BUTTONS}/{int(button.id)}")
        missing = await self.http.delete(f"{_BUTTONS}/{_ABSENT_ID}")

        assert updated.json()["data"]["name"] == "改名"
        assert updated.json()["data"]["type"] == "interface"
        assert deleted.json()["code"] == 0
        assert missing.json()["code"] == 40201

    # ------------------------------------------------------------------ 字段（修复点）

    async def test_field_list_carries_owner_form_id(self) -> None:
        """字段列表回带所属表单主键（本批修复）。"""
        form = await self._form(suffix="fld-list")
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("fldk"), name="金额")

        response = await self.http.get(_FIELDS, params={"form_id": int(form.id)})
        items = response.json()["data"]["items"]

        assert response.json()["code"] == 0
        assert [item["id"] for item in items] == [str(field.id)]
        assert items[0]["form_id"] == str(form.id)
        assert items[0]["i18n"]["zh-CN"] == "金额"

    async def test_create_field_carries_owner_form_id(self) -> None:
        """创建字段的响应同样回带所属表单主键（修复点）。"""
        form = await self._form(suffix="fld-create")

        response = await self.http.post(
            _FIELDS,
            json={
                "form_id": str(form.id),
                "field_key": self.slug("newfld"),
                "type": "input",
                "sort": 1,
                "status": "enabled",
                "help_key": None,
                "i18n": {"zh-CN": "名称"},
            },
        )
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["form_id"] == str(form.id)
        assert data["name"] == "名称"

    async def test_create_field_rejects_duplicate_key(self) -> None:
        """同表单字段键重复即拒（40205）。"""
        form = await self._form(suffix="fld-dup")
        key = self.slug("dupkey")
        await seed_field(self.platform_session, form_id=int(form.id), field_key=key)

        response = await self.http.post(
            _FIELDS,
            json={
                "form_id": str(form.id),
                "field_key": key,
                "type": "input",
                "sort": 0,
                "status": "enabled",
                "help_key": None,
                "i18n": {"zh-CN": "重复"},
            },
        )

        assert response.json()["code"] == 40205

    async def test_update_and_delete_field(self) -> None:
        """更新字段（改名 / 停用）→ 删除；不存在的字段（40201）。"""
        form = await self._form(suffix="fld-upd")
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("updk"), name="旧名")

        updated = await self.http.put(
            f"{_FIELDS}/{int(field.id)}",
            json={
                "type": "textarea",
                "sort": 3,
                "status": "disabled",
                "help_key": None,
                "i18n": {"zh-CN": "新名"},
            },
        )
        deleted = await self.http.delete(f"{_FIELDS}/{int(field.id)}")
        missing = await self.http.delete(f"{_FIELDS}/{_ABSENT_ID}")

        assert updated.json()["data"]["name"] == "新名"
        assert updated.json()["data"]["form_id"] == str(form.id)
        assert deleted.json()["code"] == 0
        assert missing.json()["code"] == 40201

    # ------------------------------------------------------------------ 动态菜单

    async def test_my_menus_contains_own_entry(self) -> None:
        """动态菜单：本用例造的「菜单 + 表单」入口出现在树里（系统管理员豁免放行）。"""
        menu = await self._menu(suffix="my")
        await self._form(suffix="my-biz", menu_ids=ConcurrentStableList([int(menu.id)]))

        response = await self.http.get(f"{_MENUS}/my")
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["locale"]
        assert str(menu.id) in [item["id"] for item in data["menus"]]

    async def test_my_menus_requires_login(self) -> None:
        """动态菜单未带令牌 401。"""
        response = await self.http.get(f"{_MENUS}/my", headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_menu_module_states_helper_handles_missing_tenant(self) -> None:
        """无租户上下文的模块状态助手直接返回空映射（不查门禁）。"""

        class _NoTenantRequest:
            """最小请求替身：只提供模块门禁取用入口。"""

            def __init__(self) -> None:
                """初始化。"""
                self.app = None

        states = await menu_api._module_states(_NoTenantRequest())  # type: ignore[arg-type]

        assert list(states) == []
