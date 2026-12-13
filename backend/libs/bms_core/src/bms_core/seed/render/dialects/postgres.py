"""PostgreSQL 方言（16-4 首批）：布尔 `TRUE/FALSE`、`json` 转型、空值安全比较。"""

from __future__ import annotations

from typing import ClassVar

from bms_core.seed.render.dialects.base import BaseDialect
from bms_core.seed.render.literal import json_text, quote_string

__all__ = ["PostgresDialect"]


class PostgresDialect(BaseDialect):
    """PostgreSQL 脚本方言。"""

    name: ClassVar[str] = "postgres"

    def bool_literal(self, value: bool) -> str:
        """布尔字面量（`TRUE` / `FALSE`）。

        Args:
            value: 布尔值。

        Returns:
            str: 布尔写法。
        """
        return "TRUE" if value else "FALSE"

    def json_literal(self, value: object) -> str:
        """JSON 字面量（显式转型 `::json`）。

        Args:
            value: JSON 结构。

        Returns:
            str: `'[...]'::json`。
        """
        return f"{quote_string(json_text(value))}::json"

    def id_literal(self, value: int) -> str:
        """雪花 ID 字面量（`DECIMAL(38,0)` 十进制）。

        Args:
            value: 雪花 ID。

        Returns:
            str: 十进制字面量。
        """
        return str(int(value))

    def now_expr(self) -> str:
        """当前 UTC 时间（审计列与台账）。

        Returns:
            str: `(now() AT TIME ZONE 'utc')`。
        """
        return "(now() AT TIME ZONE 'utc')"

    def null_equal(self, column: str, literal: str) -> str:
        """空值安全相等（`IS NOT DISTINCT FROM`）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。
        """
        return f"{column} IS NOT DISTINCT FROM {literal}"

    def null_differs(self, column: str, literal: str) -> str:
        """空值安全不相等（`IS DISTINCT FROM`）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。
        """
        return f"{column} IS DISTINCT FROM {literal}"
