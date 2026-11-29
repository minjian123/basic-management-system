"""字典高级查询（Kiwi 2774）：固定字段 schema、条件引擎白名单与全部操作符、分页与业务提供者。

为什么钉住：条件引擎接收的是前端直接传来的 JSON 树——字段 / 操作符必须走白名单（否则会变成
「任意属性读取 + 任意比较」），嵌套深度必须封顶（否则深树递归打爆栈），分页参数必须归一
（`size=100000` 会一次拉空整表）。`target=business` 未注册提供者要报 404 语义错，不能静默查空。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import NotFoundError, ParamError
from bms_core.dict import query as query_module
from bms_core.dict.base import BaseDataSource, DictBatchQuery, DictBatchResult, DictItem, DictQuery, DictTypeResult
from bms_core.dict.query import (
    DICT_ADV_MAX_DEPTH,
    DICT_ADV_PAGE_SIZE_MAX,
    DICT_OPERATORS_BY_TYPE,
    DictAdvQueryPayload,
    DictQueryService,
)
from bms_core.query.base import BaseQueryProvider, BaseQueryProviderRegistry, QueryResult
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2774)


class _Source(BaseDataSource):
    """固定五条条目的取数实现。"""

    auto_register = False

    async def by_type(self, query: DictQuery) -> DictTypeResult:
        """回五条固定条目。"""
        statuses = ("enabled", "disabled", "enabled", "disabled", "enabled")
        labels = ("甲", "乙", "丙", "丁", "戊")
        items = ConcurrentStableList(
            DictItem(
                id=index,
                value=f"v{index}",
                label=labels[index - 1],
                code=f"c{index}",
                parent_id=None if index % 2 else 1,
                sort=index,
                status=statuses[index - 1],
            )
            for index in range(1, 6)
        )
        return DictTypeResult(version=1, items=items, total=len(items))

    async def batch(self, query: DictBatchQuery) -> DictBatchResult:
        """未使用。"""
        return DictBatchResult()


class _Provider(BaseQueryProvider):
    """记录入参并回固定行的业务查询提供者。"""

    def __init__(self, provider_key: str = "builtin") -> None:
        self._key = provider_key
        self.params: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    @property
    def key(self) -> str:
        """提供者标识。"""
        return self._key

    def describe(self) -> str:
        """提供者说明。"""
        return "用例提供者"

    async def query(self, params: ConcurrentStableDict[str, object]) -> QueryResult:
        """记录入参并回一行。"""
        self.params.append(ConcurrentStableDict(params))
        return QueryResult(rows=ConcurrentStableFrozenList((ConcurrentStableFrozenDict({"value": "biz-1"}),)), total=1)


class _Registry(BaseQueryProviderRegistry):
    """最小查询提供者注册表。"""

    auto_register = False

    @classmethod
    def _provider_key(cls, provider: BaseQueryProvider) -> str:
        """注册项键取提供者标识。"""
        return provider.key


def _service() -> DictQueryService:
    """构造字典高级查询服务。

    Returns:
        DictQueryService: 服务实例。
    """
    return DictQueryService(source=_Source())


def _group(*children: object, logic: str = "AND") -> ConcurrentStableDict[str, object]:
    """构造条件组。

    Args:
        *children: 子条件项。
        logic: 逻辑（AND / OR）。

    Returns:
        ConcurrentStableDict[str, object]: 条件组。
    """
    return ConcurrentStableDict({"logic": logic, "children": list(children)})


def _cond(field: str, operator: str, value: object = None) -> ConcurrentStableDict[str, object]:
    """构造单个条件项。

    Args:
        field: 字段。
        operator: 操作符。
        value: 条件值。

    Returns:
        ConcurrentStableDict[str, object]: 条件项。
    """
    return ConcurrentStableDict({"field": field, "operator": operator, "value": value})


async def _ids(service: DictQueryService, conditions: ConcurrentStableDict[str, object]) -> ConcurrentStableList[int]:
    """按条件查询并返回命中条目主键。

    Args:
        service: 服务实例。
        conditions: 条件组。

    Returns:
        ConcurrentStableList[int]: 命中条目序号（按条目顺序）。
    """
    result = await service.advanced_query("role", DictAdvQueryPayload(conditions=conditions))
    return ConcurrentStableList(int(item.value[1:]) for item in result.items)


class TestAttrs(UnitCase):
    """固定字段 schema（无扩展属性表）。"""

    async def test_lists_five_fixed_fields_in_order(self) -> None:
        """五个固定字段按声明顺序，类型与操作符取自映射表。"""
        attrs = await _service().load_attrs("role")

        assert [attr.attr_key for attr in attrs] == ["value", "label", "code", "sort", "status"]
        assert [attr.data_type for attr in attrs] == ["text", "text", "text", "number", "enum"]
        assert list(attrs[0].operators) == list(DICT_OPERATORS_BY_TYPE["text"])
        assert attrs[0].scope == "platform"
        assert list(attrs[0].options) == []


class TestConditionEngine(UnitCase):
    """条件引擎：全部操作符、AND / OR 组合与分页。"""

    async def test_without_conditions_returns_all(self) -> None:
        """无条件即全量（按条目顺序分页）。"""
        result = await _service().advanced_query("role", DictAdvQueryPayload())

        assert result.total == 5
        assert [item.value for item in result.items] == ["v1", "v2", "v3", "v4", "v5"]
        assert (result.page, result.size) == (1, 20)

    async def test_pagination_normalises_page_and_size(self) -> None:
        """页码自 1、页长封顶 100；越界页返回空但总数不变。"""
        service = _service()

        page2 = await service.advanced_query("role", DictAdvQueryPayload(page=2, size=2))
        assert [item.value for item in page2.items] == ["v3", "v4"]

        clamped = await service.advanced_query("role", DictAdvQueryPayload(page=0, size=1000))
        assert clamped.page == 1
        assert clamped.size == DICT_ADV_PAGE_SIZE_MAX
        assert clamped.total == 5

        beyond = await service.advanced_query("role", DictAdvQueryPayload(page=9, size=2))
        assert list(beyond.items) == []

    async def test_text_operators(self) -> None:
        """文本：eq / ne / contains / not_contains / starts_with / in / not_in。"""
        service = _service()

        assert list(await _ids(service, _group(_cond("label", "eq", "丙")))) == [3]
        assert list(await _ids(service, _group(_cond("code", "ne", "c1")))) == [2, 3, 4, 5]
        assert list(await _ids(service, _group(_cond("value", "contains", "vv")))) == []
        assert list(await _ids(service, _group(_cond("value", "starts_with", "v1")))) == [1]
        assert list(await _ids(service, _group(_cond("label", "in", ["甲", "戊"])))) == [1, 5]
        assert list(await _ids(service, _group(_cond("label", "not_in", ["甲", "戊"])))) == [2, 3, 4]

    async def test_not_contains(self) -> None:
        """`not_contains` 取反。"""
        assert list(await _ids(_service(), _group(_cond("value", "not_contains", "v1")))) == [2, 3, 4, 5]

    async def test_number_operators(self) -> None:
        """数值：gt / lt / between；非数字值按 0 参与比较。"""
        service = _service()

        assert list(await _ids(service, _group(_cond("sort", "gt", 3)))) == [4, 5]
        assert list(await _ids(service, _group(_cond("sort", "lt", 2)))) == [1]
        assert list(await _ids(service, _group(_cond("sort", "between", [2, 4])))) == [2, 3, 4]
        assert list(await _ids(service, _group(_cond("sort", "gt", "非数字")))) == [1, 2, 3, 4, 5]

    async def test_enum_operators_and_null_checks(self) -> None:
        """枚举：eq / in；`is_null` / `not_null` 按字段是否为空判定。"""
        service = _service()

        assert list(await _ids(service, _group(_cond("status", "eq", "disabled")))) == [2, 4]
        assert list(await _ids(service, _group(_cond("status", "in", ["enabled"])))) == [1, 3, 5]

    async def test_null_operators_on_optional_field(self) -> None:
        """可空字段（未在白名单）不可查；白名单内空值用 `is_null` 判定。"""
        service = _service()

        with pytest.raises(ParamError, match="字段不在白名单"):
            await service.advanced_query("role", DictAdvQueryPayload(conditions=_group(_cond("parent_id", "is_null"))))

    async def test_and_or_nesting(self) -> None:
        """AND / OR 组合与二层嵌套。"""
        service = _service()

        both = _group(_cond("status", "eq", "enabled"), _cond("sort", "gt", 3))
        assert list(await _ids(service, both)) == [5]

        either = _group(_cond("sort", "lt", 2), _cond("sort", "gt", 4), logic="OR")
        assert list(await _ids(service, either)) == [1, 5]

        nested = _group(
            _cond("status", "eq", "disabled"),
            _group(_cond("sort", "lt", 2), _cond("sort", "gt", 3), logic="OR"),
            logic="OR",
        )
        assert list(await _ids(service, nested)) == [1, 2, 4, 5]

    async def test_group_without_children_matches_all(self) -> None:
        """子项缺失 / 空组按「不过滤」处理。"""
        service = _service()

        no_children = ConcurrentStableDict({"logic": "AND"})
        assert list(await _ids(service, no_children)) == [1, 2, 3, 4, 5]
        assert list(await _ids(service, _group())) == [1, 2, 3, 4, 5]


class TestOperatorEdges(UnitCase):
    """操作符边界：可空判定、单值 in、布尔数值、防御分支。"""

    async def test_null_operators_on_whitelist_field(self) -> None:
        """白名单字段恒非空：`is_null` 恒不命中、`not_null` 恒命中。"""
        service = _service()

        assert list(await _ids(service, _group(_cond("code", "is_null")))) == []
        assert len(list(await _ids(service, _group(_cond("code", "not_null"))))) == 5

    async def test_in_operator_accepts_single_value(self) -> None:
        """`in` 传单值即按单元素集合比较（不要求数组）。"""
        assert list(await _ids(_service(), _group(_cond("label", "in", "甲")))) == [1]

    async def test_boolean_condition_value_counts_as_number(self) -> None:
        """布尔条件值按 1 / 0 参与数值比较。"""
        assert list(await _ids(_service(), _group(_cond("sort", "gt", True)))) == [2, 3, 4, 5]
        assert list(await _ids(_service(), _group(_cond("sort", "lt", False)))) == []

    async def test_between_requires_list_value(self) -> None:
        """`between` 传非数组即拒绝（不做隐式切分）。"""
        with pytest.raises(ParamError, match="两个值"):
            await _ids(_service(), _group(_cond("sort", "between", "1,2")))

    async def test_private_compare_rejects_unknown_operator(self) -> None:
        """比较器兜底拒绝白名单外的操作符（防御分支可达）。"""
        with pytest.raises(ParamError, match="不支持的操作符"):
            query_module._compare(1, "like", 1, "text")  # pyright: ignore[reportPrivateUsage]


class TestConditionErrors(UnitCase):
    """条件非法：深度 / 逻辑 / 结构 / 字段 / 操作符 / 取值。"""

    async def test_depth_limit(self) -> None:
        """嵌套超过上限即拒绝。"""
        inner = _group(_cond("sort", "gt", 1))
        middle = _group(_cond("sort", "gt", 1), inner)
        outer = _group(_cond("sort", "gt", 1), middle)

        with pytest.raises(ParamError, match=f"超过 {DICT_ADV_MAX_DEPTH} 层"):
            await _service().advanced_query("role", DictAdvQueryPayload(conditions=outer))

    async def test_illegal_logic(self) -> None:
        """逻辑只支持 AND / OR。"""
        with pytest.raises(ParamError, match="AND / OR"):
            await _service().advanced_query(
                "role", DictAdvQueryPayload(conditions=_group(_cond("sort", "gt", 1), logic="XOR"))
            )

    async def test_illegal_child_structure(self) -> None:
        """子项不是对象即拒绝。"""
        with pytest.raises(ParamError, match="条件项结构非法"):
            await _service().advanced_query(
                "role",
                DictAdvQueryPayload(conditions=ConcurrentStableDict({"logic": "AND", "children": ["bad"]})),
            )

    async def test_unknown_field_and_operator(self) -> None:
        """字段与操作符都走白名单。"""
        service = _service()

        with pytest.raises(ParamError, match="字段不在白名单"):
            await _ids(service, _group(_cond("nope", "eq", "x")))
        with pytest.raises(ParamError, match="不支持的操作符"):
            await _ids(service, _group(_cond("label", "like", "x")))

    async def test_operator_not_applicable_to_type(self) -> None:
        """操作符与字段类型不匹配即拒绝（枚举不支持 gt）。"""
        with pytest.raises(ParamError, match="不适用于"):
            await _ids(_service(), _group(_cond("status", "gt", "a")))

    async def test_illegal_values(self) -> None:
        """`in` / `not_in` 空值、`between` 非双值、模糊匹配空值都拒绝。"""
        service = _service()

        with pytest.raises(ParamError, match="至少一个值"):
            await _ids(service, _group(_cond("label", "in", [])))
        with pytest.raises(ParamError, match="至少一个值"):
            await _ids(service, _group(_cond("label", "in", None)))
        with pytest.raises(ParamError, match="两个值"):
            await _ids(service, _group(_cond("sort", "between", [1])))
        with pytest.raises(ParamError, match="需要文本值"):
            await _ids(service, _group(_cond("label", "contains", None)))


class TestBusinessTarget(UnitCase):
    """`target=business`：提供者注册表解析与参数合并。"""

    async def test_registry_required(self) -> None:
        """缺注册表即参数错（不能静默查空）。"""
        with pytest.raises(ParamError, match="注册表未就绪"):
            await _service().advanced_query("role", DictAdvQueryPayload(target="business"))

    async def test_defaults_to_builtin_provider(self) -> None:
        """未指定提供者时用 `builtin`；参数补 `data_source_key` 与分页。"""
        provider = _Provider()
        registry = _Registry()
        registry.register(provider)

        result = await _service().advanced_query(
            "role", DictAdvQueryPayload(target="business", page=2, size=10), registry=registry
        )

        assert (result.total, result.page, result.size) == (1, 2, 10)
        assert dict(result.rows[0]) == {"value": "biz-1"}
        assert dict(provider.params[0]) == {"data_source_key": "role", "page": 2, "size": 10}

    async def test_explicit_provider_and_params_merge(self) -> None:
        """显式提供者生效；业务参数原样透传、分页以顶层 payload 为准、缺省数据源标识补齐。"""
        provider = _Provider("custom")
        registry = _Registry()
        registry.register(provider)

        await _service().advanced_query(
            "role",
            DictAdvQueryPayload(
                target="business",
                provider="custom",
                params=ConcurrentStableDict({"keyword": "甲", "size": 3}),
                size=50,
            ),
            registry=registry,
        )

        params = provider.params[0]
        assert params["keyword"] == "甲"
        assert params["data_source_key"] == "role"
        assert params["size"] == 50

    async def test_unknown_provider_raises_not_found(self) -> None:
        """未注册提供者按 404 语义抛错（注册表模板方法）。"""
        with pytest.raises(NotFoundError, match="查询提供者不存在"):
            await _service().advanced_query(
                "role", DictAdvQueryPayload(target="business", provider="nope"), registry=_Registry()
            )
