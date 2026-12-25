"""分片注册表、模板渲染与同源一致性（Kiwi 3642；任务 13/02_01）。

为什么钉住：
- 注册表是分片规则单一来源：四类审计日志 `enabled`、`ai_chat_log` 仅 `planned` 登记位（不建表 / 模型）；
- 模板与月份同源：审计域 `shard_table_name` 必须与注册表渲染逐字一致，否则分片表与查询定位漂移；
- 注册校验与冲突必须失败关闭且原子（不留下半成品登记）。
"""

from __future__ import annotations

import importlib
import pkgutil
from types import SimpleNamespace
from typing import cast

import pytest

from bms_core.audit.shards import (
    LOG_TYPE_DATA_AUDIT,
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPEN,
    LOG_TYPE_OPERATION,
    LOGIC_TABLES,
    shard_table_name,
)
from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import ConfigError, ParamError
from bms_core.services.table_registry import TABLE_OWNERSHIP
from bms_core.sharding.registry import (
    SHARD_KEY_TYPE_TIME,
    SHARD_STATUS_ENABLED,
    SHARD_STATUS_PLANNED,
    SHARD_TABLE_RECORDS,
    SHARD_TABLE_TEMPLATE,
    ShardTableRecord,
    get_shard_record,
    physical_table_name,
    register_shard_tables,
    render_physical_table,
    require_shard_record,
    reset_shard_tables,
    shard_table_records,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3642)

_FOUR_LOGICAL: ConcurrentStableSet[str] = ConcurrentStableSet(
    ("sys_operation_log", "sys_login_log", "sys_data_audit_log", "sys_open_log")
)


def _valid(
    logical_table: str = "tmp_shard_extra",
    *,
    owner: str = "ops",
    domain: str = "ops",
    key_type: str = "time",
    table_template: str = "{logical_table}_{yyyyMM}",
    status: str = "enabled",
    note: str = "",
) -> ShardTableRecord:
    """构造一条合法登记记录（默认用于新增登记用例）。

    Args:
        logical_table: 逻辑表名。
        owner: 归属服务。
        domain: 归属业务域。
        key_type: 分片键类型。
        table_template: 物理表名模板。
        status: 状态。
        note: 备注。

    Returns:
        ShardTableRecord: 登记记录。
    """
    return ShardTableRecord(
        logical_table=logical_table,
        owner=owner,
        domain=domain,
        key_type=key_type,
        table_template=table_template,
        status=status,
        note=note,
    )


class TestBaseRecords(UnitCase):
    """基座五项登记、字段与只读视图。"""

    async def test_base_records_shape(self) -> None:
        """四类审计日志 enabled + ai_chat_log planned；字段与模板为约定值。"""
        tuples = ConcurrentStableList(
            (r.logical_table, r.owner, r.domain, r.status, r.key_type, r.table_template) for r in SHARD_TABLE_RECORDS
        )
        assert tuples == ConcurrentStableList(
            (
                ("sys_operation_log", "platform", "log", "enabled", "time", "{logical_table}_{yyyyMM}"),
                ("sys_login_log", "platform", "log", "enabled", "time", "{logical_table}_{yyyyMM}"),
                ("sys_data_audit_log", "platform", "audit", "enabled", "time", "{logical_table}_{yyyyMM}"),
                ("sys_open_log", "platform", "log", "enabled", "time", "{logical_table}_{yyyyMM}"),
                ("ai_chat_log", "ai", "ai", "planned", "time", "{logical_table}_{yyyyMM}"),
            )
        )
        assert SHARD_KEY_TYPE_TIME == "time"
        assert SHARD_STATUS_ENABLED == "enabled"
        assert SHARD_STATUS_PLANNED == "planned"
        assert SHARD_TABLE_TEMPLATE == "{logical_table}_{yyyyMM}"

    async def test_lookup_and_view(self) -> None:
        """按逻辑表取记录；未登记返回 None；初始视图与基座一致。"""
        record = get_shard_record("sys_operation_log")
        assert record is not None
        assert record.status == SHARD_STATUS_ENABLED
        assert get_shard_record("no_such_table") is None
        assert shard_table_records() == ConcurrentStableList(SHARD_TABLE_RECORDS)
        with pytest.raises(ParamError, match="未登记的分片表"):
            require_shard_record("no_such_table")

    async def test_from_row(self) -> None:
        """同构对象构造记录（全字段与缺省可选字段两路）。"""
        full = ShardTableRecord.from_row(
            SimpleNamespace(
                logical_table="tmp_from_row",
                owner="ops",
                domain="ops",
                key_type="time",
                table_template="{logical_table}_{yyyyMM}",
                status="planned",
                note="n",
            )
        )
        assert full == ShardTableRecord(
            logical_table="tmp_from_row",
            owner="ops",
            domain="ops",
            status="planned",
            note="n",
        )
        minimal = ShardTableRecord.from_row(SimpleNamespace(logical_table="tmp_from_row2", owner="ops", domain="ops"))
        assert minimal.key_type == SHARD_KEY_TYPE_TIME
        assert minimal.table_template == SHARD_TABLE_TEMPLATE
        assert minimal.status == SHARD_STATUS_ENABLED
        assert minimal.note == ""


