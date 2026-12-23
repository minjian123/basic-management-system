"""开放接口权限码、菜单按钮与帮助锚点种子（01_03；Kiwi 3614）。

覆盖：
- `seed-menu.toml` 中 `open` 业务中文名称「开放接口与网络回调」，三权限码 `view` / `call` / `manage`
  均启用且种子内无 `open:query`；
- `/open` 一级目录无组件 / 无锚点，`/open/clients`、`/open/logs`、`/open/webhooks` 三子菜单路径 /
  组件 / 图标 / 排序 / 父级 / 中英文案 / `help_key`；
- 共享 `open` 表单（component `open/clients`）+ 三条 `sys_menu_form` 关联；
- 三个按钮（查询绑 `open:view`、管理绑 `open:manage`、调用绑 `open:call`）名称 / 类型 / 排序 / 权限 / `help_key`；
- 五锚点表 `help_key` 形状合法且全局唯一；`coverage_exemptions.json` 保持空；
- 平台库真实执行种子后行可读，`open` 分组帮助覆盖率台账动作与菜单覆盖率 100%、零豁免、对账一致。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.paths import resolve_backend_root
from bms_core.db.sync import DbSession
from bms_core.help.anchors import HelpAnchorKind, validate_help_key
from bms_core.help.coverage import HelpCoverageScope, build_help_coverage_ledger
from bms_core.models.platform.menu_form import (
    SysButton,
    SysForm,
    SysMenu,
    SysMenuForm,
    SysMenuI18n,
)
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.repositories.help_coverage import load_help_coverage_snapshot
from bms_core.seed.datafile import DataPackage, DataRef, DataRow
from bms_core.seed.executor import run_data_package
from bms_core.tenant.seed import menu as menu_seed
from bms_core.testing.case import DbCase, UnitCase

pytestmark = [
    pytest.mark.kiwi_id(3614),
    pytest.mark.xdist_group("seed-relocation"),
]

_OPEN_MENUS: ConcurrentStableDict[str, tuple[str, str, str, str, int, str, str | None]] = ConcurrentStableDict(
    {
        "/open": ("开放接口", "Open API", "", "el:connection", 16, "0", None),
        "/open/clients": (
            "开放接口管理",
            "Open API management",
            "open/clients",
            "el:key",
            1,
            "/open",
            "platform:open_clients:::",
        ),
        "/open/logs": (
            "调用日志",
            "Call logs",
            "open/logs",
            "el:document",
            2,
            "/open",
            "platform:open_logs:::",
        ),
        "/open/webhooks": (
            "网络回调管理",
            "Webhook management",
            "open/webhooks",
            "el:bell",
            3,
            "/open",
            "platform:open_webhooks:::",
        ),
    }
)
"""`/open` 目录 + 三子菜单的期望元数据（中文名 / 英文名 / 组件 / 图标 / 排序 / 父路径 / help_key）。"""

_OPEN_BUTTONS: ConcurrentStableDict[str, tuple[str, str, int, str]] = ConcurrentStableDict(
    {
        "查询": ("view", "toolbar", 1, "platform:open:open::query"),
        "管理": ("manage", "toolbar", 2, "platform:open:open::manage"),
        "调用": ("call", "interface", 3, "platform:open:open::call"),
    }
)
"""三个按钮的期望权限动作 / 类型 / 排序 / help_key。"""

_SUBMENU_PATHS = ConcurrentStableFrozenList(("/open/clients", "/open/logs", "/open/webhooks"))


def _package() -> DataPackage:
    """读取 seed-menu 数据包。"""
    return menu_seed.load_package()


def _ref_code(value: object) -> str:
    """取 `$ref` 目标的 code（非引用即断言失败）。"""
    assert isinstance(value, DataRef)
    return str(value.key["code"])


def _ref_path(value: object) -> str:
    """取 `$ref` 目标的菜单 path（非引用即断言失败）。"""
    assert isinstance(value, DataRef)
    return str(value.key["path"])


def _as_ref(value: object) -> DataRef:
    """断言并返回 `$ref` 对象（用于嵌套引用逐级取值）。"""
    assert isinstance(value, DataRef)
    return value


def _menu_rows() -> ConcurrentStableDict[str, DataRow]:
    """取全部 sys_menu 行（按 path 索引）。"""
    rows: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
    for row in _package().rows:
        if row.table == "sys_menu":
            rows.set(str(row.key["path"]), row)
    return rows


class TestOpenSeedPackage(UnitCase):
    """种子数据文件契约：权限码、菜单、共享表单、按钮、帮助锚点与豁免。"""

    def test_open_business_and_three_permissions_enabled(self) -> None:
        """`open` 业务中文名与三权限码（view / call / manage）启用；种子内无 open:query。"""
        rows = _package().rows
        businesses = {str(row.key["code"]): row for row in rows if row.table == "sys_business"}
        assert "open" in businesses
        assert businesses["open"].values["name"] == "开放接口与网络回调"
        actions = {str(row.key["code"]): row for row in rows if row.table == "sys_action"}
        assert {"view", "call", "manage"} <= set(actions)
        business_i18n: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for row in rows:
            if row.table == "sys_business_i18n" and _ref_code(row.key["mid"]) == "open":
                business_i18n.set((_ref_code(row.key["mid"]), str(row.key["locale"])), str(row.values["name"]))
        assert business_i18n.get(("open", "zh-CN")) == "开放接口与网络回调"
        assert business_i18n.get(("open", "en-US")) == "Open API and webhooks"
        open_permissions: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in rows:
            if row.table == "sys_permission" and _ref_code(row.key["business_id"]) == "open":
                open_permissions.set(_ref_code(row.key["action_id"]), str(row.values["status"]))
        assert dict(open_permissions) == {
            "view": "enabled",
            "call": "enabled",
            "manage": "enabled",
        }

    def test_menu_rows_and_i18n_match_proposal(self) -> None:
        """`/open` 目录无组件 / 无锚点；三子菜单路径、顺序、组件、图标、文案与 help_key 符合提案。"""
        menu_rows = _menu_rows()
        menu_i18n: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for row in _package().rows:
            if row.table == "sys_menu_i18n":
                menu_i18n.set((_ref_path(row.key["mid"]), str(row.key["locale"])), str(row.values["name"]))
        for path, (zh, en, component, icon, sort, parent, help_key) in _OPEN_MENUS.items():
            assert path in menu_rows
            row = menu_rows[path]
            if parent == "0":
                assert row.values["parent_id"] == 0
            else:
                assert _ref_path(row.values["parent_id"]) == parent
            assert row.values["name"] == zh
            assert row.values.get("component", "") == component
            assert row.values["icon"] == icon
            assert row.values["sort"] == sort
            assert row.values["hidden"] is False
            assert row.values["status"] == "enabled"
            assert row.values.get("help_key") == help_key
            assert menu_i18n.get((path, "zh-CN")) == zh
            assert menu_i18n.get((path, "en-US")) == en

    def test_shared_open_form_and_three_menu_links(self) -> None:
        """共享表单挂 open 业务（component open/clients）；三个子菜单均关联该表单。"""
        rows = _package().rows
        forms = [row for row in rows if row.table == "sys_form" and _ref_code(row.key["business_id"]) == "open"]
        assert len(forms) == 1
        form = forms[0]
        assert form.values["component"] == "open/clients"
        assert form.values["status"] == "enabled"
        assert form.values.get("help_key") is None
        links = [row for row in rows if row.table == "sys_menu_form"]
        linked_paths: ConcurrentStableList[str] = ConcurrentStableList()
        for link in links:
            form_ref = _as_ref(link.key["form_id"])
            if _ref_code(form_ref.key["business_id"]) != "open":
                continue
            linked_paths.add(_ref_path(link.key["menu_id"]))
        assert set(linked_paths) == set(_SUBMENU_PATHS)
        assert len(linked_paths) == 3

    def test_buttons_bind_permissions_and_help_keys(self) -> None:
        """三个按钮逐权限码绑定，名称 / 类型 / 排序 / help_key 符合提案。"""
        rows = _package().rows
        buttons: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_button":
                continue
            mid_ref = _as_ref(row.key["mid"])
            if _ref_code(mid_ref.key["business_id"]) != "open":
                continue
            buttons.set(str(row.values["name"]), row)
        assert set(buttons) == set(_OPEN_BUTTONS)
        for name, (action, button_type, sort, help_key) in _OPEN_BUTTONS.items():
            row = buttons[name]
            permission_ref = _as_ref(row.key["permission_id"])
            assert _ref_code(permission_ref.key["business_id"]) == "open"
            assert _ref_code(permission_ref.key["action_id"]) == action
            assert row.values["type"] == button_type
            assert row.values["sort"] == sort
            assert row.values["status"] == "enabled"
            assert row.values["help_key"] == help_key

    def test_help_keys_valid_and_globally_unique(self) -> None:
        """五个锚点表全部非空 help_key 形状合法且全局唯一；open 锚点集合齐备。"""
        kind_by_table = {
            "sys_menu": HelpAnchorKind.MENU,
            "sys_form": HelpAnchorKind.FORM,
            "sys_field": HelpAnchorKind.FIELD,
            "sys_button": HelpAnchorKind.BUTTON,
            "sys_action": HelpAnchorKind.ACTION,
        }
        seen: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in _package().rows:
            kind = kind_by_table.get(row.table)
            if kind is None:
                continue
            raw = row.values.get("help_key")
            if raw is None:
                continue
            value = validate_help_key(str(raw), kind=kind, declaring_product="platform")
            assert value is not None
            assert value not in seen, f"help_key 重复：{value}（{seen.get(value)} / {row.table}）"
            seen.set(value, row.table)
        expected = {str(help_key) for *_, help_key in _OPEN_MENUS.values() if help_key is not None} | {
            str(help_key) for _, _, _, help_key in _OPEN_BUTTONS.values()
        }
        assert expected <= set(seen)
        assert set(expected) == {
            "platform:open_clients:::",
            "platform:open_logs:::",
            "platform:open_webhooks:::",
            "platform:open:open::query",
            "platform:open:open::manage",
            "platform:open:open::call",
        }

    def test_help_coverage_exemptions_empty(self) -> None:
        """帮助覆盖率豁免文件为空（零豁免）。"""
        path = resolve_backend_root("alembic.ini").parent / "deploy" / "help" / "coverage_exemptions.json"
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        assert payload == {"schema_version": 1, "exemptions": []}


class TestOpenSeedExecution(DbCase):
    """平台库真实执行 seed-menu 后行可读，open 分组帮助覆盖率 100%。"""

    db_kind = "platform"

    async def test_seed_rows_and_help_coverage_full(self) -> None:
        """种子实跑后业务 / 三权限 / 菜单 / 表单 / 关联 / 三按钮可读；open 分组动作与菜单覆盖率 100%。"""
        await run_data_package(self.db, data_file=menu_seed.DATA_FILE, policy=menu_seed.POLICY)
        await self.db.commit()

        business = (
            (
                await self.db.execute(
                    select(SysBusiness).where(SysBusiness.code == "open", SysBusiness.deleted_at.is_(None))
                )
            )
            .scalars()
            .first()
        )
        assert business is not None
        actions = {
            row.code: row
            for row in (
                await self.db.execute(
                    select(SysAction).where(
                        SysAction.code.in_(["view", "call", "manage"]),
                        SysAction.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        assert set(actions) == {"view", "call", "manage"}
        permissions = (
            (
                await self.db.execute(
                    select(SysPermission).where(
                        SysPermission.business_id == business.id,
                        SysPermission.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        granted_actions = {
            action_code
            for action_code, action in actions.items()
            if any(row.action_id == action.id and row.status == "enabled" for row in permissions)
        }
        assert granted_actions == {"view", "call", "manage"}

        menus = {
            row.path: row
            for row in (
                await self.db.execute(
                    select(SysMenu).where(
                        SysMenu.path.in_(list(_OPEN_MENUS)),
                        SysMenu.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        assert set(menus) == set(_OPEN_MENUS)
        assert all(menus[path].help_key == _OPEN_MENUS[path][6] for path in _OPEN_MENUS)
        i18n_rows = (
            (
                await self.db.execute(
                    select(SysMenuI18n).where(
                        SysMenuI18n.mid.in_([menu.id for menu in menus.values()]),
                        SysMenuI18n.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(i18n_rows) == 8

        form = (
            (
                await self.db.execute(
                    select(SysForm).where(SysForm.business_id == business.id, SysForm.deleted_at.is_(None))
                )
            )
            .scalars()
            .first()
        )
        assert form is not None
        assert form.component == "open/clients"
        links = (
            (
                await self.db.execute(
                    select(SysMenuForm).where(SysMenuForm.form_id == form.id, SysMenuForm.deleted_at.is_(None))
                )
            )
            .scalars()
            .all()
        )
        assert {link.menu_id for link in links} == {menus[path].id for path in _SUBMENU_PATHS}

        buttons = (
            (await self.db.execute(select(SysButton).where(SysButton.mid == form.id, SysButton.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        assert len(buttons) == 3
        assert {button.help_key for button in buttons} == {item[3] for item in _OPEN_BUTTONS.values()}

        snapshot = await load_help_coverage_snapshot(cast("DbSession", self.db))
        scope = HelpCoverageScope(
            product_keys=ConcurrentStableFrozenList(),
            module_keys=ConcurrentStableFrozenList(("open",)),
            kinds=ConcurrentStableFrozenList(),
            include_covered=True,
        )
        ledger = build_help_coverage_ledger(snapshot, as_of=date(2026, 12, 23), scope=scope)
        assert ledger.actions.total == 3
        assert ledger.actions.covered == 3
        assert ledger.actions.gap == 0
        assert ledger.actions.coverage == 1.0
        assert ledger.menus.total == 3
        assert ledger.menus.covered == 3
        assert ledger.menus.gap == 0
        assert ledger.menus.coverage == 1.0
        assert all(unit.status == "covered" for unit in ledger.units)
        assert not ledger.applied_exemptions
        assert not ledger.expired_exemptions
        assert not ledger.stale_exemptions
