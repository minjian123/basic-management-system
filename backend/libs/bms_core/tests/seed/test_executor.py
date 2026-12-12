"""数据种子执行器（Kiwi 3530）：三类幂等口径、引用与失败分支。"""

# pyright: reportPrivateUsage=false
# 理由：兜底分支（无审计列 / 无软删列）只能直调执行器内部助手构造表对象断言，
# 公共入口到不了这些表形态（表都由 BaseModel 派生）。

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, select
from sqlalchemy.engine import Connection

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.models.platform.archive import SysArchivePolicy
from bms_core.registry.products import parse_seed_record
from bms_core.seed import executor as executor_module
from bms_core.seed.datafile import DataPackage, DataRef, DataRow
from bms_core.seed.executor import (
    _insert_values,
    _key_filter,
    _retire_out_of_list,
    resolve_data_value,
    run_data_package,
    run_data_seed,
)
from bms_core.services.module_registry import SeedRecord, register_seed_records, seed_catalog_view
from bms_core.tenant.seed.orchestrator import SeedPlanItem, build_branch_ops
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(3530)

_TABLE = "sys_archive_policy"


def record_name(base: str, suffix: str) -> str:
    """生成唯一测试种子名。"""
    return f"test-data-seed-{base}-{suffix}"


def _inline(value: object) -> str:
    """把标量 / 映射 / 列表写成 TOML 内联值（键加引号，布尔小写）。"""
    if hasattr(value, "items"):
        items = cast("dict[str, object]", value)
        return "{ " + ", ".join(f'"{key}" = {_inline(item)}' for key, item in items.items()) + " }"
    if isinstance(value, list):
        items = cast("list[object]", value)
        return "[" + ", ".join(_inline(item) for item in items) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _toml(key: object, values: object) -> str:
    """生成单行数据文件。"""
    return f'[[rows]]\ntable = "{_TABLE}"\nkey = {_inline(key)}\nvalues = {_inline(values)}\n'


def _values(**overrides: object) -> ConcurrentStableDict[str, object]:
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "time_field": "occurred_at",
            "threshold_days": 30,
            "retention_days": 60,
            "target": "archive_db",
            "batch_size": 500,
            "require_chain": False,
            "remark": "初版",
        }
    )
    for key, value in overrides.items():
        base.set(key, value)
    return base


