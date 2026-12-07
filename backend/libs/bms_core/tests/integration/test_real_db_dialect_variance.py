"""三库真库方言差异套（第一批：分页 / 主键映射 / 大小写）。

与基础套（`test_real_db_dialect.py`，6 例：种子租户 / 表归属 / 服务目录 / 升序分页 / 归档库 /
回滚不留痕）分文件：基础套守「真连真读写能跑通」，本套守「三库已知差异到底落在哪一侧」。
`《测试规范》§7` 列出的六项方言差异重点里，本批落**分页 / 主键映射 / 大小写**三项，日期 / 字符串 /
布尔留下一批（那三项要先定播种数据口径）。

口径：
- **只读**：只用初始化阶段播种的行（种子租户 / 表归属登记）与一次纯参数求值，不写行、不删行、不建表；
- **期望表驱动**：同一套用例函数，差异只由每个方言类声明的期望值表达（如大写写法查小写编码的命中数），
  断言内不判方言——与基础套「差异归方言实现」口径一致，新增维度只加声明行；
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


class TestMysqlRealDbVariance(_DialectVarianceCases):
    """MySQL 真库差异档（`-k mysql`）：默认排序规则不区分大小写，大写写法命中种子行。"""

    dialect = "mysql"
    uppercase_code_hits = 1


class TestPostgresRealDbVariance(_DialectVarianceCases):
    """PostgreSQL 真库差异档（`-k postgres`）：默认排序规则区分大小写，大写写法不命中。"""

    dialect = "postgresql"
    uppercase_code_hits = 0


class TestDm8RealDbVariance(_DialectVarianceCases):
    """达梦 DM8 真库差异档（`-k dm8`）：默认区分大小写，大写写法不命中（实例参数改过则按实测回写）。"""

    dialect = "dm"
    uppercase_code_hits = 0
