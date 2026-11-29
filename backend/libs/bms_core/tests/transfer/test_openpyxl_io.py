"""xlsx 读写助手与容器安全边界（Kiwi 2840）：解压炸弹闸门与模板口径。

为什么钉住：xlsx 是 zip 容器，`inspect_xlsx` 是唯一在解析前拦住「解压炸弹 / 路径穿越 / 加密包」
的地方——少一条检查就等于把上传口直接交给外部文件；表头严格核对是「按模板填写」的唯一保证。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from zipfile import ZipFile, ZipInfo

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.openpyxl_io import (
    DATA_SHEET_NAME,
    NOTES_SHEET_NAME,
    XlsxInvalidFileError,
    XlsxTemplateMismatchError,
    _cell_value,
    _is_blank,
    build_error_report,
    build_export_workbook,
    build_template,
    inspect_xlsx,
    read_sheet_rows,
)

pytestmark = pytest.mark.kiwi_id(2840)

_MAX_UNCOMPRESSED = 10 * 1024 * 1024
"""容器检查：解压后总大小上限（字节）。"""

_MAX_ENTRIES = 100
"""容器检查：zip 条目数上限。"""

_TWO_COLUMNS: ConcurrentStableList[ColumnSpec] = ConcurrentStableList(
    (ColumnSpec(key="a", title="A"), ColumnSpec(key="b", title="B"))
)
"""两列定义（读取口径用例共用）。"""

_MINIMAL_PARTS: ConcurrentStableList[tuple[str, bytes]] = ConcurrentStableList(
    (("[Content_Types].xml", b"<Types/>"), ("xl/workbook.xml", b"<workbook/>"))
)
"""OOXML 必需条目（最小合法容器）。"""


def _zip(entries: ConcurrentStableList[tuple[str, bytes]]) -> bytes:
    """构造最小 zip 容器。

    Args:
        entries: 条目（名称, 内容）序列。

    Returns:
        bytes: zip 字节。
    """
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in entries:
            archive.writestr(ZipInfo(name), data)
    return buffer.getvalue()


def _xlsx(
    rows: ConcurrentStableList[ConcurrentStableList[object]],
    columns: ConcurrentStableList[ColumnSpec],
    *,
    sheet: str = DATA_SHEET_NAME,
    header: bool = True,
    trailing_blank_cells: int = 0,
    header_titles: ConcurrentStableList[str] | None = None,
) -> bytes:
    """构造真实 xlsx（可控表头与残留列）。

    Args:
        rows: 数据行。
        columns: 列定义（决定表头文本）。
        sheet: sheet 名。
        header: 是否写表头行。
        trailing_blank_cells: 表头末尾追加的空单元格数。
        header_titles: 自定义表头文本（缺省取列标题）。

    Returns:
        bytes: xlsx 字节。
    """
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    assert worksheet is not None
    worksheet.title = sheet
    if header:
        titles: ConcurrentStableList[str] = (
            ConcurrentStableList(header_titles)
            if header_titles is not None
            else ConcurrentStableList(column.title for column in columns)
        )
        worksheet.append(list(titles) + [None] * trailing_blank_cells)
    for row in rows:
        worksheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


class TestInspectXlsx(UnitCase):
    """容器安全检查各拒绝分支。"""

    def test_required_parts_pass(self) -> None:
        """带两个 OOXML 必需条目的容器通过检查。"""
        assert (
            inspect_xlsx(_zip(_MINIMAL_PARTS), max_uncompressed_bytes=_MAX_UNCOMPRESSED, max_zip_entries=_MAX_ENTRIES)
            is None
        )

    def test_empty_and_broken_zip(self) -> None:
        """空字节与非 zip 内容分别报「文件为空」与「容器损坏」。"""
        with pytest.raises(XlsxInvalidFileError) as empty:
            inspect_xlsx(b"", max_uncompressed_bytes=_MAX_UNCOMPRESSED, max_zip_entries=_MAX_ENTRIES)

        assert "文件为空" in str(empty.value)

        with pytest.raises(XlsxInvalidFileError) as broken:
            inspect_xlsx(b"not-a-zip", max_uncompressed_bytes=_MAX_UNCOMPRESSED, max_zip_entries=_MAX_ENTRIES)

        assert "zip 容器损坏" in str(broken.value)

    def test_missing_required_part(self) -> None:
        """缺少 OOXML 必需条目即非有效工作簿。"""
        data = _zip(ConcurrentStableList((("only.txt", b"x"),)))

        with pytest.raises(XlsxInvalidFileError) as excinfo:
            inspect_xlsx(data, max_uncompressed_bytes=_MAX_UNCOMPRESSED, max_zip_entries=_MAX_ENTRIES)

        assert "缺少 [Content_Types].xml" in str(excinfo.value)

    def test_entry_count_limit(self) -> None:
        """条目数超上限即拒（防大量小条目撑爆解压）。"""
        with pytest.raises(XlsxInvalidFileError) as excinfo:
            inspect_xlsx(_zip(_MINIMAL_PARTS), max_uncompressed_bytes=1024, max_zip_entries=1)

        assert "条目数超限" in str(excinfo.value)

    def test_absolute_and_parent_path_entries(self) -> None:
        """条目名以 / 开头或含上级目录即路径穿越，一律拒绝。"""
        absolute = _zip(
            ConcurrentStableList(
                (("/evil", b"x"), ("[Content_Types].xml", b"<Types/>"), ("xl/workbook.xml", b"<workbook/>"))
            )
        )
        parent = _zip(
            ConcurrentStableList(
                (("../evil", b"x"), ("[Content_Types].xml", b"<Types/>"), ("xl/workbook.xml", b"<workbook/>"))
            )
        )

        for data in (absolute, parent):
            with pytest.raises(XlsxInvalidFileError) as excinfo:
                inspect_xlsx(data, max_uncompressed_bytes=_MAX_UNCOMPRESSED, max_zip_entries=_MAX_ENTRIES)

            assert "路径非法" in str(excinfo.value)

    def test_encrypted_entry(self) -> None:
        """带加密标志位的条目即拒（服务端不解密工作簿）。

        `zipfile` 写盘时会重算标志位，真实加密包无法就地造出，故本用例只把容器入口换成
        带加密标志的条目清单（加密判定是纯位运算，不依赖真实加密数据）。
        """

        class _EncryptedInfo:
            """zip 条目替身（名称 / 标志位 / 声明大小）。"""

            def __init__(self, filename: str, flag_bits: int) -> None:
                """记录条目名与标志位。"""
                self.filename = filename
                self.flag_bits = flag_bits
                self.file_size = 1

        class _EncryptedArchive:
            """只回显条目清单的容器替身。"""

            def __init__(self, *args: object, **kwargs: object) -> None:
                """忽略入参。"""
                del args, kwargs

            def __enter__(self) -> _EncryptedArchive:
                """进入上下文。"""
                return self

            def __exit__(self, *exc: object) -> bool:
                """退出（不处理异常）。"""
                del exc
                return False

            def infolist(self) -> ConcurrentStableList[object]:
                """返回含加密条目的清单（必需条目齐备，只让加密判定命中）。"""
                return ConcurrentStableList(
                    (_EncryptedInfo("[Content_Types].xml", 0x1), _EncryptedInfo("xl/workbook.xml", 0))
                )

        self.monkeypatch.setattr("bms_core.transfer.openpyxl_io.ZipFile", _EncryptedArchive)

        with pytest.raises(XlsxInvalidFileError) as excinfo:
            inspect_xlsx(
                b"any-bytes",
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "加密工作簿" in str(excinfo.value)

    def test_uncompressed_size_limit(self) -> None:
        """解压后总大小超上限即拒（按声明大小累加，不解压即判）。"""
        with pytest.raises(XlsxInvalidFileError) as excinfo:
            inspect_xlsx(_zip(_MINIMAL_PARTS), max_uncompressed_bytes=5, max_zip_entries=_MAX_ENTRIES)

        assert "解压后大小超限" in str(excinfo.value)


class TestReadSheetRows(UnitCase):
    """按列定义读取数据 sheet。"""

    def test_reads_rows_and_cleans_cells(self) -> None:
        """日期转 ISO 文本、字符串去空白、空串归 None；整行为空的跳过。"""
        data = _xlsx(
            ConcurrentStableList(
                (
                    ConcurrentStableList((" 张三 ", "  ")),
                    ConcurrentStableList((None, None)),
                    ConcurrentStableList((date(2026, 1, 2), datetime(2026, 1, 2, 3, 4, 5))),
                )
            ),
            _TWO_COLUMNS,
        )

        rows = read_sheet_rows(
            data,
            sheet_name=DATA_SHEET_NAME,
            columns=_TWO_COLUMNS,
            max_uncompressed_bytes=_MAX_UNCOMPRESSED,
            max_zip_entries=_MAX_ENTRIES,
        )

        assert [(row.row_no, dict(row.values)) for row in rows] == [
            (2, {"a": "张三", "b": None}),
            (4, {"a": "2026-01-02 00:00:00", "b": "2026-01-02 03:04:05"}),
        ]

    def test_missing_sheet(self) -> None:
        """缺少指定 sheet 即模板不匹配。"""
        data = _xlsx(ConcurrentStableList(), _TWO_COLUMNS, sheet="其它")

        with pytest.raises(XlsxTemplateMismatchError) as excinfo:
            read_sheet_rows(
                data,
                sheet_name=DATA_SHEET_NAME,
                columns=_TWO_COLUMNS,
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "缺少「数据」sheet" in str(excinfo.value)

    def test_missing_header(self) -> None:
        """空 sheet 没有表头行即文件非法。"""
        data = _xlsx(ConcurrentStableList(), _TWO_COLUMNS, header=False)

        with pytest.raises(XlsxInvalidFileError) as excinfo:
            read_sheet_rows(
                data,
                sheet_name=DATA_SHEET_NAME,
                columns=_TWO_COLUMNS,
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "缺少表头" in str(excinfo.value)

    def test_header_mismatch(self) -> None:
        """表头文本不一致即模板不匹配。"""
        data = _xlsx(
            ConcurrentStableList((ConcurrentStableList(("张三", "高")),)),
            _TWO_COLUMNS,
            header_titles=ConcurrentStableList(("X", "Y")),
        )

        with pytest.raises(XlsxTemplateMismatchError) as excinfo:
            read_sheet_rows(
                data,
                sheet_name=DATA_SHEET_NAME,
                columns=ConcurrentStableList((ColumnSpec(key="a", title="A"), ColumnSpec(key="b", title="B"))),
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "表头列数、列序或列头文本与模板不一致" in str(excinfo.value)

    def test_no_data_rows(self) -> None:
        """只有表头没有数据行即文件非法。"""
        data = _xlsx(ConcurrentStableList(), _TWO_COLUMNS)

        with pytest.raises(XlsxInvalidFileError) as excinfo:
            read_sheet_rows(
                data,
                sheet_name=DATA_SHEET_NAME,
                columns=_TWO_COLUMNS,
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "模板没有数据行" in str(excinfo.value)

    def test_broken_ooxml_after_container_check(self) -> None:
        """容器条目齐备但内容不是合法工作簿时统一转文件非法（openpyxl 异常不外泄）。"""
        with pytest.raises(XlsxInvalidFileError) as excinfo:
            read_sheet_rows(
                _zip(_MINIMAL_PARTS),
                sheet_name=DATA_SHEET_NAME,
                columns=_TWO_COLUMNS,
                max_uncompressed_bytes=_MAX_UNCOMPRESSED,
                max_zip_entries=_MAX_ENTRIES,
            )

        assert "xlsx 解析失败" in str(excinfo.value)

    def test_trailing_blank_header_cells_are_trimmed(self) -> None:
        """表头末尾的空单元格被裁掉（模板残留列不影响匹配）。"""
        data = _xlsx(
            ConcurrentStableList((ConcurrentStableList(("张三", "高")),)),
            _TWO_COLUMNS,
            trailing_blank_cells=2,
        )

        rows = read_sheet_rows(
            data,
            sheet_name=DATA_SHEET_NAME,
            columns=_TWO_COLUMNS,
            max_uncompressed_bytes=_MAX_UNCOMPRESSED,
            max_zip_entries=_MAX_ENTRIES,
        )

        assert dict(rows[0].values) == {"a": "张三", "b": "高"}


class TestBuildTemplate(UnitCase):
    """模板生成：数据 sheet + 填写说明。"""

    def test_two_sheets_and_notes_content(self) -> None:
        """生成两个 sheet；说明 sheet 逐列给出必填 / 类型 / 长度 / 可选值 / 示例 / 说明。"""
        from openpyxl import load_workbook

        columns = ConcurrentStableList(
            (
                ColumnSpec(key="name", title="姓名", required=True, max_length=20, note="真实姓名", example="张三"),
                ColumnSpec(key="level", title="级别", value_type="weird", pattern=r"[A-Z]{2}"),
                ColumnSpec(key="blank", title="空列", value_type="int"),
            )
        )

        data = build_template(columns)

        workbook = load_workbook(BytesIO(data))
        try:
            assert workbook.sheetnames == [DATA_SHEET_NAME, NOTES_SHEET_NAME]
            rows = list(workbook[NOTES_SHEET_NAME].iter_rows(values_only=True))
            assert rows[0] == ("列名", "是否必填", "类型", "最大长度", "可选值 / 格式", "示例", "说明")
            assert rows[1] == ("姓名", "是", "文本", 20, None, "张三", "真实姓名")
            assert rows[2] == ("级别", "否", "weird", "不限", r"[A-Z]{2}", None, None)
            assert rows[3][3] == "不限"
        finally:
            workbook.close()

    def test_template_requires_default_sheet(self) -> None:
        """默认 sheet 缺失时报错（不静默产出空文件）。

        真实 `Workbook()` 恒有默认 sheet，该分支只在工厂异常时可达，故本用例只替换工作簿工厂。
        """

        class _NoSheetWorkbook:
            """无默认 sheet 的工作簿替身。"""

            active = None

        def _factory(*args: object, **kwargs: object) -> _NoSheetWorkbook:
            """忽略入参返回无默认 sheet 的工作簿替身。"""
            del args, kwargs
            return _NoSheetWorkbook()

        self.monkeypatch.setattr("bms_core.transfer.openpyxl_io.Workbook", _factory)

        with pytest.raises(RuntimeError):
            build_template(_TWO_COLUMNS)

    def test_choices_column_adds_dropdown(self) -> None:
        """有可选值的列在数据 sheet 上加下拉校验。"""
        from openpyxl import load_workbook

        columns = ConcurrentStableList(
            (ColumnSpec(key="level", title="级别", choices=ConcurrentStableFrozenList(("高", "低"))),)
        )

        data = build_template(columns)

        workbook = load_workbook(BytesIO(data))
        try:
            assert len(workbook[DATA_SHEET_NAME].data_validations.dataValidation) == 1
        finally:
            workbook.close()


class TestBuildErrorReportAndExport(UnitCase):
    """错误明细与导出工作簿生成。"""

    def test_error_report_maps_unknown_key_to_itself(self) -> None:
        """未知列键按字段键展示（不丢错误行）。"""
        from openpyxl import load_workbook

        data = build_error_report(
            [(2, "name", "必填"), (3, "unknown", "格式非法")],
            column_titles=ConcurrentStableDict[str, str]({"name": "姓名"}),
        )

        workbook = load_workbook(BytesIO(data))
        try:
            rows = list(workbook["错误明细"].iter_rows(values_only=True))
            assert rows[0] == ("行号", "列", "原因")
            assert rows[1] == (2, "姓名", "必填")
            assert rows[2] == (3, "unknown", "格式非法")
        finally:
            workbook.close()

    def test_export_workbook_falls_back_for_scalar_types(self) -> None:
        """导出单元格兜底：布尔转中文、日期时间格式化、空值留空、其余原样。"""
        from openpyxl import load_workbook

        columns = ConcurrentStableList(
            (
                ColumnSpec(key="flag_t", title="真"),
                ColumnSpec(key="flag_f", title="假"),
                ColumnSpec(key="when", title="时间"),
                ColumnSpec(key="day", title="日期"),
                ColumnSpec(key="none", title="空"),
                ColumnSpec(key="raw", title="原值"),
            )
        )
        rows = ConcurrentStableList(
            (
                ConcurrentStableDict[str, object](
                    {
                        "flag_t": True,
                        "flag_f": False,
                        "when": datetime(2026, 1, 2, 3, 4, 5),
                        "day": date(2026, 1, 2),
                        "none": None,
                        "raw": 7,
                    }
                ),
            )
        )

        data = build_export_workbook(columns, rows)

        workbook = load_workbook(BytesIO(data))
        try:
            values = list(workbook[DATA_SHEET_NAME].iter_rows(values_only=True))
            assert values[1] == ("是", "否", "2026-01-02 03:04:05", "2026-01-02", None, 7)
        finally:
            workbook.close()


class TestCellHelpers(UnitCase):
    """单元格值清洗小件。"""

    def test_is_blank(self) -> None:
        """None 与纯空白算空，其它不算。"""
        assert _is_blank(None) is True
        assert _is_blank("   ") is True
        assert _is_blank("x") is False
        assert _is_blank(0) is False

    def test_cell_value_conversion(self) -> None:
        """日期时间 / 日期转 ISO 文本，字符串去空白，空串归 None，其余原样。"""
        assert _cell_value(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05"
        assert _cell_value(date(2026, 1, 2)) == "2026-01-02"
        assert _cell_value(" 张三 ") == "张三"
        assert _cell_value("   ") is None
        assert _cell_value(18) == 18