class TestDataSeedExecutor(DbCase):
    """通用执行器：按数据文件写真实表（用例事务内，回滚隔离）。"""

    db_kind = "platform"

    def _record(self, data_file: Path, *, name: str = "", policy: str = "correct", preserve: object = "") -> SeedRecord:
        return parse_seed_record(
            {
                "name": name or f"test-data-seed-{id(self)}",
                "kind": "data",
                "data": str(data_file),
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": 1,
                "policy": policy,
                "preserve": preserve,
                "environments": "dev",
            },
            scope="seeds",
            product_key="platform",
        )

    def _write(self, body: str) -> Path:
        assert self.tmp_path is not None
        path = self.tmp_path / "seed.toml"
        path.write_text(body, encoding="utf-8")
        return path

    async def _row(self, table_name: str) -> SysArchivePolicy | None:
        result = await self.db.execute(
            select(SysArchivePolicy)
            .where(SysArchivePolicy.table_name == table_name, SysArchivePolicy.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return result.scalars().first()

    async def _run(self, record: SeedRecord) -> None:
        register_seed_records(ConcurrentStableList((record,)))
        await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))

    async def test_insert_then_correct_and_preserve(self) -> None:
        table_name = f"test_archive_{id(self)}"
        file = self._write(_toml({"table_name": table_name}, _values()))
        record = self._record(file, policy="correct", preserve="status")
        await self._run(record)
        row = await self._row(table_name)
        assert row is not None
        assert row.threshold_days == 30
        row.status = "disabled"
        await self.db.flush()

        file.write_text(
            _toml(
                {"table_name": table_name},
                _values(threshold_days=45, retention_days=90, batch_size=800, require_chain=True, remark="改版"),
            ),
            encoding="utf-8",
        )
        await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))
        row = await self._row(table_name)
        assert row is not None
        assert row.threshold_days == 45
        assert row.remark == "改版"
        assert row.status == "disabled"

    async def test_insert_only_skips_existing(self) -> None:
        table_name = f"test_archive_skip_{id(self)}"
        file = self._write(_toml({"table_name": table_name}, _values(remark="新值")))
        record = self._record(file, policy="insert_only")
        self.db.add(
            SysArchivePolicy(
                table_name=table_name,
                time_field="old",
                threshold_days=1,
                retention_days=2,
                target="archive_db",
                batch_size=3,
                remark="旧值",
            )
        )
        await self.db.flush()
        await self._run(record)
        row = await self._row(table_name)
        assert row is not None
        assert row.remark == "旧值"
        assert row.threshold_days == 1

    async def test_retirable_soft_deletes_out_of_list(self) -> None:
        table_name = f"test_archive_retire_{id(self)}"
        extra = f"test_archive_extra_{id(self)}"
        file = self._write(_toml({"table_name": table_name}, _values()))
        record = self._record(file, policy="retirable")
        self.db.add(
            SysArchivePolicy(
                table_name=extra,
                time_field="occurred_at",
                threshold_days=1,
                retention_days=2,
                target="archive_db",
                batch_size=3,
            )
        )
        await self.db.flush()
        await self._run(record)
        assert await self._row(table_name) is not None
        assert await self._row(extra) is None

    async def test_ref_resolves_parent_value(self) -> None:
        parent = f"test_archive_parent_{id(self)}"
        child = f"test_archive_child_{id(self)}"
        self.db.add(
            SysArchivePolicy(
                table_name=parent,
                time_field="occurred_at",
                threshold_days=1,
                retention_days=2,
                target="archive_db",
                batch_size=3,
            )
        )
        await self.db.flush()
        ref = {"$ref": {"table": _TABLE, "key": {"table_name": parent}, "column": "table_name"}}
        file = self._write(_toml({"table_name": child}, _values(remark=ref)))
        await self._run(self._record(file))
        row = await self._row(child)
        assert row is not None
        assert row.remark == parent

    async def test_platform_archive_seed_declared_as_data(self) -> None:
        """真实声明：归档策略种子已切为数据载体，数据文件可被解析并执行。"""
        record = next(item for item in seed_catalog_view() if item.name == "seed-archive-policies")
        assert record.kind == "data"
        assert record.policy == "correct"
        await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))
        names = ("sys_operation_log", "sys_login_log", "sys_data_audit_log")
        for name in names:
            assert await self._row(name) is not None
        await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))
        assert await self._row(names[0]) is not None

    async def test_resolve_dict_and_list(self) -> None:
        assert await resolve_data_value({"a": 1}, self.db) == {"a": 1}
        assert await resolve_data_value([1, "x"], self.db) == [1, "x"]

    async def test_branch_args_carry_seed_name(self) -> None:
        record = self._record(self._write(_toml({"table_name": "x"}, _values())))
        item = SeedPlanItem(record=record, branch_id="b", db_key="platform_platform")
        ops = build_branch_ops(item, tenant="demo")
        assert ops[0].args["seed"] == record.name

    async def test_invalid_columns_and_refs_fail(self) -> None:
        name = f"{id(self)}"
        cases: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList(
            [
                (
                    "key",
                    _toml({"nope": "x"}, _values()),
                    "不存在自然键列",
                ),
                (
                    "value",
                    _toml({"table_name": f"t_{name}_v"}, {"nope": 1}),
                    "不存在列",
                ),
                (
                    "preserve",
                    _toml({"table_name": f"t_{name}_p"}, _values()),
                    "不存在保留列",
                ),
                (
                    "ref_col",
                    _toml(
                        {"table_name": f"t_{name}_rc"},
                        _values(remark={"$ref": {"table": _TABLE, "key": {"table_name": "x"}, "column": "nope"}}),
                    ),
                    "引用列不存在",
                ),
                (
                    "ref_missing",
                    _toml(
                        {"table_name": f"t_{name}_rm"},
                        _values(
                            remark={"$ref": {"table": _TABLE, "key": {"table_name": "missing"}, "column": "table_name"}}
                        ),
                    ),
                    "引用无法解析",
                ),
            ]
        )
        for suffix, body, message in cases:
            record = self._record(
                self._write(body),
                name=f"{record_name(name, suffix)}",
                preserve=["nope"] if suffix == "preserve" else "",
            )
            register_seed_records(ConcurrentStableList((record,)))
            with pytest.raises(ParamError, match=message):
                await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))

    async def test_retirable_composite_key_fails(self) -> None:
        file = self._write(_toml({"table_name": f"t_{id(self)}", "time_field": "occurred_at"}, _values()))
        record = self._record(file, policy="retirable")
        register_seed_records(ConcurrentStableList((record,)))
        with pytest.raises(ParamError, match="单列自然键"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))

    async def test_secret_and_invalid_inputs_fail(self) -> None:
        secret = self._write(_toml({"table_name": "test_secret"}, {"remark": {"$secret": "demo"}}))
        record = self._record(secret)
        register_seed_records(ConcurrentStableList((record,)))
        with pytest.raises(ParamError, match="敏感值"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))
        with pytest.raises(ParamError, match="未找到种子声明"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": "missing-seed"}))

        code = replace(record, name=f"{record.name}-code", kind="code", data_file="")
        register_seed_records(ConcurrentStableList((code,)))
        with pytest.raises(ParamError, match="不是数据载体"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": code.name}))

        unknown = self._write('[[rows]]\ntable = "not_a_table"\nkey = { k = "v" }\nvalues = { v = 1 }\n')
        bad = replace(record, name=f"{record.name}-unknown", data_file=str(unknown))
        register_seed_records(ConcurrentStableList((bad,)))
        with pytest.raises(ParamError, match="未注册的表"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": bad.name}))

    async def test_row_level_preserve_and_absent_seed_preserve(self) -> None:
        """行级 `preserve` 覆盖种子级；不传种子级保留列时按空处理。"""
        table_name = f"test_archive_row_preserve_{id(self)}"
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{table_name}" }}\n'
            f'values = {_inline(_values())}\npreserve = ["status"]\n'
        )
        file = self._write(body)

        await run_data_package(self.db, data_file=str(file), policy="correct")

        row = await self._row(table_name)
        assert row is not None
        row.status = "disabled"
        await self.db.flush()

        file.write_text(
            body.replace('"remark" = "初版"', '"remark" = "改版"'),
            encoding="utf-8",
        )
        await run_data_package(self.db, data_file=str(file), policy="correct")

        row = await self._row(table_name)
        assert row is not None
        assert row.remark == "改版"
        assert row.status == "disabled"

    async def test_guard_column_and_policy_fail(self) -> None:
        """行级条件列不存在 / 幂等口径非法均在写入前拒绝。"""
        name = f"test_archive_guard_{id(self)}"
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{name}" }}\n'
            f"values = {_inline(_values())}\nupdate_when = {{ nope = 1 }}\n"
        )
        record = self._record(self._write(body))
        register_seed_records(ConcurrentStableList((record,)))
        with pytest.raises(ParamError, match="不存在行级条件列"):
            await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))

        plain = self._write(_toml({"table_name": f"{name}_policy"}, _values()))
        with pytest.raises(ParamError, match="未知的幂等口径"):
            await run_data_package(self.db, data_file=str(plain), policy="nope")


