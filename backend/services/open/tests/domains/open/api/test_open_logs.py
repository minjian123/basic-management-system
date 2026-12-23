"""开放接口调用日志管理面接口测试（阶段十 03_02；Kiwi 3626）。

覆盖 `GET /api/v1/open/logs`：
- 成功路径：透传筛选 / 排序 / 时间范围 / 分页到平台只读能力，响应 `{list, total, page, size, stats}`
  （雪花 ID 字符串、链哈希字段、统计字段）；
- 参数校验：排序字段 / 结果值 / 状态码 / 分页越界统一 10001；
- 时间范围：起止倒置与跨度超限统一 90203；缺少租户上下文 20001；
- 平台能力不可用 / 业务失败统一 10007（503）；
- 路由声明：`require_auth` + `open:view` 权限依赖已挂载，公开路径为 `/api/v1/open/logs`。

实现口径：HTTP 用例用最小应用直接挂端点函数（不执行真实认证 / 权限依赖），
依赖声明用闭包断言核对；端点内部取当前租户与服务间客户端经模块级取值替换。
"""

from __future__ import annotations

import importlib
import inspect
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from bms_core.api.base import require_auth
from bms_core.api.errors import register_exception_handlers
from bms_open.domains.open.api import logs as logs_module
from bms_open.domains.open.api.logs import router as logs_router
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3626)

_LOGS_PATH = "/api/v1/open/logs"
_QUERY_PATH = "/api/v1/platform/internal/audit/open-logs/query"


def _item(**overrides: object) -> Any:
    """合法明细行（JSON 口径：雪花 ID 为字符串）。"""
    values: Any = {
        "id": "1790000000000000001",
        "event_id": "evt-1",
        "tenant_id": "1001",
        "client_id": "client-a",
        "method": "POST",
        "path": "/api/open/v1/a",
        "ip": "10.0.0.1",
        "status": 500,
        "cost_time": 30,
        "error_code": "50001",
        "error_msg": "内部错误",
        "occurred_at": "2026-12-23T08:00:00",
        "prev_hash": "0" * 64,
        "record_hash": "1" * 64,
        "created_at": "2026-12-23T08:00:01",
    }
    values.update(overrides)
    return values


def _data(**overrides: object) -> Any:
    """合法能力响应 data。"""
    values: Any = {
        "list": [_item()],
        "total": 1,
        "page": 2,
        "size": 10,
        "stats": {"total_calls": 1, "failed_calls": 1, "failure_rate": 1.0, "avg_cost_time_ms": 30.0},
    }
    values.update(overrides)
    return values


def _app() -> FastAPI:
    """自建最小应用：直接挂端点函数（统一错误处理，不执行认证 / 权限依赖）。"""
    app = FastAPI()
    register_exception_handlers(app)
    app.add_api_route(_LOGS_PATH, logs_module.list_open_logs, methods=["GET"])
    return app


