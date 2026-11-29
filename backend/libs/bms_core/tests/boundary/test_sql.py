"""SQL 表名与操作提取（Kiwi 2729）：静态校验与运行时守卫的共同入口。

为什么钉住：越界判定完全建立在「这条语句碰了哪些表、是什么操作」上——提取漏表就等于漏检，
提取错表就是误报。口径是**尽力提取、宁漏不误**：注释与标识符引号必须先清掉（否则 `-- from x`
会被当成真实引用），`schema.table` 取末段（方言前缀不是表名），子查询里的关键字（`from` / `join`）
不得被当成表名，同名表只算一次。
"""

from __future__ import annotations

import pytest

from bms_core.boundary.sql import TableRef, analyze, extract_tables, operation_of
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2729)


class TestOperation(UnitCase):
    """语句操作归类。"""

    async def test_read_write_ddl(self) -> None:
        """三类主操作按首词归类（大小写不敏感）。"""
        assert operation_of("SELECT * FROM sys_user") == "read"
        assert operation_of("with x as (select 1) select * from x") == "read"
        assert operation_of("INSERT INTO sys_user (id) VALUES (1)") == "write"
        assert operation_of("update sys_user set name = 'x'") == "write"
        assert operation_of("delete from sys_user") == "write"
        assert operation_of("CREATE TABLE t (id int)") == "ddl"
        assert operation_of("ALTER TABLE t ADD COLUMN c int") == "ddl"

    async def test_unknown_or_masked_statements(self) -> None:
        """无法归类（空语句 / 非 SQL）为 unknown；前导括号与注释被清掉。"""
        assert operation_of("") == "unknown"
        assert operation_of("explain select 1") == "unknown"
        assert operation_of("(-- comment\n select * from sys_user)") == "read"

    async def test_block_comment_prefix_is_ignored(self) -> None:
        """块注释不能影响首词判定（否则读语句会被当成 unknown 而漏检）。"""
        assert operation_of("/* batch */ delete from sys_user") == "write"


class TestExtract(UnitCase):
    """表名提取：多种引用形态、去重与误命中防护。"""

    async def test_from_join_into_update(self) -> None:
        """`from` / `join` / `into` / `update` 四种引用位置都提取（按引用位置分组保序）。"""
        statement = "insert into sys_user select * from sys_role join pur_order on 1=1"
        assert sorted(extract_tables(statement)) == ["pur_order", "sys_role", "sys_user"]

        assert list(extract_tables("update sys_menu set name = 'x'")) == ["sys_menu"]

    async def test_schema_qualified_takes_last_segment(self) -> None:
        """`schema.table` 取末段（方言前缀不是表名）。"""
        assert list(extract_tables("select * from public.sys_user")) == ["sys_user"]

    async def test_comments_and_quotes_are_cleaned(self) -> None:
        """注释内容不算引用，标识符引号被去掉（`` `sys_user` `` 与 `sys_user` 同表）。"""
        statement = "select * from `sys_user` -- from sys_role\n/* join sys_menu */"
        assert list(extract_tables(statement)) == ["sys_user"]

    async def test_duplicates_collapse(self) -> None:
        """同表多次引用只出现一次（保序去重）。"""
        statement = "select * from sys_user u join sys_user v on u.id = v.id"
        assert list(extract_tables(statement)) == ["sys_user"]

    async def test_keyword_lookalikes_are_ignored(self) -> None:
        """子查询 / 关键字误命中（`from select` / `join from`）不产生表名。"""
        assert list(extract_tables("select * from (select 1) t")) == []
        assert list(extract_tables("select * from dual")) == []


class TestAnalyze(UnitCase):
    """按操作归类产出表引用。"""

    async def test_pairs_tables_with_operation(self) -> None:
        """每条引用带同一语句的操作归类。"""
        refs = analyze("update sys_user set name = 'x'")

        assert isinstance(refs[0], TableRef)
        assert refs[0].table == "sys_user"
        assert refs[0].operation == "write"

    async def test_no_tables_yields_empty(self) -> None:
        """识别不到表名时返回空（宁漏不误，不臆造）。"""
        assert len(analyze("select 1")) == 0
