"""数据范围条件与端口契约（Kiwi 2716）：操作符清单、永假条件、读写双向端口。

为什么钉住：`ScopeCondition` 是「权限规则 → 库过滤」之间的**唯一中性表示**，内存基线与数据库实现
都按它翻译；操作符清单一旦缺项，配置页能存下、运行期却静默过滤不到（表现为「配了没效果」）。
`DENY_ALL_CONDITION`（`id ∈ ∅`）是「该条不产生放行」的载体，任何策略异常都收敛到它——它的形态
被写校验按「是否含永假条件」判定，改了形态就等于改了写侧拒绝口径。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from bms_core.core.objects import BaseFieldRuleContract
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME
from bms_core.scope.base import DENY_ALL_CONDITION, SCOPE_OPERATORS, DataScope, ScopeCondition
from bms_core.scope.null import NullDataScope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2716)


class TestCondition(UnitCase):
    """作用域条件的缺省、不可变与操作符清单。"""

    async def test_defaults(self) -> None:
        """缺省等值匹配、无目标值、非数据源维度。"""
        condition = ScopeCondition("dept_id")

        assert condition.operator == "eq"
        assert condition.value is None
        assert condition.data_source_key is None

    async def test_is_value_contract(self) -> None:
        """条件属值对象契约（跨实现共享，不做可变状态载体）。"""
        assert isinstance(ScopeCondition("dept_id", "in", [1]), BaseFieldRuleContract)

    async def test_is_frozen(self) -> None:
        """条件不可变（同一份条件会被多线程复用，改动即跨请求污染）。"""
        condition = ScopeCondition("dept_id")

        with pytest.raises(FrozenInstanceError):
            condition.field = "user_id"  # type: ignore[misc]

    async def test_operator_catalog_is_complete(self) -> None:
        """操作符清单固定为十一项（读写两侧都按它分派，缺项即静默不生效）。"""
        assert list(SCOPE_OPERATORS) == [
            "eq",
            "ne",
            "in",
            "like",
            "gt",
            "gte",
            "lt",
            "lte",
            "between",
            "is_null",
            "is_not_null",
        ]

    async def test_deny_all_is_empty_in(self) -> None:
        """永假条件是 `id in ()`：任何行都不命中，且按相等比较可被写校验识别。"""
        assert ScopeCondition("id", "in", []) == DENY_ALL_CONDITION
        assert DENY_ALL_CONDITION.data_source_key is None


class TestPort(UnitCase):
    """数据范围端口：默认插件名与抽象面。"""

    async def test_default_plugin_identity(self) -> None:
        """端口标识与默认实现名（装配按 `[data_scope].provider` 解析）。"""
        assert DataScope.key == "data_scope"
        assert DataScope.plugin_key == "data_scope"
        assert DataScope.plugin_name == NULL_PLUGIN_NAME
        assert DataScope.contract_version == DEFAULT_CONTRACT_VERSION

    async def test_abstract_surface_is_read_write(self) -> None:
        """读写双向：读谓词 + 写校验，缺一不可（只有读过滤会放过越权写）。"""
        assert DataScope.__abstractmethods__ == frozenset({"read_predicate", "allow_write"})

    async def test_port_cannot_be_instantiated(self) -> None:
        """端口本身不可实例化（必须落到占位或真实实现）。"""
        with pytest.raises(TypeError):
            DataScope()  # pyright: ignore[reportAbstractUsage]

    async def test_null_implementation_satisfies_port(self) -> None:
        """占位实现可实例化并承接端口（未接入 RBAC 时的缺省装配）。"""
        scope = NullDataScope()

        assert isinstance(scope, DataScope)
        assert scope.key == "data_scope"
