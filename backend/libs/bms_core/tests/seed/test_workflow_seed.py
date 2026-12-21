"""工作流权限码、菜单按钮与帮助锚点种子（05_02；Kiwi 3597）。

覆盖：
- `seed-menu.toml` 中 wf 业务、四权限码（含 manage）、四菜单、共享表单、关联、四按钮与帮助锚点；
- `help_key` 形状合法且跨五表全局唯一；豁免文件为空；
- `wf.task_timeout_days="0"` 平台默认可供 04_02 消费；
- 平台库真实执行种子后行可读，帮助覆盖率台账 wf 分组动作 / 菜单覆盖率 100%、零豁免。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import select

from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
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
    pytest.mark.kiwi_id(3597),
    pytest.mark.xdist_group("seed-relocation"),
]

_WF_MENUS: ConcurrentStableDict[str, tuple[str, str, str, str, int, str, str | None]] = ConcurrentStableDict(
    {
        "/wf": ("工作流", "Workflow", "", "el:connection", 15, "0", None),
        "/wf/processes": (
            "流程建模",
            "Process modeling",
            "wf/processes",
            "el:edit",
            1,
            "/wf",
            "platform:wf_processes:::",
        ),
        "/wf/instances": (
            "流程实例",
            "Process instances",
            "wf/instances",
            "el:list",
            2,
            "/wf",
            "platform:wf_instances:::",
        ),
        "/wf/tasks": (
            "我的待办/已办",
            "My tasks",
            "wf/tasks",
            "el:check",
            3,
            "/wf",
            "platform:wf_tasks:::",
        ),
        "/wf/records": (
            "审批记录",
            "Approval records",
            "wf/records",
            "el:document",
            4,
            "/wf",
            "platform:wf_records:::",
        ),
    }
)
"""四类菜单 + 工作流目录的期望元数据（中文名 / 英文名 / 组件 / 图标 / 排序 / 父路径 / help_key）。"""

_WF_BUTTONS: ConcurrentStableDict[str, tuple[str, str, int, str]] = ConcurrentStableDict(
    {
        "define": ("流程建模与发布", "toolbar", 1, "platform:wf:wf::define"),
        "approve": ("审批办理", "interface", 2, "platform:wf:wf::approve"),
        "query": ("查询", "toolbar", 3, "platform:wf:wf::query"),
        "manage": ("异常实例处置", "interface", 4, "platform:wf:wf::manage"),
    }
)
"""四个权限按钮的期望名称 / 类型 / 排序 / help_key。"""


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


class TestWorkflowSeedPackage(UnitCase):
    """种子数据文件契约：权限码、菜单、表单、按钮、帮助锚点与参数。"""

    def test_wf_business_and_four_permissions_enabled(self) -> None:
        """wf 业务码存在；query / approve / define / manage 四权限码均启用且动作码存在。"""
        rows = _package().rows
        businesses = {str(row.key["code"]) for row in rows if row.table == "sys_business"}
        actions = {str(row.key["code"]): row for row in rows if row.table == "sys_action"}
        assert "wf" in businesses
        assert {"define", "approve", "query", "manage"} <= set(actions)
        wf_actions = ConcurrentStableDict[str, str]()
        for row in rows:
            if row.table == "sys_permission" and _ref_code(row.key["business_id"]) == "wf":
                wf_actions.set(_ref_code(row.key["action_id"]), str(row.values["status"]))
        assert dict(wf_actions) == {
            "query": "enabled",
            "approve": "enabled",
            "define": "enabled",
            "manage": "enabled",
        }

    def test_menu_rows_and_i18n_match_proposal(self) -> None:
        """/wf 目录无组件 / 无锚点；四子菜单路径、顺序、组件、图标、文案与 help_key 符合提案。"""
        menu_rows = _menu_rows()
        menu_i18n: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for row in _package().rows:
            if row.table == "sys_menu_i18n":
                menu_i18n.set((_ref_path(row.key["mid"]), str(row.key["locale"])), str(row.values["name"]))
        for path, (zh, en, component, icon, sort, parent, help_key) in _WF_MENUS.items():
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

    def test_shared_wf_form_and_four_menu_links(self) -> None:
        """共享表单挂 wf 业务（component wf/processes）；四个子菜单均关联该表单。"""
        rows = _package().rows
        forms = [row for row in rows if row.table == "sys_form" and _ref_code(row.key["business_id"]) == "wf"]
        assert len(forms) == 1
        form = forms[0]
        assert form.values["component"] == "wf/processes"
        assert form.values["status"] == "enabled"
        links = [row for row in rows if row.table == "sys_menu_form"]
        linked_paths = ConcurrentStableList[str]()
        for link in links:
            form_ref = _as_ref(link.key["form_id"])
            if _ref_code(form_ref.key["business_id"]) != "wf":
                continue
            linked_paths.add(_ref_path(link.key["menu_id"]))
        assert set(linked_paths) == {"/wf/processes", "/wf/instances", "/wf/tasks", "/wf/records"}
        assert len(linked_paths) == 4

    def test_buttons_bind_permissions_and_help_keys(self) -> None:
        """四个按钮逐权限码绑定，名称 / 类型 / 排序 / help_key 符合提案。"""
        rows = _package().rows
        buttons: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
        for row in rows:
            if row.table != "sys_button":
                continue
            mid_ref = _as_ref(row.key["mid"])
            if _ref_code(mid_ref.key["business_id"]) != "wf":
                continue
            permission_ref = _as_ref(row.key["permission_id"])
            action = _ref_code(permission_ref.key["action_id"])
            assert _ref_code(permission_ref.key["business_id"]) == "wf"
            buttons.set(action, row)
        assert set(buttons) == {"define", "approve", "query", "manage"}
        for action, (name, button_type, sort, help_key) in _WF_BUTTONS.items():
            row = buttons[action]
            assert row.values["name"] == name
            assert row.values["type"] == button_type
            assert row.values["sort"] == sort
            assert row.values["status"] == "enabled"
            assert row.values["help_key"] == help_key

    def test_help_keys_valid_and_globally_unique(self) -> None:
        """五个锚点表全部非空 help_key 形状合法且全局唯一；wf 锚点集合齐备。"""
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
        expected = {str(help_key) for *_, help_key in _WF_MENUS.values() if help_key is not None} | {
            str(help_key) for _, _, _, help_key in _WF_BUTTONS.values()
        }
        assert expected <= set(seen)
        assert set(expected) == {
            "platform:wf_processes:::",
            "platform:wf_instances:::",
            "platform:wf_tasks:::",
            "platform:wf_records:::",
            "platform:wf:wf::define",
            "platform:wf:wf::approve",
            "platform:wf:wf::query",
            "platform:wf:wf::manage",
        }

    def test_help_coverage_exemptions_empty(self) -> None:
        """帮助覆盖率豁免文件为空（零豁免）。"""
        path = resolve_backend_root("alembic.ini").parent / "deploy" / "help" / "coverage_exemptions.json"
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        assert payload == {"schema_version": 1, "exemptions": []}

    def test_task_timeout_days_platform_default(self) -> None:
        """平台默认参数 wf.task_timeout_days 值为 0（供 04_02 消费）。"""
        item = next(item for item in PLATFORM_CONFIG_DEFAULTS if item.config_key == "wf.task_timeout_days")
        assert item.value == "0"
        assert "待办超时提醒天数" in item.remark


class TestWorkflowSeedExecution(DbCase):
    """平台库真实执行 seed-menu 后行可读，wf 分组帮助覆盖率 100%。"""

    db_kind = "platform"

    async def test_seed_rows_and_help_coverage_full(self) -> None:
        """种子实跑后四权限 / 四菜单 / 表单 / 四按钮可读；wf 分组动作与菜单覆盖率 100%、对账一致。"""
        await run_data_package(self.db, data_file=menu_seed.DATA_FILE, policy=menu_seed.POLICY)
        await self.db.commit()

        business = (
            (
                await self.db.execute(
                    select(SysBusiness).where(SysBusiness.code == "wf", SysBusiness.deleted_at.is_(None))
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
                    select(SysAction).where(SysAction.code.in_(["define", "approve", "query", "manage"]))
                )
            )
            .scalars()
            .all()
        }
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
        permission_actions = {
            row.id: next(code for code, item in actions.items() if item.id == row.action_id) for row in permissions
        }
        assert set(permission_actions.values()) == {"define", "approve", "query", "manage"}
        assert all(row.status == "enabled" for row in permissions)

        menus = {
            row.path: row
            for row in (
                await self.db.execute(
                    select(SysMenu).where(SysMenu.path.in_(list(_WF_MENUS)), SysMenu.deleted_at.is_(None))
                )
            )
            .scalars()
            .all()
        }
        assert set(menus) == set(_WF_MENUS)
        assert all(menus[path].help_key == _WF_MENUS[path][6] for path in _WF_MENUS)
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
        assert len(i18n_rows) == 10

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
        assert form.component == "wf/processes"
        links = (
            (
                await self.db.execute(
                    select(SysMenuForm).where(SysMenuForm.form_id == form.id, SysMenuForm.deleted_at.is_(None))
                )
            )
            .scalars()
            .all()
        )
        assert {link.menu_id for link in links} == {menu.id for menu in menus.values() if menu.path != "/wf"}

        buttons = (
            (await self.db.execute(select(SysButton).where(SysButton.mid == form.id, SysButton.deleted_at.is_(None))))
            .scalars()
            .all()
        )
        assert len(buttons) == 4
        assert {button.help_key for button in buttons} == {item[3] for item in _WF_BUTTONS.values()}

        snapshot = await load_help_coverage_snapshot(cast("DbSession", self.db))
        scope = HelpCoverageScope(
            product_keys=ConcurrentStableFrozenList(),
            module_keys=ConcurrentStableFrozenList(("wf",)),
            kinds=ConcurrentStableFrozenList(),
            include_covered=True,
        )
        ledger = build_help_coverage_ledger(snapshot, as_of=date(2026, 12, 21), scope=scope)
        assert ledger.actions.total == 4
        assert ledger.actions.covered == 4
        assert ledger.actions.gap == 0
        assert ledger.actions.coverage == 1.0
        assert ledger.menus.total == 4
        assert ledger.menus.covered == 4
        assert ledger.menus.gap == 0
        assert ledger.menus.coverage == 1.0
        assert all(unit.status == "covered" for unit in ledger.units)
        assert not ledger.applied_exemptions
        assert not ledger.expired_exemptions
        assert not ledger.stale_exemptions
