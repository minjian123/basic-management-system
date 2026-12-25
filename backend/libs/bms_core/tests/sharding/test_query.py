"""分片查询规格、跨分片声明注册表与分片键守卫（Kiwi 3643；任务 13/02_02）。

为什么钉住：
- 守卫是「缺分片键 / 非法键 / 非法排序 / 缺租户 / 非法分页在 SQL 前拒绝」的唯一校验源；
- 跨分片声明注册表同分片注册表模式：基座四条与 `LOGIC_TABLES` 一致、`ai_chat_log` 不在内、
  装载期同内容幂等、冲突 / 非法字段整批原子拒绝；
- 旧三类声明 `ledger_scope=all`（保持阶段十遗留口径）、开放日志 `ledger_scope=active` 与租户强制策略。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit.shards import LOGIC_TABLES
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, ParamError
from bms_core.sharding.query import (
    CROSS_SHARD_LEDGER_ACTIVE,
    CROSS_SHARD_LEDGER_ALL,
    CROSS_SHARD_QUERY_RECORDS,
    CROSS_SHARD_SORT_ORDERS,
    CROSS_SHARD_TENANT_PLATFORM_ADMIN,
    CROSS_SHARD_TENANT_REQUIRED,
    SHARD_QUERY_REASON_INVALID_PAGINATION,
    SHARD_QUERY_REASON_INVALID_RANGE,
    SHARD_QUERY_REASON_INVALID_SHARD_KEY,
    SHARD_QUERY_REASON_INVALID_SORT,
    SHARD_QUERY_REASON_INVALID_TENANT,
    SHARD_QUERY_REASON_MISSING_SHARD_KEY,
    SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
    SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
    CrossShardQueryRecord,
    ShardQuerySpec,
    cross_shard_query_records,
    get_cross_shard_query_record,
    register_cross_shard_queries,
    require_cross_shard_query_record,
    require_shard_key,
    reset_cross_shard_queries,
    shard_key_rejection_reason,
    shard_query_spec_rejection_reason,
    validate_shard_query_spec,
)
from bms_core.sharding.registry import (
    SHARD_STATUS_ENABLED,
    ShardTableRecord,
    get_shard_record,
    register_shard_tables,
    reset_shard_tables,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3643)

_RANGE_FROM = datetime(2026, 11, 1)
_RANGE_TO = datetime(2026, 12, 1)


def _spec(
    logical_table: str = "sys_operation_log",
    *,
    occurred_from: datetime | None = _RANGE_FROM,
    occurred_to: datetime | None = _RANGE_TO,
    shard_key: str | datetime | None = None,
    tenant_id: int | None = None,
    sort_by: str | None = None,
    sort_order: str = "desc",
    page: int = 1,
    size: int = 20,
) -> ShardQuerySpec:
    """构造查询规格（缺省为操作日志合法范围）。"""
    return ShardQuerySpec(
        logical_table=logical_table,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        shard_key=shard_key,
        tenant_id=tenant_id,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        size=size,
    )


def _decl(
    logical_table: str = "tmp_q_shard",
    *,
    log_type: str = "open",
    tenant_policy: str = CROSS_SHARD_TENANT_REQUIRED,
    time_field: str = "occurred_at",
    sortable_fields: object = ConcurrentStableFrozenList(("occurred_at", "id")),
    default_sort_by: str = "occurred_at",
    default_sort_order: str = "desc",
    ledger_scope: str = CROSS_SHARD_LEDGER_ACTIVE,
) -> CrossShardQueryRecord:
    """构造跨分片查询声明（缺省合法）。"""
    return CrossShardQueryRecord(
        logical_table=logical_table,
        log_type=log_type,
        tenant_policy=tenant_policy,
        time_field=time_field,
        sortable_fields=cast("Any", sortable_fields),
        default_sort_by=default_sort_by,
        default_sort_order=default_sort_order,
        ledger_scope=ledger_scope,
    )


def _register_shard(logical_table: str) -> None:
    """登记一个已启用的临时分片表。"""
    register_shard_tables(
        ConcurrentStableList(
            (
                ShardTableRecord(
                    logical_table=logical_table, owner="platform", domain="ops", status=SHARD_STATUS_ENABLED
                ),
            )
        )
    )


def _register_query_shard(logical_table: str) -> None:
    """清空声明注册并登记一个已启用分片表供跨分片声明使用。"""
    reset_shard_tables()
    reset_cross_shard_queries()
    _register_shard(logical_table)


class TestSpecAndDefaults(UnitCase):
    """查询规格字段、缺省与冻结性。"""

    async def test_defaults(self) -> None:
        """缺省字段：无范围 / 无键 / 无租户 / 默认排序 desc / 第 1 页 20 条。"""
        spec = ShardQuerySpec(logical_table="sys_open_log")

        assert spec.logical_table == "sys_open_log"
        assert spec.occurred_from is None
        assert spec.occurred_to is None
        assert spec.shard_key is None
        assert spec.tenant_id is None
        assert spec.sort_by is None
        assert spec.sort_order == "desc"
        assert (spec.page, spec.size) == (1, 20)

    async def test_frozen(self) -> None:
        """规格不可写（冻结值对象）。"""
        spec = _spec()

        with pytest.raises(FrozenInstanceError):
            cast("Any", spec).page = 2


class TestDeclarationBase(UnitCase):
    """基座跨分片声明四条与一致性。"""

    async def test_base_records_shape(self) -> None:
        """四条声明字段、顺序、租户策略、白名单、默认排序与台账范围。"""
        rows = ConcurrentStableList(
            (
                r.logical_table,
                r.log_type,
                r.tenant_policy,
                r.time_field,
                tuple(r.sortable_fields),
                r.default_sort_by,
                r.default_sort_order,
                r.ledger_scope,
            )
            for r in CROSS_SHARD_QUERY_RECORDS
        )
        assert rows == ConcurrentStableList(
            (
                (
                    "sys_operation_log",
                    "operation",
                    "platform_admin",
                    "occurred_at",
                    ("occurred_at", "id"),
                    "occurred_at",
                    "desc",
                    "all",
                ),
                (
                    "sys_login_log",
                    "login",
                    "platform_admin",
                    "occurred_at",
                    ("occurred_at", "id"),
                    "occurred_at",
                    "desc",
                    "all",
                ),
                (
                    "sys_data_audit_log",
                    "data_audit",
                    "platform_admin",
                    "occurred_at",
                    ("occurred_at", "id"),
                    "occurred_at",
                    "desc",
                    "all",
                ),
                (
                    "sys_open_log",
                    "open",
                    "required",
                    "occurred_at",
                    ("occurred_at", "cost_time", "status", "id"),
                    "occurred_at",
                    "desc",
                    "active",
                ),
            )
        )
        assert CROSS_SHARD_TENANT_REQUIRED == "required"
        assert CROSS_SHARD_TENANT_PLATFORM_ADMIN == "platform_admin"
        assert CROSS_SHARD_LEDGER_ACTIVE == "active"
        assert CROSS_SHARD_LEDGER_ALL == "all"
        assert list(CROSS_SHARD_SORT_ORDERS) == ["asc", "desc"]

    async def test_consistency_with_logic_tables_and_registry(self) -> None:
        """四类逻辑表一一对应且分片启用；`ai_chat_log` 不在声明内。"""
        declared = ConcurrentStableList(record.logical_table for record in CROSS_SHARD_QUERY_RECORDS)
        assert set(declared) == set(LOGIC_TABLES.values())
        for record in CROSS_SHARD_QUERY_RECORDS:
            shard = get_shard_record(record.logical_table)
            assert shard is not None
            assert shard.status == SHARD_STATUS_ENABLED
            assert LOGIC_TABLES[record.log_type] == record.logical_table
        assert "ai_chat_log" not in declared
        assert get_cross_shard_query_record("ai_chat_log") is None

    async def test_from_row(self) -> None:
        """同构对象构造（全字段 / 缺省字段 / 非法可排序集合收敛为空）。"""
        full = CrossShardQueryRecord.from_row(
            SimpleNamespace(
                logical_table="tmp_q_from_row",
                log_type="open",
                tenant_policy="platform_admin",
                time_field="occurred_at",
                sortable_fields=("occurred_at", "id", "status"),
                default_sort_by="status",
                default_sort_order="asc",
                ledger_scope="all",
            )
        )
        assert full.logical_table == "tmp_q_from_row"
        assert list(full.sortable_fields) == ["occurred_at", "id", "status"]
        assert full.default_sort_by == "status"
        assert full.default_sort_order == "asc"
        assert full.ledger_scope == "all"

        minimal = CrossShardQueryRecord.from_row(SimpleNamespace(logical_table="tmp_min", log_type="operation"))
        assert minimal.tenant_policy == CROSS_SHARD_TENANT_REQUIRED
        assert minimal.time_field == "occurred_at"
        assert list(minimal.sortable_fields) == ["occurred_at", "id"]
        assert minimal.default_sort_by == "occurred_at"
        assert minimal.default_sort_order == "desc"
        assert minimal.ledger_scope == CROSS_SHARD_LEDGER_ACTIVE

        non_iterable = CrossShardQueryRecord.from_row(
            SimpleNamespace(logical_table="tmp_min2", log_type="open", sortable_fields=cast("Any", 123))
        )
        assert list(non_iterable.sortable_fields) == []
        text_fields = CrossShardQueryRecord.from_row(
            SimpleNamespace(logical_table="tmp_min3", log_type="open", sortable_fields="occurred_at")
        )
        assert list(text_fields.sortable_fields) == []

    async def test_default_sortable_factory(self) -> None:
        """显式记录缺省可排序字段为冻结列表（构造函数默认工厂）。"""
        record = CrossShardQueryRecord(
            logical_table="tmp_factory",
            log_type="open",
            tenant_policy=CROSS_SHARD_TENANT_REQUIRED,
        )

        assert isinstance(record.sortable_fields, ConcurrentStableFrozenList)
        assert list(record.sortable_fields) == ["occurred_at", "id"]


class TestDeclarationRegistry(UnitCase):
    """装载期注册、幂等、原子拒绝、合并视图与重置。"""

    async def test_register_view_and_reset(self) -> None:
        """同内容幂等、视图基座在前注册在后、require 命中与重置。"""
        _register_query_shard("tmp_q_shard")
        extra = _decl("tmp_q_shard", log_type="open")
        try:
            register_cross_shard_queries(ConcurrentStableList((extra, extra)))
            register_cross_shard_queries(ConcurrentStableList((extra,)))
            assert get_cross_shard_query_record("tmp_q_shard") == extra
            assert require_cross_shard_query_record("tmp_q_shard") == extra
            records = cross_shard_query_records()
            assert len(records) == len(CROSS_SHARD_QUERY_RECORDS) + 1
            assert records[-1] == extra
            assert require_cross_shard_query_record("sys_open_log").log_type == "open"

            reset_cross_shard_queries()
            assert get_cross_shard_query_record("tmp_q_shard") is None
            assert cross_shard_query_records() == ConcurrentStableList(CROSS_SHARD_QUERY_RECORDS)
        finally:
            reset_shard_tables()
            reset_cross_shard_queries()

    async def test_missing_declaration_raises(self) -> None:
        """未登记声明 require 抛 ParamError。"""
        with pytest.raises(ParamError):
            require_cross_shard_query_record("no_such_table")

    async def test_conflicts_atomic(self) -> None:
        """与基座 / 已注册 / 同批冲突均拒绝；先批合法项不写入。"""
        _register_query_shard("tmp_q_shard")
        _register_shard("tmp_q_shard2")
        registered = _decl("tmp_q_shard", log_type="open")
        try:
            register_cross_shard_queries(ConcurrentStableList((registered,)))
            pending = _decl("tmp_q_shard2", log_type="open")
            with pytest.raises(ConfigError, match="声明冲突"):
                register_cross_shard_queries(
                    ConcurrentStableList(
                        (
                            pending,
                            _decl("sys_open_log", tenant_policy=CROSS_SHARD_TENANT_REQUIRED),
                        )
                    )
                )
            assert get_cross_shard_query_record("tmp_q_shard2") is None

            with pytest.raises(ConfigError, match="声明冲突"):
                register_cross_shard_queries(
                    ConcurrentStableList((pending, _decl("tmp_q_shard2", ledger_scope=CROSS_SHARD_LEDGER_ALL)))
                )
            assert get_cross_shard_query_record("tmp_q_shard2") is None

            with pytest.raises(ConfigError, match="声明冲突"):
                register_cross_shard_queries(
                    ConcurrentStableList((_decl("tmp_q_shard", ledger_scope=CROSS_SHARD_LEDGER_ALL),))
                )
        finally:
            reset_shard_tables()
            reset_cross_shard_queries()

    async def test_same_batch_duplicate_skipped(self) -> None:
        """同批同内容重复只登记一条（幂等去重）。"""
        _register_query_shard("tmp_q_shard")
        extra = _decl("tmp_q_shard", log_type="open")
        try:
            register_cross_shard_queries(ConcurrentStableList((extra, extra)))
            assert len(cross_shard_query_records()) == len(CROSS_SHARD_QUERY_RECORDS) + 1
        finally:
            reset_shard_tables()
            reset_cross_shard_queries()

    async def test_invalid_fields_atomic(self) -> None:
        """逐项非法字段整批拒绝；合法同批项不留下半成品。"""
        _register_query_shard("tmp_q_shard")
        cases: ConcurrentStableList[tuple[CrossShardQueryRecord, str]] = ConcurrentStableList(
            (
                (_decl("Bad-Name"), "逻辑表名非法"),
                (_decl(cast("str", 123)), "逻辑表名非法"),
                (_decl("tmp_q_shard", log_type="Bad-Type"), "日志类型非法"),
                (_decl("no_such_table"), "未在分片注册表启用"),
                (_decl("ai_chat_log"), "未在分片注册表启用"),
                (_decl("tmp_q_shard", tenant_policy="bad"), "租户策略非法"),
                (_decl("tmp_q_shard", time_field="created_at"), "时间字段非法"),
                (_decl("tmp_q_shard", sortable_fields=ConcurrentStableList(("id",))), "冻结列表"),
                (_decl("tmp_q_shard", sortable_fields=ConcurrentStableFrozenList()), "不得为空"),
                (_decl("tmp_q_shard", sortable_fields=ConcurrentStableFrozenList(("id", "Bad"))), "排序字段非法"),
                (
                    _decl("tmp_q_shard", sortable_fields=ConcurrentStableFrozenList(("id", cast("Any", 1)))),
                    "排序字段非法",
                ),
                (_decl("tmp_q_shard", sortable_fields=ConcurrentStableFrozenList(("id", "id"))), "排序字段重复"),
                (_decl("tmp_q_shard", sortable_fields=ConcurrentStableFrozenList(("occurred_at",))), "必须包含 id"),
                (_decl("tmp_q_shard", default_sort_by="status"), "默认排序字段不在白名单"),
                (_decl("tmp_q_shard", default_sort_by=cast("str", 1)), "默认排序字段不在白名单"),
                (_decl("tmp_q_shard", default_sort_order="up"), "默认排序方向非法"),
                (_decl("tmp_q_shard", ledger_scope="recent"), "台账范围非法"),
            )
        )
        try:
            for bad, match in cases:
                with pytest.raises(ConfigError, match=match):
                    register_cross_shard_queries(ConcurrentStableList((bad,)))

            valid = _decl("tmp_q_shard", log_type="open")
            with pytest.raises(ConfigError, match="默认排序方向非法"):
                register_cross_shard_queries(
                    ConcurrentStableList((valid, _decl("tmp_q_shard", default_sort_order="up")))
                )
            assert get_cross_shard_query_record("tmp_q_shard") is None
        finally:
            reset_shard_tables()
            reset_cross_shard_queries()


class TestShardKeyGuard(UnitCase):
    """`require_shard_key` 注册表级守卫。"""

    async def test_unregistered_table_passthrough(self) -> None:
        """未登记普通表返回 None（不加约束，任意键形态均不拒绝）。"""
        assert require_shard_key("no_such_table", None) is None
        assert require_shard_key("no_such_table", "bad") is None
        assert shard_key_rejection_reason("no_such_table", None) is None

    async def test_planned_table_rejected(self) -> None:
        """planned 表（ai_chat_log）无论键是否合法均拒绝。"""
        with pytest.raises(ParamError):
            require_shard_key("ai_chat_log", "202611")
        assert shard_key_rejection_reason("ai_chat_log", "202611") == SHARD_QUERY_REASON_TABLE_NOT_ENABLED

    async def test_enabled_table_requires_key(self) -> None:
        """已启用表缺键 / 非法键 / 非法类型拒绝；合法 str / datetime 归一月份键。"""
        with pytest.raises(ParamError):
            require_shard_key("sys_operation_log", None)
        assert shard_key_rejection_reason("sys_operation_log", None) == SHARD_QUERY_REASON_MISSING_SHARD_KEY

        assert require_shard_key("sys_operation_log", "202611") == "202611"
        assert shard_key_rejection_reason("sys_operation_log", "202611") is None
        assert require_shard_key("sys_operation_log", datetime(2026, 11, 15, 8, 30)) == "202611"
        assert require_shard_key("sys_operation_log", datetime(2026, 11, 30, 23, 30, tzinfo=UTC)) == "202611"
        assert require_shard_key("sys_operation_log", datetime(2026, 12, 1, 0, 30, tzinfo=UTC)) == "202612"

        for bad in ("20261", "2026-11", "202613", "abcd12"):
            with pytest.raises(ParamError):
                require_shard_key("sys_operation_log", bad)
            assert shard_key_rejection_reason("sys_operation_log", bad) == SHARD_QUERY_REASON_INVALID_SHARD_KEY
        with pytest.raises(ParamError):
            require_shard_key("sys_operation_log", cast("Any", 202611))
        assert shard_key_rejection_reason("sys_operation_log", cast("Any", 202611)) == (
            SHARD_QUERY_REASON_INVALID_SHARD_KEY
        )


class TestSpecValidation(UnitCase):
    """`validate_shard_query_spec` 校验矩阵与 `shard_query_spec_rejection_reason`。"""

    def assert_rejected(self, spec: ShardQuerySpec, reason: str) -> None:
        """断言规格被拒且原因一致。"""
        assert shard_query_spec_rejection_reason(spec) == reason
        with pytest.raises(ParamError):
            validate_shard_query_spec(spec)

    async def test_valid_specs(self) -> None:
        """四类日志合法规格（范围 / 分片键 / 默认与显式排序 / 租户策略）。"""
        operation = validate_shard_query_spec(_spec())
        assert operation.logical_table == "sys_operation_log"
        login = validate_shard_query_spec(_spec("sys_login_log"))
        assert login.logical_table == "sys_login_log"
        audit = validate_shard_query_spec(_spec("sys_data_audit_log", sort_by="occurred_at", sort_order="asc"))
        assert audit.logical_table == "sys_data_audit_log"
        open_spec = validate_shard_query_spec(_spec("sys_open_log", tenant_id=7, sort_by="cost_time", sort_order="asc"))
        assert open_spec.logical_table == "sys_open_log"

        key_only = validate_shard_query_spec(
            _spec("sys_open_log", occurred_from=None, occurred_to=None, shard_key="202611", tenant_id=7)
        )
        assert key_only.logical_table == "sys_open_log"
        datetime_key = validate_shard_query_spec(
            _spec(
                "sys_open_log",
                occurred_from=None,
                occurred_to=None,
                shard_key=datetime(2026, 11, 5),
                tenant_id=7,
            )
        )
        assert datetime_key.logical_table == "sys_open_log"
        default_empty = validate_shard_query_spec(_spec("sys_open_log", tenant_id=7, sort_by=""))
        assert default_empty.logical_table == "sys_open_log"
        platform_with_tenant = validate_shard_query_spec(_spec("sys_operation_log", tenant_id=9))
        assert platform_with_tenant.logical_table == "sys_operation_log"

    async def test_table_rejections(self) -> None:
        """未登记 / 空 / planned / 非法类型逻辑表均 table_not_enabled。"""
        self.assert_rejected(_spec(cast("str", 123)), SHARD_QUERY_REASON_TABLE_NOT_ENABLED)
        self.assert_rejected(_spec(""), SHARD_QUERY_REASON_TABLE_NOT_ENABLED)
        self.assert_rejected(_spec("no_such_table"), SHARD_QUERY_REASON_TABLE_NOT_ENABLED)
        self.assert_rejected(_spec("ai_chat_log"), SHARD_QUERY_REASON_TABLE_NOT_ENABLED)

    async def test_missing_and_invalid_shard_key(self) -> None:
        """既无键也无范围 → missing_shard_key；键非法 → invalid_shard_key。"""
        self.assert_rejected(
            _spec(occurred_from=None, occurred_to=None, shard_key=None), SHARD_QUERY_REASON_MISSING_SHARD_KEY
        )
        self.assert_rejected(_spec(shard_key="202613"), SHARD_QUERY_REASON_INVALID_SHARD_KEY)
        self.assert_rejected(_spec(shard_key=cast("str", 202611)), SHARD_QUERY_REASON_INVALID_SHARD_KEY)

    async def test_invalid_range(self) -> None:
        """范围只给一端 / 类型非法 / 倒置 / 时区混用 → invalid_range。"""
        self.assert_rejected(
            _spec(occurred_from=_RANGE_FROM, occurred_to=None, shard_key="202611"),
            SHARD_QUERY_REASON_INVALID_RANGE,
        )
        self.assert_rejected(
            _spec(occurred_from=None, occurred_to=_RANGE_TO, shard_key="202611"),
            SHARD_QUERY_REASON_INVALID_RANGE,
        )
        self.assert_rejected(
            _spec(occurred_from=cast("Any", "2026-11-01")),
            SHARD_QUERY_REASON_INVALID_RANGE,
        )
        self.assert_rejected(
            _spec(occurred_from=_RANGE_TO, occurred_to=_RANGE_FROM, shard_key="202611"),
            SHARD_QUERY_REASON_INVALID_RANGE,
        )
        self.assert_rejected(
            _spec(
                occurred_from=datetime(2026, 11, 1),
                occurred_to=datetime(2026, 11, 2, tzinfo=UTC),
                shard_key="202611",
            ),
            SHARD_QUERY_REASON_INVALID_RANGE,
        )

    async def test_unknown_declaration(self) -> None:
        """分片已启用但未登记跨分片声明 → unknown_declaration。"""
        _register_query_shard("tmp_q_no_decl")
        try:
            self.assert_rejected(
                _spec("tmp_q_no_decl", occurred_from=_RANGE_FROM, occurred_to=_RANGE_TO),
                SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
            )
        finally:
            reset_shard_tables()
            reset_cross_shard_queries()

    async def test_invalid_sort(self) -> None:
        """排序字段不在白名单 / 类型非法 / 方向非法 → invalid_sort。"""
        self.assert_rejected(_spec(sort_by="module"), SHARD_QUERY_REASON_INVALID_SORT)
        self.assert_rejected(_spec(sort_by=cast("str", 1)), SHARD_QUERY_REASON_INVALID_SORT)
        self.assert_rejected(_spec(sort_order="up"), SHARD_QUERY_REASON_INVALID_SORT)
        self.assert_rejected(_spec(sort_order=cast("str", 1)), SHARD_QUERY_REASON_INVALID_SORT)
        self.assert_rejected(_spec("sys_open_log", tenant_id=7, sort_by="hack"), SHARD_QUERY_REASON_INVALID_SORT)

    async def test_invalid_tenant(self) -> None:
        """required 策略缺租户 / 非法租户 / bool / 非 int / 非正数 → invalid_tenant。"""
        self.assert_rejected(_spec("sys_open_log", tenant_id=None), SHARD_QUERY_REASON_INVALID_TENANT)
        self.assert_rejected(_spec("sys_open_log", tenant_id=0), SHARD_QUERY_REASON_INVALID_TENANT)
        self.assert_rejected(_spec("sys_open_log", tenant_id=-1), SHARD_QUERY_REASON_INVALID_TENANT)
        self.assert_rejected(_spec("sys_open_log", tenant_id=cast("Any", True)), SHARD_QUERY_REASON_INVALID_TENANT)
        self.assert_rejected(_spec("sys_open_log", tenant_id=cast("Any", "7")), SHARD_QUERY_REASON_INVALID_TENANT)
        self.assert_rejected(_spec("sys_operation_log", tenant_id=0), SHARD_QUERY_REASON_INVALID_TENANT)

    async def test_invalid_pagination(self) -> None:
        """页码 / 每页条数非正整数或 bool → invalid_pagination。"""
        self.assert_rejected(_spec(page=0), SHARD_QUERY_REASON_INVALID_PAGINATION)
        self.assert_rejected(_spec(page=cast("int", True)), SHARD_QUERY_REASON_INVALID_PAGINATION)
        self.assert_rejected(_spec(page=cast("int", "1")), SHARD_QUERY_REASON_INVALID_PAGINATION)
        self.assert_rejected(_spec(size=0), SHARD_QUERY_REASON_INVALID_PAGINATION)
        self.assert_rejected(_spec(size=cast("int", False)), SHARD_QUERY_REASON_INVALID_PAGINATION)
        self.assert_rejected(_spec(size=cast("int", "20")), SHARD_QUERY_REASON_INVALID_PAGINATION)
