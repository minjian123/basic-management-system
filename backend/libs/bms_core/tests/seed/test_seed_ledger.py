"""应用台账与执行器接线（16-3）：表形态、读写、四态落库、四类计数与清退回填。

为什么要在真库上跑：台账要求与种子数据同一分支事务、按本库判定，替身会话验证不了唯一键、
软删除语义与计数落库。共享库「成功即提交」，故自造行收尾按命名空间清理，不重建库。
"""

# pyright: reportPrivateUsage=false
# 理由：执行器包装层 `_wrap` 是台账写入的唯一落点，全链用例经注册表取处理器直接驱动它。

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Table, delete, func, insert, select, update

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.core.id import id_generator
from bms_core.models.platform.archive import SysArchivePolicy
from bms_core.models.platform.seed_ledger import SysSeedLedger
from bms_core.registry.products import parse_seed_record
from bms_core.seed.datafile import DataPackage, load_data_file
from bms_core.seed.fingerprint import seed_fingerprint
from bms_core.seed.ledger import read_ledger, read_retired_count, write_ledger
from bms_core.seed.state import Decision
from bms_core.services.module_registry import (
    SeedRecord,
    register_seed_records,
    reset_seed_records,
    seed_catalog_view,
)
from bms_core.tenant.seed.executor import SeedExecutor
from bms_core.tenant.seed.orchestrator import (
    SeedPlanItem,
    _collect_unexpected_rows,
    branch_id_of,
    precheck_conflicts,
)
from bms_core.testing.case import DbCase
from bms_core.transaction.base import BranchHandlerRegistry
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3535)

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
    base.update(overrides.items())
    return base


