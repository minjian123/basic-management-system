"""字典域内建查询提供者（Kiwi 2773）：清单项与只读查询（关键字 + 分页归一）。

为什么钉住：这是高级查询 `target=business` 的默认提供者——分页参数必须归一（页码自 1、页长 1~100），
否则前端传 `size=1000` 会让一次查询拖垮接口；缺 `data_source_key` 必须报参数错而不是静默查空。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOperatorIssue=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.dict.base import BaseDataSource, DictBatchQuery, DictBatchResult, DictItem, DictQuery, DictTypeResult
from bms_core.dict.providers import PAGE_SIZE_MAX, BuiltinDictQueryProvider
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2773)


class _Source(BaseDataSource):
    """固定五条条目的取数实现（供分页断言）。"""

    auto_register = False

    def __init__(self) -> None:
        self.queries: ConcurrentStableList[DictQuery] = ConcurrentStableList()

    async def by_type(self, query: DictQuery) -> DictTypeResult:
        """返回五条固定条目（记录入参）。"""
        self.queries.append(query)
        items = ConcurrentStableList(
            DictItem(
                id=index,
                value=f"v{index}",
                label=f"标签{index}",
                code=f"c{index}",
                sort=index,
            )
            for index in range(1, 6)
        )
        return DictTypeResult(version=1, items=items, total=len(items))

    async def batch(self, query: DictBatchQuery) -> DictBatchResult:
        """未使用。"""
        return DictBatchResult()


def _params(**values: object) -> ConcurrentStableDict[str, object]:
    """构造查询参数。

    Args:
        **values: 参数字段。

    Returns:
        ConcurrentStableDict[str, object]: 参数映射。
    """
    return ConcurrentStableDict(values)


class TestMetadata(UnitCase):
    """提供者元信息（发现—选择—调用链的发现端）。"""

    async def test_key_describe_and_info(self) -> None:
        """标识 `builtin`、描述非空、清单项含参数 schema 子集。"""
        provider = BuiltinDictQueryProvider(source=_Source())

        assert provider.key == "builtin"
        assert "字典条目查询" in provider.describe()
        info = provider.info()
        assert (info.key, info.target) == ("builtin", "business")
        assert list(info.data_source_keys) == []
        schema = info.param_schema
        assert schema["required"] == ["data_source_key"]
        assert "page" in schema["properties"]


class TestQuery(UnitCase):
    """只读查询：必填校验、关键字过滤与分页归一。"""

    async def test_missing_data_source_key_raises(self) -> None:
        """缺 `data_source_key` 抛参数错（不发起查询）。"""
        source = _Source()

        with pytest.raises(ParamError, match="缺少 data_source_key"):
            await BuiltinDictQueryProvider(source=source).query(_params())

        assert list(source.queries) == []

    async def test_blank_data_source_key_raises(self) -> None:
        """空字符串同样视为缺失。"""
        with pytest.raises(ParamError):
            await BuiltinDictQueryProvider(source=_Source()).query(_params(data_source_key=""))

    async def test_first_page_defaults(self) -> None:
        """缺省第一页、页长 20；总数与命中数一致。"""
        result = await BuiltinDictQueryProvider(source=_Source()).query(_params(data_source_key="role"))

        assert result.total == 5
        assert [row["value"] for row in result.rows] == ["v1", "v2", "v3", "v4", "v5"]
        assert result.rows[0]["label"] == "标签1"
        assert result.rows[0]["color"] is None

    async def test_keyword_filters_across_label_value_and_code(self) -> None:
        """关键字命中 label / value / code 任一处即保留；首尾空白被忽略。"""
        provider = BuiltinDictQueryProvider(source=_Source())

        by_label = await provider.query(_params(data_source_key="role", keyword=" 标签2 "))
        assert [row["value"] for row in by_label.rows] == ["v2"]

        by_code = await provider.query(_params(data_source_key="role", keyword="c3"))
        assert [row["value"] for row in by_code.rows] == ["v3"]

        blank = await provider.query(_params(data_source_key="role", keyword="   "))
        assert blank.total == 5

    async def test_pagination_uses_page_and_capped_size(self) -> None:
        """页码自 1、页长封顶 100；非法值回落默认。"""
        provider = BuiltinDictQueryProvider(source=_Source())

        second = await provider.query(_params(data_source_key="role", page="2", size="2"))
        assert [row["value"] for row in second.rows] == ["v3", "v4"]
        assert second.total == 5

        capped = await provider.query(_params(data_source_key="role", size=1000))
        assert len(capped.rows) == 5
        assert PAGE_SIZE_MAX == 100

        fallback = await provider.query(_params(data_source_key="role", page=True, size="abc"))
        assert [row["value"] for row in fallback.rows] == ["v1", "v2", "v3", "v4", "v5"]

    async def test_page_beyond_range_returns_empty_rows(self) -> None:
        """页码越界返回空行但总数仍为命中数。"""
        result = await BuiltinDictQueryProvider(source=_Source()).query(_params(data_source_key="role", page=9, size=2))

        assert list(result.rows) == []
        assert result.total == 5
