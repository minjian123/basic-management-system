"""服务间调用契约（策略与请求响应、边界校验、地址拼装、提供者）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.api.base import API_PREFIX
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import ServiceClientSettings, Settings
from bms_core.core.exceptions import ParamError
from bms_core.core.service_endpoints import register_service_endpoints, reset_service_endpoints
from bms_core.servicecall import base as base_module
from bms_core.servicecall import http as http_module
from bms_core.servicecall import null as null_module
from bms_core.servicecall.base import (
    AUTHORIZATION_HEADER,
    DEFAULT_BASE_URL_TEMPLATE,
    DEFAULT_CALL_TIMEOUT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_BACKOFF,
    DEFAULT_RETRY_STATUSES,
    SERVICE_CALL_DEPENDENCY_PREFIX,
    SERVICE_CLIENT_OPTION_BASE_URL,
    BaseServiceClient,
    ServiceCallPolicy,
    ServiceRequest,
    ServiceResponse,
    build_service_url,
    get_service_client,
    resolve_rate_limit_key,
    service_dependency,
    validate_service_request,
)
from bms_core.servicecall.null import NullServiceClient
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2683)

_ENABLED_SERVICE = "platform"
"""服务目录里登记启用的平台服务（校验用例的目标）。"""


def _request(
    *,
    service: str = _ENABLED_SERVICE,
    method: str = "POST",
    path: str = "/api/v1/demo",
    **overrides: Any,
) -> ServiceRequest:
    """构造一次调用请求（只覆盖用例关心的字段）。"""
    fields: ConcurrentStableDict[str, Any] = ConcurrentStableDict({"service": service, "method": method, "path": path})
    for key, value in overrides.items():
        fields.set(key, value)
    return ServiceRequest(**dict(fields.items()))


class TestConstants(UnitCase):
    """常量与依赖标识是熔断 / 降级 / 寻址的唯一来源。"""

    def test_defaults(self) -> None:
        assert DEFAULT_CALL_TIMEOUT == 5.0
        assert DEFAULT_MAX_RETRIES == 2
        assert DEFAULT_RETRY_BACKOFF == 0.1
        assert list(DEFAULT_RETRY_STATUSES) == [429, 500, 502, 503, 504]
        assert DEFAULT_BASE_URL_TEMPLATE == "http://{service}:8000"
        assert SERVICE_CLIENT_OPTION_BASE_URL == "base_url_template"
        assert SERVICE_CALL_DEPENDENCY_PREFIX == "service:"
        assert AUTHORIZATION_HEADER == "authorization"

    def test_dependency_identifier(self) -> None:
        assert service_dependency("msg") == "service:msg"


class TestPolicyAndValues(UnitCase):
    """策略 / 请求 / 响应值对象的缺省与解析口径。"""

    def test_policy_defaults(self) -> None:
        policy = ServiceCallPolicy()

        assert policy.timeout == DEFAULT_CALL_TIMEOUT
        assert policy.max_retries == DEFAULT_MAX_RETRIES
        assert policy.retry_backoff == DEFAULT_RETRY_BACKOFF
        assert policy.circuit_breaker is True
        assert policy.rate_limit is None
        assert policy.rate_limit_key is None
        assert list(policy.retry_statuses) == [429, 500, 502, 503, 504]
        assert list(policy.scopes) == []

    def test_policy_collections_are_not_shared(self) -> None:
        first = ServiceCallPolicy()
        second = ServiceCallPolicy()

        # 缺省值经工厂复制：两个实例不共享同一张表。
        assert first.retry_statuses is not second.retry_statuses
        assert isinstance(first.retry_statuses, ConcurrentStableFrozenList)
        assert first.scopes is not second.scopes

    def test_request_defaults(self) -> None:
        first = _request()
        second = _request()

        assert first.policy is not second.policy
        assert first.base_url is None
        assert first.local is False
        assert first.query is None
        assert first.headers is None
        assert first.json_body is None
        assert first.content is None
        assert first.tenant_id is None

    def test_payload_parses_json(self) -> None:
        response = ServiceResponse(status_code=200, content=b'{"ok": true}')

        assert response.payload() == {"ok": True}

    def test_payload_empty_body_is_none(self) -> None:
        assert ServiceResponse(status_code=204).payload() is None

    def test_payload_non_json_is_none(self) -> None:
        assert ServiceResponse(status_code=200, content=b"not-json").payload() is None

    def test_payload_non_utf8_is_none(self) -> None:
        assert ServiceResponse(status_code=200, content=b"\xff\xfe").payload() is None

    def test_response_defaults(self) -> None:
        response = ServiceResponse(status_code=200)

        assert isinstance(response.headers, ConcurrentStableFrozenDict)
        assert list(response.headers.items()) == []
        assert response.content == b""

    def test_rate_limit_key_explicit_and_default(self) -> None:
        explicit = _request(policy=ServiceCallPolicy(rate_limit_key="bms:global:rate:service:custom"))

        assert resolve_rate_limit_key(explicit) == "bms:global:rate:service:custom"
        assert resolve_rate_limit_key(_request()) == f"bms:global:rate:service:{_ENABLED_SERVICE}"


class TestValidate(UnitCase):
    """公开契约边界校验：越界即拒、不发起调用。"""

    def test_valid_request_passes(self) -> None:
        validate_service_request(_request())
        validate_service_request(_request(path=API_PREFIX))

    def test_unknown_service_is_rejected(self) -> None:
        with pytest.raises(ParamError) as caught:
            validate_service_request(_request(service="not-registered"))

        assert caught.value.code == 10001
        assert "未登记" in str(caught.value.message)

    def test_empty_service_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_service_request(_request(service=""))

    def test_path_outside_public_surface_is_rejected(self) -> None:
        for path in ("/internal/demo", "/api/v2/demo", "/api/v1x/demo"):
            with pytest.raises(ParamError):
                validate_service_request(_request(path=path))

    def test_empty_method_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_service_request(_request(method=""))

    def test_non_http_base_url_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_service_request(_request(base_url="msg:8000"))

        validate_service_request(_request(base_url="https://msg.internal"))

    def test_non_positive_timeout_is_rejected(self) -> None:
        for timeout in (0.0, -1.0):
            with pytest.raises(ParamError):
                validate_service_request(_request(policy=ServiceCallPolicy(timeout=timeout)))

    def test_negative_retries_are_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_service_request(_request(policy=ServiceCallPolicy(max_retries=-1)))

        validate_service_request(_request(policy=ServiceCallPolicy(max_retries=0)))


class TestBuildUrl(UnitCase):
    """地址拼装三段：显式基址 → 端点覆盖 → 基址模板。"""

    def test_template_derivation(self) -> None:
        assert build_service_url(_request(method="GET")) == "http://platform:8000/api/v1/demo"
        assert build_service_url(_request(method="GET"), "https://{service}.internal") == (
            "https://platform.internal/api/v1/demo"
        )

    def test_explicit_base_url_wins(self) -> None:
        request = _request(base_url="http://127.0.0.1:9001/")

        assert build_service_url(request) == "http://127.0.0.1:9001/api/v1/demo"

    def test_endpoint_override_wins_over_template(self) -> None:
        register_service_endpoints(ConcurrentStableDict({"platform": "http://10.0.0.5:8001/"}))
        try:
            assert build_service_url(_request()) == "http://10.0.0.5:8001/api/v1/demo"
        finally:
            reset_service_endpoints()

    def test_query_is_appended_in_insertion_order(self) -> None:
        request = _request(query=ConcurrentStableFrozenDict({"b": "2", "a": "1"}))

        assert build_service_url(request) == "http://platform:8000/api/v1/demo?b=2&a=1"


class _PlainClient(BaseServiceClient):
    """只实现 `call` 的最小客户端（验证基类缺省方法）。"""

    auto_register = False

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        del request
        return ServiceResponse(status_code=200)


class TestBaseClient(UnitCase):
    """基类缺省与空实现。"""

    def test_base_defaults(self) -> None:
        client = _PlainClient()

        assert client.key == "service_client"
        assert client.plugin_key == "service_client"
        assert client.contract_version == BaseServiceClient.contract_version

    def test_bind_local_app_default_is_noop(self) -> None:
        client = _PlainClient()

        assert client.bind_local_app(cast(Any, object())) is None
        assert not hasattr(client, "_local_app")

    async def test_null_client_always_succeeds(self) -> None:
        response = await NullServiceClient().call(_request())

        assert response.status_code == 200
        assert list(response.headers.items()) == []
        assert response.content == b""


class TestProvider(UnitCase):
    """依赖注入提供者按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        sentinel = SimpleNamespace(name="client")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings(service_client=ServiceClientSettings(provider="http"))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_service_client(cast(Any, request)) is sentinel
        assert list(calls) == [("service_client", "http", BaseServiceClient.contract_version)]


class TestPackageExports(UnitCase):
    """包出口与定义模块是同一对象（防重复定义 / 漏导出）。"""

    def test_public_names_are_bound_to_definition_modules(self) -> None:
        from bms_core import servicecall as package

        assert package.ServiceRequest is ServiceRequest
        assert package.ServiceResponse is ServiceResponse
        assert package.ServiceCallPolicy is ServiceCallPolicy
        assert package.BaseServiceClient is BaseServiceClient
        assert package.HttpServiceClient is http_module.HttpServiceClient
        assert package.NullServiceClient is null_module.NullServiceClient
        assert package.build_service_url is build_service_url
        assert package.validate_service_request is validate_service_request
        assert package.get_service_client is get_service_client
        assert package.service_dependency is service_dependency
        assert package.register_service_endpoints is base_module.register_service_endpoints
        assert package.reset_service_endpoints is base_module.reset_service_endpoints
