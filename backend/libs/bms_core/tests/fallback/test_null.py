"""降级占位实现（Kiwi 2973）。

为什么钉住：未接入降级矩阵时占位策略恒「不降级」——这是最保守的语义：
① 任意依赖、任意异常都返回 `raise`，调用方按原调用链上抛，不会静默给出默认值；
② 占位不区分依赖、不读配置、无副作用；
③ 值必须与 `FallbackAction.RAISE` 同一枚举成员（调用方按枚举分支判断）。
"""

from __future__ import annotations

import pytest

from bms_core.fallback.base import FallbackAction
from bms_core.fallback.null import NullFallbackPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2973)


class TestNullFallbackPolicy(UnitCase):
    """占位策略：恒不降级。"""

    async def test_any_dependency_resolves_to_raise(self) -> None:
        """任意依赖恒返回 `raise`（不静默降级）。"""
        policy = NullFallbackPolicy()

        for dependency in ("redis", "database", "unknown_dep"):
            assert await policy.resolve(dependency) is FallbackAction.RAISE

    async def test_exception_argument_does_not_change_action(self) -> None:
        """异常入参不改变动作（占位不按异常类型细分）。"""
        policy = NullFallbackPolicy()

        assert await policy.resolve("elasticsearch", exc=TimeoutError("超时")) is FallbackAction.RAISE

    def test_null_policy_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullFallbackPolicy().plugin_name == "null"
