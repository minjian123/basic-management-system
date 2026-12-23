"""open 消费方身份客户端配置只读能力测试（阶段十 03_01；Kiwi 3624）。

覆盖：
- `bms_open.capabilities` 能力名与使用声明（client-verify + client-config 均 `degrade=none`）；
- `resolve_capability` 定位 `identity.identity_federation.client-config`（路径 / 域 / kind / 服务）；
- `OpenClientConfigClient.fetch` 经能力契约调用、严格解析 `ClientConfig`（集合为不可变集合类）、每次调用不缓存；
- 能力取用 / 调用异常 / 非 200 / 响应体非映射 / 业务码非 0 / `data` 非映射 / 字段类型或列表元素非法
  统一 `ServiceUnavailableError`（10007 / 503 fail-closed）。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.collaboration.resolver import resolve_capability
from bms_core.collaboration.usage import DEGRADE_NONE
from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_open.capabilities import (
    CAPABILITY_IDENTITY_CLIENT_CONFIG,
    CAPABILITY_IDENTITY_CLIENT_VERIFY,
    CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
    OPEN_CAPABILITY_USAGES,
)
from bms_open.domains.open.services.open_identity_config import ClientConfig, OpenClientConfigClient
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3624)

_CONFIG_PATH = "/api/v1/identity/internal/clients/config"


def _data(**overrides: object) -> Any:
    """构造合法配置能力响应 data。"""
    values: Any = {
        "found": True,
        "client_id": "bms_demo",
        "tenant_id": "1001",
        "grant_types": ["client_credentials"],
        "scopes": ["open:read", "open:write"],
        "ip_whitelist": ["10.0.0.0/8"],
        "status": "enabled",
        "version": 3,
    }
    values.update(overrides)
    return values


class TestCapabilityDeclaration(ServiceUnitCase):
    """能力常量 / 使用声明 / 能力解析定位。"""

    async def test_usage_declaration_includes_config_with_degrade_none(self) -> None:
        """使用声明含客户端校验 / 配置与平台调用日志查询能力（均 degrade=none）。"""
        _ = self.app

        assert CAPABILITY_IDENTITY_CLIENT_CONFIG == "identity.identity_federation.client-config"
        assert CAPABILITY_PLATFORM_LOG_OPEN_QUERY == "platform.log.open-log-query"
        assert [usage.name for usage in OPEN_CAPABILITY_USAGES] == [
            CAPABILITY_IDENTITY_CLIENT_VERIFY,
            CAPABILITY_IDENTITY_CLIENT_CONFIG,
            CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
        ]
        assert [usage.degrade for usage in OPEN_CAPABILITY_USAGES] == [DEGRADE_NONE, DEGRADE_NONE, DEGRADE_NONE]

    async def test_capability_resolves_to_identity_config_path(self) -> None:
        """能力解析指向身份服务配置端点（只读、域 identity_federation）。"""
        _ = self.app
        endpoint = resolve_capability(CAPABILITY_IDENTITY_CLIENT_CONFIG)

        assert endpoint.path == _CONFIG_PATH
        assert endpoint.domain == "identity_federation"
        assert endpoint.kind == "read"
        assert endpoint.target.service_key == "identity"


class TestOpenClientConfigClient(ServiceUnitCase):
    """能力客户端成功解析与 fail-closed 失败分支。"""

    async def test_fetch_calls_capability_and_parses_result(self) -> None:
        """按能力路径 POST `client_id` 并解析为不可变 `ClientConfig`。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_CONFIG_PATH, body={"code": 0, "data": _data()})
        config_client = OpenClientConfigClient(client=client)

        result = await config_client.fetch(client_id="bms_demo")

        assert isinstance(result, ClientConfig)
        assert (result.found, result.client_id, result.tenant_id) == (True, "bms_demo", "1001")
        assert isinstance(result.grant_types, ConcurrentStableFrozenList)
        assert list(result.grant_types) == ["client_credentials"]
        assert list(result.scopes) == ["open:read", "open:write"]
        assert list(result.ip_whitelist) == ["10.0.0.0/8"]
        assert (result.status, result.version) == ("enabled", 3)
        assert len(client.requests) == 1
        request = client.requests[0]
        assert (request.path, request.method) == (_CONFIG_PATH, "POST")
        body = request.json_body
        assert body is not None
        assert body.get("client_id") == "bms_demo"

    async def test_fetch_does_not_cache_results(self) -> None:
        """连续调用每次重新请求能力（不缓存）。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_CONFIG_PATH, body={"code": 0, "data": _data(version=1)})
        config_client = OpenClientConfigClient(client=client)
        first = await config_client.fetch(client_id="bms_demo")
        client.respond(_CONFIG_PATH, body={"code": 0, "data": _data(version=2)})
        second = await config_client.fetch(client_id="bms_demo")

        assert (first.version, second.version) == (1, 2)
        assert len(client.requests) == 2

    async def test_config_defaults_are_empty_frozen_collections(self) -> None:
        """未找到场景默认构造的集合字段为不可变空列表。"""
        config = ClientConfig(found=False, client_id="absent", tenant_id="1001")

        assert isinstance(config.grant_types, ConcurrentStableFrozenList)
        assert isinstance(config.scopes, ConcurrentStableFrozenList)
        assert isinstance(config.ip_whitelist, ConcurrentStableFrozenList)
        assert list(config.grant_types) == []
        assert list(config.scopes) == []
        assert list(config.ip_whitelist) == []
        assert (config.status, config.version) == ("", 0)

    @pytest.mark.parametrize(
        "body",
        (
            {"code": 0, "data": _data(found="yes")},
            {"code": 0, "data": _data(client_id=1)},
            {"code": 0, "data": _data(tenant_id=None)},
            {"code": 0, "data": _data(grant_types="not-list")},
            {"code": 0, "data": _data(scopes=["open:read", 1])},
            {"code": 0, "data": _data(ip_whitelist={"a": 1})},
            {"code": 0, "data": _data(status=1)},
            {"code": 0, "data": _data(version=True)},
            {"code": 0, "data": _data(version="3")},
            {"code": 0, "data": ["not", "mapping"]},
            {"code": 0, "data": None},
            {"code": 1, "data": _data()},
        ),
    )
    async def test_invalid_payload_fields_fail_closed(self, body: Any) -> None:
        """字段缺失 / 类型非法 / data 非映射 / 业务码非 0 → 10007/503。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_CONFIG_PATH, body=body)
        config_client = OpenClientConfigClient(client=client)

        with pytest.raises(ServiceUnavailableError) as exc:
            await config_client.fetch(client_id="bms_demo")
        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    @pytest.mark.parametrize(
        ("status_code", "body"),
        (
            (503, {"code": 0, "data": _data()}),
            (200, ["not-mapping"]),
            (200, None),
        ),
    )
    async def test_transport_and_envelope_failures_fail_closed(self, status_code: int, body: Any) -> None:
        """非 200 / 响应体非映射 / 空体 → 10007/503。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_CONFIG_PATH, status_code=status_code, body=body)
        config_client = OpenClientConfigClient(client=client)

        with pytest.raises(ServiceUnavailableError) as exc:
            await config_client.fetch(client_id="bms_demo")
        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    async def test_client_exception_fails_closed(self) -> None:
        """能力取用 / 调用异常 → 10007/503。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.raise_error = True
        config_client = OpenClientConfigClient(client=client)

        with pytest.raises(ServiceUnavailableError) as exc:
            await config_client.fetch(client_id="bms_demo")
        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503