class TestRegistration(UnitCase):
    """装载期注册：幂等、视图插入序、冲突与非法字段原子拒绝。"""

    async def test_register_idempotent_and_view_order(self) -> None:
        """新增登记出现在视图末尾；同内容重复幂等；重置只清装载期注册。"""
        reset_shard_tables()
        extra = _valid("tmp_extra")
        try:
            register_shard_tables(ConcurrentStableList((extra, extra)))
            assert get_shard_record("tmp_extra") == extra
            records = shard_table_records()
            assert records[-1] == extra
            assert len(records) == len(SHARD_TABLE_RECORDS) + 1

            register_shard_tables(ConcurrentStableList((extra,)))
            reset_shard_tables()
            assert get_shard_record("tmp_extra") is None
            assert shard_table_records() == ConcurrentStableList(SHARD_TABLE_RECORDS)
        finally:
            reset_shard_tables()

    async def test_conflicts_rejected_atomically(self) -> None:
        """与基座冲突、与已注册冲突、同批冲突均拒绝；先批条目不被写入。"""
        reset_shard_tables()
        registered = _valid("tmp_registered")
        try:
            register_shard_tables(ConcurrentStableList((registered,)))
            valid = _valid("tmp_pending")
            with pytest.raises(ConfigError, match="登记冲突"):
                register_shard_tables(
                    ConcurrentStableList(
                        (
                            valid,
                            _valid("sys_operation_log", owner="platform", domain="log", note="conflict"),
                        )
                    )
                )
            assert get_shard_record("tmp_pending") is None

            with pytest.raises(ConfigError, match="登记冲突"):
                register_shard_tables(
                    ConcurrentStableList(
                        (
                            valid,
                            _valid("tmp_pending", note="different"),
                        )
                    )
                )
            assert get_shard_record("tmp_pending") is None

            with pytest.raises(ConfigError, match="登记冲突"):
                register_shard_tables(ConcurrentStableList((_valid("tmp_registered", note="changed"),)))
        finally:
            reset_shard_tables()

    async def test_invalid_records_rejected_atomically(self) -> None:
        """字段 / 模板逐项非法即拒；同批合法项不留下半成品登记。"""
        reset_shard_tables()
        cases: ConcurrentStableList[tuple[ShardTableRecord, str]] = ConcurrentStableList(
            (
                (ShardTableRecord(logical_table="Bad-Name", owner="o", domain="d"), "逻辑表名非法"),
                (
                    ShardTableRecord(logical_table=cast("str", 123), owner="o", domain="d"),
                    "逻辑表名非法",
                ),
                (ShardTableRecord(logical_table="tmp_owner_empty", owner=" ", domain="d"), "归属服务不得为空"),
                (
                    ShardTableRecord(logical_table="tmp_owner_type", owner=cast("str", None), domain="d"),
                    "归属服务不得为空",
                ),
                (ShardTableRecord(logical_table="tmp_domain_empty", owner="o", domain=""), "归属业务域不得为空"),
                (
                    ShardTableRecord(logical_table="tmp_domain_type", owner="o", domain=cast("str", 1)),
                    "归属业务域不得为空",
                ),
                (
                    ShardTableRecord(logical_table="tmp_key_type", owner="o", domain="d", key_type="tenant"),
                    "分片键类型非法",
                ),
                (
                    ShardTableRecord(logical_table="tmp_status", owner="o", domain="d", status="disabled"),
                    "分片表状态非法",
                ),
                (
                    ShardTableRecord(logical_table="tmp_tpl_empty", owner="o", domain="d", table_template=""),
                    "物理表模板不得为空",
                ),
                (
                    ShardTableRecord(
                        logical_table="tmp_tpl_type", owner="o", domain="d", table_template=cast("str", None)
                    ),
                    "物理表模板不得为空",
                ),
                (
                    ShardTableRecord(logical_table="tmp_tpl_braces", owner="o", domain="d", table_template="{"),
                    "物理表模板语法非法",
                ),
                (
                    ShardTableRecord(
                        logical_table="tmp_tpl_unknown", owner="o", domain="d", table_template="{foo}_{yyyyMM}"
                    ),
                    "未登记占位符",
                ),
                (
                    ShardTableRecord(logical_table="tmp_tpl_fmt", owner="o", domain="d", table_template="{yyyyMM:>6}"),
                    "不支持格式说明",
                ),
                (
                    ShardTableRecord(logical_table="tmp_tpl_conv", owner="o", domain="d", table_template="{yyyyMM!r}"),
                    "不支持格式说明",
                ),
                (
                    ShardTableRecord(
                        logical_table="tmp_tpl_nomonth", owner="o", domain="d", table_template="x_{logical_table}"
                    ),
                    "必须包含",
                ),
            )
        )
        try:
            for bad, match in cases:
                with pytest.raises(ConfigError, match=match):
                    register_shard_tables(ConcurrentStableList((bad,)))

            valid = _valid("tmp_atomic_ok")
            with pytest.raises(ConfigError):
                register_shard_tables(
                    ConcurrentStableList(
                        (valid, ShardTableRecord(logical_table="tmp_bad_status", owner="o", domain="d", status="bad"))
                    )
                )
            assert get_shard_record("tmp_atomic_ok") is None
        finally:
            reset_shard_tables()


