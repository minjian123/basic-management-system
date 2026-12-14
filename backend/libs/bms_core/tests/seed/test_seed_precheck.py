"""数据种子冲突预检（Kiwi 3534）：按 policy 分流、保留列与行级条件、fail-closed。

口径（16-2 详设 §2 / §4 / §7）：
- `correct` / `retirable`：已有行与声明不一致 → 冲突（退 1）；跳过 `preserve` 列；
  `update_when` 不满足的行不判。
- `insert_only`：命中即跳过、不覆盖客户改动，漂移只记告警。
- `$ref` 解析不到、表 / 列未登记、数据文件非法 → fail-closed 计入冲突，明细带种子名与自然键。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import update

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.archive import SysArchivePolicy
from bms_core.registry.products import parse_seed_record
from bms_core.services.module_registry import (
    SeedRecord,
    register_seed_records,
    reset_seed_records,
    seed_catalog_view,
)
from bms_core.tenant.seed.orchestrator import (
    SeedPlanItem,
    branch_id_of,
    precheck_conflicts,
)
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3534)

_TABLE = "sys_archive_policy"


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


def _values(**overrides: object) -> ConcurrentStableDict[str, object]:
    """归档策略行值（与执行器用例同构）。"""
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


class TestDataSeedPrecheck(DbCase):
    """真库只读预检：自造数据文件 + 自造种子，行级收尾清理。"""

    db_kind = "platform"

    table_name: str = ""
    """本用例自造行的自然键（收尾按它软删除）。"""

    async def setup_layer(self) -> None:
        """记录种子目录基线并打开共享库引擎。"""
        await super().setup_layer()
        self._baseline = ConcurrentStableList(seed_catalog_view())
        self._engine = shared_engine(shared_platform_url())

    async def cleanup_layer(self) -> None:
        """恢复种子目录、软删除自造行并释放引擎。"""
        reset_seed_records()
        if self._baseline:
            register_seed_records(self._baseline)
        if self.table_name:
            await self.db.execute(
                update(SysArchivePolicy)
                .where(SysArchivePolicy.table_name == self.table_name)
                .values(deleted_at=datetime.now(UTC).replace(tzinfo=None))
            )
            await self.db.commit()
        await self._engine.dispose()
        await super().cleanup_layer()

    def _seed(
        self,
        body: str = "",
        *,
        policy: str = "correct",
        preserve: ConcurrentStableList[str] | None = None,
        suffix: str = "",
    ) -> SeedRecord:
        """写数据文件并构造种子声明（名字按用例命名空间唯一）。"""
        self.table_name = f"pre_{self.ns.prefix}"
        default = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            f"values = {_inline(_values())}\n"
        )
        path = self.workdir / f"{self.table_name}{suffix}.toml"
        path.write_text(body or default, encoding="utf-8")
        record = parse_seed_record(
            {
                "name": f"test-pre-{self.ns.prefix}{suffix}",
                "kind": "data",
                "data": str(path),
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": 1,
                "policy": policy,
                "preserve": list(preserve or ConcurrentStableList()),
                "environments": "dev",
            },
            scope="seeds",
            product_key="platform",
        )
        register_seed_records(ConcurrentStableList((record,)))
        return record

    async def _precheck(self, record: SeedRecord) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str]]:
        """按单个计划项跑真库只读预检。"""
        plan = ConcurrentStableList(
            (SeedPlanItem(record=record, branch_id=branch_id_of(record.name), db_key="platform_platform"),)
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        return result.conflicts, result.warnings

    async def _seed_row(self, record: SeedRecord) -> None:
        """按当前数据文件插入一行并提交（预检走独立连接，必须可见）。"""
        from bms_core.seed.executor import run_data_seed

        await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))
        await self.db.commit()

    def _rewrite(self, record: SeedRecord, *, remark: str, update_when: str = "") -> None:
        """改写数据文件（只改 remark，可选追加行级条件）。"""
        condition = f"update_when = {update_when}\n" if update_when else ""
        Path(record.data_file).write_text(
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            f"values = {_inline(_values(remark=remark))}\n{condition}",
            encoding="utf-8",
        )

    async def test_correct_drift_is_conflict(self) -> None:
        """`correct`：已有行与声明不一致 → 冲突，明细带种子名与自然键。"""
        record = self._seed(policy="correct")
        await self._seed_row(record)
        self._rewrite(record, remark="改版")
        conflicts, warnings = await self._precheck(record)
        assert not warnings
        assert len(conflicts) == 1
        assert record.name in conflicts[0]
        assert self.table_name in conflicts[0]
        assert "remark" in conflicts[0]

    async def test_insert_only_drift_is_warning(self) -> None:
        """`insert_only`：漂移只记告警，不阻断（客户改过的菜单 / 卡片不会被拒启）。"""
        record = self._seed(policy="insert_only")
        await self._seed_row(record)
        self._rewrite(record, remark="客户改名")
        conflicts, warnings = await self._precheck(record)
        assert not conflicts
        assert len(warnings) == 1
        assert record.name in warnings[0]
        assert "insert_only" in warnings[0]

    async def test_preserve_column_is_not_conflict(self) -> None:
        """`preserve` 列不参与冲突判定（客户可改运行期列）。"""
        record = self._seed(policy="correct", preserve=ConcurrentStableList(("remark",)))
        await self._seed_row(record)
        self._rewrite(record, remark="客户改名")
        conflicts, warnings = await self._precheck(record)
        assert not warnings
        assert not conflicts

    async def test_update_when_not_satisfied_is_not_conflict(self) -> None:
        """`update_when` 不满足的行，执行器会跳过校正，预检也不判冲突。"""
        record = self._seed(policy="correct")
        await self._seed_row(record)
        self._rewrite(record, remark="改版", update_when='{ table_name = "其他行" }')
        conflicts, warnings = await self._precheck(record)
        assert not warnings
        assert not conflicts

    async def test_missing_ref_is_conflict(self) -> None:
        """`$ref` 目标行解析不到 → fail-closed 冲突。"""
        ref = {"$ref": {"table": _TABLE, "key": {"table_name": "missing"}, "column": "table_name"}}
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "pre_ref_{self.ns.prefix}" }}\n'
            f"values = {_inline(_values(remark=ref))}\n"
        )
        record = self._seed(body)
        conflicts, _ = await self._precheck(record)
        assert len(conflicts) == 1
        assert "引用无法解析" in conflicts[0]

    async def test_intra_package_ref_is_not_conflict(self) -> None:
        """同包前序行的 `$ref`（空库查不到）不判冲突：目标行由本包先插入。

        2026-12-14 起因：`seed-menu` 整份迁数据后，`sys_business_i18n.mid` 按 `$ref` 回查
        同包的 `sys_business` 行，空库首装时预检误报冲突（CI #2126 的 `dry_run` 用例红）。
        """
        parent = f"pre_pkg_{self.ns.prefix}"
        child = f"{parent}_c"
        ref = {"$ref": {"table": _TABLE, "key": {"table_name": parent}, "column": "table_name"}}
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{parent}" }}\n'
            f"values = {_inline(_values())}\n"
            f'\n[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{child}" }}\n'
            f"values = {_inline(_values(remark=ref))}\n"
        )
        record = self._seed(body)
        conflicts, _ = await self._precheck(record)
        assert not conflicts

    async def test_unregistered_table_is_conflict(self) -> None:
        """数据文件引用未登记的表 → fail-closed 冲突。"""
        record = self._seed('[[rows]]\ntable = "not_a_table"\nkey = { code = "x" }\nvalues = { value = "v" }\n')
        conflicts, _ = await self._precheck(record)
        assert len(conflicts) == 1
        assert "未登记的表" in conflicts[0]

    async def test_unregistered_column_is_conflict(self) -> None:
        """数据文件引用未登记的列 → fail-closed 冲突。"""
        record = self._seed(
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "pre_col_{self.ns.prefix}" }}\n'
            f"values = {_inline(_values(nope=1))}\n",
            suffix="-col",
        )
        conflicts, _ = await self._precheck(record)
        assert len(conflicts) == 1
        assert "值列不存在" in conflicts[0]

    async def test_missing_data_file_is_conflict(self) -> None:
        """数据文件缺失 → 冲突（预检读文件阶段即失败，不进事务）。"""
        record = self._seed()
        Path(record.data_file).unlink()
        conflicts, _ = await self._precheck(record)
        assert len(conflicts) == 1
        assert "数据文件非法" in conflicts[0]

    async def test_empty_data_file_is_clean(self) -> None:
        """空数据文件（无 rows）不产生冲突，也不连库。"""
        record = self._seed('seed = "empty"\n')
        conflicts, warnings = await self._precheck(record)
        assert not conflicts
        assert not warnings

    async def test_engine_failure_is_precheck_error(self) -> None:
        """目标库结构不可查（SQLAlchemyError）→ 归前置错误（退 3），不误报冲突。"""
        from sqlalchemy.exc import OperationalError

        class _DownProvider:
            """取引擎即失败的提供者（模拟目标库不可连）。"""

            async def get(self, db_key: str, *, read_only: bool = False) -> object:
                del db_key, read_only
                raise OperationalError("select 1", {}, Exception("down"))

        record = self._seed()
        plan = ConcurrentStableList(
            (SeedPlanItem(record=record, branch_id=branch_id_of(record.name), db_key="platform_platform"),)
        )
        result = await precheck_conflicts(plan, engines=_DownProvider())  # type: ignore[arg-type]
        assert not result.conflicts
        assert len(result.errors) == 1
        assert "目标库结构不可查" in result.errors[0]

    async def test_existing_row_matching_is_clean(self) -> None:
        """已有行与声明完全一致：无冲突、无告警。"""
        record = self._seed(policy="correct")
        await self._seed_row(record)
        conflicts, warnings = await self._precheck(record)
        assert not conflicts
        assert not warnings

    async def test_code_seed_does_not_read_data_file(self) -> None:
        """`kind=code` 不会被数据文件预检误伤（仍走 `expected_rows()`）。"""
        record = parse_seed_record(
            {
                "name": f"test-pre-code-{self.ns.prefix}",
                "kind": "code",
                "code_reason": "用例覆盖代码种子预检路径",
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": 1,
                "module": "tests_support.platform_registry",
                "entry": "expected_rows",
                "environments": "dev",
            },
            scope="seeds",
            product_key="platform",
        )
        register_seed_records(ConcurrentStableList((record,)))
        plan = ConcurrentStableList(
            (SeedPlanItem(record=record, branch_id=branch_id_of(record.name), db_key="platform_platform"),)
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        assert not result.conflicts
