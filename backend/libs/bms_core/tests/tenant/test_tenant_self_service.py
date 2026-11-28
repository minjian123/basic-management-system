"""租户自助契约与缺省实现（Kiwi 2625）：取值集合、数据契约、占位服务与 fail-closed 守卫。

为什么这层要测：`get_tenant_self_service` 是「我的租户 / 切换 / 品牌」的唯一出口，选错实例会跨服务
读到别家的库（装配实例优先于进程级插件解析，这是 13_10 §14.6 的硬口径）；而占位守卫必须
**调用即拒**——照抄模块门禁的恒放行会让「provider 未配」的租户静默通过校验。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.core.plugin import NULL_PLUGIN_NAME
from bms_core.db.tenant import DEMO_TENANT
from bms_core.tenant import base as base_module
from bms_core.tenant import null as null_module
from bms_core.tenant.base import (
    DEFAULT_BRAND_PRIMARY_COLOR,
    TENANT_MEMBERSHIP_SELF_HEAL_SOURCE,
    TENANT_MEMBERSHIP_SOURCES,
    TENANT_MEMBERSHIP_STATUSES,
    TENANT_SELF_SERVICE_DB_PROVIDER,
    TENANT_STATUSES,
    TENANT_SWITCH_MODES,
    THEME_MODES,
    BaseTenantSelfService,
    TenantBrand,
    TenantSelfOverview,
    TenantSwitchResult,
    get_tenant_self_service,
)
from bms_core.tenant.guard import TenantTarget
from bms_core.tenant.lifecycle import TenantLifecycleContext
from bms_core.tenant.null import NullTenantGuard, NullTenantResourceHandler, NullTenantSelfService
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2625)


class TestValueSets(UnitCase):
    """取值集合与默认品牌色（前后端共享的枚举口径）。"""

    async def test_value_sets(self) -> None:
        """主题 / 状态 / 切换方式 / 关系来源与状态逐项对齐设计。"""
        assert list(THEME_MODES) == ["light", "dark", "system"]
        assert list(TENANT_STATUSES) == ["active", "suspended"]
        assert list(TENANT_SWITCH_MODES) == ["token", "session"]
        assert list(TENANT_MEMBERSHIP_STATUSES) == ["active", "disabled"]
        assert TENANT_MEMBERSHIP_SOURCES[0] == "super_admin"
        assert TENANT_MEMBERSHIP_SOURCES[-1] == TENANT_MEMBERSHIP_SELF_HEAL_SOURCE == "self_heal"
        assert (DEFAULT_BRAND_PRIMARY_COLOR, TENANT_SELF_SERVICE_DB_PROVIDER) == ("#1677ff", "sql")


class TestContracts(UnitCase):
    """四类数据契约的默认值与契约元信息。"""

    async def test_overview_defaults(self) -> None:
        """概览默认空列表、非多租户、当前租户留空。"""
        overview = TenantSelfOverview()
        assert isinstance(overview.tenants, ConcurrentStableList)
        assert (len(overview.tenants), overview.current_code, overview.multi_tenant) == (0, None, False)

    async def test_switch_result_defaults(self) -> None:
        """切换结果默认已生效、经令牌、不重发、无令牌。"""
        result = TenantSwitchResult(tenant_code="demo", db_key="tenant_demo")
        assert (result.applied, result.mode, result.reissue_token, result.token) == (True, "token", False, None)

    async def test_brand_defaults(self) -> None:
        """品牌默认主色 / 跟随系统 / 允许强调色 / 不禁暗色。"""
        brand = TenantBrand()
        assert (brand.primary_color, brand.default_mode) == (DEFAULT_BRAND_PRIMARY_COLOR, "system")
        assert (brand.allow_user_accent, brand.disable_dark) == (True, False)
        assert brand.name is None

    async def test_contract_metadata(self) -> None:
        """契约键与占位实现名对齐插件体系。"""
        assert BaseTenantSelfService.key == "tenant_self_service"
        assert BaseTenantSelfService.plugin_key == "tenant_self_service"
        assert BaseTenantSelfService.plugin_name == NULL_PLUGIN_NAME


class TestProvider(UnitCase):
    """自助服务提供者：装配实例优先，缺省回退插件解析。"""

    async def test_uses_assembled_instance_first(self) -> None:
        """应用状态上有实例时直接用，不再走插件解析。"""
        assembled = NullTenantSelfService()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    tenant_self_service=assembled,
                    settings=SimpleNamespace(tenant_self_service=SimpleNamespace(provider="null")),
                )
            )
        )

        def _explode(*args: object, **kwargs: object) -> object:
            """兜底解析不应被调用。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Raises:
                AssertionError: 恒抛（证明未走回退）。
            """
            del args, kwargs
            raise AssertionError("不应回退插件解析")

        self.monkeypatch.setattr(base_module, "resolve_plugin", _explode)
        assert get_tenant_self_service(cast("Any", request)) is assembled

    async def test_falls_back_to_plugin_resolution(self) -> None:
        """应用状态上没有实例（单测壳 / 未装配）时按配置 provider 解析。"""
        fallback = NullTenantSelfService()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=SimpleNamespace(tenant_self_service=SimpleNamespace(provider="null")))
            )
        )
        calls = ConcurrentStableList[tuple[object, ...]]()

        def _resolve(*args: object, **kwargs: object) -> object:
            """记录解析入参并返回占位实现。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。

            Returns:
                object: 占位实现。
            """
            calls.add((*args, kwargs.get("expected_version")))
            return fallback

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        assert get_tenant_self_service(cast("Any", request)) is fallback
        assert calls[0] == ("tenant_self_service", "null", BaseTenantSelfService.contract_version)


class TestNullSelfService(UnitCase):
    """占位自助服务：固定单租户、切换回显、默认品牌（零副作用）。"""

    async def test_my_tenants_is_demo_only(self) -> None:
        """概览固定为演示租户单条、非多租户。"""
        overview = await NullTenantSelfService().my_tenants(current_code="other", tenant_id=9, user_id=8)
        assert [item.code for item in overview.tenants] == [DEMO_TENANT.code]
        assert overview.tenants[0].id == DEMO_TENANT.code
        assert (overview.current_code, overview.multi_tenant) == (DEMO_TENANT.code, False)

    async def test_switch_echoes_target(self) -> None:
        """切换原样回显编码并按编码派生数据源键，不签发令牌。"""
        result = await NullTenantSelfService().switch("demo_two", tenant_id=1, user_id=2)
        assert (result.tenant_code, result.db_key) == ("demo_two", "tenant_demo_two")
        assert (result.applied, result.mode, result.reissue_token, result.token) == (True, "token", False, None)

    async def test_brand_returns_platform_default(self) -> None:
        """品牌固定返回平台默认（名称取演示租户）。"""
        brand = await NullTenantSelfService().brand(code="anything")
        assert brand.name == DEMO_TENANT.name
        assert brand.primary_color == DEFAULT_BRAND_PRIMARY_COLOR


class TestNullGuard(UnitCase):
    """占位守卫：fail-closed（调用即拒，只读通道同样拒）。"""

    async def test_resolve_always_rejects(self) -> None:
        """无论是否只读通道都抛配置错误，并带上租户标识。"""
        guard = NullTenantGuard()
        target = TenantTarget(code="demo")
        with pytest.raises(ConfigError, match="租户可用性守卫未启用"):
            await guard.resolve(target)
        with pytest.raises(ConfigError, match="demo"):
            await guard.resolve(target, readonly=True)


class TestNullResourceHandler(UnitCase):
    """占位资源处理器：进程内账本 + 四动作漏配告警。"""

    def _context(self, action: str) -> TenantLifecycleContext:
        """构造一次生命周期动作上下文。

        Args:
            action: 动作名。

        Returns:
            TenantLifecycleContext: 上下文。
        """
        return TenantLifecycleContext(
            tenant_id=7,
            action=action,
            version=3,
            db_key="tenant_demo",
            status="active",
        )

    async def test_ledger_starts_empty_and_records(self) -> None:
        """账本初始为 -1，标记后按（租户，动作）读回。"""
        handler = NullTenantResourceHandler()
        assert await handler.applied_version(tenant_id=7, action="deleted") == -1
        await handler.mark_applied(tenant_id=7, action="deleted", version=3)
        assert await handler.applied_version(tenant_id=7, action="deleted") == 3
        assert await handler.applied_version(tenant_id=8, action="deleted") == -1

    async def test_actions_warn_without_touching_ledger(self) -> None:
        """四动作都是 no-op，但每条都记漏配告警（便于发现未选产品实现）。"""
        events = ConcurrentStableList[str]()

        def _warning(event: str, **kwargs: object) -> None:
            """记录告警事件名与动作。

            Args:
                event: 事件名。
                **kwargs: 结构化字段。
            """
            events.add(f"{event}:{kwargs.get('action')}")

        self.monkeypatch.setattr(null_module, "_LOGGER", SimpleNamespace(warning=_warning))
        handler = NullTenantResourceHandler()
        for action in ("created", "suspended", "activated", "deleted"):
            context = self._context(action)
            await getattr(handler, f"on_{action}")(context)
        assert list(events) == [
            f"tenant_resource_action_skipped:{item}" for item in ("created", "suspended", "activated", "deleted")
        ]
        assert await handler.applied_version(tenant_id=7, action="created") == -1
