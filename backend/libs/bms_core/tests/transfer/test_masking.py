"""导出脱敏逐行逐列掩码（Kiwi 2841）：按「列名 → 策略」掩码且不改入参。

为什么钉住：导出是敏感字段最大的一次「批量出站」——漏掩一列等于把整表明文下载走；同时导出行
是调用方持有的集合，就地改写会让同一批数据在审计留痕里也变成掩码值。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.masking.base import BaseMasker
from bms_core.permission.null import NullPermissionChecker
from bms_core.testing.case import UnitCase
from bms_core.transfer.masking import mask_rows

pytestmark = pytest.mark.kiwi_id(2841)


class _StrategyMasker(BaseMasker):
    """业务端口替身：输出「字段|策略|原值」，便于断言逐列调用与策略透传。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化（权限检查器用占位实现，替身不判定明文权限）。"""
        super().__init__(checker=NullPermissionChecker())

    def mask(self, field: str, value: object, strategy: str | None = None) -> object:
        """按字段与策略输出可辨识的掩码串。"""
        return f"{field}|{strategy}|{value}"

    def reveal(self, field: str, value: object, strategy: str | None = None) -> object:
        """原样返回（替身不承担解密路径）。"""
        return value


def _rows() -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造两行导出行（含敏感列 phone 与普通列 name）。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 导出行。
    """
    return ConcurrentStableList(
        (
            ConcurrentStableDict[str, object]({"name": "张三", "phone": "13800000000"}),
            ConcurrentStableDict[str, object]({"name": "李四", "phone": "13900000000"}),
        )
    )


class TestMaskRows(UnitCase):
    """导出前逐行逐列掩码。"""

    def test_empty_fields_returns_input_as_is(self) -> None:
        """未声明脱敏列时原样返回入参（不复制，避免大文件多一次全量拷贝）。"""
        rows = _rows()

        assert mask_rows(rows, ConcurrentStableDict[str, str](), _StrategyMasker()) is rows

    def test_declared_columns_are_masked_and_inputs_kept(self) -> None:
        """声明列按策略逐列掩码；未声明列原样；入参行不被改写。"""
        rows = _rows()
        fields = ConcurrentStableDict[str, str]({"phone": "phone"})

        masked = mask_rows(rows, fields, _StrategyMasker())

        assert masked is not rows
        assert [row["phone"] for row in masked] == ["phone|phone|13800000000", "phone|phone|13900000000"]
        assert [row["name"] for row in masked] == ["张三", "李四"]
        assert [row["phone"] for row in rows] == ["13800000000", "13900000000"]
        assert masked[0] is not rows[0]
