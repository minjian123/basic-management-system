"""月份工具（自 `bms_core.audit.shards` 下沉，语义不变）：月份键解析、取月与偏移。

分片路由与审计域共用同一份月份口径，避免两处解析漂移；审计域经 `bms_core.audit.shards`
保留原导出名（同名转发），既有调用方与测试导入路径不变。
"""

from __future__ import annotations

from datetime import UTC, datetime

__all__ = ["month_key", "month_shift", "parse_month"]


def parse_month(month: str) -> tuple[int, int]:
    """解析 `yyyyMM`。

    Args:
        month: 月份键。

    Returns:
        tuple[int, int]: （年，月）。

    Raises:
        ValueError: 形态非法或月份越界。
    """
    if len(month) != 6 or not month.isdigit():
        raise ValueError(f"月份键非法（应为 yyyyMM）：{month!r}")
    year, month_number = int(month[:4]), int(month[4:])
    if not 1 <= month_number <= 12:
        raise ValueError(f"月份键非法（月份越界）：{month!r}")
    return year, month_number


def month_key(value: datetime) -> str:
    """取时间所在月（`yyyyMM`；带时区转 UTC naive，naive 原样）。

    Args:
        value: 时间（UTC naive / 带时区均可）。

    Returns:
        str: `yyyyMM`。
    """
    normalized = value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value
    return f"{normalized.year:04d}{normalized.month:02d}"


def month_shift(month: str, delta: int) -> str:
    """月份加减。

    Args:
        month: 起始月份（`yyyyMM`）。
        delta: 偏移（正数向后、负数向前）。

    Returns:
        str: 目标月份。

    Raises:
        ValueError: 起始月份非法。
    """
    year, month_number = parse_month(month)
    index = year * 12 + (month_number - 1) + delta
    return f"{index // 12:04d}{index % 12 + 1:02d}"
