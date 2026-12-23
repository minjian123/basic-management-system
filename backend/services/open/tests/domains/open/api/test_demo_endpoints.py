"""最小示范开放端点与接入登记口径测试（阶段十 03_03；Kiwi 3629）。

覆盖：
- 生产登记表 `OPEN_ENDPOINT_SPECS`：两个示范端点（GET `/demo/profile` → `open:read`；POST `/demo/echo` →
  `open:write`）、网关路由挂载与 `/api/open/v1` 前缀不变；
- 只读示范端点：成功返回固定通用示例档案（服务标识 / 契约版本 / 两条示例条目）与调用审计；
- 写入示范端点：成功返回无状态回执（`received` / 原样 `message` / `client_id` / `received_at`）；
  请求体非法统一 `10001` 并审计；防线拒绝 `81106/403` 不出回执且审计一条；消息内容不进入审计字段；
- 契约快照 `deploy/contracts/open.json`、基线 `baseline/open.json` 与前端类型 `open.ts` 含示范端点路径与 schema / 类型；
- 概要设计 20「开放业务接入登记口径」与架构设计 09 语义链接存在且与代码登记表、契约路径一致。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request

from bms_core.api.errors import register_exception_handlers
from bms_core.audit.open_call import OpenCallAuditRecord, OpenCallAuditRecorder
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import AuthError, OpenScopeNotGrantedError
from bms_open import CONTRACT_VERSION, SERVICE_NAME
from bms_open.domains.open.api.open_gateway import build_open_gateway_router, open_api_router
from bms_open.domains.open.schemas.demo import DemoEchoRequest
from bms_open.domains.open.services.open_access import OpenCallContext
from bms_open.domains.open.services.open_demo import get_demo_profile, post_demo_echo
from bms_open.domains.open.services.open_registry import (
    OPEN_ENDPOINT_SPECS,
    OpenEndpointSpec,
    build_open_registry,
)
from tests_support.identity import build_request
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3629)

_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_REPO_ROOT = _BACKEND_ROOT.parent
_CONTRACT_PATH = _REPO_ROOT / "deploy" / "contracts" / "open.json"
_BASELINE_PATH = _REPO_ROOT / "deploy" / "contracts" / "baseline" / "open.json"
_OPEN_TS_PATH = _REPO_ROOT / "frontend" / "packages" / "api_types" / "src" / "open.ts"
_OVERVIEW_DOC = _REPO_ROOT / "bms文档" / "设计" / "概要设计" / "20_概要设计_开放接口管理.md"
_ARCH_DOC = _REPO_ROOT / "bms文档" / "设计" / "架构设计" / "09_架构设计_接口与集成.md"
_READ_PATH = "/api/open/v1/demo/profile"
_WRITE_PATH = "/api/open/v1/demo/echo"


class _StubGuard:
    """脚本化防线替身：记录命中端点 / 回填 trace / 返回上下文或抛错。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error
        self.specs: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    async def authenticate(self, request: Request, spec: OpenEndpointSpec, trace: Any) -> OpenCallContext:
        """记录命中端点并按配置回填 trace / 返回上下文或抛错。"""
        del request
        self.specs.add((spec.method, spec.path))
        trace.set("tenant_id", "1001")
        trace.set("client_id", "client-demo")
        trace.set("ip", "127.0.0.1")
        if self._error is not None:
            raise self._error
        return OpenCallContext(
            client_id="client-demo",
            tenant_id="1001",
            ip="127.0.0.1",
            method=spec.method,
            path=f"/api/open/v1{spec.path}",
        )


class _RecordingAuditor(OpenCallAuditRecorder):
    """记录型调用审计记录器替身。"""

    def __init__(self) -> None:
        self.records: ConcurrentStableList[OpenCallAuditRecord] = ConcurrentStableList()

    async def record(self, record: OpenCallAuditRecord) -> None:
        """记录审计条目。"""
        self.records.add(record)


def _build_app(*, guard: _StubGuard | None = None, auditor: _RecordingAuditor | None = None) -> FastAPI:
    """构建挂载生产登记表网关路由的局部应用（桩防线 / 记录型审计）。"""
    active_guard = guard or _StubGuard()
    active_auditor = auditor or _RecordingAuditor()
    resolver = build_open_registry(OPEN_ENDPOINT_SPECS)
    router = build_open_gateway_router(
        registry=resolver,
        guard_factory=lambda request: active_guard,  # type: ignore[return-value]  # pyright: ignore[reportReturnType]
        auditor_provider=lambda request: active_auditor,
    )
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)
    return app


