"""筛选契约（Kiwi 2700）：条件序列化口径、多值 / 区间 / 空值三形态与操作符白名单同源。

为什么逐条钉住：筛选序列化是「前端把条件拼成查询串、后端再解回来」的**唯一约定**。
`between` 写成 `{field}_start` / `{field}_end`、`in` 用逗号连接、`is_null` 用 `{field}_is_null=1`——
任一处口径漂移，前端发的条件后端解不出来，表现是「筛选框选了但列表没变」，
不报错、只错数据。操作符白名单与数据范围同源（`SCOPE_OPERATORS`），两处各写一份必然漂移。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.filters import (
    FILTER_MULTI_SEPARATOR,
    FILTER_OPERATORS,
    BaseFilterQuery,
    FilterSpec,
    serialize_filters,
)
from bms_core.scope.base import SCOPE_OPERATORS
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2700)


class TestOperatorWhitelist(UnitCase):
    """操作符白名单：与数据范围同源，避免两处漂移。"""

    async def test_operators_reuse_scope_operators(self) -> None:
        """筛选操作符即数据范围操作符（同一份清单，不是副本）。"""
        assert list(FILTER_OPERATORS) == list(SCOPE_OPERATORS)

    async def test_operator_set_is_the_eleven_contract(self) -> None:
        """十一种操作符稳定（增删即改契约，前端条件编辑器同步失效）。"""
        assert len(FILTER_OPERATORS) == 11
        assert "is_not_null" in FILTER_OPERATORS
        assert "between" in FILTER_OPERATORS


class TestSerialize(UnitCase):
    """单条条件序列化：按操作符分派到三种查询参数形态。"""

    async def test_between_uses_start_and_end_keys(self) -> None:
        """区间拆成 `{field}_start` / `{field}_end`（单边可空由值本身表达）。"""
        params = FilterSpec(field="created_at", operator="between", value=["2026-01-01", "2026-02-01"]).serialize()

        assert dict(params) == {"created_at_start": "2026-01-01", "created_at_end": "2026-02-01"}

    async def test_between_with_wrong_arity_falls_through(self) -> None:
        """区间值不是两项时不猜另一半，原样带值（由服务端报参数非法，不静默补空）。"""
        params = FilterSpec(field="created_at", operator="between", value=["2026-01-01"]).serialize()

        assert dict(params) == {"created_at": ["2026-01-01"]}

    async def test_multi_value_is_comma_joined(self) -> None:
        """`in` 多值逗号连接（沿用《API接口规范》的参数口径）。"""
        params = FilterSpec(field="status", operator="in", value=["a", "b"]).serialize()

        assert dict(params) == {"status": f"a{FILTER_MULTI_SEPARATOR}b"}

    async def test_not_in_is_comma_joined(self) -> None:
        """`not_in` 与 `in` 同口径（两者只差语义方向）。"""
        params = FilterSpec(field="status", operator="not_in", value=["a", "b"]).serialize()

        assert dict(params) == {"status": "a,b"}

    async def test_null_operators_use_flag_keys(self) -> None:
        """空值判定用 `{field}_is_null=1` / `{field}_is_not_null=1`（不占字段本身的值位）。"""
        assert dict(FilterSpec(field="remark", operator="is_null").serialize()) == {"remark_is_null": "1"}
        assert dict(FilterSpec(field="remark", operator="is_not_null").serialize()) == {"remark_is_not_null": "1"}

    async def test_plain_operator_keeps_field_key(self) -> None:
        """其余操作符（`eq` / `like` / `gt` …）字段名直传。"""
        assert dict(FilterSpec(field="status", value="enabled").serialize()) == {"status": "enabled"}

    async def test_list_value_with_plain_operator_keeps_value(self) -> None:
        """`eq` 配数组值时不拼逗号（多值语义只属 `in` / `not_in`）。"""
        assert dict(FilterSpec(field="status", value=["a", "b"]).serialize()) == {"status": ["a", "b"]}

    async def test_default_operator_is_eq(self) -> None:
        """缺省操作符为 `eq`。"""
        assert FilterSpec(field="status").operator == "eq"


class TestSerializeFilters(UnitCase):
    """条件列表合并：同名字段后者覆盖，顺序稳定。"""

    async def test_merge_keeps_last_value_for_same_key(self) -> None:
        """同名字段后者覆盖（与查询串解析语义一致，避免出现两份互相矛盾的值）。"""
        filters = ConcurrentStableList[FilterSpec](
            [FilterSpec(field="status", value="a"), FilterSpec(field="status", value="b")]
        )

        assert dict(serialize_filters(filters)) == {"status": "b"}

    async def test_merge_keeps_distinct_keys(self) -> None:
        """不同字段各自保留。"""
        filters = ConcurrentStableList[FilterSpec](
            [FilterSpec(field="status", value="a"), FilterSpec(field="name", operator="like", value="张")]
        )

        assert isinstance(serialize_filters(filters), ConcurrentStableDict)
        assert dict(serialize_filters(filters)) == {"status": "a", "name": "张"}


class TestBaseFilterQuery(UnitCase):
    """列表筛选请求契约：条件 + 关键字。"""

    async def test_query_params_include_keyword(self) -> None:
        """关键字非空时并入查询参数（空关键字不传，避免空串模糊全表）。"""
        query = BaseFilterQuery(
            keyword="张三", filters=ConcurrentStableList[FilterSpec]([FilterSpec(field="status", value="a")])
        )

        assert dict(query.to_query_params()) == {"status": "a", "keyword": "张三"}

    async def test_empty_keyword_is_omitted(self) -> None:
        """空关键字不写入参数。"""
        query = BaseFilterQuery(filters=ConcurrentStableList[FilterSpec]([FilterSpec(field="status", value="a")]))

        assert "keyword" not in query.to_query_params()

    async def test_defaults_are_empty(self) -> None:
        """缺省无关键字、无条件。"""
        query = BaseFilterQuery()

        assert query.keyword is None
        assert len(query.filters) == 0
