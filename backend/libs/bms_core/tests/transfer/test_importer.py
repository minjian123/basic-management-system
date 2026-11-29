"""导入通用行校验与结果契约（Kiwi 2848）：类型转换、五类校验与错误回执。

为什么钉住：通用校验是「业务定义之前」的最后一道统一闸门——类型转换把 Excel 的宽松值收成
契约值（`int` / `bool` / 日期），五类校验决定哪些行进业务校验。放宽任一项都会让脏值落到库表，
收紧（抛错而非记错误）会让一行脏数据毁掉整批导入。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.plugin import NULL_PLUGIN_NAME
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.importer import (
    BaseImporter,
    ImportResult,
    ParsedRow,
    RowError,
    get_importer,
    validate_rows_common,
)

pytestmark = pytest.mark.kiwi_id(2848)


class _EchoImporter(BaseImporter):
    """业务端口替身：解析固定回一行，校验委托公共实现（供旧口径委托用例使用）。"""

    auto_register = False

    async def parse_rows(
        self, data: bytes, *, columns: ConcurrentStableList[ColumnSpec]
    ) -> ConcurrentStableList[ParsedRow]:
        """恒返回一行（不读真实文件）。"""
        del data, columns
        return ConcurrentStableList(
            (ParsedRow(row_no=2, values=ConcurrentStableFrozenDict[str, object]({"name": "张三"})),)
        )

    async def validate_rows(
        self,
        rows: ConcurrentStableList[ParsedRow],
        *,
        columns: ConcurrentStableList[ColumnSpec],
    ) -> ImportResult:
        """委托公共行校验。"""
        return await validate_rows_common(rows, columns=columns)


def _column(**kwargs: object) -> ColumnSpec:
    """构造单列（键固定 f，标题「字段」；其余按用例覆盖）。

    Args:
        **kwargs: 覆盖列定义字段。

    Returns:
        ColumnSpec: 列定义。
    """
    return ColumnSpec(key="f", title="字段", **cast("Any", kwargs))


async def _validate(column: ColumnSpec, value: object) -> ImportResult:
    """跑一次单行单列校验。

    Args:
        column: 列定义。
        value: 单元格原始值。

    Returns:
        ImportResult: 校验结果。
    """
    rows = ConcurrentStableList((ParsedRow(row_no=2, values=ConcurrentStableFrozenDict[str, object]({"f": value})),))
    return await validate_rows_common(rows, columns=ConcurrentStableList((column,)))


class TestResultContracts(UnitCase):
    """解析行 / 行错误 / 导入结果契约。"""

    def test_defaults_and_identity(self) -> None:
        """结果默认空集合；契约插件键与版本就位。"""
        result = ImportResult()

        assert list(result.rows) == []
        assert list(result.errors) == []
        assert list(result.valid_rows) == []
        assert (BaseImporter.key, BaseImporter.plugin_key, BaseImporter.plugin_name) == (
            "importer",
            "importer",
            NULL_PLUGIN_NAME,
        )
        assert BaseImporter.contract_version == "0.2.0"

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（解析与校验都必须由实现给出）。"""
        with pytest.raises(TypeError):
            BaseImporter()  # type: ignore[abstract]

    def test_row_error_field_is_optional(self) -> None:
        """行错误字段可空（整行级错误不指向具体列）。"""
        error = RowError(row=3, message="整行非法")

        assert error.field is None


class TestLegacyEntrypoints(UnitCase):
    """旧口径解析 / 校验委托新口径。"""

    async def test_parse_drops_row_numbers(self) -> None:
        """旧口径只给行字典（丢弃行号）。"""
        rows = await _EchoImporter().parse(b"ignored", columns=ConcurrentStableList((_column(),)))

        assert [dict(row) for row in rows] == [{"name": "张三"}]

    async def test_validate_renumbers_from_two(self) -> None:
        """旧口径按 2 起顺延行号后委托。"""
        rows = ConcurrentStableList(
            (
                ConcurrentStableDict[str, object]({"f": "ok"}),
                ConcurrentStableDict[str, object]({"f": "  "}),
            )
        )

        result = await _EchoImporter().validate(rows, columns=ConcurrentStableList((_column(required=True),)))

        assert [row.row_no for row in result.valid_rows] == [2]
        assert [(error.row, error.message) for error in result.errors] == [(3, "字段必填")]


