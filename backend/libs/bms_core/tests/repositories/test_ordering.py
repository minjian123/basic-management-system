"""排序与键集谓词的公共实现（Kiwi 2754）：NULL 恒末位、主键兜底、内存 / SQL 同口径。

为什么钉住：内存基线与数据库实现必须对同一排序得同一结果，否则「测试过、线上错」。这里钉四件事：
① ORDER BY 先按 `IS NULL` 升序（把空值整体压到末尾，跨方言不依赖 `NULLS LAST`），再按方向排序，最后补主键兜底；
② 键集续查谓词是「前缀相等 + 当前位更大」的逐位或，末尾再补「全等 + 主键更大」；
③ 内存排序用「类型分桶 + 值」作键，混合类型不抛 `TypeError`，空值单独沉底；
④ 可排序字段必须有索引（主键 / 表级索引 / 单列唯一约束），否则配置期就报错。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import ConfigError
from bms_core.listing.models import SysQueryScheme
from bms_core.repositories import ordering as ordering_module
from bms_core.repositories.ordering import (
    assert_sortable_fields_indexed,
    is_after_cursor,
    keyset_condition,
    order_criteria,
    sort_items,
)
from bms_core.schemas.sorting import SortDirection, SortSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2754)

_METADATA = MetaData()
_TABLE = Table(
    "probe",
    _METADATA,
    Column("id", Integer, primary_key=True),
    Column("name", String(32)),
    Column("score", Integer),
)


class _AliasBase(DeclarativeBase):
    """测试专用声明基类（独立元数据，不并入全局 `Base`）。"""


class _AliasModel(_AliasBase):
    """属性名与 DB 列名不同的探针模型（`alias` → 列 `code`）。"""

    __tablename__ = "probe_alias"
    __table_args__ = (UniqueConstraint("code", name="uq_probe_alias_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alias: Mapped[str] = mapped_column("code", String(8))


def _resolve(field: str) -> object:
    """按字段名解析模型列。

    Args:
        field: 字段名。

    Returns:
        object: 列对象（未知字段为 None）。
    """
    return _TABLE.c.get(field)


@dataclass(frozen=True)
class _Row:
    """内存排序条目。"""

    id: int
    name: str | None = None
    score: int | None = None


class TestOrderCriteria(UnitCase):
    """ORDER BY 元素构造。"""

    async def test_empty_sort_still_adds_id(self) -> None:
        """无排序规格时仍补主键兜底（保证稳定序）。"""
        criteria = order_criteria(ConcurrentStableList(), resolve=_resolve, id_column=_TABLE.c.id)

        assert len(criteria) == 1

    async def test_null_first_then_direction(self) -> None:
        """每字段先 `IS NULL` 升序、再按方向；用主键时不再追加兜底。"""
        criteria = order_criteria(
            ConcurrentStableList([SortSpec(field="name", direction=SortDirection.DESC)]),
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        assert len(criteria) == 3
        assert "IS NULL" in str(criteria[0])
        assert "DESC" in str(criteria[1]).upper()

    async def test_unknown_field_is_skipped(self) -> None:
        """白名单外 / 非映射列直接跳过。"""
        criteria = order_criteria(
            ConcurrentStableList([SortSpec(field="ghost")]), resolve=_resolve, id_column=_TABLE.c.id
        )

        assert len(criteria) == 1

    async def test_id_field_does_not_duplicate_fallback(self) -> None:
        """排序键已含主键时不再追加兜底（避免重复列）。"""
        criteria = order_criteria(ConcurrentStableList([SortSpec(field="id")]), resolve=_resolve, id_column=_TABLE.c.id)

        assert len(criteria) == 2


class TestKeysetCondition(UnitCase):
    """键集续查谓词。"""

    async def test_single_key_condition(self) -> None:
        """单键：当前位更大 或 全等且主键更大。"""
        condition = keyset_condition(
            ConcurrentStableList([SortSpec(field="score")]),
            ConcurrentStableList([("score", "asc")]),
            ConcurrentStableList[object]([10]),
            2,
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        text = str(condition)
        assert "OR" in text.upper()
        assert ">" in text

    async def test_desc_direction_flips_comparison(self) -> None:
        """方向取自游标指纹；降序用 `<`。"""
        condition = keyset_condition(
            ConcurrentStableList([SortSpec(field="score", direction=SortDirection.DESC)]),
            ConcurrentStableList([("score", "desc")]),
            ConcurrentStableList[object]([10]),
            2,
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        assert "<" in str(condition)

    async def test_null_cursor_value_has_no_successor(self) -> None:
        """游标键值为空时该位无更大者（空值组已到末尾）。"""
        condition = keyset_condition(
            ConcurrentStableList([SortSpec(field="name")]),
            ConcurrentStableList([("name", "asc")]),
            ConcurrentStableList[object]([None]),
            2,
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        assert len(str(condition)) > 0

    async def test_unknown_field_raises_config_error(self) -> None:
        """声明的排序字段不在映射列内即配置错（声明与游标不一致）。"""
        with pytest.raises(ConfigError, match="不在可排序列"):
            keyset_condition(
                ConcurrentStableList([SortSpec(field="ghost")]),
                ConcurrentStableList([("ghost", "asc")]),
                ConcurrentStableList[object]([1]),
                1,
                resolve=_resolve,
                id_column=_TABLE.c.id,
            )

    async def test_missing_fingerprint_position_falls_back(self) -> None:
        """指纹比排序规格短时，缺失位的方向回落生效规格。"""
        condition = keyset_condition(
            ConcurrentStableList([SortSpec(field="score", direction=SortDirection.DESC)]),
            ConcurrentStableList(),
            ConcurrentStableList[object]([10]),
            1,
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        assert "<" in str(condition)

    async def test_direction_falls_back_when_fingerprint_invalid(self) -> None:
        """指纹缺失 / 非法时回落生效规格方向。"""
        condition = keyset_condition(
            ConcurrentStableList([SortSpec(field="score", direction=SortDirection.DESC)]),
            ConcurrentStableList([("score", "weird")]),
            ConcurrentStableList[object]([10]),
            1,
            resolve=_resolve,
            id_column=_TABLE.c.id,
        )

        assert "<" in str(condition)


class TestSortItems(UnitCase):
    """内存排序：方向、NULL 沉底与主键兜底。"""

    async def test_ascending_with_nulls_last(self) -> None:
        """升序时空值沉底（与 SQL 同口径）。"""
        rows = ConcurrentStableList([_Row(1, "b"), _Row(2, None), _Row(3, "a")])

        ordered = sort_items(
            rows,
            ConcurrentStableList([SortSpec(field="name", direction=SortDirection.ASC)]),
            id_of=lambda item: item.id,
        )

        assert [item.id for item in ordered] == [3, 1, 2]

    async def test_descending_with_nulls_last(self) -> None:
        """降序时空值同样沉底（不是浮到最前）。"""
        rows = ConcurrentStableList([_Row(1, "b"), _Row(2, None), _Row(3, "a")])

        ordered = sort_items(
            rows,
            ConcurrentStableList([SortSpec(field="name", direction=SortDirection.DESC)]),
            id_of=lambda item: item.id,
        )

        assert [item.id for item in ordered] == [1, 3, 2]

    async def test_stable_by_id_without_sort(self) -> None:
        """无规格时按主键升序（稳定序）。"""
        rows = ConcurrentStableList([_Row(3), _Row(1), _Row(2)])

        assert [item.id for item in sort_items(rows, ConcurrentStableList(), id_of=lambda item: item.id)] == [1, 2, 3]

    async def test_mixed_types_do_not_raise(self) -> None:
        """混合类型按分桶比较（不抛 TypeError）。"""

        class _Mix:
            def __init__(self, item_id: int, value: object) -> None:
                self.id = item_id
                self.value = value

        rows = ConcurrentStableList([_Mix(1, 1), _Mix(2, "a"), _Mix(3, True), _Mix(4, 2.5)])

        ordered = sort_items(
            rows,
            ConcurrentStableList([SortSpec(field="value", direction=SortDirection.ASC)]),
            id_of=lambda item: item.id,
        )

        assert len(ordered) == 4


class TestIsAfterCursor(UnitCase):
    """内存键集判定与 SQL 谓词同义。"""

    async def test_null_handling(self) -> None:
        """空值组：双方皆空继续比下一位；当前空为「在后」、游标空为「在前」。"""
        sort = ConcurrentStableList([SortSpec(field="name", direction=SortDirection.ASC)])

        assert is_after_cursor(_Row(2, None), sort, ConcurrentStableList[object]([None]), 1, id_of=lambda i: i.id)
        assert not is_after_cursor(_Row(2, "a"), sort, ConcurrentStableList[object]([None]), 1, id_of=lambda i: i.id)
        assert is_after_cursor(_Row(2, None), sort, ConcurrentStableList[object](["a"]), 1, id_of=lambda i: i.id)

    async def test_value_comparison_respects_direction(self) -> None:
        """非空值按方向比较。"""
        asc = ConcurrentStableList([SortSpec(field="score", direction=SortDirection.ASC)])
        desc = ConcurrentStableList([SortSpec(field="score", direction=SortDirection.DESC)])

        assert is_after_cursor(_Row(1, None, 20), asc, ConcurrentStableList[object]([10]), 0, id_of=lambda i: i.id)
        assert is_after_cursor(_Row(1, None, 5), desc, ConcurrentStableList[object]([10]), 0, id_of=lambda i: i.id)

    async def test_equal_values_fall_back_to_id(self) -> None:
        """排序键全等时以主键定序。"""
        sort = ConcurrentStableList([SortSpec(field="score", direction=SortDirection.ASC)])

        assert is_after_cursor(_Row(5, None, 10), sort, ConcurrentStableList[object]([10]), 3, id_of=lambda i: i.id)
        assert not is_after_cursor(_Row(2, None, 10), sort, ConcurrentStableList[object]([10]), 3, id_of=lambda i: i.id)

    async def test_incomparable_values_treated_as_equal(self) -> None:
        """类型不可比视为相等（不抛错，落到主键兜底）。"""
        sort = ConcurrentStableList([SortSpec(field="score", direction=SortDirection.ASC)])

        assert is_after_cursor(_Row(9, None, "x"), sort, ConcurrentStableList[object]([10]), 1, id_of=lambda i: i.id)


class TestIndexCheck(UnitCase):
    """可排序字段必须有索引。"""

    async def test_indexed_field_passes(self) -> None:
        """表级索引列可排序。"""
        assert_sortable_fields_indexed(SysQueryScheme, ConcurrentStableSet({"target", "field_key", "status", "scope"}))

    async def test_primary_key_passes(self) -> None:
        """主键可排序。"""
        assert_sortable_fields_indexed(SysQueryScheme, ConcurrentStableSet({"id"}))

    async def test_unindexed_field_raises(self) -> None:
        """缺索引字段即配置错（建索引或移出白名单）。"""
        with pytest.raises(ConfigError, match="可排序字段缺索引"):
            assert_sortable_fields_indexed(SysQueryScheme, ConcurrentStableSet({"name"}))

    async def test_mapper_attribute_maps_to_column_name(self) -> None:
        """ORM 属性名与 DB 列名不同时按 mapper 映射判定（`alias` → `code`）。"""
        assert_sortable_fields_indexed(_AliasModel, ConcurrentStableSet({"alias"}))

    async def test_model_without_table_raises(self) -> None:
        """非 ORM 模型即配置错。"""

        class _Plain:
            pass

        with pytest.raises(ConfigError, match="无 __table__"):
            assert_sortable_fields_indexed(_Plain, ConcurrentStableSet({"id"}))

    async def test_single_column_unique_constraint_counts_as_index(self) -> None:
        """单列唯一约束视为索引；复合唯一约束不算。"""
        metadata = MetaData()
        table = Table(
            "probe_uq",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("code", String(8), unique=True),
            Column("a", String(8)),
            Column("b", String(8)),
        )
        table.append_constraint(UniqueConstraint("a", "b", name="uq_pair"))
        model = type("_Probe", (), {"__table__": metadata.tables["probe_uq"]})

        assert_sortable_fields_indexed(model, ConcurrentStableSet({"code"}))

        with pytest.raises(ConfigError, match="可排序字段缺索引"):
            assert_sortable_fields_indexed(model, ConcurrentStableSet({"a"}))

    async def test_value_key_buckets(self) -> None:
        """排序键分桶覆盖布尔 / 整数 / 浮点 / 文本 / 时间 / 其它。"""
        from datetime import UTC, date, datetime

        assert ordering_module._value_key(None)[0] == "~"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(True)[0] == "b"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(1)[0] == "i"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(1.5)[0] == "f"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key("x")[0] == "s"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(datetime.now(UTC))[0] == "t"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(date.today())[0] == "d"  # pyright: ignore[reportPrivateUsage]
        assert ordering_module._value_key(object())[0] == "o"  # pyright: ignore[reportPrivateUsage]
