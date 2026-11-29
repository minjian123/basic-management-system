"""作用域过滤中间层（Kiwi 2752）：条件翻译、比较归一、软删与租户叠加。

为什么钉住：这层决定「一条记录在不在我的可见 / 可写范围内」，四类口径最容易出错：
① **数据源维度条件**必须按本表声明的 `scope_columns` 翻译成列；未声明且无字段可回落时整批退化为**永假**
   （从严不放大可见范围）并上报计数；
② **类型归一**：数据权限的集合值来自字典项（字符串），业务列可能是 BIGINT——不归一会「配了却过滤不到」；
③ **软删**只在开启时参与（物理删除出口要能穿透已软删行）；
④ **租户条件**强制叠加（任何策略不得跨租户）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.tenant import TenantContext
from bms_core.repositories import base_scoped_repository as scoped_module
from bms_core.repositories.base_scoped_repository import BaseScopedRepository
from bms_core.schemas.sorting import SortSpec
from bms_core.scope.base import DENY_ALL_CONDITION, ScopeCondition
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2752)


@dataclass(frozen=True)
class _Item:
    """作用域实体（用例用）。"""

    id: int
    dept_id: int | None = None
    tenant_id: int | None = None
    deleted_at: str | None = None


class _Repo(BaseScopedRepository[_Item]):
    """只实现契约方法的仓储（作用域过滤由中间层提供）。"""

    async def list(self, *, sort: ConcurrentStableList[SortSpec] | None = None) -> ConcurrentStableList[_Item]:
        """空实现（本文件不验证列表）。

        Args:
            sort: 排序规格。

        Returns:
            ConcurrentStableList[_Item]: 空列表。
        """
        del sort
        return ConcurrentStableList()

    async def get(self, item_id: int) -> _Item | None:
        """空实现。

        Args:
            item_id: 主键。

        Returns:
            _Item | None: None。
        """
        del item_id
        return None

    async def count(self) -> int:
        """空实现。

        Returns:
            int: 0。
        """
        return 0

    async def create(self, **values: object) -> _Item:
        """空实现。

        Args:
            **values: 字段值。

        Returns:
            _Item: 实体。
        """
        return _Item(**values)  # type: ignore[arg-type]

    async def update(self, item_id: int, **values: object) -> _Item | None:
        """空实现。

        Args:
            item_id: 主键。
            **values: 字段值。

        Returns:
            _Item | None: None。
        """
        del item_id, values
        return None

    async def delete(self, item_id: int) -> bool:
        """记录被删除的主键。

        Args:
            item_id: 主键。

        Returns:
            bool: 恒 True。
        """
        self.deleted = item_id
        return True


class _Scope:
    """数据范围替身（只提供读条件）。"""

    def __init__(self, predicate: object) -> None:
        """初始化。

        Args:
            predicate: 读过滤条件。
        """
        self._predicate = predicate

    def read_predicate(self) -> object:
        """读过滤条件。

        Returns:
            object: 条件。
        """
        return self._predicate

    def allow_write(self, values: ConcurrentStableDict[str, object], *, scope_columns: Any = None) -> bool:
        """写校验（本文件不使用）。

        Args:
            values: 待写值。
            scope_columns: 列映射。

        Returns:
            bool: 恒允许。
        """
        del values, scope_columns
        return True


class TestCoerce(UnitCase):
    """类型归一。"""

    async def test_boolean_is_kept(self) -> None:
        """布尔不做字符串转换（`"1"` 与 `True` 不能混）。"""
        assert scoped_module._coerce("1", True) == "1"  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._coerce(True, "1") is True  # pyright: ignore[reportPrivateUsage]

    async def test_non_text_is_kept(self) -> None:
        """非字符串原样返回。"""
        assert scoped_module._coerce(5, 1) == 5  # pyright: ignore[reportPrivateUsage]

    async def test_numeric_conversion(self) -> None:
        """整数 / 浮点列把字符串转成数值（配了才过滤得到）。"""
        assert scoped_module._coerce("7", 1) == 7  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._coerce("1.5", 1.0) == 1.5  # pyright: ignore[reportPrivateUsage]

    async def test_unconvertible_falls_back(self) -> None:
        """无法转换时保留原值（比较自然不命中）。"""
        assert scoped_module._coerce("abc", 1) == "abc"  # pyright: ignore[reportPrivateUsage]

    async def test_text_column_keeps_text(self) -> None:
        """文本列不做转换。"""
        assert scoped_module._coerce("7", "x") == "7"  # pyright: ignore[reportPrivateUsage]


class TestCompare(UnitCase):
    """比较与等值。"""

    async def test_unknown_operator_is_false(self) -> None:
        """未支持的操作符一律不命中。"""
        assert scoped_module._compare(1, 2, "weird") is False  # pyright: ignore[reportPrivateUsage]

    async def test_plain_comparison(self) -> None:
        """同类型直接比较。"""
        assert scoped_module._compare(3, 2, "gt") is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._compare(1, 2, "gt") is False  # pyright: ignore[reportPrivateUsage]

    async def test_type_mismatch_falls_back_to_normalized(self) -> None:
        """类型不匹配时双向归一后重试。"""
        assert scoped_module._compare("10", 2, "gt") is True  # pyright: ignore[reportPrivateUsage]

    async def test_incomparable_is_false(self) -> None:
        """两侧都不可比时不命中。"""
        assert scoped_module._compare(object(), object(), "gt") is False  # pyright: ignore[reportPrivateUsage]

    async def test_equal_handles_bool_and_numeric(self) -> None:
        """等值：布尔不跨类型；数值与字符串互归。"""
        assert scoped_module._equal(True, True) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._equal(True, "true") is False  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._equal(5, "5") is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._equal("5", 5) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._equal("a", 5) is False  # pyright: ignore[reportPrivateUsage]

    async def test_unconvertible_equality_is_false(self) -> None:
        """归一失败时不判等。"""
        assert scoped_module._equal(5, "abc") is False  # pyright: ignore[reportPrivateUsage]


class TestRangeAndLike(UnitCase):
    """区间与 LIKE。"""

    async def test_between_shapes(self) -> None:
        """区间必须是两元素容器。"""
        assert scoped_module._between(5, (1, 9)) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._between(5, [1, 9]) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._between(5, "19") is False  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._between(5, (1, 2, 3)) is False  # pyright: ignore[reportPrivateUsage]

    async def test_like_substring_without_wildcard(self) -> None:
        """无通配符时按子串（向后兼容）。"""
        assert scoped_module._like("zhangsan", "san") is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._like("zhangsan", "li") is False  # pyright: ignore[reportPrivateUsage]

    async def test_like_wildcards_match_sql_semantics(self) -> None:
        """`%` 任意串、`_` 单字符，其余字符转义。"""
        assert scoped_module._like("zhangsan", "zhang%") is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._like("zhangsan", "zhang___") is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._like("zhang.san", "zhang.san") is True  # pyright: ignore[reportPrivateUsage]

    async def test_like_requires_text(self) -> None:
        """非文本一律不命中。"""
        assert scoped_module._like(1, "1") is False  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._like("1", 1) is False  # pyright: ignore[reportPrivateUsage]


class TestMatch(UnitCase):
    """单条件命中。"""

    async def test_null_operators(self) -> None:
        """`is_null` / `is_not_null`。"""
        assert scoped_module._match(_Item(1, None), ScopeCondition("dept_id", "is_null", None)) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "is_not_null", None)) is True  # pyright: ignore[reportPrivateUsage]

    async def test_equality_and_inequality(self) -> None:
        """`eq` / `ne`。"""
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "eq", 7)) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "ne", 7)) is False  # pyright: ignore[reportPrivateUsage]

    async def test_in_with_and_without_members(self) -> None:
        """`in` 需要容器；非容器一律不命中。"""
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "in", [7, 8])) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "in", 7)) is False  # pyright: ignore[reportPrivateUsage]

    async def test_like_between_and_compare(self) -> None:
        """`like` / `between` / 比较类操作符。"""
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "like", "7")) is False  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "between", (1, 9))) is True  # pyright: ignore[reportPrivateUsage]
        assert scoped_module._match(_Item(1, 7), ScopeCondition("dept_id", "gte", 7)) is True  # pyright: ignore[reportPrivateUsage]


class TestScopeConditions(UnitCase):
    """条件装配：软删、数据范围翻译与租户叠加。"""

    async def test_soft_delete_toggle(self) -> None:
        """开启时带 `deleted_at IS NULL`；物理删除出口可关掉。"""
        repo = _Repo()

        assert [item.field for item in repo._scope_conditions()] == ["deleted_at"]  # pyright: ignore[reportPrivateUsage]
        assert len(repo._scope_conditions(include_soft_delete=False)) == 0  # pyright: ignore[reportPrivateUsage]

    async def test_soft_delete_disabled_on_repository(self) -> None:
        """仓储关闭软删后不带该条件。"""

        class _NoSoft(_Repo):
            soft_delete_enabled = False

        assert len(_NoSoft()._scope_conditions()) == 0  # pyright: ignore[reportPrivateUsage]

    async def test_single_predicate_is_translated(self) -> None:
        """单条条件直接翻译（映射命中时用映射列）。"""

        class _Mapped(_Repo):
            scope_columns = ConcurrentStableDict({"bms.user": "dept_id"})

        repo = _Mapped()
        repo._apply_data_scope(cast("Any", _Scope(ScopeCondition("", "in", [7], "bms.user"))))  # pyright: ignore[reportPrivateUsage]

        conditions = repo._scope_conditions()  # pyright: ignore[reportPrivateUsage]

        assert ("dept_id", "in") in [(item.field, item.operator) for item in conditions]

    async def test_predicate_list_is_translated(self) -> None:
        """多条条件列表逐条翻译（非条件元素被忽略）。"""
        repo = _Repo()
        repo._apply_data_scope(  # pyright: ignore[reportPrivateUsage]
            cast("Any", _Scope([ScopeCondition("dept_id", "eq", 7), "not-a-condition"]))
        )

        assert any(item.field == "dept_id" for item in repo._scope_conditions())  # pyright: ignore[reportPrivateUsage]

    async def test_unknown_predicate_shape_is_ignored(self) -> None:
        """非条件 / 非列表的读条件不产生附加条件（只留软删）。"""
        repo = _Repo()
        repo._apply_data_scope(cast("Any", _Scope("weird")))  # pyright: ignore[reportPrivateUsage]

        assert [item.field for item in repo._scope_conditions()] == ["deleted_at"]  # pyright: ignore[reportPrivateUsage]

    async def test_unmapped_data_source_denies_all(self) -> None:
        """未声明映射且无字段可回落 ⇒ 整批退化为永假（从严）。"""
        repo = _Repo()
        repo._apply_data_scope(cast("Any", _Scope(ScopeCondition("", "in", [7], "bms.user"))))  # pyright: ignore[reportPrivateUsage]

        conditions = repo._scope_conditions()  # pyright: ignore[reportPrivateUsage]

        assert any(item == DENY_ALL_CONDITION for item in conditions)

    async def test_field_fallback_when_unmapped(self) -> None:
        """有字段可回落时用原名落列（不退化）。"""
        repo = _Repo()
        repo._apply_data_scope(cast("Any", _Scope(ScopeCondition("dept_id", "eq", 7, "bms.user"))))  # pyright: ignore[reportPrivateUsage]

        assert any(item.field == "dept_id" for item in repo._scope_conditions())  # pyright: ignore[reportPrivateUsage]

    async def test_tenant_condition(self) -> None:
        """启用租户隔离且有上下文主键时强制叠加。"""

        class _TenantScoped(_Repo):
            tenant_scoped = True

        repo = _TenantScoped()
        assert repo._tenant_condition() is None  # pyright: ignore[reportPrivateUsage]

        from bms_core.core.context import current_tenant_context_var

        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=9))
        try:
            condition = repo._tenant_condition()  # pyright: ignore[reportPrivateUsage]
            assert condition is not None
            assert (condition.field, condition.value) == ("tenant_id", 9)
            assert ("tenant_id", "eq") in [
                (item.field, item.operator)
                for item in repo._scope_conditions()  # pyright: ignore[reportPrivateUsage]
            ]
        finally:
            current_tenant_context_var.reset(token)


class TestMatchesAndDeletes(UnitCase):
    """整体命中与删除出口。"""

    async def test_matches_scope_uses_all_conditions(self) -> None:
        """软删行不满足作用域（`all` 合取）。"""
        repo = _Repo()

        assert repo._matches_scope(_Item(1, 7, None, None)) is True  # pyright: ignore[reportPrivateUsage]
        assert repo._matches_scope(_Item(1, 7, None, "2026-01-01")) is False  # pyright: ignore[reportPrivateUsage]

    async def test_soft_and_hard_delete_delegate_to_delete(self) -> None:
        """默认两种删除都落 `delete`（数据库实现覆写为置软删列 / 真删）。"""
        repo = _Repo()

        assert await repo.soft_delete(11) is True
        assert repo.deleted == 11  # type: ignore[attr-defined]
        assert await repo.hard_delete(12) is True


class TestClassDefaults(UnitCase):
    """类级缺省值。"""

    async def test_comparison_operators_are_registered(self) -> None:
        """四种比较操作符都有登记（否则规则静默不命中）。"""
        for operator in ("gt", "gte", "lt", "lte"):
            assert scoped_module._COMPARATORS.get(operator) is not None  # pyright: ignore[reportPrivateUsage]

    async def test_scope_columns_default_is_collection(self) -> None:
        """`scope_columns` 缺省为空集合类（未声明映射）。"""
        assert isinstance(_Repo.scope_columns, ConcurrentStableDict)
        assert len(_Repo.scope_columns) == 0
