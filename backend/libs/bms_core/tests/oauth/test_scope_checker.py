"""开放接口 scope 校验真实实现测试（阶段十 02_02；Kiwi 3621）。

覆盖：
- `OAuthScopeChecker`（`plugin_name = "scope"`）：只读 scope 精确覆盖放行；写 scope 须显式授予（不推导）；
  未登记 scope / 空需求 / 空授予一律拒绝；空白与重复归一化；
- `NullScopeChecker` 占位恒放行口径保持；
- 装配登记解析真实实现。
"""

from __future__ import annotations

import pytest

from bms_core.core.plugin import resolve_plugin
from bms_core.oauth.base import BaseScopeChecker
from bms_core.oauth.null import NullScopeChecker
from bms_core.oauth.scope_checker import OAuthScopeChecker
from bms_core.testing.case import UnitCase
from tests_support.identity import app_scope
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3621)


class TestOAuthScopeChecker(UnitCase):
    """真实 scope 校验实现分支。"""

    def test_read_scope_granted_allows(self) -> None:
        """只读 scope 精确出现在已授予集合即放行；支持空白 / 重复。"""
        checker = OAuthScopeChecker()

        assert checker.check(["open:read"], "open:read") is True
        assert checker.check([" open:read ", "open:read"], " open:read ") is True
        assert checker.check(("open:read", "open:write"), "open:write") is True
        assert checker.check([""], "open:read") is False

    def test_write_scope_requires_explicit_grant(self) -> None:
        """仅含只读 scope 不推导写 scope；显式授予写 scope 才放行。"""
        checker = OAuthScopeChecker()

        assert checker.check(["open:read"], "open:write") is False
        assert checker.check(["open:read", "open:write"], "open:write") is True

    def test_unregistered_and_empty_rejected(self) -> None:
        """未登记 scope / 空需求 / 空授予一律 fail-closed。"""
        checker = OAuthScopeChecker()

        assert checker.check(["unknown:read"], "unknown:read") is False
        assert checker.check(["open:read"], "unknown:read") is False
        assert checker.check(["open:read"], "") is False
        assert checker.check(["open:read"], "   ") is False
        assert checker.check([], "open:read") is False

    def test_null_placeholder_still_allows(self) -> None:
        """占位实现语义保持（未接入时恒定放行，由配置显式启用）。"""
        assert NullScopeChecker().check([], "open:write") is True


class TestRegistration(ServiceUnitCase):
    """真实实现登记与解析（装配面）。"""

    async def test_scope_checker_real_registered(self) -> None:
        """`scope_checker` 的 `scope` 实现已登记且解析为 `OAuthScopeChecker`。"""
        app = self.app
        with app_scope(app):
            resolved = resolve_plugin("scope_checker", "scope", expected_version=BaseScopeChecker.contract_version)

        assert isinstance(resolved, OAuthScopeChecker)
        assert OAuthScopeChecker.plugin_name == "scope"