class TestTypeConversion(UnitCase):
    """五类值类型的转换口径。"""

    async def test_text_keeps_text_and_formats_temporal(self) -> None:
        """文本列：字符串原样、整数转文本、日期与日期时间转 ISO 文本。"""
        assert dict((await _validate(_column(), " 张三 ")).valid_rows[0].values) == {"f": "张三"}
        assert dict((await _validate(_column(), 18)).valid_rows[0].values) == {"f": "18"}
        assert dict((await _validate(_column(), date(2026, 1, 2))).valid_rows[0].values) == {"f": "2026-01-02"}
        assert dict((await _validate(_column(), datetime(2026, 1, 2, 3, 4, 5))).valid_rows[0].values) == {
            "f": "2026-01-02 03:04:05"
        }

    async def test_int_conversion_and_rejections(self) -> None:
        """整数列：文本整数被转换；布尔与非数字被拒。"""
        column = _column(value_type="int")

        assert dict((await _validate(column, " 42 ")).valid_rows[0].values) == {"f": 42}
        assert (await _validate(column, True)).errors[0].message == "字段必须为整数"
        assert (await _validate(column, "abc")).errors[0].message == "字段必须为整数"

    async def test_number_conversion_and_rejections(self) -> None:
        """数字列：小数被转换；布尔与非数字被拒。"""
        column = _column(value_type="number")

        assert dict((await _validate(column, "3.5")).valid_rows[0].values) == {"f": 3.5}
        assert (await _validate(column, False)).errors[0].message == "字段必须为数字"
        assert (await _validate(column, "x")).errors[0].message == "字段必须为数字"

    async def test_bool_accepts_both_chinese_and_english(self) -> None:
        """布尔列：中英文真 / 假值均可识别；其它文本被拒。"""
        column = _column(value_type="bool")

        assert dict((await _validate(column, "是")).valid_rows[0].values) == {"f": True}
        assert dict((await _validate(column, "OFF")).valid_rows[0].values) == {"f": False}
        assert (await _validate(column, "maybe")).errors[0].message == "字段必须为布尔值"

    async def test_date_and_datetime_from_text_and_objects(self) -> None:
        """日期列只留日期；日期时间列保留时刻（支持 Z 结尾与 date 对象补零点）。"""
        date_column = _column(value_type="date")
        datetime_column = _column(value_type="datetime")

        assert dict((await _validate(date_column, "2026-01-02T03:04:05")).valid_rows[0].values) == {
            "f": date(2026, 1, 2)
        }
        assert dict((await _validate(date_column, datetime(2026, 1, 2, 3, 4))).valid_rows[0].values) == {
            "f": date(2026, 1, 2)
        }
        assert dict((await _validate(date_column, date(2026, 1, 2))).valid_rows[0].values) == {"f": date(2026, 1, 2)}
        parsed = dict((await _validate(datetime_column, "2026-01-02T03:04:05Z")).valid_rows[0].values)["f"]
        assert parsed == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        assert dict((await _validate(datetime_column, date(2026, 1, 2))).valid_rows[0].values) == {
            "f": datetime(2026, 1, 2)
        }
        assert dict((await _validate(datetime_column, datetime(2026, 1, 2, 3))).valid_rows[0].values) == {
            "f": datetime(2026, 1, 2, 3)
        }

    async def test_illegal_date_text_and_column_type(self) -> None:
        """日期文本非法与列类型未登记分别报错（不抛未捕获异常）。"""
        assert (await _validate(_column(value_type="date"), "2026/13/01")).errors[0].message == "字段日期格式非法"
        assert (await _validate(_column(value_type="weird"), "x")).errors[0].message == "字段列类型配置非法"


class TestFieldChecks(UnitCase):
    """必填 / 长度 / 正则 / 可选值四类校验。"""

    async def test_required_missing_and_blank(self) -> None:
        """必填列：None 与纯空白都算缺失；非必填列缺值落 None。"""
        assert (await _validate(_column(required=True), None)).errors[0].message == "字段必填"
        assert (await _validate(_column(required=True), "   ")).errors[0].message == "字段必填"
        assert dict((await _validate(_column(), None)).valid_rows[0].values) == {"f": None}

    async def test_max_length(self) -> None:
        """超出最大长度即拒（边界值本身允许）。"""
        column = _column(max_length=3)

        assert dict((await _validate(column, "abc")).valid_rows[0].values) == {"f": "abc"}
        assert (await _validate(column, "abcd")).errors[0].message == "字段长度不能超过 3"

    async def test_pattern(self) -> None:
        """正则整串匹配（部分命中不算通过）。"""
        column = _column(pattern=r"[A-Z]{2}")

        assert dict((await _validate(column, "AB")).valid_rows[0].values) == {"f": "AB"}
        assert (await _validate(column, "ABC")).errors[0].message == "字段格式非法"

    async def test_choices(self) -> None:
        """可选值越界即拒。"""
        column = _column(choices=ConcurrentStableFrozenList(("高", "低")))

        assert dict((await _validate(column, "高")).valid_rows[0].values) == {"f": "高"}
        assert (await _validate(column, "中")).errors[0].message == "字段取值非法"


class TestValidationAggregation(UnitCase):
    """有效行与错误回执汇总。"""

    async def test_mixed_rows_produce_both_sides(self) -> None:
        """有效行与新 / 旧两套口径一一对应；一行多错产出多条回执。"""
        columns = ConcurrentStableList((_column(required=True, max_length=2),))
        rows = ConcurrentStableList(
            (
                ParsedRow(row_no=2, values=ConcurrentStableFrozenDict[str, object]({"f": "ok"})),
                ParsedRow(row_no=3, values=ConcurrentStableFrozenDict[str, object]({"f": "too-long"})),
            )
        )

        result = await validate_rows_common(rows, columns=columns)

        assert [row.row_no for row in result.valid_rows] == [2]
        assert [dict(row) for row in result.rows] == [{"f": "ok"}]
        assert [(error.row, error.field) for error in result.errors] == [(3, "f")]

    async def test_multiple_failures_in_one_row(self) -> None:
        """同一行命中多处校验时全部回执（不只报第一条）。"""
        columns = ConcurrentStableList(
            (ColumnSpec(key="a", title="A", required=True), ColumnSpec(key="b", title="B", required=True))
        )
        rows = ConcurrentStableList((ParsedRow(row_no=4, values=ConcurrentStableFrozenDict[str, object]()),))

        result = await validate_rows_common(rows, columns=columns)

        assert [(error.row, error.field) for error in result.errors] == [(4, "a"), (4, "b")]
        assert list(result.valid_rows) == []


class TestGetImporter(UnitCase):
    """依赖注入提供者：按应用配置的实现名解析插件。"""

    def test_resolves_configured_provider_with_contract_version(self) -> None:
        """取配置的导入器实现名解析，并带上契约版本做兼容校验。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr("bms_core.transfer.importer.resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_importer(cast("Any", request)) is sentinel
        assert calls.get("args") == ("importer", settings.importer.provider, BaseImporter.contract_version)
