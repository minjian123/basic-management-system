"""字面量与列类型判定（16-4）：把声明里的语义值转成目标方言可接受的片段。

**为什么单独一层**：声明只写语义值（整数、字符串、布尔、时间、JSON），不得出现方言写法；
方言差异（布尔、当前时间、38 位 ID、JSON 转型）只允许出现在本层与 `dialects/`，不渗透到声明。

**口径**：

- 字符串一律单引号转义（`'` → `''`）；不做方言专属的 `E'...'` / 反斜杠转义。
- JSON 列按「插入序对象 / 数组」序列化，与执行器 `StableJson` 的绑定形态一致。
- 38 位 ID 的落库形态由方言决定：PostgreSQL 十进制字面量，SQLite 38 位补零文本
  （与 `SnowflakeId` 的 SQLite 实现同口径，避免 `NUMERIC` 把超 64 位整数转 `REAL` 丢精度）。
- 时间统一 UTC、秒级、无时区后缀；业务时间值按数据文件字面量渲染，当前时间只用于审计列与台账。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.sql.schema import Column

from bms_core.core.exceptions import ConfigError
from bms_core.core.serialization import normalize_collections
from bms_core.models.base import SQLITE_PADDED_WIDTH, SnowflakeId

__all__ = [
    "ScriptLiteralError",
    "decimal_text",
    "is_snowflake_column",
    "json_text",
    "quote_string",
    "sqlite_id_text",
    "timestamp_text",
]


class ScriptLiteralError(ConfigError):
    """值无法渲染为脚本字面量（生成期失败，退出码 `2`）。"""


def is_snowflake_column(column: Column[Any]) -> bool:
    """列是否为雪花 ID 类型（126 位，跨方言落库形态不同）。

    Args:
        column: 列元数据。

    Returns:
        bool: 雪花 ID 列返回 True。
    """
    return isinstance(column.type, SnowflakeId)


def quote_string(value: str) -> str:
    """把字符串渲染成单引号字面量（`'` 双写）。

    Args:
        value: 原字符串。

    Returns:
        str: 单引号字面量。
    """
    return "'" + value.replace("'", "''") + "'"


def decimal_text(value: float | Decimal) -> str:
    """把小数归一化成十进制文本（去尾零、不用科学计数法、负零归一为 0）。

    Args:
        value: 小数。

    Returns:
        str: 十进制文本。
    """
    text = format(Decimal(str(value)).normalize(), "f")
    return "0" if text == "-0" else text


def json_text(value: object) -> str:
    """把 JSON 结构序列化为稳定文本（插入序，UTF-8 不转义）。

    Args:
        value: 映射 / 数组 / 标量（数据文件解析后的插入序集合）。

    Returns:
        str: JSON 文本。
    """
    return json.dumps(normalize_collections(value), ensure_ascii=False)


def timestamp_text(value: datetime | date) -> str:
    """把时间渲染成 UTC、秒级、无时区后缀的文本。

    Args:
        value: 时间 / 日期（无时区按 UTC 处理）。

    Returns:
        str: `YYYY-MM-DD HH:MM:SS`。
    """
    moment = datetime(
        value.year,
        value.month,
        value.day,
        getattr(value, "hour", 0),
        getattr(value, "minute", 0),
        getattr(value, "second", 0),
        getattr(value, "microsecond", 0),
        tzinfo=getattr(value, "tzinfo", None),
    )
    normalized = moment.replace(tzinfo=moment.tzinfo or UTC).astimezone(UTC)
    return normalized.replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def sqlite_id_text(value: int) -> str:
    """把雪花 ID 渲染成 SQLite 的 38 位补零文本（字典序 = 数值序）。

    Args:
        value: 雪花 ID。

    Returns:
        str: 38 位十进制文本。
    """
    return str(int(value)).zfill(SQLITE_PADDED_WIDTH)
