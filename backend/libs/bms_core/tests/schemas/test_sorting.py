"""排序契约（Kiwi 2713）：`order_by` / `order` 解析、方向回退、去重与白名单过滤。

为什么逐条钉住：列表接口的用户输入是「逗号分隔字段 + 位置对应的方向数组」，两者长度天然会对不上
（前端只给 `order_by`、或方向少给一项），本模块的口径是**不回错、只回退**——缺位 / 非法方向一律降序，
字段去重保留首次。方向铺错会让「最近创建」变成「最早创建」，这类错在页面上完全看不出来，
所以按输入形态逐格断言。白名单过滤则是安全边界：白名单外字段必须被丢掉，否则用户能按任意列排序。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.schemas.sorting import BaseSortQuery, SortDirection, SortSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2713)

_WHITELIST: ConcurrentStableSet[str] = ConcurrentStableSet[str]({"status", "created_at"})


def _pairs(specs: ConcurrentStableList[SortSpec]) -> ConcurrentStableList[tuple[str, str]]:
    """把规格列表压成 `(字段, 方向值)` 序列便于断言。

    Args:
        specs: 排序规格列表。

    Returns:
        ConcurrentStableList[tuple[str, str]]: 扁平序列。
    """
    return ConcurrentStableList((spec.field, spec.direction.value) for spec in specs)


class TestDirection(UnitCase):
    """方向取值与回退口径。"""

    async def test_enum_values_are_wire_values(self) -> None:
        """枚举值即传输值（前端按字面量比对，改值等于改契约）。"""
        assert tuple((member.name, member.value) for member in SortDirection) == (("ASC", "asc"), ("DESC", "desc"))

    async def test_parse_lowercases_direction(self) -> None:
        """大小写不敏感：`ASC` 归一化为升序。"""
        assert list(_pairs(SortSpec.parse("status", ConcurrentStableList[str](["ASC"])))) == [("status", "asc")]

    async def test_illegal_direction_falls_back_to_desc(self) -> None:
        """非法方向回退降序（不回错，避免一处拼错整页 500）。"""
        assert list(_pairs(SortSpec.parse("status", ConcurrentStableList[str](["sideways"])))) == [("status", "desc")]

    async def test_missing_direction_falls_back_to_desc(self) -> None:
        """方向数组缺位回退降序（前端只传 `order_by` 是最常见形态）。"""
        assert list(_pairs(SortSpec.parse("status,created_at", ConcurrentStableList[str](["asc"])))) == [
            ("status", "asc"),
            ("created_at", "desc"),
        ]

    async def test_absent_order_by_yields_no_specs(self) -> None:
        """空 / `None` 的 `order_by` 表示不排序（不是「按空字段排序」）。"""
        assert len(SortSpec.parse(None)) == 0
        assert len(SortSpec.parse("")) == 0


class TestParse(UnitCase):
    """字段解析：去空白、跳过空段、去重保留首次。"""

    async def test_trims_and_skips_empty_segments(self) -> None:
        """逗号分段去首尾空白，空段跳过（`a, ,b` 不产生空字段名规格）。"""
        assert list(_pairs(SortSpec.parse(" status , , created_at "))) == [("status", "desc"), ("created_at", "desc")]

    async def test_duplicate_field_keeps_first(self) -> None:
        """同一字段重复出现只保留首次（后者覆盖会造成「方向取决于书写顺序」的歧义）。"""
        specs = SortSpec.parse("status,created_at,status", ConcurrentStableList[str](["desc", "asc", "asc"]))

        assert list(_pairs(specs)) == [("status", "desc"), ("created_at", "asc")]

    async def test_allowed_filters_by_whitelist(self) -> None:
        """白名单外字段被丢掉（否则用户可按任意列排序，绕过索引与权限语义）。"""
        specs = SortSpec.parse("status,secret_column")

        assert list(_pairs(SortSpec.allowed(specs, _WHITELIST))) == [("status", "desc")]

    async def test_allowed_keeps_order(self) -> None:
        """过滤后保持原顺序（排序优先级由书写顺序决定）。"""
        specs = SortSpec.parse("secret,created_at,status")

        assert list(_pairs(SortSpec.allowed(specs, _WHITELIST))) == [("created_at", "desc"), ("status", "desc")]


class TestBaseSortQuery(UnitCase):
    """请求契约：`specs()` 在有 / 无白名单两条路径上的口径。"""

    async def test_specs_without_whitelist(self) -> None:
        """内部可信调用不传白名单时不做过滤（用户输入禁止走此路径）。"""
        query = BaseSortQuery(order_by="status", order=ConcurrentStableList[str](["asc"]))

        assert list(_pairs(query.specs())) == [("status", "asc")]

    async def test_specs_with_whitelist_drops_unknown(self) -> None:
        """带白名单时过滤白名单外字段。"""
        query = BaseSortQuery(order_by="status,secret")

        assert list(_pairs(query.specs(_WHITELIST))) == [("status", "desc")]

    async def test_defaults_are_empty(self) -> None:
        """缺省不排序、方向数组为空。"""
        query = BaseSortQuery()

        assert query.order_by is None
        assert query.order is None
        assert len(query.specs()) == 0

    async def test_order_array_parsed_into_collection(self) -> None:
        """方向数组字段落插入序集合类（契约集合口径）。"""
        query = BaseSortQuery(order=ConcurrentStableList[str](["asc"]))

        assert isinstance(query.order, ConcurrentStableList)

    async def test_invalid_field_type_is_rejected(self) -> None:
        """`order` 必须是字符串数组（数字会让下游 `lower()` 直接抛错）。"""
        with pytest.raises(Exception, match="valid string"):
            BaseSortQuery.model_validate({"order": [1]})
