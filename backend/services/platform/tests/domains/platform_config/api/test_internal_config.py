"""系统参数内部端点（Kiwi 3218）：批量取参数值、能力或服务白名单。

`/platform/internal/configs/resolve` 的鉴权是 `require_capability_or_service("platform.platform_config.snapshot",
"identity", "file", "open")`：产品调用按**能力分配**判定，`identity` / `file` / `open` 等平台自持服务走白名单。

测试装配态 `[config_source]` 由装配层缺省置为 `sql`（真实读租户库 `sys_config`），故这里直接断言**取数结果**：
种子键回带真实值、未登记键不返回（缺失由调用方回落代码默认）。
"""

from __future__ import annotations

import pytest

from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from tests_support.cases import PlatformTenantSessionCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3218)

_RESOLVE_API = "/api/v1/platform/internal/configs/resolve"
_SEED_KEY = "captcha.scene.login.ttl"
_SEED_VALUE = next(item.value for item in PLATFORM_CONFIG_DEFAULTS if item.config_key == _SEED_KEY)
_ABSENT_KEY = "absent.key.for.test"


class TestInternalConfigApi(PlatformTenantSessionCase):
    """批量取参数值（服务间调用）。"""

    async def test_whitelisted_service_gets_real_values(self) -> None:
        """`identity` 属白名单：种子键回带真实值，未登记键不返回。"""
        async with service_http("platform", "identity") as client:
            response = await client.post(_RESOLVE_API, json={"keys": [_SEED_KEY, _ABSENT_KEY]})

        values = response.json()["data"]["values"]
        assert values == {_SEED_KEY: _SEED_VALUE}

    async def test_second_whitelisted_service_allowed(self) -> None:
        """本仓其余平台自持服务（如 `file` / `tenant`）同在白名单内。"""
        for service in ("file", "tenant", "open"):
            async with service_http("platform", service) as client:
                response = await client.post(_RESOLVE_API, json={"keys": [_SEED_KEY]})

            assert response.status_code == 200
            assert response.json()["data"]["values"] == {_SEED_KEY: _SEED_VALUE}

    async def test_other_service_rejected(self) -> None:
        """非白名单外部服务（如 `biz`）且无能力分配时被拒（403）。"""
        async with service_http("platform", "biz") as client:
            response = await client.post(_RESOLVE_API, json={"keys": [_SEED_KEY]})

        assert response.status_code == 403

    async def test_user_token_rejected(self) -> None:
        """用户票据不得访问内部端点（401 / 403）。"""
        response = await self.http.post(_RESOLVE_API, json={"keys": [_SEED_KEY]})

        assert response.status_code in (401, 403)