class TestBranchFallbacks(DbCase):
    """无审计列 / 无软删列的兜底分支（模块级 100% 的护栏用例）。"""

    db_kind = "platform"

    def _plain_table(self) -> Table:
        """无 id / 审计 / 版本 / 软删列的表（构造最小列集）。"""
        meta = MetaData()
        return Table(
            "seed_probe_plain",
            meta,
            Column("code", String(32), primary_key=True),
            Column("value", String(32)),
        )

    async def test_plain_table_filter_and_insert_payload(self) -> None:
        """无 `deleted_at` / `id` / 审计列 / `version` 时：过滤器与插入载荷只带声明列，引用不加软删条件。"""
        table = self._plain_table()
        row = DataRow(table="seed_probe_plain", key=ConcurrentStableFrozenDict({"code": "x"}))

        def _create(connection: Connection) -> None:
            table.create(connection, checkfirst=True)

        connection = await self.db.connection()
        await connection.run_sync(_create)
        await self.db.execute(table.insert().values(code="x", value="v"))

        def _table_of(name: str) -> Table:
            del name
            return table

        self.monkeypatch.setattr(executor_module, "_table_of", _table_of)

        condition = _key_filter(table, row, ConcurrentStableDict({"code": "x"}))
        payload = _insert_values(table, ConcurrentStableDict({"code": "x", "value": "v"}), ConcurrentStableFrozenList())
        resolved = await resolve_data_value(
            DataRef(table="seed_probe_plain", key=ConcurrentStableFrozenDict({"code": "x"}), column="value"),
            self.db,
        )

        assert "deleted_at" not in str(condition)
        assert set(payload) == {"code", "value"}
        assert resolved == "v"

        def _drop(connection: Connection) -> None:
            table.drop(connection, checkfirst=True)

        await connection.run_sync(_drop)

    async def test_soft_delete_table_without_updated_at(self) -> None:
        """有软删列、无 `updated_at` 的表：引用解析与清单外清退走兜底分支。"""
        meta = MetaData()
        table = Table(
            "seed_probe_soft",
            meta,
            Column("code", String(32), primary_key=True),
            Column("value", String(32)),
            Column("deleted_at", DateTime, nullable=True),
        )

        def _create(connection: Connection) -> None:
            table.create(connection, checkfirst=True)

        connection = await self.db.connection()
        await connection.run_sync(_create)
        await self.db.execute(table.insert().values(code="a", value="v1"))
        await self.db.execute(table.insert().values(code="c", value="v3"))

        def _table_of(name: str) -> Table:
            del name
            return table

        self.monkeypatch.setattr(executor_module, "_table_of", _table_of)

        resolved = await resolve_data_value(
            DataRef(table="seed_probe_soft", key=ConcurrentStableFrozenDict({"code": "a"}), column="value"),
            self.db,
        )
        assert resolved == "v1"

        package = DataPackage(
            rows=ConcurrentStableFrozenList(
                (
                    DataRow(table="seed_probe_soft", key=ConcurrentStableFrozenDict({"code": "a"})),
                    DataRow(table="seed_probe_soft", key=ConcurrentStableFrozenDict({"code": "b"})),
                )
            )
        )
        await _retire_out_of_list(self.db, package, ConcurrentStableFrozenList())

        rows = (await self.db.execute(select(table.c.code, table.c.deleted_at))).all()
        assert {code: deleted is None for code, deleted in rows} == {"a": True, "c": False}

        def _drop(connection: Connection) -> None:
            table.drop(connection, checkfirst=True)

        await connection.run_sync(_drop)