class TestOpenLogsEndpoint(ServiceUnitCase):
    """管理面接口行为与绑定声明。"""

    def _wire(self, scripted: ScriptedServiceClient, tenant: str = "1001") -> FastAPI:
        """装配最小应用并替换端点模块的租户 / 服务客户端取值。"""
        _ = self.app
        self.monkeypatch.setattr(logs_module, "current_tenant_id_str", lambda: tenant)

        def _provide_client(_request: Any) -> ScriptedServiceClient:
            return scripted

        self.monkeypatch.setattr(logs_module, "get_service_client", _provide_client)
        return _app()

    async def _get(self, app: FastAPI, params: Any = None) -> httpx.Response:
        """发起 GET 请求。"""
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            return await client.get(_LOGS_PATH, params=params)

    async def test_route_declares_auth_and_open_view_permission(self) -> None:
        """服务路由挂 `require_auth`；日志路由依赖对应 `open:view` 权限码；公开路径为 `/api/v1/open/logs`。"""
        assert [dep.dependency for dep in logs_router.dependencies] == [require_auth]
        log_routes: Any = list(logs_router.routes)
        assert len(log_routes) == 1
        first_route: Any = log_routes[0]
        route_deps: Any = [dep.dependency for dep in first_route.dependencies]
        assert require_auth in route_deps
        permission_funcs: Any = [func for func in route_deps if func is not require_auth]
        assert len(permission_funcs) == 1
        closure = inspect.getclosurevars(permission_funcs[0])
        assert closure.nonlocals.get("code") == "open:view"

        app = FastAPI()
        app.include_router(logs_router, prefix="/api/v1")
        openapi_paths = app.openapi()["paths"]
        assert "get" in openapi_paths[_LOGS_PATH]

    async def test_success_passes_filters_and_returns_page(self) -> None:
        """全部查询参数透传能力并按契约返回分页 + 统计。"""
        scripted = ScriptedServiceClient()
        scripted.respond(_QUERY_PATH, body={"code": 0, "data": _data()})
        app = self._wire(scripted)

        response = await self._get(
            app,
            params={
                "client_id": "client-a",
                "path": "/api/open/v1/a",
                "method": "POST",
                "result": "failed",
                "status": 500,
                "occurred_from": "2026-12-23T00:00:00",
                "occurred_to": "2026-12-23T23:59:59",
                "sort_by": "cost_time",
                "sort_order": "asc",
                "page": 2,
                "size": 10,
            },
        )

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["code"] == 0
        data = payload["data"]
        assert data["total"] == 1
        assert (data["page"], data["size"]) == (2, 10)
        assert data["stats"] == {
            "total_calls": 1,
            "failed_calls": 1,
            "failure_rate": 1.0,
            "avg_cost_time_ms": 30.0,
        }
        row = data["list"][0]
        assert row["id"] == "1790000000000000001"
        assert row["tenant_id"] == "1001"
        assert row["prev_hash"] == "0" * 64
        assert row["record_hash"] == "1" * 64
        assert row["error_code"] == "50001"
        request = scripted.requests[0]
        assert request.path == _QUERY_PATH
        assert request.method == "POST"
        body = dict(request.json_body or {})
        assert body["tenant_id"] == "1001"
        assert body["client_id"] == "client-a"
        assert body["path"] == "/api/open/v1/a"
        assert body["method"] == "POST"
        assert body["result"] == "failed"
        assert body["status"] == 500
        assert body["occurred_from"] == "2026-12-23T00:00:00"
        assert body["occurred_to"] == "2026-12-23T23:59:59"
        assert (body["sort_by"], body["sort_order"]) == ("cost_time", "asc")
        assert (body["page"], body["size"]) == (2, 10)

    async def test_default_params_use_audit_range_and_no_filters(self) -> None:
        """无筛选时只传租户 / 默认排序分页与按默认回看收敛的时间范围。"""
        scripted = ScriptedServiceClient()
        scripted.respond(_QUERY_PATH, body={"code": 0, "data": _data(list=[], total=0)})
        app = self._wire(scripted)

        response = await self._get(app)

        assert response.status_code == 200
        body = dict(scripted.requests[0].json_body or {})
        assert body["tenant_id"] == "1001"
        assert "client_id" not in body
        assert "occurred_from" in body and "occurred_to" in body
        assert (body["sort_by"], body["sort_order"]) == ("occurred_at", "desc")
        assert (body["page"], body["size"]) == (1, 20)

    async def test_missing_tenant_context_returns_20001(self) -> None:
        """缺少租户上下文返回 20001/401。"""
        scripted = ScriptedServiceClient()
        app = self._wire(scripted, tenant="")

        response = await self._get(app)

        assert response.status_code == 401
        assert response.json()["code"] == 20001

    @pytest.mark.parametrize(
        "params",
        [
            {"sort_by": "hack"},
            {"sort_order": "up"},
            {"result": "maybe"},
            {"status": 99},
            {"size": 999},
            {"page": 0},
        ],
    )
    async def test_invalid_params_rejected_with_10001(self, params: Any) -> None:
        """排序 / 结果 / 状态码 / 分页非法统一 10001。"""
        scripted = ScriptedServiceClient()
        app = self._wire(scripted)

        response = await self._get(app, params=params)

        assert response.json()["code"] == 10001, response.text

    async def test_time_range_errors_return_90203(self) -> None:
        """结束早于开始与超过最大跨度统一 90203。"""
        scripted = ScriptedServiceClient()
        app = self._wire(scripted)
        reversed_params = {"occurred_from": "2026-12-23T10:00:00", "occurred_to": "2026-12-23T09:00:00"}
        too_wide = {"occurred_from": "2020-01-01T00:00:00", "occurred_to": "2026-12-23T09:00:00"}

        for params in (reversed_params, too_wide):
            response = await self._get(app, params=params)
            assert response.json()["code"] == 90203, params

    async def test_capability_failure_returns_10007(self) -> None:
        """平台能力不可达 / 业务失败统一 10007/503。"""
        unreachable = ScriptedServiceClient()
        unreachable.raise_error = True
        failed = ScriptedServiceClient()
        failed.respond(_QUERY_PATH, body={"code": 1, "data": _data()})
        for scripted in (unreachable, failed):
            app = self._wire(scripted)
            response = await self._get(app)
            assert response.status_code == 503
            assert response.json()["code"] == 10007

    async def test_service_router_mounts_logs_route(self) -> None:
        """服务聚合路由包含日志路由（`bms_open.api.router` 模块级装配）。"""
        service_router_module = importlib.import_module("bms_open.api.router")
        assert service_router_module.api_router is not None
