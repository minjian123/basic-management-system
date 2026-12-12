"""菜单种子归位（16-1 第四批）：数据文件完整性、嵌套引用解析、只增不改幂等。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import delete, func, select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.models.platform.menu_form import (
    SysButton,
    SysField,
    SysFieldI18n,
    SysForm,
    SysMenu,
    SysMenuForm,
)
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.seed.datafile import DataPackage, DataRef, DataRow, data_seed_path
from bms_core.seed.executor import run_data_package
from bms_core.services.module_registry import seed_catalog_view
from bms_core.tenant.seed import menu as menu_seed
from bms_core.testing.case import DbCase, UnitCase
from tests_support.shared_access import shared_platform_url

pytestmark = [
    pytest.mark.kiwi_id(3533),
    pytest.mark.xdist_group("seed-relocation"),
]
"""种子归位用例操作共享默认数据，串行执行避免并行插入同一自然键。"""

_EXPECTED_TABLES: ConcurrentStableFrozenDict[str, int] = ConcurrentStableFrozenDict(
    {
        "sys_action": 36,
        "sys_action_i18n": 72,
        "sys_business": 44,
        "sys_business_i18n": 88,
        "sys_button": 43,
        "sys_field": 32,
        "sys_field_i18n": 64,
        "sys_form": 13,
        "sys_menu": 21,
        "sys_menu_form": 18,
        "sys_menu_i18n": 42,
        "sys_permission": 123,
    }
)
"""迁移后各表行数（与迁移前代码播种结果一致；表单 / 按钮 / 字段按自然键去重后计数）。"""


def _canonical(value: object) -> Any:
    """把自然键 / 值归一成可比较形态（`$ref` 递归展开为结构元组）。"""
    if isinstance(value, DataRef):
        return ("ref", value.table, _canonical(value.key), value.column)
    if hasattr(value, "items"):
        items = cast("dict[str, object]", value)
        return tuple(sorted(((key, _canonical(item)) for key, item in items.items()), key=lambda pair: pair[0]))
    if isinstance(value, (list, tuple)):
        return tuple(_canonical(item) for item in cast("list[object] | tuple[object, ...]", value))
    return (type(value).__name__, value)


def _refs_of(row: DataRow) -> ConcurrentStableList[DataRef]:
    """收集一行里出现的全部 `$ref`（键 / 值 / 条件都看）。"""
    found: ConcurrentStableList[DataRef] = ConcurrentStableList()

    def walk(value: object) -> None:
        if isinstance(value, DataRef):
            found.add(value)
        elif hasattr(value, "items"):
            for item in cast("dict[str, object]", value).values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in cast("list[object] | tuple[object, ...]", value):
                walk(item)

    walking: ConcurrentStableList[object] = ConcurrentStableList()
    walking.add(ConcurrentStableFrozenDict(dict(row.key)))
    walking.add(ConcurrentStableFrozenDict(dict(row.values)))
    walking.add(ConcurrentStableFrozenDict(dict(row.update_when)))
    for entry in walking:
        walk(entry)
    return found


class TestMenuDataFile(UnitCase):
    """数据文件是菜的单一来源：声明、行数、引用闭合与父子树。"""

    def test_declared_as_data_insert_only(self) -> None:
        """声明切为数据载体：只增不改、入口由装载器填通用执行器。"""
        record = next(item for item in seed_catalog_view() if item.name == "seed-menu")

        assert record.kind == "data"
        assert record.policy == "insert_only"
        assert record.data_file == menu_seed.DATA_FILE
        assert record.module == "bms_core.seed.executor"
        assert record.entry == "run_data_seed"
        assert record.code_reason == ""

    def test_manifest_shows_data_file_hash(self) -> None:
        """清单可见该种子：数据文件与指纹都在，`kind=code` 的空理由不适用。"""
        payload = json.loads(Path(data_seed_path("manifest.json")).read_text(encoding="utf-8"))
        entry = next(item for item in cast("list[dict[str, Any]]", payload) if item["name"] == "seed-menu")

        assert entry["kind"] == "data"
        assert entry["policy"] == "insert_only"
        assert entry["data_file"] == menu_seed.DATA_FILE
        assert len(entry["data_sha256"]) == 64
        assert entry["renderable"] is True

    def test_table_counts_match_relocation(self) -> None:
        """各表行数与迁移前代码播种结果一致（表单 / 按钮 / 字段按自然键去重）。"""
        package = menu_seed.load_package()
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for row in package.rows:
            counts.set(row.table, counts.get(row.table, 0) + 1)

        assert package.seed == "seed-menu"
        assert len(package.rows) == sum(_EXPECTED_TABLES.values())
        assert dict(counts) == dict(_EXPECTED_TABLES)

    def test_refs_closed_and_parents_before_children(self) -> None:
        """所有 `$ref` 目标都在本包内，且父行先于引用行出现（逐行执行的前提）。"""
        package = menu_seed.load_package()
        position: ConcurrentStableDict[tuple[str, Any], int] = ConcurrentStableDict()
        for index, row in enumerate(package.rows):
            position.set((row.table, _canonical(row.key)), index)

        for index, row in enumerate(package.rows):
            for target in _refs_of(row):
                found = position.get((target.table, _canonical(target.key)))
                assert found is not None, f"{row.table}{dict(row.key)} 引用了包外行 {target.table}"
                assert found < index, f"{row.table}{dict(row.key)} 引用了后置行 {target.table}"

    def test_menu_parents_follow_path_prefix(self) -> None:
        """菜单父级按 path 的最长已声明前缀解析（历史位置索引错位已修正）。"""
        package = menu_seed.load_package()
        menus: ConcurrentStableDict[str, DataRow] = ConcurrentStableDict()
        for row in package.rows:
            if row.table == "sys_menu":
                menus.set(str(row.key["path"]), row)
        paths = tuple(menus)

        for path, row in menus.items():
            parent = row.values["parent_id"]
            prefix = ""
            for candidate in paths:
                if candidate != path and path.startswith(candidate + "/") and len(candidate) > len(prefix):
                    prefix = candidate
            if not prefix:
                assert parent == 0
                continue
            assert isinstance(parent, DataRef)
            assert parent.table == "sys_menu"
            assert parent.key["path"] == prefix

    def test_corrected_parents_cover_reported_defect(self) -> None:
        """曾错位的 9 条菜单回到意图父级（租户 / 监控 / 归档 / 回收站）。"""
        package = menu_seed.load_package()
        parents: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for row in package.rows:
            if row.table != "sys_menu":
                continue
            parent = row.values["parent_id"]
            parents.set(str(row.key["path"]), str(parent.key["path"]) if isinstance(parent, DataRef) else "")

        assert parents["/platform/tenants"] == "/platform"
        for path in ("/monitor/sessions", "/monitor/operation-logs", "/monitor/login-logs", "/monitor/data-changes"):
            assert parents[path] == "/monitor"
        for path in ("/platform/archive-policies", "/platform/archive-logs", "/platform/archive-data"):
            assert parents[path] == "/platform"
        assert parents["/platform/recycle"] == "/platform"

    def test_names_helper_reads_data_file(self) -> None:
        """码名助手只认数据文件：业务码 / 动作码清单与中英文名可回读。"""
        businesses = menu_seed.business_seeds()
        actions = menu_seed.action_seeds()

        assert len(businesses) == 44
        assert tuple(businesses[0]) == ("sys", "平台运维总控", "Platform operations")
        assert {code for code, _zh, _en in actions} >= {"publish", "consume", "rpc"}

    def test_expected_rows_cover_stable_keys(self) -> None:
        """期望行只覆盖有稳定自然键的三类（业务码 / 动作码 / 菜单）。"""
        rows = menu_seed.expected_rows()

        assert len(rows) == 44 + 36 + 21
        assert {row.table for row in rows} == {"sys_business", "sys_action", "sys_menu"}
        menu = next(row for row in rows if row.table == "sys_menu" and row.key["path"] == "/sys")
        assert menu.values["name"] == "系统管理"

    def test_names_helper_rejects_broken_i18n_mid(self) -> None:
        """文案附表 `mid` 不是 `$ref` 时明确失败（不静默取错父行）。"""
        package = DataPackage(
            seed="broken",
            rows=ConcurrentStableFrozenList(
                (
                    DataRow(
                        table="sys_business",
                        key=ConcurrentStableFrozenDict({"code": "x"}),
                        values=ConcurrentStableFrozenDict({"name": "X"}),
                    ),
                    DataRow(
                        table="sys_business_i18n",
                        key=ConcurrentStableFrozenDict({"mid": 1, "locale": "zh-CN"}),
                        values=ConcurrentStableFrozenDict({"name": "X"}),
                    ),
                )
            ),
        )
        self.monkeypatch.setattr(menu_seed, "load_package", lambda: package)

        with pytest.raises(ValueError, match="mid 须为"):
            menu_seed.business_seeds()


class TestMenuSeedExecution(DbCase):
    """平台库真实执行：引用全部可解析，重复执行零新增（只增不改）。"""

    db_kind = "platform"

    async def _count(self, model: Any) -> int:
        statement = select(func.count()).select_from(model).where(model.deleted_at.is_(None))
        return int((await self.db.execute(statement)).scalar_one())

    async def _counts(self) -> ConcurrentStableDict[str, int]:
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for model in (SysBusiness, SysAction, SysPermission, SysMenu, SysForm, SysMenuForm, SysButton, SysField):
            counts.set(cast("str", model.__tablename__), await self._count(model))
        return counts

    async def test_real_execution_is_idempotent(self) -> None:
        """共享库上整份数据文件执行两遍：引用可解析、行数不变。"""
        await menu_seed.seed(shared_platform_url())
        first = await self._counts()
        await menu_seed.seed(shared_platform_url())

        assert await self._counts() == first
        menu = (
            (await self.db.execute(select(SysMenu).where(SysMenu.path == "/sys/users", SysMenu.deleted_at.is_(None))))
            .scalars()
            .first()
        )
        assert menu is not None
        assert menu.name == "用户管理"


class TestNestedRefInsertion(DbCase):
    """执行器：`$ref` 的键值本身是 `$ref`（运行期主键自然键）时按父行二次解析。"""

    db_kind = "platform"

    def _inline(self, value: object) -> str:
        """把标量 / 映射 / 列表写成 TOML 内联值。"""
        if hasattr(value, "items"):
            items = cast("dict[str, object]", value)
            return "{ " + ", ".join(f'"{key}" = {self._inline(item)}' for key, item in items.items()) + " }"
        if isinstance(value, list):
            items = cast("list[object]", value)
            return "[" + ", ".join(self._inline(item) for item in items) + "]"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, str):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def _row(self, table: str, key: object, values: object) -> str:
        """生成一行数据。"""
        return f'[[rows]]\ntable = "{table}"\nkey = {self._inline(key)}\nvalues = {self._inline(values)}\n'

    def _file(self, body: str) -> Path:
        assert self.tmp_path is not None
        path = self.tmp_path / "seed.toml"
        path.write_text(body, encoding="utf-8")
        return path

    def _chain(self, code: str, action_code: str, path: str) -> str:
        """业务码 → 动作码 → 权限码 → 菜单 / 表单 / 关联 / 按钮 / 字段 / 字段文案 的嵌套引用链。"""
        business = {"$ref": {"table": "sys_business", "key": {"code": code}, "column": "id"}}
        action = {"$ref": {"table": "sys_action", "key": {"code": action_code}, "column": "id"}}
        menu = {"$ref": {"table": "sys_menu", "key": {"path": path}, "column": "id"}}
        form = {"$ref": {"table": "sys_form", "key": {"business_id": business}, "column": "id"}}
        permission = {
            "$ref": {
                "table": "sys_permission",
                "key": {"business_id": business, "action_id": action},
                "column": "id",
            }
        }
        field = {"$ref": {"table": "sys_field", "key": {"mid": form, "field_key": "f1"}, "column": "id"}}
        body = self._row(
            "sys_business", {"code": code}, {"form_key": "business", "name": "测试业务", "status": "enabled"}
        )
        body += self._row(
            "sys_action", {"code": action_code}, {"form_key": "action", "name": "测试动作", "status": "enabled"}
        )
        body += self._row("sys_permission", {"business_id": business, "action_id": action}, {"status": "enabled"})
        body += self._row(
            "sys_menu",
            {"path": path},
            {"parent_id": 0, "name": "测试菜单", "sort": 1, "hidden": False, "status": "enabled"},
        )
        body += self._row("sys_form", {"business_id": business}, {"component": "demo", "status": "enabled"})
        body += self._row("sys_menu_form", {"menu_id": menu, "form_id": form}, {})
        body += self._row(
            "sys_button",
            {"mid": form, "permission_id": permission},
            {"name": "新增", "type": "toolbar", "sort": 1, "status": "enabled"},
        )
        body += self._row(
            "sys_field",
            {"mid": form, "field_key": "f1"},
            {"name": "字段", "type": "input", "sort": 1, "status": "enabled"},
        )
        body += self._row("sys_field_i18n", {"mid": field, "locale": "zh-CN"}, {"name": "字段"})
        return body

    async def test_nested_ref_binds_parent_primary_keys(self) -> None:
        """关联 / 按钮 / 字段 / 字段文案的外键都指到父行真实主键；重复执行零新增。"""
        suffix = f"{id(self)}"
        code = f"seedcase{suffix}"
        action_code = f"act{suffix}"
        path = f"/seedcase{suffix}"
        file = self._file(self._chain(code, action_code, path))

        await run_data_package(self.db, data_file=str(file), policy="insert_only")

        business = (await self.db.execute(select(SysBusiness).where(SysBusiness.code == code))).scalars().first()
        action = (await self.db.execute(select(SysAction).where(SysAction.code == action_code))).scalars().first()
        menu = (await self.db.execute(select(SysMenu).where(SysMenu.path == path))).scalars().first()
        assert business is not None
        assert action is not None
        assert menu is not None
        form = (await self.db.execute(select(SysForm).where(SysForm.business_id == business.id))).scalars().first()
        assert form is not None
        permission = (
            (
                await self.db.execute(
                    select(SysPermission).where(
                        SysPermission.business_id == business.id, SysPermission.action_id == action.id
                    )
                )
            )
            .scalars()
            .first()
        )
        assert permission is not None
        link = (await self.db.execute(select(SysMenuForm).where(SysMenuForm.menu_id == menu.id))).scalars().first()
        button = (await self.db.execute(select(SysButton).where(SysButton.mid == form.id))).scalars().first()
        field = (
            (await self.db.execute(select(SysField).where(SysField.mid == form.id, SysField.field_key == "f1")))
            .scalars()
            .first()
        )
        assert link is not None
        assert int(link.form_id) == int(form.id)
        assert button is not None
        assert int(button.permission_id) == int(permission.id)
        assert field is not None
        i18n = (await self.db.execute(select(SysFieldI18n).where(SysFieldI18n.mid == field.id))).scalars().first()
        assert i18n is not None
        assert i18n.name == "字段"

        await run_data_package(self.db, data_file=str(file), policy="insert_only")
        statement = select(func.count()).select_from(SysMenuForm).where(SysMenuForm.menu_id == menu.id)
        assert int((await self.db.execute(statement)).scalar_one()) == 1

        # 收尾：用例会话在成功时提交，自造行必须自己删掉（带 where 限定），否则共享库越跑越脏。
        await self.db.execute(delete(SysFieldI18n).where(SysFieldI18n.mid == field.id))
        await self.db.execute(delete(SysField).where(SysField.mid == form.id))
        await self.db.execute(delete(SysButton).where(SysButton.mid == form.id))
        await self.db.execute(delete(SysMenuForm).where(SysMenuForm.menu_id == menu.id))
        await self.db.execute(delete(SysForm).where(SysForm.business_id == business.id))
        await self.db.execute(delete(SysMenu).where(SysMenu.path == path))
        await self.db.execute(delete(SysPermission).where(SysPermission.business_id == business.id))
        await self.db.execute(delete(SysAction).where(SysAction.code == action_code))
        await self.db.execute(delete(SysBusiness).where(SysBusiness.code == code))
        await self.db.flush()

    async def test_nested_ref_unknown_key_column_fails(self) -> None:
        """嵌套引用的自然键列写错即拒（不静默退化成 0 外键）。"""
        suffix = f"{id(self)}"
        code = f"seedkey{suffix}"
        business = {"$ref": {"table": "sys_business", "key": {"code": code}, "column": "id"}}
        body = self._row(
            "sys_business", {"code": code}, {"form_key": "business", "name": "测试业务", "status": "enabled"}
        )
        body += self._row(
            "sys_form",
            {"business_id": {"$ref": {"table": "sys_business", "key": {"nope": code}, "column": "id"}}},
            {"status": "enabled"},
        )
        body += self._row(
            "sys_menu_form",
            {
                "menu_id": {"$ref": {"table": "sys_menu", "key": {"path": "/none"}, "column": "id"}},
                "form_id": business,
            },
            {},
        )
        file = self._file(body)

        with pytest.raises(ParamError, match="引用自然键列不存在"):
            await run_data_package(self.db, data_file=str(file), policy="insert_only")