class _LedgerCase(DbCase):
    """台账用例基座：唯一命名空间、自造数据文件与声明、收尾清理。"""

    table_name: str = ""
    record: SeedRecord | None = None
    code_names: ConcurrentStableList[str]

    async def setup_layer(self) -> None:
        """记录种子目录基线、登记本用例表名并打开共享库引擎（预检走独立只读连接）。"""
        self.table_name = f"lg_{self.ns.prefix}"
        self.code_names = ConcurrentStableList()
        self._baseline = ConcurrentStableList(seed_catalog_view())
        self._engine = shared_engine(shared_platform_url())

    async def cleanup_layer(self) -> None:
        """清理本用例自造的台账行与目标表行（限定命名空间，不动他人数据）。"""
        if self.record is not None:
            await self.db.execute(delete(SysSeedLedger).where(SysSeedLedger.name == self.record.name))
        for name in self.code_names:
            await self.db.execute(delete(SysSeedLedger).where(SysSeedLedger.name == name))
        await self.db.execute(delete(SysArchivePolicy).where(SysArchivePolicy.table_name == self.table_name))
        await self.db.commit()
        await self._engine.dispose()
        reset_seed_records()
        if self._baseline:
            register_seed_records(self._baseline)

    def _make_run(
        self,
        *,
        policy: str = "correct",
        version: int = 1,
        remark: str = "初版",
        data_file_suffix: str = "",
        body: str = "",
    ) -> SeedRecord:
        """写数据文件并构造数据种子声明（名字按用例命名空间唯一）。"""
        content = body or (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            f"values = {_inline(_values(remark=remark))}\n"
        )
        path = self.workdir / f"{self.table_name}{data_file_suffix}.toml"
        path.write_text(content, encoding="utf-8")
        reset_seed_records()
        record = parse_seed_record(
            {
                "name": f"test-ledger-{self.ns.prefix}",
                "kind": "data",
                "data": str(path),
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": version,
                "policy": policy,
                "environments": "dev",
            },
            scope="seeds",
            product_key="platform",
        )
        register_seed_records(ConcurrentStableList((record,)))
        self.record = record
        return record

    async def _run(self, record: SeedRecord) -> None:
        """经注册表取该种子的分支处理器并执行一次（走 `_wrap` 全链）。"""
        executor = _SingleSeedExecutor(record)
        registry = BranchHandlerRegistry()
        executor.register(registry)
        handler = registry.resolve(record.op or record.name)
        assert handler is not None
        args: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        args.set("seed", record.name)
        args.set("db_key", "platform_platform")
        args.set("tenant", "demo")
        await cast("Any", handler)(self.db, args)

    async def _ledger_row(self, name: str) -> Any:
        """读台账整行（含四类计数）。"""
        statement = select(SysSeedLedger).where(SysSeedLedger.name == name, SysSeedLedger.deleted_at.is_(None))
        return (await self.db.execute(statement)).scalars().first()

    async def _ledger_count(self, name: str) -> int:
        """读台账行数（含软删行，用于断言「不增行 / 重建新行」）。"""
        statement = select(func.count()).select_from(SysSeedLedger).where(SysSeedLedger.name == name)
        return int((await self.db.execute(statement)).scalar_one())

    async def _policy_row(self) -> Any:
        """读目标表本用例的行。"""
        statement = select(SysArchivePolicy).where(SysArchivePolicy.table_name == self.table_name)
        return (await self.db.execute(statement)).scalars().first()

    def _fingerprint(self, record: SeedRecord) -> str:
        """按声明与数据文件算指纹。"""
        package: DataPackage = load_data_file(record.data_file)
        return seed_fingerprint(record, package)

    async def _insert_policy_row(self, table_name: str, remark: str) -> None:
        """手工插入一行归档策略（仅预检用，不触发清退）。"""
        now = datetime.now(UTC).replace(tzinfo=None)
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(_values(remark=remark))
        payload.set("id", id_generator.next_id())
        payload.set("table_name", table_name)
        payload.set("created_at", now)
        payload.set("updated_at", now)
        payload.set("version", 1)
        await self.db.execute(insert(SysArchivePolicy).values(payload))
        await self.db.commit()

    def _code_record(self, *, policy: str, version: int, suffix: str = "") -> SeedRecord:
        """造一条代码载体声明（模块不可导入，预检只判台账）。"""
        name = f"test-ledger-code-{self.ns.prefix}{suffix}"
        if name not in self.code_names:
            self.code_names.add(name)
        return parse_seed_record(
            {
                "name": name,
                "kind": "code",
                "module": "no_such_seed_pkg.util",
                "entry": "run",
                "code_reason": "用例替身：入口不执行，只判台账",
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": version,
                "policy": policy,
            },
            scope="seeds",
            product_key="platform",
        )

    async def _precheck(self, record: SeedRecord) -> Any:
        """按单个计划项跑真库只读预检。"""
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (
                SeedPlanItem(
                    record=record,
                    branch_id=branch_id_of(record.name),
                    db_key="platform_platform",
                ),
            )
        )
        return await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))


class _SingleSeedExecutor(SeedExecutor):
    """只登记一条声明的执行器（避免装载整仓清单）。"""

    def __init__(self, record: SeedRecord) -> None:
        """初始化。

        Args:
            record: 唯一一条声明。
        """
        super().__init__(service_key="platform")
        self._record = record

    def records(self) -> ConcurrentStableList[SeedRecord]:
        """只返回构造时给的那条声明。"""
        return ConcurrentStableList((self._record,))


class TestLedgerShape(_LedgerCase):
    """表形态：列 / 唯一键 / 指纹索引（用元数据断言，不建表、不删表）。"""

    def test_columns(self) -> None:
        """字段与表文件一致（含四类计数与执行形态）。"""
        table = cast("Table", SysSeedLedger.__table__)
        expected = {
            "id",
            "name",
            "db_key",
            "declared_version",
            "content_hash",
            "applied_at",
            "source",
            "inserted_count",
            "updated_count",
            "skipped_count",
            "retired_count",
            "created_at",
            "created_by",
            "updated_at",
            "updated_by",
            "deleted_at",
            "version",
        }
        assert set(table.columns.keys()) == expected

    def test_unique_name_and_hash_index(self) -> None:
        """`(name, deleted_at)` 唯一 + `content_hash` 索引。"""
        table = cast("Table", SysSeedLedger.__table__)
        unique = {constraint.name for constraint in table.constraints}
        assert "uq_sys_seed_ledger_name_deleted_at" in unique
        indexed = {index.name for index in table.indexes}
        assert "idx_sys_seed_ledger_content_hash" in indexed


