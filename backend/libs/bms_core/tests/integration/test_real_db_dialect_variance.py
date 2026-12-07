"""三库真库方言差异套（第一批：分页 / 主键映射 / 大小写；第二批：日期 / 字符串 / 布尔）。

与基础套（`test_real_db_dialect.py`，6 例：种子租户 / 表归属 / 服务目录 / 升序分页 / 归档库 /
回滚不留痕）分文件：基础套守「真连真读写能跑通」，本套守「三库已知差异到底落在哪一侧」。
`《测试规范》§7` 列出的六项方言差异重点按两批落满：第一批分页 / 主键映射 / 大小写（只读），
第二批日期 / 字符串 / 布尔（租户库 `sys_config` 上事务内写探针、读回后回滚，库内不留痕）。

口径：
- **第一批只读**（初始化播种行 + 纯参数求值）；**第二批只写自己的探针行且在事务内回滚**
  （`add → flush → 读回 → rollback`），不提交、不删他人行、不建表；
- **期望表驱动**：同一套用例函数，差异只由每个方言类声明的期望值表达（大写写法命中数 /
  微秒是否保留 / 空串是否落 NULL / 尾部空格是否判等），断言内不判方言——与基础套
  「差异归方言实现」口径一致，新增维度只加声明行；
- 连接串缺失或注入方言与本档不符即跳过（`real_db.ensure_dialect`），不在别档库上「假绿」。
"""

from __future__ import annotations

import pytest

from bms_core.testing.case import FlowCase
from tests_support import real_db

pytestmark = [pytest.mark.kiwi_id(3513), pytest.mark.integration]


class _DialectVarianceCases(FlowCase):
    """三库方言差异公共用例（三档共用同一套断言，差异归期望表）。"""

    dialect = ""
    """本档期望的方言（SQLAlchemy 后端名；与注入连接串不符即跳过）。"""

    uppercase_code_hits = 0
    """大写写法查小写种子编码的期望命中数（本档方言的比较语义）。"""

    trailing_space_hits = 0
    """`'probe'` 与 `'probe  '` 判等时的期望命中数（PAD SPACE 排序规则下为 1）。"""

    datetime_keeps_microseconds = False
    """审计时间是否保留微秒（默认 DATETIME 无小数秒的方言为 False）。"""

    empty_string_stored_as_null = False
    """空串是否落为 NULL（Oracle 兼容口径为 True）。"""

    async def setup_layer(self) -> None:
        """真库档前置：连接串缺失或方言不符即跳过（并行档只连 PostgreSQL）。"""
        await super().setup_layer()
        real_db.ensure_dialect(self.dialect)

    async def test_pagination_page_edges(self) -> None:
        """分页边界：首页恰取满一页、末页取残余行数。"""
        await real_db.assert_pagination_page_edges()

    async def test_pagination_out_of_range_is_empty(self) -> None:
        """`offset` 越过总行数时返回空页（不报错、不回落到首页）。"""
        await real_db.assert_pagination_out_of_range_is_empty()

    async def test_pagination_pages_join_in_stable_order(self) -> None:
        """两页首尾相接不重不漏，并列值按主键稳定序。"""
        await real_db.assert_pagination_pages_join_in_stable_order()

    async def test_primary_key_reads_as_integer(self) -> None:
        """种子主键经方言读回为整数（雪花宽列 `DECIMAL(38,0)` 统一转 `int`）。"""
        await real_db.assert_primary_key_reads_as_integer()

    async def test_big_integer_precision_roundtrip(self) -> None:
        """`DECIMAL(38,0)` 的 2^125 参数化往返不丢精度、不退化字符串。"""
        await real_db.assert_big_integer_precision_roundtrip()

    async def test_code_lookup_case_semantics(self) -> None:
        """大小写比较语义：大写写法查小写编码的命中数按本档期望值。"""
        await real_db.assert_code_lookup_case_semantics(self.uppercase_code_hits)

    async def test_identifiers_reflect_lowercase(self) -> None:
        """标识符小写：表名与列名经方言反射为小写。"""
        await real_db.assert_identifiers_reflect_lowercase()

    async def test_datetime_readback_in_utc(self) -> None:
        """日期：审计时间读回 naive UTC，微秒按本档期望（保留 / 截断）。"""
        await real_db.assert_datetime_readback_in_utc(keeps_microseconds=self.datetime_keeps_microseconds)

    async def test_datetime_window_filter(self) -> None:
        """日期：参数化时间窗绑定 datetime 上下界，命中自己造的行。"""
        await real_db.assert_datetime_window_filter()

    async def test_string_char_length_semantics(self) -> None:
        """字符串：`VARCHAR(255)` 按字符计长（255 字符含 4 字节 emoji）。"""
        await real_db.assert_string_char_length_semantics()

    async def test_string_space_and_empty(self) -> None:
        """字符串：尾部空格比较语义与空串 / NULL 区分，按本档期望值。"""
        await real_db.assert_string_space_and_empty(
            trailing_space_hits=self.trailing_space_hits,
            empty_stored_as_null=self.empty_string_stored_as_null,
        )

    async def test_boolean_roundtrip_and_literal(self) -> None:
        """布尔：列往返读回 `bool`、字面量读回 `True`、真值转整数为 `1`。"""
        await real_db.assert_boolean_roundtrip_and_literal()


class TestMysqlRealDbVariance(_DialectVarianceCases):
    """MySQL 真库差异档（`-k mysql`）：不区分大小写、PAD SPACE 忽略尾部空格；DATETIME 无小数秒。"""

    dialect = "mysql"
    uppercase_code_hits = 1
    trailing_space_hits = 1


class TestPostgresRealDbVariance(_DialectVarianceCases):
    """PostgreSQL 真库差异档（`-k postgres`）：区分大小写、比较不忽略尾部空格；`TIMESTAMP` 保留微秒。"""

    dialect = "postgresql"
    uppercase_code_hits = 0
    datetime_keeps_microseconds = True


class TestDm8RealDbVariance(_DialectVarianceCases):
    """达梦 DM8 真库差异档（`-k dm8`）：区分大小写；空格填充比较判等；空串不落 NULL；DATETIME 保留微秒。"""

    dialect = "dm"
    uppercase_code_hits = 0
    trailing_space_hits = 1
    datetime_keeps_microseconds = True
