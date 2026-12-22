"""跨服务插件聚合视图用例（Kiwi 3543）：真实取数、并发降级、鉴权与共享端点。

- 聚合真实响应：`placeholder=false`、`services` 为全部已启用平台服务（升序，含 `platform` 自身），
  自身本进程直取、其余经服务间契约 `GET /api/v1/plugins` 取数；远端多余字段 / 密钥不透传；
- 并发与策略：远端调用并发执行，策略 `timeout=5.0`、`max_retries=0`；
- 单服务失败（调用异常 / 非 2xx / 载荷非法）降级为 `unreachable` + 空分组，整请求仍 200；
- 鉴权：登录用户须持 `platform:manage`（普通用户 403 + 30001，系统管理员放行），服务身份放行，无凭证 401；
- 共享插件清单路由由应用工厂自动挂载到各服务；只读无写方法；响应不含 `options` 密钥。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError, ServiceUnavailableError
from bms_core.servicecall.base import ServiceRequest, ServiceResponse
from bms_core.servicecall.http import HttpServiceClient
from bms_core.services.module_registry import (
    SERVICE_CATALOG,
    ModuleRecord,
    ModuleStatus,
    ServiceGroup,
)
from tests_support.auth import auth_headers
from tests_support.cases import PlatformCase
from tests_support.identity import app_scope, build_request
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3543)

_API = "/api/v1/plugins"
_AGGREGATE = f"{_API}/aggregate"


def _target_records() -> ConcurrentStableList[ModuleRecord]:
    """期望纳入聚合的服务目录记录（已启用、非产品分组的平台服务，按 `service_key` 升序）。"""
    records = ConcurrentStableList(
        record
        for record in SERVICE_CATALOG
        if record.service_key is not None
        and record.status == ModuleStatus.ENABLED
        and record.service_group != ServiceGroup.PRODUCT
    )
    return ConcurrentStableList(sorted(records, key=lambda record: cast("str", record.service_key)))


def _service_keys() -> ConcurrentStableList[str]:
    """期望纳入聚合的服务键清单（升序）。"""
    return ConcurrentStableList(cast("str", record.service_key) for record in _target_records())


_Responder = Callable[[ServiceRequest], ServiceResponse | Awaitable[ServiceResponse]]
_PayloadFactory = Callable[[str], object]


class _StubCall:
    """服务间调用替身（记录请求，按服务返回定制响应或抛错）。"""

    def __init__(
        self,
        *,
        responder: _Responder | None = None,
        payload_factory: _PayloadFactory | None = None,
    ) -> None:
        """初始化。

        Args:
            responder: 自定义应答（同步返回或异步返回 `ServiceResponse`）。
            payload_factory: 按服务键生成成功响应 `data` 载荷。
        """
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()
        self._responder = responder
        self._payload_factory = payload_factory

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回替身响应。"""
        self.calls.add(request)
        if self._responder is not None:
            result = self._responder(request)
            if isinstance(result, ServiceResponse):
                return result
            return await result
        data: object = self._payload_factory(request.service) if self._payload_factory is not None else []
        return _ok_response(data)


def _ok_response(data: object) -> ServiceResponse:
    """构造统一成功响应（JSON 字节体）。"""
    content = json.dumps({"code": 0, "message": "ok", "data": data}).encode("utf-8")
    return ServiceResponse(status_code=200, content=content)