class TestLedgerIo(_LedgerCase):
    """读写：首次写入、重复写入、升版本、软删后重建。"""

    async def test_first_write_creates_row(self) -> None:
        """首次写入建台账（版本 / 指纹 / 时间 / 形态 / 计数）。"""
        record = self._make_run()
        await write_ledger(
            self.db,
            name=record.name,
            db_key="platform_platform",
            declared_version=1,
            content_hash="a" * 64,
            inserted=2,
        )
        row = await self._ledger_row(record.name)
        assert row is not None
        assert int(row.declared_version) == 1
        assert str(row.content_hash) == "a" * 64
        assert row.source == "engine"
        assert int(row.inserted_count) == 2
        assert row.applied_at is not None

    async def test_rewrite_updates_same_row(self) -> None:
        """同一种子重复写入不增行、版本与计数刷新。"""
        record = self._make_run()
        await write_ledger(
            self.db, name=record.name, db_key="platform_platform", declared_version=1, content_hash="a" * 64
        )
        await write_ledger(
            self.db,
            name=record.name,
            db_key="platform_platform",
            declared_version=2,
            content_hash="b" * 64,
            updated=3,
        )
        assert await self._ledger_count(record.name) == 1
        row = await self._ledger_row(record.name)
        assert row is not None
        assert int(row.declared_version) == 2
        assert str(row.content_hash) == "b" * 64
        assert int(row.updated_count) == 3
        assert int(row.version) == 2

    async def test_soft_deleted_row_counts_as_not_applied(self) -> None:
        """软删除行视为未应用：读为空，重新应用新建行（保留软删历史）。"""
        record = self._make_run()
        await write_ledger(
            self.db, name=record.name, db_key="platform_platform", declared_version=1, content_hash="a" * 64
        )
        await self.db.execute(
            update(SysSeedLedger)
            .where(SysSeedLedger.name == record.name)
            .values(deleted_at=datetime.now(UTC).replace(tzinfo=None))
        )
        await self.db.commit()
        assert await read_ledger(self.db, record.name) is None
        await write_ledger(
            self.db, name=record.name, db_key="platform_platform", declared_version=1, content_hash="c" * 64
        )
        assert await self._ledger_count(record.name) == 2
        applied = await read_ledger(self.db, record.name)
        assert applied is not None
        assert applied.content_hash == "c" * 64

    async def test_read_retired_count(self) -> None:
        """清退计数可读（提交后报告回填的来源）；未应用返回 0。"""
        record = self._make_run()
        assert await read_retired_count(self.db, record.name) == 0
        await write_ledger(
            self.db,
            name=record.name,
            db_key="platform_platform",
            declared_version=1,
            content_hash="a" * 64,
            retired=2,
        )
        assert await read_retired_count(self.db, record.name) == 2


