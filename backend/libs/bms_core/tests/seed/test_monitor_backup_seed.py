"""监控与备份权限码、菜单表单按钮与帮助锚点种子（01_02；Kiwi 3641）。

覆盖：
- `seed-menu.toml` 中 `monitor` / `backup` 业务名称不变；`monitor:view` / `monitor:cache` /
  `backup:query` 保持启用，新增 `backup:manage` / `backup:trigger`；无 `monitor:manage`；
- `/monitor/overview`、`/monitor/cache`、`/platform/backup` 三菜单路径 / 组件 / 图标 / 排序 /
  父级 / 中英文案 / `help_key`；
- `monitor` / `backup` 共享表单（不设 `help_key`）+ 三条 `sys_menu_form` 关联；
- 五按钮（查询 / 缓存管理；查询 / 配置 / 手动备份）权限 / 类型 / 排序 / `help_key`；
- 八锚点五段式形状合法且跨五表全局唯一；豁免文件为空；
- 平台库真实执行种子后行可读，`monitor` / `backup` 分组帮助覆盖率动作与菜单 100%、零豁免、对账一致。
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
    pytest.mark.kiwi_id(3641),
    pytest.mark.xdist_group("seed-relocation"),
]

_MONITOR_BACKUP_MENUS: ConcurrentStableDict[str, tuple[str, str, str, str, int, str, str | None]] = (
    ConcurrentStableDict(
        {
            "/monitor/overview": (
                "系统监控",
                "System monitoring",
                "monitor/overview",
                "el:monitor",
                5,
                "/monitor",
                "platform:monitor_overview:::",
            ),
            "/monitor/cache": (
                "缓存管理",
                "Cache management",
                "monitor/cache",
                "el:refresh",
                6,
                "/monitor",
                "platform:monitor_cache:::",
            ),
            "/platform/backup": (
                "备份管理",
                "Backup management",
                "platform/backup",
                "el:folder-opened",
                6,
                "/platform",
                "platform:backup:::",
            ),
        }
    )
)
"""三菜单的期望元数据（中文名 / 英文名 / 组件 / 图标 / 排序 / 父路径 / help_key）。"""

_MONITOR_BUTTONS: ConcurrentStableDict[str, tuple[str, str, int, str]] = ConcurrentStableDict(
    {
        "查询": ("view", "toolbar", 1, "platform:monitor:monitor::view"),
        "缓存管理": ("cache", "interface", 2, "platform:monitor:monitor::cache"),
    }
)
"""monitor 表单两个按钮的期望权限动作 / 类型 / 排序 / help_key。"""

_BACKUP_BUTTONS: ConcurrentStableDict[str, tuple[str, str, int, str]] = ConcurrentStableDict(
    {
        "查询": ("query", "toolbar", 1, "platform:backup:backup::query"),
        "配置": ("manage", "toolbar", 2, "platform:backup:backup::manage"),
        "手动备份": ("trigger", "interface", 3, "platform:backup:backup::trigger"),
    }
)
"""backup 表单三个按钮的期望权限动作 / 类型 / 排序 / help_key。"""

_SUBMENU_PATHS = ConcurrentStableFrozenList(("/monitor/overview", "/monitor/cache", "/platform/backup"))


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


class TestMonitorBackupSeedPackage(UnitCase):
    """种子数据文件契约：权限码、菜单、共享表单、按钮、帮助锚点与豁免。"""

    def test_business_names_unchanged_and_permissions_enabled(self) -> None:
        """业务中英文名称不变；monitor 两权限与 backup 三权限启用；种子内无 monitor:manage。"""
        rows = _package().rows
        businesses = {str(row.key["code"]): row for row in rows if row.table == "sys_business"}
        assert businesses["monitor"].values["name"] == "系统监控"
        assert businesses["backup"].values["name"] == "备份管理"
        business_i18n: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for row in rows:
            if row.table == "sys_business_i18n":
                business_i18n.set((_ref_code(row.key["mid"]), str(row.key["locale"])), str(row.values["name"]))
        assert business_i18n.get(("monitor", "zh-CN")) == "系统监控"
        assert business_i18n.get(("monitor", "en-US")) == "System monitoring"
        assert business_i18n.get(("backup", "zh-CN")) == "备份管理"
        assert business_i18n.get(("backup", "en-US")) == "Backup management"

        permissions: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        actions_used: ConcurrentStableList[str] = ConcurrentStableList()
        for row in rows:
            if row.table != "sys_permission":
                continue
            business_code = _ref_code(row.key["business_id"])
            if business_code not in ("monitor", "backup"):
                continue
            action_code = _ref_code(row.key["action_id"])
            permissions.set((business_code, action_code), str(row.values["status"]))
            actions_used.add(action_code)
        assert dict(permissions) == {
            ("monitor", "view"): "enabled",
            ("monitor", "cache"): "enabled",
            ("backup", "query"): "enabled",
            ("backup", "manage"): "enabled",
            ("backup", "trigger"): "enabled",
        }
        assert ("monitor", "manage") not in permissions
        actions = {str(row.key["code"]): row for row in rows if row.table == "sys_action"}
        assert {"view", "cache", "query", "manage", "trigger"} <= set(actions)
        assert set(actions_used) <= set(actions)

    def test_menu_rows_and_i18n_match_proposal(self) -> None:
        """三菜单路径、顺序、组件、图标、文案与 help_key 符合提案。"""
        menu_rows = _menu_rows()
        menu_i18n: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for row in _package().rows:
            if row.table == "sys_menu_i18n":
                menu_i18n.set((_ref_path(row.key["mid"]), str(row.key["locale"])), str(row.values["name"]))
        assert set(_MONITOR_BACKUP_MENUS) <= set(menu_rows)
        for path, (zh, en, component, icon, sort, parent, help_key) in _MONITOR_BACKUP_MENUS.items():
            row = menu_rows[path]
            assert _ref_path(row.values["parent_id"]) == parent
            assert row.values["name"] == zh
            assert row.values["component"] == component
            assert row.values["icon"] == icon
            assert row.values["sort"] == sort
            assert row.values["hidden"] is False
            assert row.values["status"] == "enabled"
            assert row.values.get("help_key") == help_key
            assert menu_i18n.get((path, "zh-CN")) == zh
            assert menu_i18n.get((path, "en-US")) == en

    def test_shared_forms_and_three_menu_links(self) -> None:
        """monitor / backup 各一个共享表单（不设 help_key）；三个新菜单均关联对应表单。"""
        rows = _package().rows
        forms: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
        for row in rows:
            if row.table == "sys_form" and _ref_code(row.key["business_id"]) in ("monitor", "backup"):
                forms.set(_ref_code(row.key["business_id"]), row)
        assert set(forms) == {"monitor", "backup"}
        assert forms["monitor"].values["component"] == "monitor/overview"
        assert forms["backup"].values["component"] == "platform/backup"
        for form in forms.values():
            assert form.values["status"] == "enabled"
            assert form.values.get("help_key") is None

        links: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_menu_form":
                continue
            form_ref = _as_ref(row.key["form_id"])
            business_code = _ref_code(form_ref.key["business_id"])
            if business_code not in ("monitor", "backup"):
                continue
            links.set(_ref_path(row.key["menu_id"]), business_code)
        assert dict(links) == {
            "/monitor/overview": "monitor",
            "/monitor/cache": "monitor",
            "/platform/backup": "backup",
        }

    def test_buttons_bind_permissions_and_help_keys(self) -> None:
        """五按钮逐权限码绑定，名称 / 类型 / 排序 / help_key 符合提案。"""
        rows = _package().rows
        buttons: ConcurrentStableDict[tuple[str, str], DataRow] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_button":
                continue
            mid_ref = _as_ref(row.key["mid"])
            business_code = _ref_code(mid_ref.key["business_id"])
            if business_code not in ("monitor", "backup"):
                continue
            buttons.set((business_code, str(row.values["name"])), row)
        assert set(buttons) == {
            ("monitor", "查询"),
            ("monitor", "缓存管理"),
            ("backup", "查询"),
            ("backup", "配置"),
            ("backup", "手动备份"),
        }
        for (business_code, name), row in buttons.items():
            expected = _MONITOR_BUTTONS if business_code == "monitor" else _BACKUP_BUTTONS
            action, button_type, sort, help_key = expected[name]
            permission_ref = _as_ref(row.key["permission_id"])
            assert _ref_code(permission_ref.key["business_id"]) == business_code
            assert _ref_code(permission_ref.key["action_id"]) == action
            assert row.values["type"] == button_type
            assert row.values["sort"] == sort
            assert row.values["status"] == "enabled"
            assert row.values["help_key"] == help_key

    def test_help_keys_valid_and_globally_unique(self) -> None:
        """五锚点表全部非空 help_key 形状合法且全局唯一；新增 8 锚点齐备。"""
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
        expected = (
            {str(help_key) for *_, help_key in _MONITOR_BACKUP_MENUS.values() if help_key is not None}
            | {str(help_key) for _, _, _, help_key in _MONITOR_BUTTONS.values()}
            | {str(help_key) for _, _, _, help_key in _BACKUP_BUTTONS.values()}
        )
        assert expected <= set(seen)
        assert expected == {
            "platform:monitor_overview:::",
            "platform:monitor_cache:::",
            "platform:backup:::",
            "platform:monitor:monitor::view",
            "platform:monitor:monitor::cache",
            "platform:backup:backup::query",
            "platform:backup:backup::manage",
            "platform:backup:backup::trigger",
        }

    def test_help_coverage_exemptions_empty(self) -> None:
        """帮助覆盖率豁免文件为空（零豁免）。"""
        path = resolve_backend_root("alembic.ini").parent / "deploy" / "help" / "coverage_exemptions.json"
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        assert payload == {"schema_version": 1, "exemptions": []}


class TestMonitorBackupSeedExecution(DbCase):
    """平台库真实执行 seed-menu 后行可读，monitor / backup 分组帮助覆盖率 100%。"""

    db_kind = "platform"

    async def test_seed_rows_and_help_coverage_full(self) -> None:
        """种子实跑后权限 / 菜单 / 表单 / 关联 / 按钮可读；monitor 与 backup 分组覆盖率 100%。"""
        await run_data_package(self.db, data_file=menu_seed.DATA_FILE, policy=menu_seed.POLICY)
        await self.db.commit()

        businesses = {
            row.code: row
            for row in (
                await self.db.execute(
                    select(SysBusiness).where(
                        SysBusiness.code.in_(["monitor", "backup"]),
                        SysBusiness.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        assert set(businesses) == {"monitor", "backup"}

        actions = {
            row.code: row
            for row in (
                await self.db.execute(
                    select(SysAction).where(
                        SysAction.code.in_(["view", "cache", "query", "manage", "trigger"]),
                        SysAction.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        expected_actions = {
            "monitor": {"view", "cache"},
            "backup": {"query", "manage", "trigger"},
        }
        for business_code, expected_codes in expected_actions.items():
            business = businesses[business_code]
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
            granted = {
                action_code
                for action_code, action in actions.items()
                if any(row.action_id == action.id and row.status == "enabled" for row in permissions)
            }
            assert granted == expected_codes, business_code

        menus = {
            row.path: row
            for row in (
                await self.db.execute(
                    select(SysMenu).where(
                        SysMenu.path.in_(list(_MONITOR_BACKUP_MENUS)),
                        SysMenu.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        assert set(menus) == set(_MONITOR_BACKUP_MENUS)
        assert all(menus[path].help_key == _MONITOR_BACKUP_MENUS[path][6] for path in _MONITOR_BACKUP_MENUS)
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
        assert len(i18n_rows) == 6

        forms: ConcurrentStableDict[str, SysForm] = ConcurrentStableDict()
        for row in (await self.db.execute(select(SysForm).where(SysForm.deleted_at.is_(None)))).scalars().all():
            for business_code, business in businesses.items():
                if row.business_id == business.id:
                    forms.set(business_code, row)
        assert set(forms) == {"monitor", "backup"}
        assert forms["monitor"].component == "monitor/overview"
        assert forms["backup"].component == "platform/backup"

        links = (
            (
                await self.db.execute(
                    select(SysMenuForm).where(
                        SysMenuForm.form_id.in_([form.id for form in forms.values()]),
                        SysMenuForm.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(links) == 3

        monitor_buttons = (
            (
                await self.db.execute(
                    select(SysButton).where(
                        SysButton.mid == forms["monitor"].id,
                        SysButton.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        backup_buttons = (
            (
                await self.db.execute(
                    select(SysButton).where(
                        SysButton.mid == forms["backup"].id,
                        SysButton.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(monitor_buttons) == 2
        assert len(backup_buttons) == 3
        assert {button.help_key for button in monitor_buttons} == {item[3] for item in _MONITOR_BUTTONS.values()}
        assert {button.help_key for button in backup_buttons} == {item[3] for item in _BACKUP_BUTTONS.values()}

        snapshot = await load_help_coverage_snapshot(cast("DbSession", self.db))
        scope = HelpCoverageScope(
            product_keys=ConcurrentStableFrozenList(),
            module_keys=ConcurrentStableFrozenList(("monitor", "backup")),
            kinds=ConcurrentStableFrozenList(),
            include_covered=True,
        )
        ledger = build_help_coverage_ledger(snapshot, as_of=date(2026, 12, 25), scope=scope)
        assert ledger.actions.total == 5
        assert ledger.actions.covered == 5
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