class _AggregateCase(PlatformCase):
    """聚合用例共用：服务间客户端（装配态 `http` 实现）以方法替身接管调用。"""

    def install_stub(self, stub: _StubCall) -> _StubCall:
        """把服务间客户端替身挂到本用例（用例结束自动还原）。

        Args:
            stub: 服务间调用替身。

        Returns:
            _StubCall: 传入的替身（便于链式断言）。
        """

        async def _call(_client: HttpServiceClient, request: ServiceRequest) -> ServiceResponse:
            """转调替身。"""
            return await stub.call(request)

        self.monkeypatch.setattr(HttpServiceClient, "call", _call)
        return stub

    async def aggregate_with_stub(self, stub: _StubCall) -> Any:
        """局部组件直调聚合端点（显式注入服务调用替身，进程内生效）。"""
        from bms_core.api.base import AuthContext
        from bms_platform.api import plugins as plugins_api

        request = build_request(self.app, path=_AGGREGATE, method="GET")
        context = AuthContext(subject="identity", source="service")
        with app_scope(self.app):
            return await plugins_api.aggregate_plugins(request, context, cast("Any", stub))

    async def own_plugin_groups(self) -> Any:
        """局部组件直调共享插件清单端点，取本服务自身分组（与聚合同应用状态）。"""
        from bms_core.api.base import AuthContext
        from bms_core.api.plugins import list_plugins

        request = build_request(self.app, path=_API, method="GET")
        context = AuthContext(subject="identity", source="service")
        with app_scope(self.app):
            result = await list_plugins(request, context)
        groups: Any = result.data
        assert groups is not None
        return [group.model_dump() for group in groups]


class TestAggregateContract(_AggregateCase):
    """聚合真实响应契约（11 服务、自身直取、远端取数、不含密钥）。"""

    async def test_aggregate_real_contract(self) -> None:
        """聚合返回全部启用平台服务、字段正确且不透传远端多余密钥字段。"""
        keys = _service_keys()
        remote_keys = [key for key in keys if key != "platform"]

        def payload_for(service: str) -> object:
            return [
                {
                    "plugin_key": f"demo_{service}",
                    "provider": f"{service}_impl",
                    "secret_key": "top-secret",
                    "implementations": [
                        {
                            "plugin_name": f"{service}_impl",
                            "contract_version": "0.1.0",
                            "status": "active",
                            "options": {"secret_key": "top-secret"},
                        },
                        {
                            "plugin_name": "null",
                            "contract_version": "0.1.0",
                            "status": "registered",
                        },
                    ],
                }
            ]

        stub = _StubCall(payload_factory=payload_for)

        result = await self.aggregate_with_stub(stub)

        assert result.code == 0
        data = result.data
        assert data is not None
        assert data.placeholder is False
        services = data.services
        assert [item.service_key for item in services] == keys

        own_groups = await self.own_plugin_groups()
        catalog_titles = {cast("str", record.service_key): record.name for record in _target_records()}
        for item in services:
            key = item.service_key
            assert item.service_title == catalog_titles[key]
            assert item.status == "ok"
            if key == "platform":
                assert [group.model_dump() for group in item.groups] == own_groups
            else:
                group = item.groups[0]
                assert group.plugin_key == f"demo_{key}"
                assert group.provider == f"{key}_impl"
                assert [entry.status for entry in group.implementations] == ["active", "registered"]
                assert set(group.model_dump()) == {"plugin_key", "provider", "implementations"}
                assert all(
                    set(entry.model_dump()) == {"plugin_name", "contract_version", "status"}
                    for entry in group.implementations
                )

        rendered = result.model_dump_json()
        assert "top-secret" not in rendered
        assert "secret_key" not in rendered
        assert "options" not in rendered

        called = [call.service for call in stub.calls]
        assert sorted(called) == remote_keys
        for call in stub.calls:
            assert call.method == "GET"
            assert call.path == _API
            assert call.policy.timeout == 5.0
            assert call.policy.max_retries == 0


class TestAggregateConcurrency(_AggregateCase):
    """远端取数并发执行与调用策略。"""

    async def test_remote_calls_concurrent(self) -> None:
        """全部远端服务同时发起调用（串行实现会因等待屏障超时失败）。"""
        expected_remote = len(_service_keys()) - 1
        all_started = asyncio.Event()
        active = 0
        max_active = 0
        barrier_timeout = 2.0

        async def responder(request: ServiceRequest) -> ServiceResponse:
            del request
            nonlocal active, max_active
            active += 1
            if active > max_active:
                max_active = active
            if active == expected_remote:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=barrier_timeout)
            active -= 1
            return _ok_response([])

        stub = _StubCall(responder=responder)

        result = await self.aggregate_with_stub(stub)

        data = result.data
        assert data is not None
        assert data.placeholder is False
        assert max_active == expected_remote
        assert len(stub.calls) == expected_remote
        assert set(call.service for call in stub.calls) == set(_service_keys()) - {"platform"}
        for call in stub.calls:
            assert call.policy.timeout == 5.0
            assert call.policy.max_retries == 0