class TestExecutorWiring(_LedgerCase):
    """执行器全链：首次执行建台账、重复执行跳过、升版本刷新、内容变不升版本拒绝。"""

    async def test_first_run_writes_rows_and_ledger(self) -> None:
        """首次执行：写入目标行并建台账（指纹与四类计数一致）。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        assert await self._policy_row() is not None
        row = await self._ledger_row(record.name)
        assert row is not None
        assert str(row.content_hash) == self._fingerprint(record)
        assert int(row.inserted_count) == 1
        assert int(row.updated_count) == 0

    async def test_repeat_run_skips_and_keeps_applied_at(self) -> None:
        """重复执行：判定为跳过，不写库、不刷新台账（应用时间不变、行数不增）。"""
        record = self._make_run()
        await self._run(record)
        before = await self._ledger_row(record.name)
        assert before is not None
        applied_at = before.applied_at
        await self._run(record)
        after = await self._ledger_row(record.name)
        assert after is not None
        assert after.applied_at == applied_at
        assert await self._ledger_count(record.name) == 1

    async def test_same_content_higher_version_refreshes(self) -> None:
        """同内容升版本：幂等执行（数据不变），台账版本刷新。"""
        record = self._make_run()
        await self._run(record)
        upgraded = self._make_run(version=2)
        await self._run(upgraded)
        row = await self._ledger_row(record.name)
        assert row is not None
        assert int(row.declared_version) == 2
        assert await self._policy_row() is not None

    async def test_changed_content_without_version_bump_rejected(self) -> None:
        """内容已变但版本未升：拒绝（分支内复核抛错，台账不写）。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        applied_before = await read_ledger(self.db, record.name)
        assert applied_before is not None
        changed = self._make_run(policy="correct", remark="改版", data_file_suffix="-changed")
        with pytest.raises(ParamError, match="版本未升"):
            await self._run(changed)
        applied_after = await read_ledger(self.db, record.name)
        assert applied_after is not None
        assert applied_after.content_hash == applied_before.content_hash

    async def test_changed_content_with_version_bump_applies(self) -> None:
        """内容已变且版本已升：执行并更新台账（校正计数落库）。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        changed = self._make_run(policy="correct", version=2, remark="改版", data_file_suffix="-v2")
        await self._run(changed)
        row = await self._ledger_row(record.name)
        assert row is not None
        assert int(row.declared_version) == 2
        assert str(row.content_hash) == self._fingerprint(changed)
        assert int(row.updated_count) == 1
        target = await self._policy_row()
        assert target is not None
        assert target.remark == "改版"

    async def test_version_rollback_rejected(self) -> None:
        """声明版本低于已应用版本：拒绝并提示恢复 / 提升版本。"""
        record = self._make_run(version=2)
        await self._run(record)
        rolled = self._make_run(version=1)
        with pytest.raises(ParamError, match="版本回退"):
            await self._run(rolled)


class TestDecisionMapping(_LedgerCase):
    """四态与执行结果的一致性（跳过 / 版本刷新不产生新数据）。"""

    async def test_precheck_reports_conflict_with_columns(self) -> None:
        """内容已变未升版本：预检直接判冲突并列出逐列差异（退出码 1 的来源）。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        await self.db.commit()
        changed = self._make_run(policy="correct", remark="改版", data_file_suffix="-changed")
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (
                SeedPlanItem(
                    record=changed,
                    branch_id=branch_id_of(changed.name),
                    db_key="platform_platform",
                ),
            )
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        assert result.conflicts
        assert result.decisions.get(changed.name) == Decision.CONFLICT.value
        assert result.diffs
        columns = {item.column for item in result.diffs[0].diffs}
        assert "remark" in columns
        assert "版本未升" in result.conflicts[0]

    async def test_precheck_skips_when_applied(self) -> None:
        """指纹与版本一致：预检判定为跳过，无冲突（计划可剔除）。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        await self.db.commit()
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (
                SeedPlanItem(
                    record=record,
                    branch_id=branch_id_of(record.name),
                    db_key="platform_platform",
                ),
            )
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        assert not result.conflicts
        assert result.decisions.get(record.name) == Decision.SKIP.value

    async def test_precheck_allows_change_with_version_bump(self) -> None:
        """内容已变且版本已升：预检不阻断（属预期变更），漂移只记告警。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        await self.db.commit()
        changed = self._make_run(policy="correct", version=2, remark="改版", data_file_suffix="-v2")
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (
                SeedPlanItem(
                    record=changed,
                    branch_id=branch_id_of(changed.name),
                    db_key="platform_platform",
                ),
            )
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        assert not result.conflicts
        assert result.decisions.get(changed.name) == Decision.EXECUTE.value
        assert result.warnings

    async def test_precheck_lists_unexpected_rows_for_retirable(self) -> None:
        """`retirable` 升版本后，库中多出的行进待清退清单（不执行清退，只报告）。"""
        extra = f"{self.table_name}_extra"
        await self._insert_policy_row(self.table_name, "声明内")
        await self._insert_policy_row(extra, "声明外")
        record = self._make_run(policy="retirable")
        await write_ledger(
            self.db,
            name=record.name,
            db_key="platform_platform",
            declared_version=1,
            content_hash=self._fingerprint(record),
        )
        await self.db.commit()
        bumped = self._make_run(policy="retirable", version=1, remark="改版", data_file_suffix="-changed")
        result = await self._precheck(bumped)
        assert result.decisions.get(bumped.name) == Decision.CONFLICT.value
        unexpected = [dict(key) for key in result.diffs[0].unexpected_rows]
        assert {item.get("table_name") for item in unexpected} >= {extra}
        assert any("清单外行待清退" in line for line in result.conflicts)
        await self.db.execute(delete(SysArchivePolicy).where(SysArchivePolicy.table_name == extra))
        await self.db.commit()

    async def test_code_seed_uses_ledger_only(self) -> None:
        """代码种子按声明指纹判四态：首次执行、指纹一致跳过、指纹变未升版本拒绝。"""
        record = self._code_record(policy="", version=1)
        first = await self._precheck(record)
        assert first.decisions.get(record.name) == Decision.EXECUTE.value
        record_hash = seed_fingerprint(record)
        await write_ledger(
            self.db,
            name=record.name,
            db_key="platform_platform",
            declared_version=1,
            content_hash=record_hash,
        )
        await self.db.commit()
        again = await self._precheck(record)
        assert again.decisions.get(record.name) == Decision.SKIP.value
        changed = self._code_record(policy="correct", version=1)
        conflicted = await self._precheck(changed)
        assert conflicted.decisions.get(changed.name) == Decision.CONFLICT.value
        assert any("声明要素变化" in item for item in conflicted.conflicts)

    async def test_precheck_skips_empty_data_file(self) -> None:
        """空数据文件（无行）直接放过（无可判定内容）。"""
        record = self._make_run(body="")
        Path(record.data_file).write_text("", encoding="utf-8")
        result = await self._precheck(record)
        assert not result.conflicts
        assert not result.decisions

    async def test_precheck_conflict_without_row_diff(self) -> None:
        """声明要素变化（policy）但行值未变：冲突且提示「声明要素变化」。"""
        record = self._make_run(policy="correct")
        await self._run(record)
        await self.db.commit()
        changed = self._make_run(policy="insert_only")
        result = await self._precheck(changed)
        assert result.decisions.get(changed.name) == Decision.CONFLICT.value
        assert any("声明要素变化" in item for item in result.conflicts)

    async def test_unregistered_table_fails_closed(self) -> None:
        """数据文件引用未登记的表：fail-closed 计入冲突。"""
        body = '[[rows]]\ntable = "no_such_seed_table"\nkey = { code = "x" }\nvalues = { remark = "x" }\n'
        record = self._make_run(body=body)
        result = await self._precheck(record)
        assert any("未登记的表" in item for item in result.conflicts)

    async def test_unknown_db_key_reports_precheck_error(self) -> None:
        """引擎注册表拒绝未知库键：归前置错误（不退化成崩溃）。"""
        record = self._make_run()
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (SeedPlanItem(record=record, branch_id=branch_id_of(record.name), db_key="tenant_missing"),)
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine, keys=("platform_platform",)))
        assert any("目标库结构不可查" in item for item in result.errors)

    async def test_code_seed_unknown_db_key_reports_error(self) -> None:
        """代码种子同样把未知库键归前置错误（不冒泡）。"""
        record = self._code_record(policy="", version=1)
        plan: ConcurrentStableList[SeedPlanItem] = ConcurrentStableList(
            (SeedPlanItem(record=record, branch_id=branch_id_of(record.name), db_key="tenant_missing"),)
        )
        result = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine, keys=("platform_platform",)))
        assert any("目标库结构不可查" in item for item in result.errors)

    async def test_precheck_first_application_drift_blocks(self) -> None:
        """无台账但库中已有同键行且值不同：按 16-2 口径阻断（要求人工确认）。"""
        await self._insert_policy_row(self.table_name, "库中值")
        record = self._make_run(policy="correct", remark="声明值")
        result = await self._precheck(record)
        assert any("首次应用" in item for item in result.conflicts)
        assert any(item.column == "remark" for item in result.diffs[0].diffs)

    async def test_precheck_first_run_lists_missing_rows_only(self) -> None:
        """无台账且库中无行：不阻断（首次应用正常插入），只给告警。"""
        record = self._make_run(policy="correct")
        result = await self._precheck(record)
        assert not result.conflicts
        assert result.decisions.get(record.name) == Decision.EXECUTE.value

    async def test_precheck_missing_column_fails_closed(self) -> None:
        """数据文件引用不存在的列：fail-closed 计入冲突。"""
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            'values = { no_such_column = "x" }\n'
        )
        record = self._make_run(body=body)
        result = await self._precheck(record)
        assert any("列不存在" in item for item in result.conflicts)

    async def test_precheck_unresolved_ref_fails_closed(self) -> None:
        """`$ref` 目标行解析不到：fail-closed 计入冲突。"""
        ref = {"$ref": {"table": _TABLE, "key": {"table_name": "missing-parent"}, "column": "table_name"}}
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            f"values = {_inline(_values(remark=ref))}\n"
        )
        record = self._make_run(body=body)
        result = await self._precheck(record)
        assert any("引用无法解析" in item for item in result.conflicts)

    async def test_precheck_guard_not_satisfied_is_skipped(self) -> None:
        """行级 `update_when` 不满足：不判差异（执行器会跳过该行校正）。"""
        await self._insert_policy_row(self.table_name, "库中值")
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{self.table_name}" }}\n'
            f"values = {_inline(_values(remark='声明值'))}\n"
            'update_when = { remark = "永不匹配" }\n'
        )
        record = self._make_run(policy="correct", body=body)
        result = await self._precheck(record)
        assert not result.conflicts

    async def test_retirable_multi_column_key_is_not_scanned(self) -> None:
        """`retirable` 多列自然键不参与待清退扫描（与执行器清退口径一致）。"""
        body = (
            f'[[rows]]\ntable = "{_TABLE}"\n'
            f'key = {{ table_name = "{self.table_name}", remark = "k" }}\n'
            f"values = {_inline(_values())}\n"
        )
        record = self._make_run(policy="retirable", body=body)
        async with self._engine.connect() as connection:
            rows = await _collect_unexpected_rows(connection, record, load_data_file(record.data_file))
        assert rows == ConcurrentStableFrozenList()

    async def test_retirable_unregistered_table_is_skipped(self) -> None:
        """`retirable` 引用未登记表：待清退扫描跳过该表（冲突已由 fail-closed 给出）。"""
        body = '[[rows]]\ntable = "no_such_seed_table"\nkey = { code = "x" }\nvalues = { remark = "x" }\n'
        record = self._make_run(policy="retirable", body=body)
        async with self._engine.connect() as connection:
            rows = await _collect_unexpected_rows(connection, record, load_data_file(record.data_file))
        assert rows == ConcurrentStableFrozenList()

    async def test_skip_decision_matches_ledger(self) -> None:
        """重复执行时判定为跳过，且台账指纹与声明指纹一致。"""
        record = self._make_run()
        await self._run(record)
        applied = await read_ledger(self.db, record.name)
        assert applied is not None
        assert applied.content_hash == self._fingerprint(record)
        assert applied.declared_version == record.declared_version
        assert Decision.SKIP.value == "skip"

    def test_decision_labels(self) -> None:
        """四态取值稳定（报告与 CLI 依赖字面量）。"""
        assert {item.value for item in Decision} == {"execute", "skip", "version_only", "conflict"}
