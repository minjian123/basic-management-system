"""openpyxl 导入器解析与行校验（Kiwi 2839）：真实 xlsx 进、带行号行出。

为什么钉住：导入器是「外部文件 → 契约行」的唯一入口——解析若把空行当数据行，行号会整体错位
（前端按行号回显错误）；校验若不落到通用实现，同一条脏值会在不同业务定义里判成不同结果。
"""

from __future__ import annotations

from io import BytesIO

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.importer import ParsedRow
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_core.transfer.openpyxl_io import (
    DATA_SHEET_NAME,
    XlsxInvalidFileError,
    XlsxTemplateMismatchError,
)

pytestmark = pytest.mark.kiwi_id(2839)

_COLUMNS: ConcurrentStableList[ColumnSpec] = ConcurrentStableList(
    (ColumnSpec(key="name", title="姓名", required=True), ColumnSpec(key="age", title="年龄", value_type="int"))
)
"""两列定义（列序即表头顺序）。"""


def _xlsx(rows: ConcurrentStableList[ConcurrentStableList[object]], *, sheet: str = DATA_SHEET_NAME) -> bytes:
    """构造真实 xlsx 字节（首行表头，随后数据行）。

    Args:
        rows: 数据行（按列序给值）。
        sheet: 数据 sheet 名。

    Returns:
        bytes: xlsx 字节。
    """
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    assert worksheet is not None
    worksheet.title = sheet
    worksheet.append([column.title for column in _COLUMNS])
    for row in rows:
        worksheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


class TestBuildImporter(UnitCase):
    """按租户参数构造导入器。"""

    async def test_from_limits_applies_zip_entry_cap(self) -> None:
        """按参数构造：zip 条目上限收紧后，普通 xlsx 也会被判超限。"""
        importer = OpenpyxlImporter.from_limits(
            ImportLimits(max_uncompressed_bytes=10 * 1024 * 1024, max_zip_entries=1)
        )

        with pytest.raises(XlsxInvalidFileError):
            await importer.parse_rows(_xlsx(ConcurrentStableList()), columns=_COLUMNS)


class TestParseRows(UnitCase):
    """解析数据 sheet 为带行号行。"""

    async def test_parses_rows_and_skips_blank_ones(self) -> None:
        """整行为空的行跳过，其余按 Excel 物理行号（自 2 起）给出。"""
        data = _xlsx(
            ConcurrentStableList(
                (
                    ConcurrentStableList((("张三"), 18)),
                    ConcurrentStableList((None, None)),
                    ConcurrentStableList((("李四"), 30)),
                )
            )
        )

        rows = await OpenpyxlImporter().parse_rows(data, columns=_COLUMNS)

        assert [(row.row_no, row.values["name"], row.values["age"]) for row in rows] == [
            (2, "张三", 18),
            (4, "李四", 30),
        ]

    async def test_missing_sheet_is_template_mismatch(self) -> None:
        """缺少「数据」sheet 即模板不匹配（不是文件损坏）。"""
        with pytest.raises(XlsxTemplateMismatchError):
            await OpenpyxlImporter().parse_rows(_xlsx(ConcurrentStableList(), sheet="其它"), columns=_COLUMNS)

    async def test_empty_bytes_are_invalid_file(self) -> None:
        """空字节即文件非法（容器检查先于解析）。"""
        with pytest.raises(XlsxInvalidFileError):
            await OpenpyxlImporter().parse_rows(b"", columns=_COLUMNS)


class TestValidateRows(UnitCase):
    """行校验落到通用实现。"""

    async def test_valid_rows_carry_converted_values(self) -> None:
        """通过校验的行带转换后的值（整数列转 int）。"""
        rows = ConcurrentStableList(
            (
                ParsedRow(
                    row_no=2,
                    values=ConcurrentStableFrozenDict[str, object]({"name": "张三", "age": "18"}),
                ),
            )
        )

        result = await OpenpyxlImporter().validate_rows(rows, columns=_COLUMNS)

        assert [dict(row.values) for row in result.valid_rows] == [{"name": "张三", "age": 18}]
        assert list(result.errors) == []

    async def test_invalid_rows_produce_errors(self) -> None:
        """必填缺失与类型非法各产出错误回执（有效行为空）。"""
        rows = ConcurrentStableList(
            (
                ParsedRow(row_no=2, values=ConcurrentStableFrozenDict[str, object]({"age": "x"})),
                ParsedRow(row_no=3, values=ConcurrentStableFrozenDict[str, object]({"name": "李四", "age": "30"})),
            )
        )

        result = await OpenpyxlImporter().validate_rows(rows, columns=_COLUMNS)

        assert [row.row_no for row in result.valid_rows] == [3]
        assert [(error.row, error.field) for error in result.errors] == [(2, "name"), (2, "age")]