class TestAggregateDegradation(_AggregateCase):
    """单服务失败降级：条目保留 `unreachable`、组为空，其余正常返回。"""

    async def test_single_service_failures_degrade(self) -> None:
        """调用异常 / 非 2xx / 非法载荷均只影响该服务条目。"""
        remote_keys = [key for key in _service_keys() if key != "platform"]
        assert len(remote_keys) == 10
        (
            unavailable,
            bad_status,
            bad_json,
            bad_code,
            bad_data,
            bad_item,
            param_error,
            healthy,
            healthy_extra,
            healthy_more,
        ) = remote_keys

        def responder(request: ServiceRequest) -> ServiceResponse:
            if request.service == unavailable:
                raise ServiceUnavailableError("服务不可达")
            if request.service == bad_status:
                return ServiceResponse(status_code=500, content=b'{"code":0,"data":[]}')
            if request.service == bad_json:
                return ServiceResponse(status_code=200, content=b"not-json")
            if request.service == bad_code:
                return ServiceResponse(
                    status_code=200,
                    content=json.dumps({"code": 500, "message": "err", "data": []}).encode("utf-8"),
                )
            if request.service == bad_data:
                return _ok_response({"unexpected": True})
            if request.service == bad_item:
                return _ok_response([{"plugin_key": "only_key"}])
            if request.service == param_error:
                raise ParamError("非法调用")
            return _ok_response(
                [
                    {
                        "plugin_key": "cache",
                        "provider": "memory",
                        "implementations": [
                            {
                                "plugin_name": "memory",
                                "contract_version": "0.1.0",
                                "status": "active",
                            }
                        ],
                    }
                ]
            )

        result = await self.aggregate_with_stub(_StubCall(responder=responder))

        data = result.data
        assert data is not None
        assert data.placeholder is False
        entries = {item.service_key: item for item in data.services}
        for key in (unavailable, bad_status, bad_json, bad_code, bad_data, bad_item, param_error):
            assert entries[key].status == "unreachable"
            assert list(entries[key].groups) == []
        assert entries[healthy].status == "ok"
        assert entries[healthy].groups[0].plugin_key == "cache"
        assert entries[healthy_extra].status == "ok"
        assert entries[healthy_extra].groups[0].plugin_key == "cache"
        assert entries[healthy_more].status == "ok"
        assert entries[healthy_more].groups[0].plugin_key == "cache"
        assert entries["platform"].status == "ok"
        assert entries["platform"].groups

    async def test_malformed_group_shapes_degrade(self) -> None:
        """分组条目 / 实现列表 / 实现项形态非法时整服务条目降级为 `unreachable`。"""
        cases: ConcurrentStableList[object] = ConcurrentStableList(
            [
                [123],
                [{"plugin_key": "k", "provider": "p"}],
                [{"plugin_key": "k", "provider": "p", "implementations": "oops"}],
                [{"plugin_key": "k", "provider": "p", "implementations": ["oops"]}],
            ]
        )
        for payload in cases:
            result = await self.aggregate_with_stub(_StubCall(payload_factory=lambda _service, data=payload: data))

            data = result.data
            assert data is not None
            entries = {item.service_key: item for item in data.services}
            assert entries["platform"].status == "ok"
            for key, entry in entries.items():
                if key != "platform":
                    assert entry.status == "unreachable"
                    assert list(entry.groups) == []


