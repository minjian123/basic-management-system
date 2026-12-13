"""SQLite 方言（16-4 首批）：布尔 `1/0`、38 位补零 ID、`IS` 空值安全比较。"""

from __future__ import annotations

from typing import ClassVar

from bms_core.seed.render.dialects.base import BaseDialect
from bms_core.seed.render.literal import json_text, quote_string, sqlite_id_text

__all__ = ["SqliteDialect"]


class SqliteDialect(BaseDialect):
    """SQLite 脚本方言。"""

    name: ClassVar[str] = "sqlite"

    def bool_literal(self, value: bool) -> str:
        """布尔字面量（`1` / `0`）。

        Args:
            value: 布尔值。

        Returns:
            str: 整数写法。
        """
        return "1" if value else "0"

    def json_literal(self, value: object) -> str:
        """JSON 字面量（文本列）。

        Args:
            value: JSON 结构。

        Returns:
            str: 单引号 JSON 文本。
        """
        return quote_string(json_text(value))

    def id_literal(self, value: int) -> str:
        """雪花 ID 字面量（38 位补零文本，与 `SnowflakeId` 的 SQLite 形态一致）。

        Args:
            value: 雪花 ID。

        Returns:
            str: 单引号 38 位文本。
        """
        return quote_string(sqlite_id_text(value))

    def now_expr(self) -> str:
        """当前 UTC 时间。

        Returns:
            str: `datetime('now')`。
        """
        return "datetime('now')"

    def null_equal(self, column: str, literal: str) -> str:
        """空值安全相等（SQLite 的 `IS` 对 NULL 安全）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。
        """
        return f"{column} IS {literal}"

    def null_differs(self, column: str, literal: str) -> str:
        """空值安全不相等（SQLite 的 `IS NOT` 对 NULL 安全）。

        Args:
            column: 已引用列名。
            literal: 已渲染字面量。

        Returns:
            str: 条件片段。
        """
        return f"{column} IS NOT {literal}"
