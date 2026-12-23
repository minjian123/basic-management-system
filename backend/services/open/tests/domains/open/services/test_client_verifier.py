"""open 消费方客户端校验测试（阶段十 02_01；Kiwi 3618）。

覆盖：
- `bms_open.capabilities` 能力常量与使用声明（`degrade=none`），`ApplicationFactory.capability_usages()`；
- 能力解析可定位 `identity.identity_federation.client-verify`；
- `OpenClientVerifier.verify` 经能力契约调用、响应解析为不可变值对象、不缓存；
- 能力取用 / 调用异常 / 非 200 / 业务码非 0 / 响应契约非法统一 `ServiceUnavailableError`（10007/503，fail-closed）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.collaboration.resolver import resolve_capability
from bms_core.collaboration.usage import DEGRADE_NONE
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_open import main as open_main
from bms_open.capabilities import (
    CAPABILITY_IDENTITY_CLIENT_CONFIG,
    CAPABILITY_IDENTITY_CLIENT_VERIFY,
    CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
    OPEN_CAPABILITY_USAGES,
)
from bms_open.domains.open.services import client_verifier as verifier_module
from bms_open.domains.open.services.client_verifier import ClientVerification, OpenClientVerifier
from bms_open.main import ApplicationFactory
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import OpenCase, ServiceUnitCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3618)

_VERIFY_PATH = "/api/v1/identity/internal/clients/verify"


def _data(**overrides: object) -> Any:
    """构造合法能力响应 data（可覆盖字段）。"""
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    values.update(
        {
            "found": True,
            "verified": True,
            "reason": "ok",
            "client_id": "bms_demo",
            "tenant_id": "1001",
            "grant_types": ["client_credentials"],
            "scopes": ["open:read", "open:write"],
            "ip_whitelist": ["10.0.0.0/8"],
            "status": "enabled",
            "version": 3,
        }
    )
    values.update(overrides)
    return values


class TestCapabilityDeclaration(ServiceUnitCase):
    """能力常量、使用声明与解析定位。"""

    async def test_usage_declaration_and_factory(self) -> None:
        """能力名与 usage 声明（degrade=none）一致，工厂返回该声明。"""
        _ = self.app  # 装载本仓清单（能力目录 / 域承载映射）

        assert CAPABILITY_IDENTITY_CLIENT_VERIFY == "identity.identity_federation.client-verify"
        assert CAPABILITY_IDENTITY_CLIENT_CONFIG == "identity.identity_federation.client-config"
        assert len(OPEN_CAPABILITY_USAGES) == 3
        assert [usage.name for usage in OPEN_CAPABILITY_USAGES] == [
            CAPABILITY_IDENTITY_CLIENT_VERIFY,
            CAPABILITY_IDENTITY_CLIENT_CONFIG,
            CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
        ]
        assert [usage.degrade for usage in OPEN_CAPABILITY_USAGES] == [DEGRADE_NONE, DEGRADE_NONE, DEGRADE_NONE]
        factory = ApplicationFactory()
        usages = factory.capability_usages()
        assert [item.name for item in usages] == [
            CAPABILITY_IDENTITY_CLIENT_VERIFY,
            CAPABILITY_IDENTITY_CLIENT_CONFIG,
            CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
        ]
        assert [item.degrade for item in usages] == [DEGRADE_NONE, DEGRADE_NONE, DEGRADE_NONE]
        assert open_main.OPEN_CAPABILITY_USAGES is OPEN_CAPABILITY_USAGES

    async def test_capability_resolves_to_identity_verify_path(self) -> None:
        """能力解析指向身份服务校验端点（只读、域 identity_federation）。"""
        _ = self.app
        endpoint = resolve_capability(CAPABILITY_IDENTITY_CLIENT_VERIFY)

        assert endpoint.path == _VERIFY_PATH
        assert endpoint.domain == "identity_federation"
        assert endpoint.kind == "read"
        assert endpoint.target.service_key == "identity"


class TestOpenClientVerifier(ServiceUnitCase):
    """能力客户端正常 / 失败分支。"""

    async def test_verify_calls_capability_and_parses_result(self) -> None:
        """按能力路径 POST 请求体（含密钥）并解析为不可变结果。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_VERIFY_PATH, body={"code": 0, "data": _data()})
        verifier = OpenClientVerifier(client=client)

        result = await verifier.verify(client_id="bms_demo", client_secret="s3cret")

        assert isinstance(result, ClientVerification)
        assert (result.found, result.verified, result.reason) == (True, True, "ok")
        assert result.client_id == "bms_demo"
        assert result.tenant_id == "1001"
        assert isinstance(result.grant_types, ConcurrentStableFrozenList)
        assert list(result.grant_types) == ["client_credentials"]
        assert list(result.scopes) == ["open:read", "open:write"]
        assert list(result.ip_whitelist) == ["10.0.0.0/8"]
        assert (result.status, result.version) == ("enabled", 3)
        assert len(client.requests) == 1
        request = client.requests[0]
        assert request.path == _VERIFY_PATH
        assert request.method == "POST"
        body = cast("ConcurrentStableFrozenDict[str, object]", request.json_body)
        assert body.get("client_id") == "bms_demo"
        assert body.get("client_secret") == "s3cret"

    async def test_verify_does_not_cache_results(self) -> None:
        """连续调用每次重新请求能力（不缓存结果）。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_VERIFY_PATH, body={"code": 0, "data": _data(version=1)})
        verifier = OpenClientVerifier(client=client)
        first = await verifier.verify(client_id="bms_demo", client_secret="s")
        client.respond(_VERIFY_PATH, body={"code": 0, "data": _data(version=2)})
        second = await verifier.verify(client_id="bms_demo", client_secret="s")

        assert (first.version, second.version) == (1, 2)
        assert len(client.requests) == 2

    async def test_verification_defaults_are_empty_frozen_collections(self) -> None:
        """结果值对象缺省集合为不可变空集合（未命中场景）。"""
        verification = ClientVerification(
            found=False,
            verified=False,
            reason="not_found",
            client_id="absent",
            tenant_id="1001",
        )

        assert isinstance(verification.grant_types, ConcurrentStableFrozenList)
        assert list(verification.grant_types) == []
        assert list(verification.scopes) == []
        assert list(verification.ip_whitelist) == []
        assert (verification.status, verification.version) == ("", 0)

    async def test_call_failures_fail_closed(self) -> None:
        """非 200 / 响应体非映射 / 业务码非 0 / data 非映射 / 调用异常统一 10007。"""
        _ = self.app
        cases = [
            ServiceResponse(status_code=500, content=b"{}"),
            ServiceResponse(status_code=200, content=b"[]"),
            ServiceResponse(status_code=200, content=b'{"code": 500, "data": {}}'),
            ServiceResponse(status_code=200, content=b'{"code": 0, "data": []}'),
        ]
        for response in cases:
            client = ScriptedServiceClient()
            client.responses.set(_VERIFY_PATH, response)
            with pytest.raises(ServiceUnavailableError) as exc:
                await OpenClientVerifier(client=client).verify(client_id="bms_demo", client_secret="s")
            self.assert_error(exc.value, code=10007)

        broken = ScriptedServiceClient()
        broken.raise_error = True
        with pytest.raises(ServiceUnavailableError) as call_exc:
            await OpenClientVerifier(client=broken).verify(client_id="bms_demo", client_secret="s")
        self.assert_error(call_exc.value, code=10007)

    async def test_resolve_failure_fail_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """能力取用失败统一 10007（不放行）。"""
        _ = self.app
        client = ScriptedServiceClient()

        def _raise(name: str) -> Any:
            del name
            raise RuntimeError("能力未声明")

        monkeypatch.setattr(verifier_module, "resolve_capability", _raise)
        with pytest.raises(ServiceUnavailableError) as exc:
            await OpenClientVerifier(client=client).verify(client_id="bms_demo", client_secret="s")

        self.assert_error(exc.value, code=10007)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"found": "yes"},
            {"verified": 1},
            {"reason": 1},
            {"client_id": 1},
            {"tenant_id": 1},
            {"status": None},
            {"version": True},
            {"version": "1"},
            {"grant_types": "x"},
            {"grant_types": [1]},
            {"scopes": "x"},
            {"ip_whitelist": [None]},
        ],
    )
    async def test_invalid_response_contract_fail_closed(self, overrides: Any) -> None:
        """响应字段类型 / 形态非法统一 10007。"""
        _ = self.app
        client = ScriptedServiceClient()
        client.respond(_VERIFY_PATH, body={"code": 0, "data": _data(**overrides)})

        with pytest.raises(ServiceUnavailableError) as exc:
            await OpenClientVerifier(client=client).verify(client_id="bms_demo", client_secret="s")

        self.assert_error(exc.value, code=10007)


class _HttpAdapter(BaseServiceClient):
    """把能力请求转成真实 HTTP 的测试适配器（服务令牌由 service_http 注入）。"""

    auto_register = False
    plugin_name = "test-http-adapter"

    def __init__(self, client: Any) -> None:
        self._client = client

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        body = dict(request.json_body or {})
        response = await self._client.post(request.path, json=body)
        return ServiceResponse(status_code=response.status_code, content=response.content)


class TestOpenClientVerifierEndToEnd(OpenCase):
    """系统档端到端：open 消费方经能力契约调用真实身份服务能力端点。"""

    async def test_open_service_calls_identity_capability_over_http(self) -> None:
        """open 服务身份 + identity_federation 域经真实 HTTP 完成一次客户端校验（未登记返回 not_found）。"""
        _ = self.app  # 装载本仓清单（能力目录），跨 worker 独立运行时不依赖同进程其它用例
        async with service_http("identity", "open", domains=("identity_federation",)) as http:
            verifier = OpenClientVerifier(client=_HttpAdapter(http))
            result = await verifier.verify(client_id="absent-e2e-client", client_secret="")

        assert isinstance(result, ClientVerification)
        assert (result.found, result.verified, result.reason) == (False, False, "not_found")
        assert result.tenant_id == "1001"
        assert result.version == 0