class TestAggregateAuth(_AggregateCase):
    """双模鉴权与 `platform:manage` 权限码口径。"""

    async def test_ordinary_login_forbidden(self) -> None:
        """无角色普通登录主体访问清单 / 明细 / 聚合均 403 + 30001。"""
        headers = dict(auth_headers(subject=str(self.user_id())))
        async with self.new_http(headers=headers) as client:
            list_response = await client.get(_API)
            detail_response = await client.get(f"{_API}/health_check_registry")
            aggregate_response = await client.get(_AGGREGATE)

        for response in (list_response, detail_response, aggregate_response):
            assert response.status_code == 403
            assert response.json()["code"] == 30001

    async def test_service_identity_allowed(self) -> None:
        """服务身份（东西向服务 JWT）可读清单 / 明细 / 聚合，不要求权限码。"""
        self.install_stub(_StubCall())
        async with service_http("platform", "identity") as client:
            list_response = await client.get(_API)
            detail_response = await client.get(f"{_API}/health_check_registry")
            aggregate_response = await client.get(_AGGREGATE)

        assert list_response.status_code == 200
        assert detail_response.status_code == 200
        assert aggregate_response.status_code == 200
        assert aggregate_response.json()["data"]["placeholder"] is False

    async def test_missing_credentials_unauthorized(self) -> None:
        """无凭证一律 401（无免登录面）。"""
        async with self.new_http(headers={"X-Tenant-ID": "1001"}) as client:
            list_response = await client.get(_API)
            aggregate_response = await client.get(_AGGREGATE)

        assert list_response.status_code == 401
        assert aggregate_response.status_code == 401


class TestSharedPluginsEndpoint(_AggregateCase):
    """共享插件清单路由自动挂载到其他服务与静态路由优先匹配。"""

    async def test_other_service_exposes_plugins(self) -> None:
        """`identity` 服务自动具备只读插件清单（`plugin_key` 升序），服务身份可读。"""
        async with service_http("identity", "platform") as client:
            list_response = await client.get(_API)
            detail_response = await client.get(f"{_API}/{list_response.json()['data'][0]['plugin_key']}")

        assert list_response.status_code == 200
        groups = list_response.json()["data"]
        keys = [group["plugin_key"] for group in groups]
        assert keys
        assert keys == sorted(keys)
        assert detail_response.status_code == 200
        assert detail_response.json()["data"] == groups[0]

    async def test_aggregate_static_route_not_shadowed(self) -> None:
        """平台 `/plugins/aggregate` 命中聚合端点而非被 `{plugin_key}` 吞成 404。"""
        self.install_stub(_StubCall())
        response = await self.http.get(_AGGREGATE)

        assert response.status_code == 200
        assert response.json()["data"]["placeholder"] is False

    async def test_other_service_detail_unknown_404(self) -> None:
        """其他服务未登记能力仍走统一 404（10002）。"""
        async with service_http("identity", "platform") as client:
            response = await client.get(f"{_API}/ghost")

        assert response.status_code == 404
        assert response.json()["code"] == 10002


class TestAggregateReadonlyAndContract(_AggregateCase):
    """只读边界与公开契约。"""

    async def test_write_methods_not_allowed(self) -> None:
        """聚合与清单端点不提供写方法（405）。"""
        self.install_stub(_StubCall())
        for path in (_AGGREGATE, _API):
            for method in ("post", "put", "delete"):
                response = await getattr(self.http, method)(path)
                assert response.status_code == 405, f"{method.upper()} {path} → {response.status_code}"

    async def test_openapi_has_plugins_paths(self) -> None:
        """公开契约含共享清单与聚合路径，聚合说明为真实实现。"""
        from fastapi import APIRouter

        from bms_core.api.plugins import router as plugins_router
        from bms_platform.api.router import api_router

        mounted_plugins = APIRouter()
        mounted_plugins.include_router(plugins_router, prefix="/api/v1")
        paths = self.openapi_paths(api_router, mounted_plugins)
        assert _API in paths
        assert f"{_API}/{{plugin_key}}" in paths
        assert _AGGREGATE in paths
        description = cast("dict[str, object]", paths[_AGGREGATE]["get"])["description"]
        assert isinstance(description, str)
        assert "真实实现" in description
        assert "触发前占位" not in description

    async def test_list_response_excludes_options_secrets(self) -> None:
        """清单响应不含 `options` 密钥字段。"""
        response = await self.http.get(_API)

        assert response.status_code == 200
        assert '"options"' not in response.text
        assert "secret_key" not in response.text
