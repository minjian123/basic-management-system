"""开放接口审计日志（`sys_open_log`）分片哈希链结构：类型登记、列与索引、规范化记录、幂等建表与基座兼容。

覆盖（01_02 决策 3 / 4 / 5 / 6）：
- `bms_core.audit.shards` 增 `open` 日志类型（常量、逻辑表名映射、规范化字段、Core 列定义与 5 个业务索引）；
- `AuditChainVerifier.LOG_TYPES` 与内置巡检 `AUDIT_LOG_TYPES` 纳入 `open`（四类口径）；
- 平台库真会话下 `LogShardRepository.ensure_shard` 幂等建表、台账 `log_type=open` 唯一、链尾读取、
  跨月衔接与校验器对真实分片链返回完整。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from bms_core.audit.hashchain import GENESIS_HASH
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.shard_repository import OPEN_LOG_SORT_FIELDS, OPEN_LOG_SORT_ORDERS, LogShardRepository
from bms_core.audit.shards import (
    LOG_TYPE_OPEN,
    OPEN_RECORD_FIELDS,
    build_shard_table,
    canonical_record,
    shard_table_name,
)
from bms_core.audit.verifier import LOG_TYPES, AuditChainVerifier
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.id import id_generator
from bms_core.sharding.query import (
    CROSS_SHARD_SORT_ORDERS,
    require_cross_shard_query_record,
)
from bms_core.tasks.builtin import AUDIT_LOG_TYPES
from bms_core.testing.case import UnitCase
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3613)

_FIELDS = (
    "id",
    "event_id",
    "tenant_id",
    "client_id",
    "method",
    "path",
    "ip",
    "status",
    "cost_time",
    "error_code",
    "error_msg",
    "occurred_at",
)
_PHYSICAL = "sys_open_log_202612"
_INDEXES = {
    f"uq_{_PHYSICAL}_event_id": ("event_id",),
    f"idx_{_PHYSICAL}_tenant_id_id": ("tenant_id", "id"),
    f"idx_{_PHYSICAL}_client_id_occurred_at": ("client_id", "occurred_at"),
    f"idx_{_PHYSICAL}_path_occurred_at": ("path", "occurred_at"),
    f"idx_{_PHYSICAL}_occurred_at": ("occurred_at",),
}


class TestOpenLogConstants(UnitCase):
    """日志类型、规范化字段序与清单登记（四类口径）。"""

    def test_log_type_and_record_fields(self) -> None:
        """类型字面量、逻辑表名与规范化字段序固定（与表文件一致）。"""
        assert LOG_TYPE_OPEN == "open"
        assert list(OPEN_RECORD_FIELDS) == list(_FIELDS)
        assert shard_table_name(LOG_TYPE_OPEN, "202612") == _PHYSICAL

    def test_verifier_and_builtin_types_cover_open(self) -> None:
        """校验器默认类型清单与内置巡检清单都含 `open`（四类审计日志）。"""
        assert LOG_TYPE_OPEN in LOG_TYPES
        assert "open" in AUDIT_LOG_TYPES
        assert len(LOG_TYPES) == 4
        assert len(AUDIT_LOG_TYPES) == 4

    def test_sort_whitelist_matches_cross_shard_declaration(self) -> None:
        """开放日志排序白名单与跨分片声明一致（`cost_time` 可空列纳入 NULL 恒末位）。"""
        declaration = require_cross_shard_query_record("sys_open_log")

        assert list(OPEN_LOG_SORT_FIELDS) == list(declaration.sortable_fields)
        assert list(OPEN_LOG_SORT_ORDERS) == list(CROSS_SHARD_SORT_ORDERS)


class TestOpenLogTable(UnitCase):
    """分片表结构：列集合 / 可空性 / 主键与 5 个业务索引。"""

    def test_columns_order_and_nullability(self) -> None:
        """列按规范化序声明 + 链 / 写入字段；主键在主表且关键列可空性合规。"""
        table = build_shard_table(LOG_TYPE_OPEN, _PHYSICAL)

        assert table.name == _PHYSICAL
        assert list(table.c.keys()) == [*_FIELDS, "prev_hash", "record_hash", "created_at"]
        assert table.c.id.primary_key is True
        assert table.c.event_id.nullable is False
        assert table.c.tenant_id.nullable is True
        assert table.c.client_id.nullable is False
        assert table.c.status.nullable is False
        assert table.c.cost_time.nullable is True
        assert table.c.error_code.nullable is True
        assert table.c.error_msg.nullable is True
        assert table.c.occurred_at.nullable is False
        assert table.c.prev_hash.nullable is False
        assert table.c.record_hash.nullable is False
        assert table.c.created_at.nullable is False

    def test_indexes_and_unique_event_id(self) -> None:
        """5 个业务索引名称与列固定；`event_id` 唯一索引为消费幂等兜底。"""
        table = build_shard_table(LOG_TYPE_OPEN, _PHYSICAL)
        actual = {str(index.name): tuple(column.name for column in index.columns) for index in table.indexes}

        assert actual == _INDEXES
        unique = [str(index.name) for index in table.indexes if index.unique]
        assert unique == [f"uq_{_PHYSICAL}_event_id"]


class TestCanonicalOpenRecord(UnitCase):
    """规范化记录：字段集合固定、ID / 整数转字符串、缺失为 None。"""

    def test_canonical_record(self) -> None:
        """固定字段序 + 标量规整 + 缺失补 None。"""
        record = canonical_record(
            LOG_TYPE_OPEN,
            ConcurrentStableDict({"id": 123, "status": 429, "method": "POST", "tenant_id": 9}),
        )

        assert list(record.keys()) == list(_FIELDS)
        assert record["id"] == "123"
        assert record["status"] == "429"
        assert record["tenant_id"] == "9"
        assert record["method"] == "POST"
        assert record["event_id"] is None
        assert record["error_code"] is None

    def test_canonical_datetime_is_iso_microseconds(self) -> None:
        """事件时间规整为 UTC naive ISO8601 微秒（带时区先换算 UTC）。"""
        value = datetime(2026, 12, 23, 16, 30, 15, tzinfo=UTC)

        record = canonical_record(LOG_TYPE_OPEN, ConcurrentStableDict({"occurred_at": value}))

        assert record["occurred_at"] == "2026-12-23T16:30:15.000000"


class TestOpenLogShard(PlatformDbCase):
    """平台库真会话：幂等建表、台账登记、链尾读取与校验通过。"""

    _MONTH = "209912"

    async def test_ensure_shard_is_idempotent_and_chain_verifies(self) -> None:
        """`ensure_shard` 连续两次同结果（台账一条）；追加一条记录后链尾可读且校验器判完整。"""
        repo = LogShardRepository(self.session)
        physical = await repo.ensure_shard(LOG_TYPE_OPEN, self._MONTH)
        again = await repo.ensure_shard(LOG_TYPE_OPEN, self._MONTH)
        await self.session.commit()

        assert physical == f"sys_open_log_{self._MONTH}"
        assert again == physical
        ledger_months = list(await repo.months(LOG_TYPE_OPEN))
        assert ledger_months.count(self._MONTH) == 1

        table = LogShardRepository.table_for(LOG_TYPE_OPEN, self._MONTH)
        record_id = id_generator.next_id()
        event_id = f"{self.slug('ev')}-{record_id}"[:64]
        occurred_at = datetime(2026, 12, 23, 8, 30, 0)
        prev = await repo.last_hash(LOG_TYPE_OPEN, self._MONTH, None)
        prev_hash = prev or GENESIS_HASH
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "id": record_id,
                "event_id": event_id,
                "tenant_id": None,
                "client_id": "bms_probe",
                "method": "GET",
                "path": "/api/open/ping",
                "ip": None,
                "status": 200,
                "cost_time": 3,
                "error_code": None,
                "error_msg": None,
                "occurred_at": occurred_at,
                "prev_hash": prev_hash,
                "created_at": occurred_at,
            }
        )
        values["record_hash"] = Sha256HashChain().compute(prev_hash, canonical_record(LOG_TYPE_OPEN, values))
        await repo.insert(LOG_TYPE_OPEN, self._MONTH, values)
        await self.session.commit()

        assert await repo.last_hash(LOG_TYPE_OPEN, self._MONTH, None) == values["record_hash"]
        assert await repo.event_exists(LOG_TYPE_OPEN, self._MONTH, event_id) is True
        stored = int((await self.session.execute(select(func.count()).select_from(table))).scalar_one())
        assert stored >= 1

        outcome = await AuditChainVerifier(self.session, Sha256HashChain()).verify(
            LOG_TYPE_OPEN, ConcurrentStableList([self._MONTH])
        )

        assert outcome.valid is True
        assert outcome.broken_month is None
        assert outcome.broken_record_id is None
        assert self._MONTH in list(outcome.checked_months)
        assert outcome.checked_records >= 1