@asynccontextmanager
async def _client_of(
    *,
    guard: _StubGuard | None = None,
    auditor: _RecordingAuditor | None = None,
) -> AsyncGenerator[tuple[httpx.AsyncClient, _StubGuard, _RecordingAuditor]]:
    """构建局部应用与异步 HTTP 客户端（保留守卫 / 记录器引用）。"""
    active_guard = guard or _StubGuard()
    recorder = auditor or _RecordingAuditor()
    app = _build_app(guard=active_guard, auditor=recorder)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        yield client, active_guard, recorder


class TestProductionRegistration(ServiceUnitCase):
    """生产登记表、网关路由与处理器声明。"""

    async def test_production_registry_entries(self) -> None:
        """登记表恰两条示范端点：方法与路径、scope、读写属性、处理器均正确且可构建登记表。"""
        specs = list(OPEN_ENDPOINT_SPECS)

        assert [(spec.method, spec.path, spec.required_scope, spec.is_write) for spec in specs] == [
            ("GET", "/demo/profile", "open:read", False),
            ("POST", "/demo/echo", "open:write", True),
        ]
        assert (specs[0].handler, specs[1].handler) == (get_demo_profile, post_demo_echo)
        registry = build_open_registry(OPEN_ENDPOINT_SPECS)
        assert [(spec.method, spec.path) for spec in registry.specs()] == [
            ("GET", "/demo/profile"),
            ("POST", "/demo/echo"),
        ]

    async def test_gateway_router_mounts_demo_routes(self) -> None:
        """生产网关路由前缀不变并挂载两条示范端点路由（方法与路径）。"""
        routes: Any = list(open_api_router.routes)
        mounted = [(sorted(route.methods), route.path) for route in routes]

        assert open_api_router.key == "open_gateway"
        assert open_api_router.prefix == "/api/open/v1"
        assert mounted == [(["GET"], "/api/open/v1/demo/profile"), (["POST"], "/api/open/v1/demo/echo")]


class TestDemoEndpointsHttp(ServiceUnitCase):
    """示范端点 HTTP 行为（成功 / 参数校验 / 防线拒绝 / 审计）。"""

    async def test_read_profile_success_returns_fixed_items_and_audits(self) -> None:
        """只读示范端点返回固定示例档案：服务标识 / 契约版本 / 两条示例条目，产出一条 200 审计。"""
        async with _client_of() as (client, guard, auditor):
            response = await client.get(_READ_PATH)

        assert response.status_code == 200
        payload = response.json()
        assert payload["code"] == 0
        data = payload["data"]
        assert data["service"] == SERVICE_NAME == "open"
        assert data["contract_version"] == CONTRACT_VERSION == "0.1.0"
        items = data["items"]
        assert len(items) == 2
        assert [item["code"] for item in items] == ["demo-item-1", "demo-item-2"]
        assert all(item["title"] and item["description"] for item in items)
        assert list(guard.specs) == [("GET", "/demo/profile")]
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert (record.method, record.path, record.status, record.error_code) == ("GET", _READ_PATH, 200, "")
        assert (record.tenant_id, record.client_id, record.ip) == ("1001", "client-demo", "127.0.0.1")

    async def test_write_echo_success_returns_receipt_and_does_not_leak_message(self) -> None:
        """写入示范端点返回无状态回执（原样消息 / 调用方 / 接收时间），消息不进入审计字段。"""
        marker = "echo-message-marker-9031"
        async with _client_of() as (client, guard, auditor):
            response = await client.post(_WRITE_PATH, json={"message": marker})

        assert response.status_code == 200
        payload = response.json()
        assert payload["code"] == 0
        data = payload["data"]
        assert data["received"] is True
        assert data["message"] == marker
        assert data["client_id"] == "client-demo"
        assert datetime.fromisoformat(str(data["received_at"])).year >= 2024
        assert list(guard.specs) == [("POST", "/demo/echo")]
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert (record.method, record.path, record.status, record.error_code) == ("POST", _WRITE_PATH, 200, "")
        assert marker not in str(record.error_msg)
        assert marker not in record.error_code
        assert marker not in record.path

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"message": ""},
            {"message": "x" * 257},
            {"message": "ok", "extra": 1},
        ],
    )
    async def test_write_echo_invalid_payload_returns_10001(self, body: Any) -> None:
        """请求体缺失 / 空消息 / 超 256 字符 / 多余字段统一 10001 并审计。"""
        async with _client_of() as (client, _guard, auditor):
            response = await client.post(_WRITE_PATH, json=body)

        assert response.status_code == 200
        assert response.json()["code"] == 10001
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert record.error_code == "10001"
        assert (record.method, record.path) == ("POST", _WRITE_PATH)

    async def test_write_echo_non_json_body_returns_10001(self) -> None:
        """非 JSON 请求体统一 10001 并审计。"""
        async with _client_of() as (client, _guard, auditor):
            response = await client.post(
                _WRITE_PATH,
                content=b"not-json",
                headers={"Content-Type": "application/json"},
            )

        assert response.status_code == 200
        assert response.json()["code"] == 10001
        assert auditor.records[0].error_code == "10001"

    async def test_guard_rejection_returns_81106_without_receipt(self) -> None:
        """防线未授予写 scope 拒绝：403/81106、不返回回执、处理器不执行且审计一条。"""
        guard = _StubGuard(error=OpenScopeNotGrantedError("未授予所需授权范围"))
        async with _client_of(guard=guard) as (client, active_guard, auditor):
            response = await client.post(_WRITE_PATH, json={"message": "blocked"})

        assert response.status_code == 403
        payload = response.json()
        assert payload["code"] == 81106
        assert payload["data"] is None
        assert "received" not in response.text
        assert list(active_guard.specs) == [("POST", "/demo/echo")]
        assert len(auditor.records) == 1
        record = auditor.records[0]
        assert (record.status, record.error_code) == (403, "81106")
        assert record.error_msg

    async def test_echo_missing_call_context_raises_auth_error(self) -> None:
        """请求未写入开放调用上下文时处理器抛 20001/401（防御性分支）。"""
        app = FastAPI()
        request = build_request(app=app, path=_WRITE_PATH, method="POST")

        with pytest.raises(AuthError) as exc:
            await post_demo_echo(request, DemoEchoRequest(message="x"))

        self.assert_error(exc.value, code=20001)
        assert exc.value.http_status == 401


