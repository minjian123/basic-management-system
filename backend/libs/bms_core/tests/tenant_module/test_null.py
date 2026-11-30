"""租户模块门禁占位实现（Kiwi 3047）。

为什么钉住：未接入真实实现时占位门禁必须**全部放行**——占位里误加拦截会让整站请求在
`[tenant_module].provider` 缺省时成片 82008。
"""

from __future__ import annotations

import pytest

from bms_core.tenant_module.base import TENANT_MODULE_STATE_ENABLED
from bms_core.tenant_module.null import NullTenantModuleGate
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3047)


class TestNullTenantModuleGate(UnitCase):
    """占位门禁：恒已开通。"""

    @pytest.mark.parametrize(("tenant_id", "module_key"), ((1, "pur"), (0, "pay"), (99, "sale"), (1, "platform")))
    async def test_state_is_always_enabled(self, tenant_id: int, module_key: str) -> None:
        """任意租户与任意模块：状态恒为已启用。"""
        gate = NullTenantModuleGate()

        state = await gate.state(tenant_id=tenant_id, tenant_code="demo", module_key=module_key)

        assert state == TENANT_MODULE_STATE_ENABLED

    async def test_ensure_never_blocks(self) -> None:
        """校验恒放行（可勾选模块也不拦）。"""
        gate = NullTenantModuleGate()

        await gate.ensure(tenant_id=1, tenant_code="demo", module_key="pur")
        await gate.ensure(tenant_id=None, tenant_code=None, module_key="pur")

    def test_plugin_identity(self) -> None:
        """占位实现登记名固定为 `null`（供按配置解析与清单展示）。"""
        gate = NullTenantModuleGate()

        assert gate.plugin_key == "tenant_module"
        assert gate.plugin_name == "null"
