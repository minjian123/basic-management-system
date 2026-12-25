"""任务调度菜单 / 表单 / 按钮 / 帮助锚点种子与执行记录筛选（阶段十三 06_01 · Kiwi 3654）。

覆盖：
- `seed-menu.toml` 中 `/platform/tasks` 菜单（组件 / 图标 / 排序 / 父级 / 中英文案 / `help_key`）；
- `task` 共享表单（不设 `help_key`）+ `sys_menu_form` 关联；
- 三按钮（查询 / 维护 / 手动触发）绑定既有 `task:query` / `task:manage` / `task:trigger` 与锚点；
- 锚点五段式合法且全局唯一；豁免文件为空；
- 平台库真实执行种子后行可读，`task` 分组帮助覆盖率动作与菜单 100%、零豁免、对账一致。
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
    pytest.mark.kiwi_id(3654),
    pytest.mark.xdist_group("seed-relocation"),
]

_TASK_MENU_PATH = "/platform/tasks"
_TASK_MENU = ("任务调度", "Task scheduling", "platform/tasks", "el:clock", 7, "/platform", "platform:tasks:::")
"""任务调度菜单的期望元数据（中文名 / 英文名 / 组件 / 图标 / 排序 / 父路径 / help_key）。"""

_TASK_BUTTONS: ConcurrentStableDict[str, tuple[str, str, int, str]] = ConcurrentStableDict(
    {
        "查询": ("query", "toolbar", 1, "platform:task:task::query"),
        "维护": ("manage", "toolbar", 2, "platform:task:task::manage"),
        "手动触发": ("trigger", "toolbar", 3, "platform:task:task::trigger"),
    }
)
"""任务表单三个按钮的期望权限动作 / 类型 / 排序 / help_key。"""


def _package() -> DataPackage:
    """读取 seed-menu 数据包。"""
    return menu_seed.load_package()


def _as_ref(value: object) -> DataRef:
    """断言并返回 `$ref` 对象（用于嵌套引用逐级取值）。"""
    assert isinstance(value, DataRef)
    return value


def _ref_code(value: object) -> str:
    """取 `$ref` 目标的 code（非引用即断言失败）。"""
    return str(_as_ref(value).key["code"])


def _ref_path(value: object) -> str:
    """取 `$ref` 目标的菜单 path（非引用即断言失败）。"""
    return str(_as_ref(value).key["path"])


class TestTaskSeedPackage(UnitCase):
    """任务调度种子数据文件契约。"""

    def test_menu_row_and_i18n(self) -> None:
        """菜单路径、父级、排序、组件、图标、中英文案与 help_key 符合口径。"""
        rows = _package().rows
        menu_row = next(row for row in rows if row.table == "sys_menu" and row.key.get("path") == _TASK_MENU_PATH)
        zh, en, component, icon, sort, parent, help_key = _TASK_MENU
        assert _ref_path(menu_row.values["parent_id"]) == parent
        assert menu_row.values["name"] == zh
        assert menu_row.values["component"] == component
        assert menu_row.values["icon"] == icon
        assert menu_row.values["sort"] == sort
        assert menu_row.values["hidden"] is False
        assert menu_row.values["status"] == "enabled"
        assert menu_row.values["help_key"] == help_key

        i18n: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in rows:
            if row.table == "sys_menu_i18n" and _ref_path(row.key["mid"]) == _TASK_MENU_PATH:
                i18n.set(str(row.key["locale"]), str(row.values["name"]))
        assert dict(i18n) == {"zh-CN": zh, "en-US": en}

    def test_shared_form_and_menu_link(self) -> None:
        """任务共享表单（不设 help_key）与菜单关联齐备。"""
        rows = _package().rows
        form_row = next(row for row in rows if row.table == "sys_form" and _ref_code(row.key["business_id"]) == "task")
        assert form_row.values["component"] == "platform/tasks"
        assert form_row.values["status"] == "enabled"
        assert form_row.values.get("help_key") is None

        links: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_menu_form":
                continue
            form_ref = _as_ref(row.key["form_id"])
            business_code = _ref_code(form_ref.key["business_id"])
            if business_code == "task":
                links.set(_ref_path(row.key["menu_id"]), business_code)
        assert dict(links) == {_TASK_MENU_PATH: "task"}

    def test_buttons_bind_existing_permissions_and_help_keys(self) -> None:
        """三按钮绑定既有 task 三权限，名称 / 类型 / 排序 / help_key 符合口径。"""
        rows = _package().rows
        actions = {str(row.key["code"]) for row in rows if row.table == "sys_action"}
        buttons: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_button":
                continue
            business_code = _ref_code(_as_ref(row.key["mid"]).key["business_id"])
            if business_code == "task":
                buttons.set(str(row.values["name"]), row)
        assert set(buttons) == set(_TASK_BUTTONS)
        for name, (action, button_type, sort, help_key) in _TASK_BUTTONS.items():
            row = buttons[name]
            permission_ref = _as_ref(row.key["permission_id"])
            assert _ref_code(permission_ref.key["business_id"]) == "task"
            assert _ref_code(permission_ref.key["action_id"]) == action
            assert action in actions
            assert row.values["type"] == button_type
            assert row.values["sort"] == sort
            assert row.values["status"] == "enabled"
            assert row.values["help_key"] == help_key

    def test_help_keys_valid_and_globally_unique(self) -> None:
        """任务新增四锚点（菜单 + 三按钮）形状合法且在五表全局唯一。"""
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
        expected = {_TASK_MENU[6]} | {item[3] for item in _TASK_BUTTONS.values()}
        assert expected == {
            "platform:tasks:::",
            "platform:task:task::query",
            "platform:task:task::manage",
            "platform:task:task::trigger",
        }
        assert expected <= set(seen)

    def test_help_coverage_exemptions_empty(self) -> None:
        """帮助覆盖率豁免文件为空（零豁免）。"""
        path = resolve_backend_root("alembic.ini").parent / "deploy" / "help" / "coverage_exemptions.json"
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        assert payload == {"schema_version": 1, "exemptions": []}


class TestTaskSeedExecution(DbCase):
    """平台库真实执行 seed-menu 后任务调度行可读，task 分组帮助覆盖率 100%。"""

    db_kind = "platform"

    async def test_seed_rows_and_help_coverage_full(self) -> None:
        """种子实跑后任务菜单 / 表单 / 关联 / 按钮可读；task 分组覆盖率 100%、零豁免。"""
        await run_data_package(self.db, data_file=menu_seed.DATA_FILE, policy=menu_seed.POLICY)
        await self.db.commit()

        business = (
            (
                await self.db.execute(
                    select(SysBusiness).where(
                        SysBusiness.code == "task",
                        SysBusiness.deleted_at.is_(None),
                    )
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
                        SysAction.code.in_(["query", "manage", "trigger"]),
                        SysAction.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        }
        assert set(actions) == {"query", "manage", "trigger"}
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
        assert granted == {"query", "manage", "trigger"}

        menu = (
            (
                await self.db.execute(
                    select(SysMenu).where(SysMenu.path == _TASK_MENU_PATH, SysMenu.deleted_at.is_(None))
                )
            )
            .scalars()
            .first()
        )
        assert menu is not None
        assert menu.help_key == _TASK_MENU[6]
        i18n_rows = (
            (
                await self.db.execute(
                    select(SysMenuI18n).where(
                        SysMenuI18n.mid == menu.id,
                        SysMenuI18n.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {row.locale: row.name for row in i18n_rows} == {"zh-CN": _TASK_MENU[0], "en-US": _TASK_MENU[1]}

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
        assert form.component == "platform/tasks"
        assert form.help_key is None

        links = (
            (
                await self.db.execute(
                    select(SysMenuForm).where(
                        SysMenuForm.menu_id == menu.id,
                        SysMenuForm.form_id == form.id,
                        SysMenuForm.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(links) == 1

        buttons = (
            (await self.db.execute(select(SysButton).where(SysButton.mid == form.id, SysButton.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        assert len(buttons) == 3
        assert {button.name for button in buttons} == set(_TASK_BUTTONS)
        assert {button.help_key for button in buttons} == {item[3] for item in _TASK_BUTTONS.values()}

        snapshot = await load_help_coverage_snapshot(cast("DbSession", self.db))
        scope = HelpCoverageScope(
            product_keys=ConcurrentStableFrozenList(),
            module_keys=ConcurrentStableFrozenList(("task",)),
            kinds=ConcurrentStableFrozenList(),
            include_covered=True,
        )
        ledger = build_help_coverage_ledger(snapshot, as_of=date(2026, 12, 25), scope=scope)
        assert ledger.actions.total == 3
        assert ledger.actions.covered == 3
        assert ledger.actions.gap == 0
        assert ledger.actions.coverage == 1.0
        assert ledger.menus.total == 1
        assert ledger.menus.covered == 1
        assert ledger.menus.gap == 0
        assert ledger.menus.coverage == 1.0
        assert all(unit.status == "covered" for unit in ledger.units)
        assert not ledger.applied_exemptions
        assert not ledger.expired_exemptions
        assert not ledger.stale_exemptions
