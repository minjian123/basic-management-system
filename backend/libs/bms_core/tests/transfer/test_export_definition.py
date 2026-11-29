"""导出定义契约与注册表（Kiwi 2845）：选中集合解析、时间格式与登记校验。

为什么钉住：`ids` 解析放宽一次（接收 0 / 负 / 非数字）就会把「按选中导出」变成「导出全部」；
脱敏字段不在列集内则等于声明了掩码却从不命中，敏感列原样出站。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import ParamError
from bms_core.db.session import DbSession
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.export_definition import (
    EXPORT_ORDERS,
    BaseExportDefinition,
    ExportDefinitionRegistry,
    ExportQuery,
    format_export_time,
    parse_ids,
)

pytestmark = pytest.mark.kiwi_id(2845)

_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="phone", title="手机号"))
)
"""默认列集（两列，含一个敏感列）。"""


class _ExportDefinition(BaseExportDefinition):
    """最小导出定义（只实现抽象面，供注册表用例使用）。"""

    def __init__(
        self,
        *,
        biz: str = "demo",
        title: str = "示例",
        columns: ConcurrentStableFrozenList[ColumnSpec] = _COLUMNS,
        masked: ConcurrentStableDict[str, str] | None = None,
    ) -> None:
        """按用例需要覆盖业务标识 / 标题 / 列集 / 脱敏列。"""
        self.biz = biz
        self.title = title
        self._columns = columns
        if masked is not None:
            self.masked_fields = masked

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """静态列集。"""
        return self._columns

    async def count(self, session: DbSession, query: ExportQuery) -> int:
        """本文件不验证取数，恒 0。"""
        del session, query
        return 0

    async def fetch(
        self,
        session: DbSession,
        query: ExportQuery,
        *,
        offset: int,
        limit: int,
    ) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """本文件不验证取数，恒空。"""
        del session, query, offset, limit
        return ConcurrentStableList()


class TestParseIds(UnitCase):
    """选中集合解析。"""

    def test_blank_inputs_mean_unbounded(self) -> None:
        """None / 空串 / 纯空白 / 纯分隔符都表示不限定。"""
        assert list(parse_ids(None)) == []
        assert list(parse_ids("")) == []
        assert list(parse_ids("   ")) == []
        assert list(parse_ids(" , , ")) == []

    def test_parses_dedupes_and_keeps_order(self) -> None:
        """去重保序，空白项跳过。"""
        assert list(parse_ids(" 3, 1 ,3,2, ")) == [3, 1, 2]

    def test_rejects_non_numeric_and_non_positive(self) -> None:
        """非数字 / 0 / 负数一律按参数错误拒绝（不得退化成全量导出）。"""
        for raw in ("abc", "1,x", "0", "-5"):
            with pytest.raises(ParamError) as excinfo:
                parse_ids(raw)

            self.assert_error(excinfo.value, code=ErrorCode.PARAM)


class TestExportQueryAndFormatting(UnitCase):
    """导出查询默认值与时间格式化。"""

    def test_query_defaults(self) -> None:
        """缺省查询：无关键字 / 状态 / 选中集合 / 排序字段，方向 asc，无透传参数。"""
        query = ExportQuery()

        assert (query.keyword, query.status, query.order_by) == (None, None, None)
        assert query.order == "asc"
        assert list(query.ids) == []
        assert dict(query.params) == {}
        assert list(EXPORT_ORDERS) == ["asc", "desc"]

    def test_time_format_utc_and_none(self) -> None:
        """空值输出空串；UTC 时间按固定格式输出。"""
        assert format_export_time(None) == ""
        assert format_export_time(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05"


class TestExportDefinitionDefaults(UnitCase):
    """导出定义默认口径。"""

    def test_default_permission_and_no_masked_fields(self) -> None:
        """缺省入口权限为下载码，且不声明敏感列。"""
        definition = _ExportDefinition()

        assert definition.export_permission == "export:download"
        assert dict(definition.masked_fields) == {}
        assert isinstance(definition.columns, ConcurrentStableFrozenList)


class TestExportDefinitionRegistry(UnitCase):
    """注册表登记拒绝分支与读取。"""

    def test_register_and_read_back(self) -> None:
        """登记成功后按业务标识取用，全量快照为只读副本。"""
        registry = ExportDefinitionRegistry()
        definition = _ExportDefinition(masked=ConcurrentStableDict[str, str]({"phone": "phone"}))

        registry.register(definition)

        assert registry.get("demo") is definition
        assert registry.get("missing") is None
        assert dict(registry.all()) == {"demo": definition}

    def test_rejects_illegal_biz(self) -> None:
        """业务标识必须小写字母开头（路径段口径）。"""
        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(biz="Demo"))

    def test_rejects_duplicate_biz(self) -> None:
        """同一业务标识不得重复登记。"""
        registry = ExportDefinitionRegistry()
        registry.register(_ExportDefinition())

        with pytest.raises(ValueError):
            registry.register(_ExportDefinition())

    def test_rejects_empty_title(self) -> None:
        """标题为空即拒（文件名前缀与 PDF 标题都要用它）。"""
        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(title=" "))

    def test_rejects_empty_columns(self) -> None:
        """空列集即拒。"""
        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(columns=ConcurrentStableFrozenList()))

    def test_rejects_duplicate_column_key(self) -> None:
        """列键重复即拒。"""
        columns = ConcurrentStableFrozenList(
            (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="name", title="名称"))
        )

        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(columns=columns))

    def test_rejects_duplicate_column_title(self) -> None:
        """列标题重复即拒（表头即列定位依据）。"""
        columns = ConcurrentStableFrozenList(
            (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="full_name", title="姓名"))
        )

        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(columns=columns))

    def test_rejects_masked_field_outside_columns(self) -> None:
        """脱敏字段必须在列集内（否则声明了掩码却永不命中）。"""
        masked = ConcurrentStableDict[str, str]({"id_card": "id"})

        with pytest.raises(ValueError):
            ExportDefinitionRegistry().register(_ExportDefinition(masked=masked))


class TestExportQueryParams(UnitCase):
    """未识别参数与选中集合的只读装配。"""

    def test_params_and_ids_are_immutable_snapshots(self) -> None:
        """透传参数与选中集合为不可变快照（定义只读消费）。"""
        query = ExportQuery(
            params=ConcurrentStableFrozenDict[str, str]({"dept": "1"}),
            ids=ConcurrentStableFrozenList((9, 8)),
        )

        assert dict(query.params) == {"dept": "1"}
        assert list(query.ids) == [9, 8]
        assert cast("object", query.status) is None
