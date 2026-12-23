"""审计分片结构再导出（Kiwi 3234）：十六项与基座同源。

`log` 域与 `audit` 域共用一份分片结构（06_02 上移到 `bms_core.audit.shards`），本模块只做再导出，
保证 06_01 的调用面与测试导入不变。再导出最容易「悄悄漂移」——故断言的是**同一对象**而不是同名符号。
"""

from __future__ import annotations

import pytest

from bms_core.audit import shards as base_shards
from bms_platform.domains.log import schema as domain_schema
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3234)

_REEXPORTED = (
    "LOGIC_TABLES",
    "LOG_TYPE_DATA_AUDIT",
    "LOG_TYPE_LOGIN",
    "LOG_TYPE_OPEN",
    "LOG_TYPE_OPERATION",
    "LOGIN_RECORD_FIELDS",
    "OPEN_RECORD_FIELDS",
    "OPERATION_RECORD_FIELDS",
    "DATA_AUDIT_RECORD_FIELDS",
    "build_shard_table",
    "canonical_record",
    "month_key",
    "month_shift",
    "parse_month",
    "shard_of_id",
    "shard_table_name",
)


class TestLogSchemaReexport(PlatformUnitCase):
    """再导出面与基座逐项同一。"""

    async def test_all_lists_every_reexport(self) -> None:
        """`__all__` 恰为十六项（不遗漏、不夹带）。"""
        assert sorted(domain_schema.__all__) == sorted(_REEXPORTED)

    async def test_symbols_are_the_same_objects(self) -> None:
        """十六项与 `bms_core.audit.shards` 是同一对象（不是同名的第二份实现）。"""
        for name in _REEXPORTED:
            assert getattr(domain_schema, name) is getattr(base_shards, name), name

    async def test_log_types_cover_four_kinds(self) -> None:
        """四类日志与逻辑表一一对应（操作 / 登录 / 字段级变更 / 开放接口调用）。"""
        assert set(domain_schema.LOGIC_TABLES) == {
            domain_schema.LOG_TYPE_OPERATION,
            domain_schema.LOG_TYPE_LOGIN,
            domain_schema.LOG_TYPE_DATA_AUDIT,
            domain_schema.LOG_TYPE_OPEN,
        }
        assert domain_schema.LOGIC_TABLES[domain_schema.LOG_TYPE_OPERATION] == "sys_operation_log"
        assert domain_schema.LOGIC_TABLES[domain_schema.LOG_TYPE_OPEN] == "sys_open_log"

    async def test_shard_table_name_shape(self) -> None:
        """分片物理表名 = 逻辑表名 + `_yyyyMM`。"""
        name = domain_schema.shard_table_name(domain_schema.LOG_TYPE_LOGIN, "202601")

        assert name == "sys_login_log_202601"