class TestTemplateRendering(UnitCase):
    """模板渲染：合法模板、尾部字面量、非法月份 / 非字符串 / 非法渲染结果。"""

    async def test_render_valid_and_trailing_literal(self) -> None:
        """基座模板与含尾部字面量的模板均可注册；渲染结果符合物理表名。"""
        reset_shard_tables()
        trailing = _valid("tmp_trailing", table_template="{logical_table}_{yyyyMM}_x")
        try:
            register_shard_tables(ConcurrentStableList((trailing,)))
            assert render_physical_table(trailing, "202612") == "tmp_trailing_202612_x"
            assert physical_table_name("sys_login_log", "202611") == "sys_login_log_202611"
            assert shard_table_name(LOG_TYPE_OPERATION, "202611") == "sys_operation_log_202611"
            assert shard_table_name(LOG_TYPE_LOGIN, "202611") == "sys_login_log_202611"
            assert shard_table_name(LOG_TYPE_DATA_AUDIT, "202611") == "sys_data_audit_log_202611"
            assert shard_table_name(LOG_TYPE_OPEN, "202611") == "sys_open_log_202611"
        finally:
            reset_shard_tables()

    async def test_render_rejections(self) -> None:
        """非法月份 / 非字符串月份 / 渲染结果非标识符均抛 ParamError；未知逻辑表拒。"""
        record = require_shard_record("sys_operation_log")
        with pytest.raises(ParamError, match="月份键非法"):
            render_physical_table(record, "2026-12")
        with pytest.raises(ParamError, match="yyyyMM 字符串"):
            render_physical_table(record, cast("str", 202612))
        with pytest.raises(ParamError, match="未登记的分片表"):
            physical_table_name("no_such_table", "202611")
        with pytest.raises(KeyError):
            shard_table_name("unknown", "202611")

        reset_shard_tables()
        bad_render = _valid("tmp_bad_render", table_template="1_{yyyyMM}")
        try:
            register_shard_tables(ConcurrentStableList((bad_render,)))
            with pytest.raises(ParamError, match="分片物理表名非法"):
                render_physical_table(bad_render, "202611")
        finally:
            reset_shard_tables()


class TestConsistency(UnitCase):
    """注册表与表归属登记 / 审计映射 / 模型清单一致性。"""

    async def test_owner_domain_matches_table_registry(self) -> None:
        """五项登记的 owner / domain 与 table_registry 一致（不比较状态：语义不同）。"""
        for record in shard_table_records():
            matches = tuple(item for item in TABLE_OWNERSHIP if item.table_name == record.logical_table)
            assert len(matches) == 1, f"表归属登记缺失 / 重复：{record.logical_table}"
            ownership = matches[0]
            assert ownership.owner == record.owner
            assert ownership.domain == record.domain

    async def test_audit_logic_tables_and_ai_chat_log(self) -> None:
        """四类审计日志 enabled 并与 LOGIC_TABLES 同源；ai_chat_log 仅 planned 且无模型。"""
        assert set(LOGIC_TABLES.values()) == set(_FOUR_LOGICAL)
        for log_type, logical in LOGIC_TABLES.items():
            record = get_shard_record(logical)
            assert record is not None, f"审计逻辑表未登记分片：{log_type} / {logical}"
            assert record.status == SHARD_STATUS_ENABLED
            assert record.table_template == SHARD_TABLE_TEMPLATE
            assert shard_table_name(log_type, "202612") == f"{logical}_202612"

        ai_record = get_shard_record("ai_chat_log")
        assert ai_record is not None
        assert ai_record.status == SHARD_STATUS_PLANNED
        assert "ai_chat_log" not in set(LOGIC_TABLES.values())

        import bms_core.models.identity as identity_pkg
        import bms_core.models.platform as platform_pkg
        import bms_core.models.tenant as tenant_pkg
        from bms_core.models.base import Base

        for package in (identity_pkg, platform_pkg, tenant_pkg):
            for info in pkgutil.iter_modules(package.__path__, prefix=f"{package.__name__}."):
                importlib.import_module(info.name)
        table_names = ConcurrentStableSet(str(name) for name in Base.metadata.tables)
        bms_core_ai_tables = ConcurrentStableSet(
            str(getattr(mapper.class_, "__tablename__", ""))
            for mapper in Base.registry.mappers
            if mapper.class_.__module__.startswith("bms_core.")
        )
        assert "ai_chat_log" not in bms_core_ai_tables, "基座不应声明 ai_chat_log 模型（预留登记位属阶段十九）"
        assert "sys_audit_shard" in table_names
