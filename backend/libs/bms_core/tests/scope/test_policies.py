"""数据范围策略注册表（Kiwi 2720）：按 `policy_type` 登记求值器。

为什么钉住：核心**不判策略类型**——把 `config` 求值成条件的责任归各策略求值器，核心只查表。
因此注册表必须做到三件事：同键覆盖（后代可替换内置策略）、保序输出（配置页按登记序展示）、
未登记返回 None（调用方据此退化为「该条不产生放行」，绝不因为缺策略而放开范围）。清空口是
用例隔离的唯一手段，缺了它整轮测试会被前一条用例登记的策略污染。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.scope.base import ScopeCondition
from bms_core.scope.policies import (
    register_scope_policy,
    registered_scope_policy_types,
    reset_scope_policies,
    scope_policy,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2720)


def _policy(conditions: ConcurrentStableList[ScopeCondition]) -> object:
    """构造一个恒返回给定条件的求值器。

    Args:
        conditions: 固定返回值。

    Returns:
        object: 求值器（签名与 `ScopePolicy` 一致）。
    """

    def _resolve(
        data_source_key: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
    ) -> ConcurrentStableList[ScopeCondition]:
        del data_source_key, rows
        return conditions

    return _resolve


class TestRegistry(UnitCase):
    """登记 / 解析 / 保序 / 覆盖 / 清空。"""

    def setup_method(self) -> None:
        """每条用例从空注册表开始。"""
        reset_scope_policies()

    def teardown_method(self) -> None:
        """收尾清空（不把临时策略留给后续用例）。"""
        reset_scope_policies()

    async def test_unknown_policy_returns_none(self) -> None:
        """未登记返回 None（调用方据此退化为永假，而不是放开）。"""
        assert scope_policy("select") is None

    async def test_registered_types_keep_order(self) -> None:
        """已登记类型按登记序输出（配置页展示序稳定）。"""
        register_scope_policy("region", _policy(ConcurrentStableList()))
        register_scope_policy("match", _policy(ConcurrentStableList()))

        assert list(registered_scope_policy_types()) == ["region", "match"]

    async def test_same_key_overrides_in_place(self) -> None:
        """同键覆盖但保持原位置（后代替换内置策略不改变展示序）。"""
        register_scope_policy("select", _policy(ConcurrentStableList()))
        register_scope_policy("region", _policy(ConcurrentStableList()))
        register_scope_policy("select", _policy(ConcurrentStableList()))

        assert list(registered_scope_policy_types()) == ["select", "region"]

    async def test_resolved_policy_is_callable_and_returns_conditions(self) -> None:
        """解析出的求值器可直接调用（注册表只做登记，不做包装）。"""
        expected: ConcurrentStableList[ScopeCondition] = ConcurrentStableList([ScopeCondition("dept_id", "eq", 1)])
        register_scope_policy("region", _policy(expected))

        resolved = scope_policy("region")
        assert resolved is not None
        assert resolved("bms.user", ConcurrentStableList()) == expected

    async def test_reset_clears_registry(self) -> None:
        """清空后回到空注册表（用例隔离口径）。"""
        register_scope_policy("select", _policy(ConcurrentStableList()))
        reset_scope_policies()

        assert scope_policy("select") is None
        assert len(registered_scope_policy_types()) == 0
