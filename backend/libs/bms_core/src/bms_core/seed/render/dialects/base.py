"""方言基类（16-4）：语句模板的公共部分，子类只覆写字面量与当前时间写法。

**边界**：本层只产出 SQL 文本，不连库、不读文件；方言差异不得回流到声明或数据文件。
幂等守卫统一走存在性子查询（唯一约束含 `deleted_at`，NULL 互不相等，`ON CONFLICT` 无实际效力）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar, cast

from sqlalchemy.sql.schema import Column

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.roots import BaseFrameworkObject
from bms_core.seed.render.literal import (
    ScriptLiteralError,
    decimal_text,
    is_snowflake_column,
    quote_string,
    timestamp_text,
)

__all__ = ["BaseDialect"]


class BaseDialect(BaseFrameworkObject):
    """脚本方言：标识符引号、字面量、当前时间与三类语句模板。"""

    name: ClassVar[str] = ""
    """方言名（与 `--dialect` 取值一致）。"""

    def quote(self, identifier: str) -> str:
        """引用标识符（双引号，内部双引号双写）。

        Args:
            identifier: 表名 / 列名。

        Returns:
            str: 带引号的标识符。
        """
        return '"' + identifier.replace('"', '""') + '"'

    def text_literal(self, value: str) -> str:
        """渲染字符串字面量。

        Args:
            value: 字符串。

        Returns:
            str: 单引号字面量。
        """
        return quote_string(value)

    def int_literal(self, value: int) -> str:
        """渲染整数字面量。

        Args:
            value: 整数。

        Returns:
            str: 十进制字面量。
        """
        return str(int(value))

    def number_literal(self, value: float | Decimal) -> str:
        """渲染小数 / 整数字面量。

        Args:
            value: 数值。

        Returns:
            str: 十进制字面量。
        """
        return decimal_text(value)

    def bool_literal(self, value: bool) -> str:
        """渲染布尔字面量（子类必须覆写）。

        Args:
            value: 布尔值。

        Returns:
            str: 方言布尔写法。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def json_literal(self, value: object) -> str:
        """渲染 JSON 字面量（子类必须覆写）。

        Args:
            value: JSON 结构。

        Returns:
            str: 方言 JSON 写法。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def id_literal(self, value: int) -> str:
        """渲染雪花 ID 字面量（子类必须覆写：PostgreSQL 数值 / SQLite 补零文本）。

        Args:
            value: 雪花 ID。

        Returns:
            str: 方言 ID 写法。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def timestamp_literal(self, value: datetime | date) -> str:
        """渲染时间字面量（统一 UTC 秒级文本）。

        Args:
            value: 时间 / 日期。

        Returns:
            str: 单引号时间字面量。
        """
        return quote_string(timestamp_text(value))

    def now_expr(self) -> str:
        """当前 UTC 时间表达式（只用于审计列与台账）。

        Returns:
            str: 方言表达式。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def null_equal(self, column: str, literal: str) -> str:
        """构造空值安全相等条件（NULL 与 NULL 视为相等）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def null_differs(self, column: str, literal: str) -> str:
        """构造空值安全「不相等」条件（用于「值确有变化才更新」）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。

        Raises:
            NotImplementedError: 子类未实现。
        """
        raise NotImplementedError

    def literal(self, value: object, column: Column[Any]) -> str:
        """把声明值渲染成目标方言字面量。

        Args:
            value: 声明值（标量 / JSON 结构 / 时间）。
            column: 目标列元数据（决定 ID 与 JSON 写法）。

        Returns:
            str: 字面量片段。

        Raises:
            ScriptLiteralError: 值类型无法渲染。
        """
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return self.bool_literal(value)
        if isinstance(value, int):
            return self.id_literal(value) if is_snowflake_column(column) else self.int_literal(value)
        if isinstance(value, (float, Decimal)):
            return self.number_literal(value)
        if isinstance(value, (datetime, date)):
            return self.timestamp_literal(value)
        if isinstance(value, str):
            return self.text_literal(value)
        if isinstance(value, Mapping):
            return self.json_literal(cast("Mapping[str, object]", value))
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return self.json_literal(cast("Sequence[object]", value))
        raise ScriptLiteralError(f"值无法渲染为脚本字面量：{type(value).__name__}（列 {column.name}）")

    def insert_select_where_not_exists(
        self,
        *,
        table: str,
        columns: ConcurrentStableList[str],
        values: ConcurrentStableList[str],
        guard: str,
    ) -> str:
        """渲染「不存在才插入」语句（`INSERT ... SELECT ... WHERE NOT EXISTS`）。

        Args:
            table: 目标表。
            columns: 列名（顺序与 values 对齐）。
            values: 已渲染字面量 / 子查询。
            guard: 存在性守卫（完整条件表达式）。

        Returns:
            str: 语句文本。
        """
        quoted = ", ".join(self.quote(column) for column in columns)
        rendered = ", ".join(values)
        return f"INSERT INTO {self.quote(table)} ({quoted})\nSELECT {rendered}\nWHERE {guard};"

    def update_by_key(
        self,
        *,
        table: str,
        assignments: ConcurrentStableList[str],
        guard: str,
    ) -> str:
        """渲染「按自然键校正」语句。

        Args:
            table: 目标表。
            assignments: `列 = 字面量` 片段（已渲染）。
            guard: 定位与「确有变化」条件。

        Returns:
            str: 语句文本。
        """
        rendered = ",\n    ".join(assignments)
        return f"UPDATE {self.quote(table)}\nSET {rendered}\nWHERE {guard};"

    def retire_not_in(
        self,
        *,
        table: str,
        column: str,
        literals: ConcurrentStableList[str],
        set_updated_at: bool,
        guard: str,
    ) -> str:
        """渲染「清单外行软删除」语句。

        Args:
            table: 目标表。
            column: 自然键列（单列）。
            literals: 声明内的键字面量。
            set_updated_at: 目标表是否有 `updated_at` 列。
            guard: 追加守卫（内容已应用则跳过）。

        Returns:
            str: 语句文本。
        """
        now = self.now_expr()
        assignments: ConcurrentStableList[str] = ConcurrentStableList([f"{self.quote('deleted_at')} = {now}"])
        if set_updated_at:
            assignments.add(f"{self.quote('updated_at')} = {now}")
        rendered = ",\n    ".join(assignments)
        keys = ", ".join(literals)
        condition = f"{self.quote('deleted_at')} IS NULL\n  AND {self.quote(column)} NOT IN ({keys})\n  AND {guard}"
        return f"UPDATE {self.quote(table)}\nSET {rendered}\nWHERE {condition};"
