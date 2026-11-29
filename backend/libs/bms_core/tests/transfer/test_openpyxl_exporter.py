"""openpyxl 导出器分块产出（Kiwi 2838）：列定义驱动工作表 + 按块切片。

为什么钉住：分块只为满足「流式产出」契约（内存上界仍是完整文件），切片边界写错会让前端拼出
截断的 xlsx——字节必须首尾相接且可被解析器回读。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.importer import ParsedRow
from bms_core.transfer.openpyxl_exporter import EXPORT_CHUNK_SIZE, OpenpyxlExporter
from bms_core.transfer.openpyxl_io import DATA_SHEET_NAME, read_sheet_rows

pytestmark = pytest.mark.kiwi_id(2838)

_COLUMNS: ConcurrentStableList[ColumnSpec] = ConcurrentStableList(
    (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="age", title="年龄", value_type="int"))
)
"""导出列定义（两列，列序即表头顺序）。"""


def _rows() -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造两列数据行。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 数据行（列键 → 值）。
    """
    return ConcurrentStableList(
        (
            ConcurrentStableDict[str, object]({"name": "张三", "age": 18}),
            ConcurrentStableDict[str, object]({"name": "李四", "age": 30}),
        )
    )


def _read_back(data: bytes) -> ConcurrentStableList[ParsedRow]:
    """用导入侧读取助手回读导出结果。

    Args:
        data: 导出字节。

    Returns:
        ConcurrentStableList[ParsedRow]: 解析出的数据行。
    """
    return ConcurrentStableList(
        read_sheet_rows(
            data,
            sheet_name=DATA_SHEET_NAME,
            columns=_COLUMNS,
            max_uncompressed_bytes=10 * 1024 * 1024,
            max_zip_entries=100,
        )
    )


class TestChunkedExport(UnitCase):
    """单块与多块两条产出路径。"""

    def test_chunk_size_is_64kb(self) -> None:
        """分块大小常量固定为 64KB（契约面可见）。"""
        assert EXPORT_CHUNK_SIZE == 64 * 1024

    async def test_small_export_yields_single_chunk(self) -> None:
        """小数据只产出一个分块，且分块即完整 xlsx（可回读表头与单元格）。"""
        chunks = [chunk async for chunk in OpenpyxlExporter().export(_rows(), columns=_COLUMNS)]

        assert len(chunks) == 1
        assert chunks[0][:2] == b"PK"
        rows = _read_back(chunks[0])
        assert [row.values["name"] for row in rows] == ["张三", "李四"]
        assert [row.values["age"] for row in rows] == [18, 30]

    async def test_large_export_is_sliced_and_reassembles(self) -> None:
        """超过分块大小时按块切片，按序拼接后仍是完整可解析工作簿。"""
        self.monkeypatch.setattr("bms_core.transfer.openpyxl_exporter.EXPORT_CHUNK_SIZE", 64)

        chunks = [chunk async for chunk in OpenpyxlExporter().export(_rows(), columns=_COLUMNS)]

        assert len(chunks) > 1
        assert all(len(chunk) <= 64 for chunk in chunks)
        merged = b"".join(chunks)
        assert merged[:2] == b"PK"
        assert len(_read_back(merged)) == 2
