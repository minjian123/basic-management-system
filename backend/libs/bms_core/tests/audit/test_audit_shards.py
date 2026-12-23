"""审计分片结构（字段口径、月份工具、建表与索引、规范化记录）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from bms_core.audit.shards import (
    DATA_AUDIT_RECORD_FIELDS,
    LOG_TYPE_DATA_AUDIT,
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPEN,
    LOG_TYPE_OPERATION,
    LOGIC_TABLES,
    LOGIN_RECORD_FIELDS,
    OPEN_RECORD_FIELDS,
    OPERATION_RECORD_FIELDS,
    build_shard_table,
    canonical_record,
    month_key,
    month_shift,
    parse_month,
    shard_of_id,
    shard_table_name,
)
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.id_bits import EPOCH_MS, TIMESTAMP_SHIFT
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2690)


class TestConstants(UnitCase):
    """四类日志的逻辑表名与链字段口径。"""

    def test_logic_tables(self) -> None:
        assert list(LOGIC_TABLES.items()) == [
            (LOG_TYPE_OPERATION, "sys_operation_log"),
            (LOG_TYPE_LOGIN, "sys_login_log"),
            (LOG_TYPE_DATA_AUDIT, "sys_data_audit_log"),
            (LOG_TYPE_OPEN, "sys_open_log"),
        ]

    def test_record_fields(self) -> None:
        for fields in (OPERATION_RECORD_FIELDS, LOGIN_RECORD_FIELDS, DATA_AUDIT_RECORD_FIELDS, OPEN_RECORD_FIELDS):
            assert fields[0] == "id"
            assert fields[-1] == "occurred_at"
            assert "event_id" in fields
            assert "record_hash" not in fields

    def test_data_audit_fields(self) -> None:
        assert list(DATA_AUDIT_RECORD_FIELDS) == [
            "id",
            "event_id",
            "tenant_id",
            "table_name",
            "record_id",
            "field",
            "old_value",
            "new_value",
            "operator_id",
            "domain_key",
            "occurred_at",
        ]


class TestMonth(UnitCase):
    """月份工具：取月、解析、加减。"""

    def test_month_key_naive(self) -> None:
        assert month_key(datetime(2026, 11, 15, 8, 30)) == "202611"

    def test_month_key_aware_is_converted_to_utc(self) -> None:
        # 东八区 12 月 1 日 07:00 = UTC 11 月 30 日 23:00 → 归上月分片。
        value = datetime(2026, 12, 1, 7, 0, tzinfo=timezone(timedelta(hours=8)))

        assert month_key(value) == "202611"

    def test_parse_month(self) -> None:
        assert parse_month("202611") == (2026, 11)
        assert parse_month("202601") == (2026, 1)
        assert parse_month("202612") == (2026, 12)

    def test_parse_month_rejects_bad_shapes(self) -> None:
        for month in ("20261", "2026111", "20261a", "202600", "202613"):
            with pytest.raises(ValueError):
                parse_month(month)

    def test_month_shift(self) -> None:
        assert month_shift("202611", 1) == "202612"
        assert month_shift("202612", 1) == "202701"
        assert month_shift("202601", -1) == "202512"
        assert month_shift("202611", 0) == "202611"
        assert month_shift("202611", -12) == "202511"

    def test_month_shift_rejects_bad_month(self) -> None:
        with pytest.raises(ValueError):
            month_shift("2026-11", 1)


class TestTableNames(UnitCase):
    """物理表名与雪花 ID 反解。"""

    def test_shard_table_name(self) -> None:
        assert shard_table_name(LOG_TYPE_OPERATION, "202611") == "sys_operation_log_202611"
        assert shard_table_name(LOG_TYPE_LOGIN, "202611") == "sys_login_log_202611"
        assert shard_table_name(LOG_TYPE_DATA_AUDIT, "202611") == "sys_data_audit_log_202611"
        assert shard_table_name(LOG_TYPE_OPEN, "202611") == "sys_open_log_202611"

    def test_unknown_log_type_is_rejected(self) -> None:
        with pytest.raises(KeyError):
            shard_table_name("unknown", "202611")

    def test_shard_of_id(self) -> None:
        moment = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
        timestamp_ms = int(moment.timestamp() * 1000)
        record_id = (timestamp_ms - EPOCH_MS) << TIMESTAMP_SHIFT

        assert shard_of_id(record_id) == "202611"


class TestBuildShardTable(UnitCase):
    """动态建表：列集合、主键与索引。"""

    def test_operation_table(self) -> None:
        table = build_shard_table(LOG_TYPE_OPERATION, "sys_operation_log_202611")
        indexes = {index.name for index in table.indexes}

        assert table.name == "sys_operation_log_202611"
        assert set(table.c.keys()) == set(OPERATION_RECORD_FIELDS) | {"prev_hash", "record_hash", "created_at"}
        assert table.c.id.primary_key is True
        assert "uq_sys_operation_log_202611_event_id" in indexes
        assert "idx_sys_operation_log_202611_module_action" in indexes
        # 列按声明顺序（规范化顺序即建表顺序）。
        assert list(table.c.keys())[:3] == ["id", "event_id", "tenant_id"]

    def test_login_table(self) -> None:
        table = build_shard_table(LOG_TYPE_LOGIN, "sys_login_log_202611")
        indexes = {index.name for index in table.indexes}

        assert set(table.c.keys()) == set(LOGIN_RECORD_FIELDS) | {"prev_hash", "record_hash", "created_at"}
        assert "idx_sys_login_log_202611_username_occurred_at" in indexes
        assert "idx_sys_login_log_202611_status_occurred_at" in indexes
        assert "idx_sys_login_log_202611_ip" in indexes

    def test_data_audit_table(self) -> None:
        table = build_shard_table(LOG_TYPE_DATA_AUDIT, "sys_data_audit_log_202611")
        indexes = {index.name for index in table.indexes}

        assert set(table.c.keys()) == set(DATA_AUDIT_RECORD_FIELDS) | {"prev_hash", "record_hash", "created_at"}
        assert "idx_sys_data_audit_log_202611_table_record" in indexes
        assert "idx_sys_data_audit_log_202611_operator_occurred" in indexes

    def test_open_table(self) -> None:
        table = build_shard_table(LOG_TYPE_OPEN, "sys_open_log_202611")
        indexes = {index.name for index in table.indexes}

        assert set(table.c.keys()) == set(OPEN_RECORD_FIELDS) | {"prev_hash", "record_hash", "created_at"}
        assert "idx_sys_open_log_202611_client_id_occurred_at" in indexes
        assert "idx_sys_open_log_202611_path_occurred_at" in indexes

    def test_event_id_is_unique(self) -> None:
        table = build_shard_table(LOG_TYPE_OPERATION, "sys_operation_log_202611")
        unique = [index for index in table.indexes if (index.name or "").endswith("_event_id")]

        assert len(unique) == 1
        assert unique[0].unique is True


class TestCanonicalRecord(UnitCase):
    """规范化记录：字段集合固定、ID 字符串化、时间 UTC ISO 微秒。"""

    def test_field_set_is_fixed_and_missing_is_none(self) -> None:
        record = canonical_record(LOG_TYPE_LOGIN, ConcurrentStableDict({"username": "alice"}))

        assert list(record.keys()) == list(LOGIN_RECORD_FIELDS)
        assert record["username"] == "alice"
        assert record["ip"] is None
        assert record["fail_reason"] is None

    def test_ints_are_stringified(self) -> None:
        record = canonical_record(LOG_TYPE_OPERATION, ConcurrentStableDict({"id": 123, "status": 200}))

        assert record["id"] == "123"
        assert record["status"] == "200"

    def test_naive_datetime_is_iso_microseconds(self) -> None:
        record = canonical_record(
            LOG_TYPE_OPERATION,
            ConcurrentStableDict({"occurred_at": datetime(2026, 11, 15, 8, 30, 15, 123456)}),
        )

        assert record["occurred_at"] == "2026-11-15T08:30:15.123456"

    def test_aware_datetime_is_converted_to_utc(self) -> None:
        value = datetime(2026, 11, 15, 16, 30, 15, tzinfo=timezone(timedelta(hours=8)))

        record = canonical_record(LOG_TYPE_DATA_AUDIT, ConcurrentStableDict({"occurred_at": value}))

        assert record["occurred_at"] == "2026-11-15T08:30:15.000000"

    def test_unknown_log_type_is_rejected(self) -> None:
        with pytest.raises(KeyError):
            canonical_record("unknown", ConcurrentStableDict())