class TestContractsAndRegistrationDoc(ServiceUnitCase):
    """契约快照 / 基线与前端类型、登记口径文档一致性。"""

    async def test_contract_snapshot_and_baseline_contain_demo_endpoints(self) -> None:
        """公开契约与基线含两个示范端点路径与请求 / 响应 schema。"""
        contract = cast("dict[str, Any]", json.loads(_CONTRACT_PATH.read_text(encoding="utf-8")))
        baseline = cast("dict[str, Any]", json.loads(_BASELINE_PATH.read_text(encoding="utf-8")))

        paths = cast("dict[str, Any]", contract["paths"])
        read_methods = cast("dict[str, Any]", paths[_READ_PATH])
        write_methods = cast("dict[str, Any]", paths[_WRITE_PATH])
        assert "get" in read_methods
        assert "post" in write_methods
        schemas = cast("dict[str, Any]", cast("dict[str, Any]", contract["components"])["schemas"])
        for name in (
            "DemoItem",
            "DemoProfileResult",
            "DemoEchoRequest",
            "DemoEchoResult",
            "ApiResponse_DemoProfileResult_",
            "ApiResponse_DemoEchoResult_",
        ):
            assert name in schemas, name
        baseline_paths = cast("dict[str, Any]", baseline["paths"])
        assert _READ_PATH in baseline_paths
        assert _WRITE_PATH in baseline_paths
        write_contract = cast("dict[str, Any]", write_methods["post"])
        assert "DemoEchoRequest" in json.dumps(write_contract, ensure_ascii=False)

    async def test_frontend_api_types_contain_demo_types(self) -> None:
        """前端契约类型含示范端点路径与请求 / 响应模型。"""
        text = _OPEN_TS_PATH.read_text(encoding="utf-8")

        assert f'"{_READ_PATH}"' in text
        assert f'"{_WRITE_PATH}"' in text
        for name in ("DemoItem", "DemoProfileResult", "DemoEchoRequest", "DemoEchoResult"):
            assert name in text, name

    async def test_registration_doc_and_architecture_link_align_with_registry(self) -> None:
        """概要设计 20 登记口径与示范端点说明、架构 09 语义链接与登记表及契约路径一致。"""
        overview = _OVERVIEW_DOC.read_text(encoding="utf-8")
        arch = _ARCH_DOC.read_text(encoding="utf-8")

        assert "5.4 开放业务接入登记口径" in overview
        assert "OPEN_ENDPOINT_SPECS" in overview
        assert "登记即公开" in overview
        assert "写接口" in overview and "显式" in overview
        assert _READ_PATH in overview
        assert _WRITE_PATH in overview
        assert "open:read" in overview and "open:write" in overview
        assert "开放业务接入登记" in arch
        assert "../概要设计/20_概要设计_开放接口管理.md" in arch

        for spec in OPEN_ENDPOINT_SPECS:
            full_path = f"/api/open/v1{spec.path}"
            assert full_path in overview, full_path
            assert full_path in _CONTRACT_PATH.read_text(encoding="utf-8"), full_path
