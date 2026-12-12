"""真库全链（Kiwi 3534）：选种 → 预检 → 拓扑 → 串行执行 → 计数 → 提交 / 回滚。

边界（2026-12-12 拍板）：共享测试库未开 2PC，编排层 XA 由既有替身用例覆盖；本用例用真实
会话的普通事务验证「提交落库 / 回滚零脏数据」，不引入 `max_prepared_transactions` 依赖。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import cast

import pytest
from sqlalchemy import select, update

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.archive import SysArchivePolicy
from bms_core.registry.products import parse_seed_record
from bms_core.seed.executor import SeedRowStats, run_data_seed
from bms_core.services.module_registry import (
    SeedRecord,
    register_seed_records,
    reset_seed_records,
    seed_catalog_view,
)
from bms_core.tenant.seed.orchestrator import (
    build_plan,
    precheck_conflicts,
    select_seeds,
)
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.shared_access import shared_engine, shared_platform_url, shared_session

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


def _row_toml(table_name: str) -> str:
    """单行数据文件片段。"""
    values = ConcurrentStableDict(
        {
            "time_field": "occurred_at",
            "threshold_days": 30,
            "retention_days": 60,
            "target": "archive_db",
            "batch_size": 500,
            "require_chain": False,
            "remark": "全链",
        }
    )
    return f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{table_name}" }}\nvalues = {_inline(values)}\n'


class TestSeedChain(DbCase):
    """真库全链：自造两个带依赖的数据种子 + 一条回滚验证。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """记录种子目录基线并打开共享库引擎。"""
        await super().setup_layer()
        self._baseline = ConcurrentStableList(seed_catalog_view())
        self._engine = shared_engine(shared_platform_url())
        self._tables: ConcurrentStableList[str] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """恢复种子目录并软删除自造行。"""
        reset_seed_records()
        if self._baseline:
            register_seed_records(self._baseline)
        if self._tables:
            await self.db.execute(
                update(SysArchivePolicy)
                .where(SysArchivePolicy.table_name.in_(list(self._tables)))
                .values(deleted_at=datetime.now(UTC).replace(tzinfo=None))
            )
            await self.db.commit()
        await self._engine.dispose()
        await super().cleanup_layer()

    def _record(self, name: str, table_name: str, *, after: ConcurrentStableList[str] | None = None) -> SeedRecord:
        """写数据文件并构造种子声明。"""
        self._tables.add(table_name)
        path = self.workdir / f"{table_name}.toml"
        path.write_text(_row_toml(table_name), encoding="utf-8")
        record = parse_seed_record(
            {
                "name": name,
                "kind": "data",
                "data": str(path),
                "service": "platform",
                "db_key": "platform_platform",
                "db_kind": "platform",
                "owner_level": "platform",
                "declared_version": 1,
                "policy": "correct",
                "after": list(after or ConcurrentStableList()),
                "environments": "dev",
            },
            scope="seeds",
            product_key="platform",
        )
        register_seed_records(ConcurrentStableList((record,)))
        return record

    async def _row(self, table_name: str) -> SysArchivePolicy | None:
        """取未软删行。"""
        result = await self.db.execute(
            select(SysArchivePolicy)
            .where(SysArchivePolicy.table_name == table_name, SysArchivePolicy.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return result.scalars().first()

    async def test_select_precheck_topology_execute_commit_and_rollback(self) -> None:
        """端到端：选种 / 预检 / 拓扑 / 串行执行 / 计数 / 提交，随后回滚零脏数据。"""
        parent_name = f"test-chain-parent-{self.ns.prefix}"
        child_name = f"test-chain-child-{self.ns.prefix}"
        parent_table = f"chain_parent_{self.ns.prefix}"
        child_table = f"chain_child_{self.ns.prefix}"
        self._record(parent_name, parent_table)
        self._record(child_name, child_table, after=ConcurrentStableList((parent_name,)))

        catalog = ConcurrentStableList(seed_catalog_view())
        selected = select_seeds(
            catalog,
            only=ConcurrentStableList((parent_name, child_name)),
            skip=ConcurrentStableList(),
            require=ConcurrentStableList(),
        )
        assert [record.name for record in selected] == [parent_name, child_name]

        plan = build_plan(selected, tenant="")
        assert [item.record.name for item in plan] == [parent_name, child_name]
        prechecked = await precheck_conflicts(plan, engines=ExistingEngineRouter(self._engine))
        assert not prechecked.conflicts
        assert not prechecked.errors

        first: ConcurrentStableList[SeedRowStats] = ConcurrentStableList()
        for item in plan:
            first.add(await run_data_seed(self.db, ConcurrentStableDict({"seed": item.record.name})))
        assert [stats.inserted for stats in first] == [1, 1]
        await self.db.commit()
        assert await self._row(parent_table) is not None
        assert await self._row(child_table) is not None

        second: ConcurrentStableList[SeedRowStats] = ConcurrentStableList()
        for item in plan:
            second.add(await run_data_seed(self.db, ConcurrentStableDict({"seed": item.record.name})))
        assert [(stats.inserted, stats.updated, stats.skipped, stats.retired) for stats in second] == [
            (0, 0, 1, 0),
            (0, 0, 1, 0),
        ]

        rollback_name = f"test-chain-rollback-{self.ns.prefix}"
        rollback_table = f"chain_rollback_{self.ns.prefix}"
        self._record(rollback_name, rollback_table)
        async with shared_session(shared_platform_url(), read_only=False) as session:
            stats = await run_data_seed(session, ConcurrentStableDict({"seed": rollback_name}))
            assert stats.inserted == 1
            visible = await session.execute(
                select(SysArchivePolicy).where(SysArchivePolicy.table_name == rollback_table)
            )
            assert visible.scalars().first() is not None
            await session.rollback()
        assert await self._row(rollback_table) is None
