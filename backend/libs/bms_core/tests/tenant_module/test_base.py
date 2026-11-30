"""租户模块门禁契约与依赖注入提供者（Kiwi 3046）。

为什么钉住：门禁只拦「可勾选产品模块」——拦错范围会让基础能力在租户未开通时被误拒；放行条件
（无租户上下文 / 非产品模块）写错，则平台内部通道与恒开通模块会整片 403。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import PluginError, TenantModuleDisabledError
from bms_core.tenant_module.base import (
    TENANT_MODULE_STATE_ABSENT,
    TENANT_MODULE_STATE_DISABLED,
    TENANT_MODULE_STATE_ENABLED,
    BaseTenantModuleGate,
    get_tenant_module_gate,
)
from bms_core.tenant_module.null import NullTenantModuleGate
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3046)

_OPTIONAL_MODULE = "pur"
_FOUNDATION_MODULE = "platform"


class _StatedGate(BaseTenantModuleGate):
    """按预设状态回答的门禁（记录被询问的模块）。"""

    auto_register = False

    def __init__(self, state: str) -> None:
        """初始化。

        Args:
            state: 固定回答的模块状态。
        """
        self._state = state
        self.asked: ConcurrentStableList[str] = ConcurrentStableList()

    async def state(self, *, tenant_id: int, tenant_code: str | None, module_key: str) -> str:
        """回答预设状态。

        Args:
            tenant_id: 租户主键。
            tenant_code: 租户编码。
            module_key: 模块标识。

        Returns:
            str: 预设状态。
        """
        del tenant_id, tenant_code
        self.asked.add(module_key)
        return self._state


def _request(settings: Settings) -> Request:
    """构造请求替身（只带应用配置）。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求。
    """
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    return Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})


class TestGateStates(UnitCase):
    """状态常量与放行条件。"""

    def test_states_are_three(self) -> None:
        """三种模块状态取值固定。"""
        assert TENANT_MODULE_STATE_ENABLED == "enabled"
        assert TENANT_MODULE_STATE_DISABLED == "disabled"
        assert TENANT_MODULE_STATE_ABSENT == "absent"

    async def test_missing_tenant_context_is_passed(self) -> None:
        """无租户上下文（平台内部通道）：直接放行且不询问状态。"""
        gate = _StatedGate(TENANT_MODULE_STATE_DISABLED)

        await gate.ensure(tenant_id=None, tenant_code=None, module_key=_OPTIONAL_MODULE)

        assert not gate.asked

    async def test_foundation_module_is_passed(self) -> None:
        """非可勾选模块（基础能力）：恒开通，不问状态。"""
        gate = _StatedGate(TENANT_MODULE_STATE_DISABLED)

        await gate.ensure(tenant_id=1, tenant_code="demo", module_key=_FOUNDATION_MODULE)

        assert not gate.asked

    async def test_enabled_module_is_passed(self) -> None:
        """已开通且启用：放行。"""
        gate = _StatedGate(TENANT_MODULE_STATE_ENABLED)

        await gate.ensure(tenant_id=1, tenant_code="demo", module_key=_OPTIONAL_MODULE)

        assert list(gate.asked) == [_OPTIONAL_MODULE]

    @pytest.mark.parametrize("state", (TENANT_MODULE_STATE_DISABLED, TENANT_MODULE_STATE_ABSENT))
    async def test_disabled_or_absent_module_is_rejected(self, state: str) -> None:
        """停用或未开通：拒绝（`82008` / 403）。"""
        gate = _StatedGate(state)

        with pytest.raises(TenantModuleDisabledError) as exc:
            await gate.ensure(tenant_id=1, tenant_code="demo", module_key=_OPTIONAL_MODULE)

        self.assert_error(exc.value, code=82008)
        assert exc.value.http_status == 403
        assert _OPTIONAL_MODULE in str(exc.value)


class TestGateProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_null_gate_by_default(self) -> None:
        """配置未选实现：解析到占位门禁（全部放行）。"""
        settings = Settings.model_validate({"app": {"name": "bms"}, "tenant_module": {"provider": ""}})

        gate = get_tenant_module_gate(_request(settings))

        assert isinstance(gate, NullTenantModuleGate)
        assert isinstance(gate, BaseTenantModuleGate)

    def test_unknown_provider_is_rejected(self) -> None:
        """配置写了未注册的实现名：解析期报插件错误（不静默回落）。"""
        settings = Settings.model_validate({"app": {"name": "bms"}, "tenant_module": {"provider": "nope"}})

        with pytest.raises(PluginError):
            get_tenant_module_gate(_request(settings))

    def test_gate_contract_identity(self) -> None:
        """契约身份：能力域键 / 插件键 / 占位名 / 契约版本。"""
        gate = NullTenantModuleGate()

        assert gate.key == "tenant_module"
        assert gate.plugin_key == "tenant_module"
        assert gate.plugin_name == "null"
        assert gate.contract_version
