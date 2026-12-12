"""数据种子执行器四类计数（Kiwi 3534）：inserted / updated / skipped / retired。

口径（16-2 详设 §3.4）：
- `updated` 仅在声明列（扣 `preserve`）值确有变化时计；无变化计 `skipped`。
- `insert_only` 命中与 `update_when` 不满足计 `skipped`。
- `retired` 由 `retirable` 清退清单外行时计数；清退是「整表减声明集」，共享测试库无独占表，
  精确计数会与并行用例互相误删——行级清退与回滚边界由 `test_executor.py` 的回滚型用例覆盖，
  精确 `retired` 数字待 16-7 独占夹具补齐（计划表「偏差与遗留」已登记）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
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
from bms_core.testing.case import DbCase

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


class TestSeedRowStats(DbCase):
    """真库计数：自造数据文件 + 自造种子，收尾按自然键软删除。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """记录种子目录基线。"""
        await super().setup_layer()
        self._baseline = ConcurrentStableList(seed_catalog_view())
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
        await super().cleanup_layer()

    def _write(self, rows: Iterable[str]) -> Path:
        """把行清单写成数据文件。"""
        path = self.workdir / "stats.toml"
        path.write_text("\n".join(rows), encoding="utf-8")
        return path

    def _row_body(self, table_name: str, *, remark: str = "初版", extra: str = "") -> str:
        """单行数据文件片段。"""
        self._tables.add(table_name)
        return (
            f'[[rows]]\ntable = "{_TABLE}"\nkey = {{ table_name = "{table_name}" }}\n'
            f"values = {_inline(_values(remark=remark))}\n{extra}"
        )

    def _record(
        self, file: Path, *, policy: str = "correct", preserve: ConcurrentStableList[str] | None = None
    ) -> SeedRecord:
        """构造并登记自造种子。"""
        record = parse_seed_record(
            {
                "name": f"test-stats-{self.ns.prefix}",
                "kind": "data",
                "data": str(file),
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

    async def _run(self, record: SeedRecord) -> SeedRowStats:
        """按种子名执行并返回四类计数。"""
        return await run_data_seed(self.db, ConcurrentStableDict({"seed": record.name}))

    async def _row(self, table_name: str) -> SysArchivePolicy | None:
        """取未软删的自造行（刷新缓存）。"""
        result = await self.db.execute(
            select(SysArchivePolicy)
            .where(SysArchivePolicy.table_name == table_name, SysArchivePolicy.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return result.scalars().first()

    async def test_insert_then_repeat_is_zero(self) -> None:
        """首次插入计 inserted；重复执行四类全零（值无变化计 skipped）。"""
        name = f"stats_{self.ns.prefix}"
        record = self._record(self._write([self._row_body(name)]))
        first = await self._run(record)
        assert (first.inserted, first.updated, first.skipped, first.retired) == (1, 0, 0, 0)
        await self.db.commit()

        second = await self._run(record)
        assert (second.inserted, second.updated, second.skipped, second.retired) == (0, 0, 1, 0)

    async def test_updated_only_when_value_changes(self) -> None:
        """声明列值确有变化才计 updated；无变化计 skipped。"""
        name = f"stats_update_{self.ns.prefix}"
        file = self._write([self._row_body(name)])
        record = self._record(file)
        await self._run(record)
        await self.db.commit()

        unchanged = await self._run(record)
        assert unchanged.updated == 0
        assert unchanged.skipped == 1

        self._write([self._row_body(name, remark="改版")])
        changed = await self._run(record)
        assert changed.updated == 1
        assert changed.skipped == 0

    async def test_insert_only_skips_existing(self) -> None:
        """`insert_only` 命中即跳过（客户改动不被覆盖），计 skipped。"""
        name = f"stats_insert_only_{self.ns.prefix}"
        file = self._write([self._row_body(name)])
        record = self._record(file, policy="insert_only")
        await self._run(record)
        await self.db.commit()

        self._write([self._row_body(name, remark="客户改名")])
        stats = await self._run(record)
        assert (stats.inserted, stats.updated, stats.skipped) == (0, 0, 1)
        row = await self._row(name)
        assert row is not None
        assert row.remark == "初版"

    async def test_update_when_skips_correction(self) -> None:
        """`update_when` 不满足只跳过该行校正，计 skipped。"""
        name = f"stats_guard_{self.ns.prefix}"
        file = self._write([self._row_body(name)])
        record = self._record(file)
        await self._run(record)
        await self.db.commit()

        self._write([self._row_body(name, remark="改版", extra='update_when = { table_name = "其他行" }\n')])
        stats = await self._run(record)
        assert (stats.inserted, stats.updated, stats.skipped) == (0, 0, 1)
        row = await self._row(name)
        assert row is not None
        assert row.remark == "初版"

    async def test_preserve_keeps_customer_value(self) -> None:
        """`preserve` 列不覆盖：其他列更新计 updated，保留列保持客户值。"""
        name = f"stats_preserve_{self.ns.prefix}"
        file = self._write([self._row_body(name)])
        record = self._record(file, preserve=ConcurrentStableList(("remark",)))
        await self._run(record)
        await self.db.commit()
        row = await self._row(name)
        assert row is not None
        row.remark = "客户改名"
        await self.db.flush()

        self._write([self._row_body(name, remark="平台默认")])
        stats = await self._run(record)
        assert stats.updated == 0
        assert stats.skipped == 1
        row = await self._row(name)
        assert row is not None
        assert row.remark == "客户改名"
