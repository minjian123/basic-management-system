"""原生 SQL 的 ID 参数助手（Kiwi 2593）：补零与还原两路，非法值显式报错。

重写口径：`sqlite_id` / `sqlite_int` 是「原生 SQL 绕过类型层」的唯一补丁点，
用例钉住三件事——补零宽度来自模型常量、字符串与整数等价、非法值不静默兜底。
纯单元，不取库也不装配。
"""

from __future__ import annotations

import pytest

from bms_core.models.base import SQLITE_PADDED_WIDTH
from bms_core.testing.case import UnitCase
from bms_core.testing.sql_ids import sqlite_id, sqlite_int

pytestmark = pytest.mark.kiwi_id(2593)


class TestSqliteId(UnitCase):
    """雪花 ID 与 SQLite 文本列之间的绑定值转换。"""

    async def test_pads_to_model_width(self) -> None:
        """整数 / 十进制字符串 / 已补零字符串三种输入得到同一个补零值。"""
        padded = "0" * (SQLITE_PADDED_WIDTH - 3) + "123"

        assert sqlite_id(123) == padded
        assert sqlite_id("123") == padded
        assert sqlite_id(padded) == padded
        assert len(sqlite_id(1)) == SQLITE_PADDED_WIDTH

    async def test_keeps_values_beyond_sixty_three_bits(self) -> None:
        """超过 2^63 的 ID 不被截断（列是 TEXT，绑定必须走字符串）。"""
        big = 2**70

        assert sqlite_id(big) == str(big).zfill(SQLITE_PADDED_WIDTH)

    async def test_sqlite_int_accepts_text_and_int(self) -> None:
        """读回值可能是补零文本、未补零文本或 int，统一还原成整数。"""
        assert sqlite_int("0" * (SQLITE_PADDED_WIDTH - 3) + "123") == 123
        assert sqlite_int("123") == 123
        assert sqlite_int(123) == 123

    async def test_invalid_values_raise_value_error(self) -> None:
        """非法值不静默兜底：转换失败直接抛 `ValueError`，避免把坏数据写进库。"""
        with pytest.raises(ValueError):
            sqlite_id("not-a-number")
        with pytest.raises(ValueError):
            sqlite_int("not-a-number")
        # `None` 经 `str()` 变成 "None" 再转整数，同样是转换失败而不是静默返回 0
        with pytest.raises(ValueError):
            sqlite_int(None)
