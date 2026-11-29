"""作用域校验第四步规则链（Kiwi 2746）：声明才执行、顺序不可调、fail-closed。

为什么钉住：规则是产品唯一能追加的作用域语义，链条口径错一条就出安全缺口：
① 只有声明过的规则才执行（注册了但没声明不生效，避免平台内置规则意外启用）；
② 首个不通过即中断（后面的规则不得覆盖前面的拒绝）；
③ 规则抛业务错原样冒泡、抛其它异常一律包成 `InternalError`——规则写崩必须变成拒绝，不能变成放行。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import BizError, ConfigError, InternalError
from bms_core.db.tenant import TenantContext
from bms_core.extension.base import SCOPE_RULE_KEY, ExtensionRequirement
from bms_core.resource_scope import rules as rules_module
from bms_core.resource_scope.base import ResourceScopeKey
from bms_core.resource_scope.resolver import ResolvedScope
from bms_core.resource_scope.rules import (
    EMPTY_SCOPE_RULE_CHAIN,
    BaseScopeRule,
    ScopeRuleChain,
    build_scope_rule_chain,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2746)


def _resolved() -> ResolvedScope:
    """构造一个已通过前四步的作用域。

    Returns:
        ResolvedScope: 解析结果。
    """
    return ResolvedScope(
        tenant=TenantContext(code="t1", db_key="tenant_t1", name="租户一"),
        key=ResourceScopeKey(tenant_id=1, module_key="bms", resource_key="user"),
    )


class _Rule(BaseScopeRule):
    """记录调用次数的规则（用例用）。"""

    def __init__(
        self, *, applies: bool = True, error: Exception | None = None, applies_error: Exception | None = None
    ) -> None:
        """初始化。

        Args:
            applies: `applies_to` 返回值。
            error: 判定时抛出的异常。
            applies_error: `applies_to` 抛出的异常。
        """
        self._applies = applies
        self._error = error
        self._applies_error = applies_error
        self.verified = False

    def applies_to(self, scope: ResolvedScope) -> bool:
        """按配置返回适用性。

        Args:
            scope: 作用域。

        Returns:
            bool: 是否适用。

        Raises:
            Exception: 配置要求 `applies_to` 抛错时抛出。
        """
        del scope
        if self._applies_error is not None:
            raise self._applies_error
        return self._applies

    def verify(self, scope: ResolvedScope) -> None:
        """按配置通过或抛错。

        Args:
            scope: 作用域。

        Raises:
            Exception: 配置了异常时抛出。
        """
        del scope
        self.verified = True
        if self._error is not None:
            raise self._error


def _chain(*items: _Rule) -> ScopeRuleChain:
    """按序构造规则链。

    Args:
        *items: 规则。

    Returns:
        ScopeRuleChain: 规则链。
    """
    return ScopeRuleChain(rules=ConcurrentStableFrozenList[BaseScopeRule](items))


class TestRuleContract(UnitCase):
    """规则契约缺省值。"""

    async def test_identity_and_defaults(self) -> None:
        """端口标识取扩展点键；缺省适用、抽象面只有 `verify`。"""
        assert BaseScopeRule.key == SCOPE_RULE_KEY
        assert BaseScopeRule.plugin_key == SCOPE_RULE_KEY
        assert _Rule().applies_to(_resolved()) is True
        assert BaseScopeRule.__abstractmethods__ == frozenset({"verify"})


class TestChain(UnitCase):
    """链执行：空链、跳过、中断与 fail-closed。"""

    async def test_empty_chain_is_falsy_and_passes(self) -> None:
        """空链为假且不做任何判定（等价现状）。"""
        EMPTY_SCOPE_RULE_CHAIN.verify(_resolved())

        assert bool(EMPTY_SCOPE_RULE_CHAIN) is False
        assert bool(_chain(_Rule())) is True

    async def test_rules_run_in_order(self) -> None:
        """按链序执行（同序由装配侧排序，链不重排）。"""
        first, second = _Rule(), _Rule()

        _chain(first, second).verify(_resolved())

        assert (first.verified, second.verified) == (True, True)

    async def test_inapplicable_rule_is_skipped(self) -> None:
        """`applies_to` 为假即零调用（不判定）。"""
        rule = _Rule(applies=False)

        _chain(rule).verify(_resolved())

        assert rule.verified is False

    async def test_biz_error_propagates_and_stops_chain(self) -> None:
        """规则抛业务错原样冒泡，后续规则不再执行。"""
        rejected = _Rule(error=BizError(30400, "不通过"))
        later = _Rule()

        with pytest.raises(BizError, match="不通过"):
            _chain(rejected, later).verify(_resolved())

        assert later.verified is False

    async def test_unexpected_error_becomes_internal(self) -> None:
        """规则抛非业务错即包成 `InternalError`（写崩不得变成放行）。"""
        with pytest.raises(InternalError, match="作用域校验规则执行失败"):
            _chain(_Rule(error=RuntimeError("boom"))).verify(_resolved())

    async def test_applies_failure_becomes_internal(self) -> None:
        """`applies_to` 抛非业务错同样转内部错（不让异常穿透成 500）。"""
        with pytest.raises(InternalError, match="作用域校验规则执行失败"):
            _chain(_Rule(applies_error=RuntimeError("applies 炸了"))).verify(_resolved())

    async def test_applies_biz_error_propagates(self) -> None:
        """`applies_to` 抛业务错原样冒泡（判定前即可拒绝）。"""
        with pytest.raises(BizError, match="不适用"):
            _chain(_Rule(applies_error=BizError(30401, "不适用"))).verify(_resolved())


class TestBuildChain(UnitCase):
    """按声明构造链：无声明即空链、解析失败即配置错。"""

    async def test_no_declaration_builds_empty_chain(self) -> None:
        """未声明任何 `scope_rule` 即空链。"""
        chain = build_scope_rule_chain([])

        assert chain is EMPTY_SCOPE_RULE_CHAIN
        assert bool(chain) is False

    async def test_declared_rule_is_resolved(self, monkeypatch: Any) -> None:
        """声明了就解析进链（解析结果按声明序收集）。"""
        rule = _Rule()
        monkeypatch.setattr(rules_module, "resolve_plugin", lambda *args, **kwargs: rule)

        chain = build_scope_rule_chain([ExtensionRequirement(SCOPE_RULE_KEY, "probe_rule")])

        assert len(chain.rules) == 1
        assert chain.rules[0] is rule

    async def test_resolution_failure_is_config_error(self, monkeypatch: Any) -> None:
        """声明了但解析失败即配置错（运行期不静默跳过）。"""

        def _explode(*args: object, **kwargs: object) -> None:
            raise RuntimeError("未登记")

        monkeypatch.setattr(rules_module, "resolve_plugin", _explode)

        with pytest.raises(ConfigError, match="作用域校验规则解析失败"):
            build_scope_rule_chain([ExtensionRequirement(SCOPE_RULE_KEY, "ghost_rule")])
