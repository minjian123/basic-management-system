"""数据范围四策略求值（Kiwi 2721）：勾选 / 区域 / 匹配 / 扩展。

为什么钉住：这四支函数把「配置页存下的 `config`」翻译成读过滤条件，**任何非法输入都必须收敛到永假**
（`id ∈ ∅`）而不是抛出或放行——放行是越权，抛出会让整个请求 500。判据细节也要钉住：`select` 兼容
前端历史键 `itemCode`、`region` 起止不可比要拒、`match` 只允许中文 / 字母 / 数字 / 下划线 / `*` `?`
（其余字符视为注入风险），`extension` 未注册求值器或求值结果为空一律拒。四支策略里前三支产出的是
**数据源维度条件**（`field` 留空、带 `data_source_key`），消费方再按自身声明的映射落到列。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.scope.base import DENY_ALL_CONDITION, ScopeCondition
from bms_core.scope.extensions import register_scope_extension_resolver, reset_scope_extension_resolvers
from bms_core.scope.policies import register_scope_policy, registered_scope_policy_types, reset_scope_policies
from bms_core.scope.policies_rbac import (
    POLICY_EXTENSION,
    POLICY_MATCH,
    POLICY_REGION,
    POLICY_SELECT,
    register_rbac_scope_policies,
    resolve_extension,
    resolve_match,
    resolve_region,
    resolve_select,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2721)


def _rows(*items: ConcurrentStableDict[str, object]) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """把若干规则行收成列表。

    Args:
        *items: 规则行。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 规则行列表。
    """
    return ConcurrentStableList(items)


class TestSelect(UnitCase):
    """勾选策略：字典项取值 → 数据源维度 `in`。"""

    async def test_collects_and_deduplicates(self) -> None:
        """多行取值去重后合并为一条 `in`（同一值重复勾选不放大条件）。"""
        conditions = resolve_select(
            "bms.user",
            _rows(
                ConcurrentStableDict({"item_code": "a"}),
                ConcurrentStableDict({"item_code": "b"}),
                ConcurrentStableDict({"item_code": "a"}),
            ),
        )

        assert len(conditions) == 1
        assert conditions[0].field == ""
        assert conditions[0].operator == "in"
        assert conditions[0].data_source_key == "bms.user"
        assert sorted(conditions[0].value) == ["a", "b"]  # type: ignore[arg-type]

    async def test_accepts_legacy_item_code_key(self) -> None:
        """兼容前端历史键 `itemCode`（老配置不能因为键名升级而全部失效）。"""
        conditions = resolve_select("bms.user", _rows(ConcurrentStableDict({"itemCode": "legacy"})))

        assert sorted(conditions[0].value) == ["legacy"]  # type: ignore[arg-type]

    async def test_missing_value_denies(self) -> None:
        """任一行缺取值 / 非字符串即整条永假（宁可不可见，不可放大）。"""
        assert resolve_select("bms.user", _rows(ConcurrentStableDict({"item_code": 1}))) == [DENY_ALL_CONDITION]

    async def test_empty_config_denies(self) -> None:
        """一行都没有 → 未勾选任何值 → 永假。"""
        assert resolve_select("bms.user", ConcurrentStableList()) == [DENY_ALL_CONDITION]


class TestRegion(UnitCase):
    """区域策略：起止值 → 数据源维度 `between`。"""

    async def test_builds_between_condition(self) -> None:
        """起止成对落 `between`，带数据源标识。"""
        conditions = resolve_region("bms.user", _rows(ConcurrentStableDict({"start": 1, "end": 9})))

        assert len(conditions) == 1
        assert conditions[0].operator == "between"
        assert conditions[0].value == (1, 9)
        assert conditions[0].data_source_key == "bms.user"

    async def test_missing_endpoint_denies(self) -> None:
        """缺 start / end 即永假（半开区间不表达）。"""
        assert resolve_region("bms.user", _rows(ConcurrentStableDict({"start": 1}))) == [DENY_ALL_CONDITION]

    async def test_reversed_range_denies(self) -> None:
        """起值大于止值即永假（配置页拦不住的历史数据也要挡住）。"""
        assert resolve_region("bms.user", _rows(ConcurrentStableDict({"start": 9, "end": 1}))) == [DENY_ALL_CONDITION]

    async def test_incomparable_endpoints_deny(self) -> None:
        """起止不可比（类型不同）即永假，不抛异常。"""
        assert resolve_region("bms.user", _rows(ConcurrentStableDict({"start": "a", "end": 1}))) == [DENY_ALL_CONDITION]


class TestMatch(UnitCase):
    """匹配策略：白名单字段 + 通配 → `LIKE`。"""

    async def test_translates_wildcards(self) -> None:
        """`*` → `%`、`?` → `_`，并带白名单字段与数据源标识。"""
        conditions = resolve_match(
            "bms.user", _rows(ConcurrentStableDict({"field": "dept_name", "pattern": "营销*部?"}))
        )

        assert conditions[0].field == "dept_name"
        assert conditions[0].operator == "like"
        assert conditions[0].value == "营销%部_"
        assert conditions[0].data_source_key == "bms.user"

    async def test_illegal_field_denies(self) -> None:
        """字段名非标识符形态即永假（防注入）。"""
        assert resolve_match("bms.user", _rows(ConcurrentStableDict({"field": "1 bad", "pattern": "x"}))) == [
            DENY_ALL_CONDITION
        ]

    async def test_missing_pattern_denies(self) -> None:
        """缺通配或非字符串即永假。"""
        assert resolve_match("bms.user", _rows(ConcurrentStableDict({"field": "dept_name"}))) == [DENY_ALL_CONDITION]
        assert resolve_match("bms.user", _rows(ConcurrentStableDict({"field": "dept_name", "pattern": 1}))) == [
            DENY_ALL_CONDITION
        ]

    async def test_out_of_charset_pattern_denies(self) -> None:
        """越界字符（如 `@`）即永假——通配只许中文 / 字母 / 数字 / 下划线 / `*` `?`。"""
        assert resolve_match("bms.user", _rows(ConcurrentStableDict({"field": "dept_name", "pattern": "a@b"}))) == [
            DENY_ALL_CONDITION
        ]


class TestExtension(UnitCase):
    """扩展策略：同 key 聚合后交求值器。"""

    def setup_method(self) -> None:
        """每条用例从空求值器册子开始。"""
        reset_scope_extension_resolvers()

    def teardown_method(self) -> None:
        """收尾清空。"""
        reset_scope_extension_resolvers()

    async def test_groups_rows_by_key(self) -> None:
        """同一 key 的多行一次性交给求值器（跨行语义归扩展方）。"""
        seen: ConcurrentStableList[int] = ConcurrentStableList()

        def _resolve(
            data_source_key: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
        ) -> ConcurrentStableList[ScopeCondition]:
            seen.add(len(rows))
            return ConcurrentStableList([ScopeCondition("dept_id", "in", ["1", "2"], data_source_key)])

        register_scope_extension_resolver("dept_tree", _resolve)
        conditions = resolve_extension(
            "bms.user", _rows(ConcurrentStableDict({"key": "dept_tree"}), ConcurrentStableDict({"key": "dept_tree"}))
        )

        assert list(seen) == [2]
        assert conditions[0].data_source_key == "bms.user"

    async def test_missing_key_denies(self) -> None:
        """规则行缺 key 即永假。"""
        assert resolve_extension("bms.user", _rows(ConcurrentStableDict({"params": {}}))) == [DENY_ALL_CONDITION]

    async def test_unregistered_resolver_denies(self) -> None:
        """未注册求值器即永假（扩展未接入时不得放开）。"""
        assert resolve_extension("bms.user", _rows(ConcurrentStableDict({"key": "dept_tree"}))) == [DENY_ALL_CONDITION]

    async def test_empty_result_denies(self) -> None:
        """求值器返回空集合即永假（「算不出放行集合」等于不放行）。"""
        register_scope_extension_resolver(
            "dept_tree", lambda data_source_key, rows: ConcurrentStableList[ScopeCondition]()
        )

        assert resolve_extension("bms.user", _rows(ConcurrentStableDict({"key": "dept_tree"}))) == [DENY_ALL_CONDITION]


class TestRegistration(UnitCase):
    """四策略登记。"""

    def teardown_method(self) -> None:
        """收尾清空策略册子。"""
        reset_scope_policies()

    async def test_registers_four_policies(self) -> None:
        """登记四支内置策略（装配期一次性调用）。"""
        register_rbac_scope_policies()

        assert list(registered_scope_policy_types()) == [POLICY_SELECT, POLICY_REGION, POLICY_MATCH, POLICY_EXTENSION]

    async def test_registration_is_overridable(self) -> None:
        """后代可登记同名策略覆盖内置实现（注册表语义）。"""
        register_rbac_scope_policies()

        def _override(
            data_source_key: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
        ) -> ConcurrentStableList[ScopeCondition]:
            del data_source_key, rows
            return ConcurrentStableList([ScopeCondition("dept_id", "eq", 1)])

        register_scope_policy(POLICY_SELECT, _override)

        assert next(iter(registered_scope_policy_types())) == POLICY_SELECT
