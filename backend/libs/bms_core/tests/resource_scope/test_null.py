"""作用域能力域占位实现（Kiwi 2745）：调用即拒（fail-closed）。

为什么钉住：这三个占位实现有一条共同红线——**不得静默放行**。作用域解析器或资源级 ACL 的 provider 留空 /
写错时，若占位实现「恒放行」，整套作用域校验就变成空转且无人察觉；因此占位必须抛 `ConfigError`，
把「配置没接」暴露成启动 / 调用即失败。唯一例外是占位规则 `NullScopeRule`：它只做显式「不做第四步校验」。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ConfigError
from bms_core.db.tenant import TenantContext
from bms_core.resource_scope.acl import AclContext
from bms_core.resource_scope.base import ResourceScopeKey
from bms_core.resource_scope.null import NullResourceAcl, NullScopeResolver, NullScopeRule
from bms_core.resource_scope.resolver import ResolvedScope
from bms_core.resource_scope.rules import BaseScopeRule
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2745)


def _resolved() -> ResolvedScope:
    """构造一个已通过前四步的作用域。

    Returns:
        ResolvedScope: 解析结果。
    """
    return ResolvedScope(
        tenant=TenantContext(code="t1", db_key="tenant_t1", name="租户一"),
        key=ResourceScopeKey(tenant_id=1, module_key="bms", resource_key="user"),
    )


class TestNullResolver(UnitCase):
    """占位解析器：调用即配置错。"""

    async def test_resolve_raises_with_context(self) -> None:
        """恒定抛 `ConfigError`，消息带定位信息（便于看出哪条链路未接）。"""
        with pytest.raises(ConfigError, match="作用域解析未启用"):
            await NullScopeResolver().resolve(module_key="bms", resource_type="bms.user", resource_key="user")


class TestNullAcl(UnitCase):
    """占位资源级 ACL：调用即配置错。"""

    async def test_check_raises_with_context(self) -> None:
        """恒定抛 `ConfigError`，消息带动作与三级标识。"""
        ctx = AclContext(tenant_id=1, module_key="bms", resource_type="bms.user", resource_key="user")

        with pytest.raises(ConfigError, match="资源级授权未启用"):
            NullResourceAcl().check(ctx, action="consume")


class TestNullRule(UnitCase):
    """占位规则：显式不做第四步校验。"""

    async def test_verify_is_noop(self) -> None:
        """空判定（不抛错即为通过）。"""
        rule = NullScopeRule()

        rule.verify(_resolved())

        assert isinstance(rule, BaseScopeRule)
        assert rule.applies_to(_resolved()) is True
