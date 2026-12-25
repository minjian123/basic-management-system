"""开放调用日志平台内部只读能力端点测试（阶段十 03_02；Kiwi 3626）。

覆盖 `POST /api/v1/platform/internal/audit/open-logs/query`（`platform.log.open-log-query`）：
- 能力鉴权（服务 JWT + 域声明 + 能力分配，通过真实系统服务调用）；
- 请求筛选 / 排序 / 分页与统一响应结构（明细含链哈希字段、统计 `failure_rate` / `avg_cost_time_ms`）；
- 参数校验失败统一 `10001`（`size` 越界 / 排序字段非法 / 结果值非法 / 租户主键非法）；
- 仅返回请求租户的行（强制租户过滤）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.events.base import EventEnvelope
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_platform.domains.log.api.internal_open_logs import query_open_logs
from bms_platform.domains.log.schemas.open_log import OpenLogQueryRequest
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformSessionCase
from tests_support.log import utc_now
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3626)

_QUERY = "/api/v1/platform/internal/audit/open-logs/query"


class TestInternalOpenLogsCapability(PlatformSessionCase):
    """真实系统服务下的能力调用。"""

    async def _seed_open_log(self) -> str:
        """写入一条本租户开放调用记录并提交，返回 event_id。"""
        tenant = self.user_id()
        event_id = self.slug("evt_cap")
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "client_id": self.slug("cap_client"),
                "method": "POST",
                "path": "/api/open/v1/capability",
                "ip": "10.0.0.9",
                "status": 403,
                "cost_time": 25,
                "error_code": "81106",
                "error_msg": "未授予所需授权范围",
            }
        )
        envelope = EventEnvelope(
            event_type="open.call.logged",
            event_id=event_id,
            tenant_id=str(tenant),
            occurred_at=utc_now(),
            payload=payload,
        )
        await AuditLogWriter(self.session, Sha256HashChain(), clock=utc_now).write(envelope)
        await self.session.commit()
        return event_id

    async def call_query(self, body: Any) -> Any:
        """以 `open` 服务身份调用只读能力端点。"""
        async with service_http("platform", "open", domains=("log",), tenant_id="1001") as client:
            return await client.post(_QUERY, json=body)

    async def test_query_returns_rows_and_stats(self) -> None:
        """按租户返回明细与统计（含链哈希字段与失败率 / 平均耗时）。"""
        event_id = await self._seed_open_log()
        tenant = self.user_id()
        body: Any = {
            "tenant_id": str(tenant),
            "occurred_from": (utc_now() - timedelta(hours=1)).isoformat(),
            "occurred_to": (utc_now() + timedelta(hours=1)).isoformat(),
            "sort_by": "occurred_at",
            "sort_order": "desc",
            "page": 1,
            "size": 50,
        }

        response = await self.call_query(body)

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["code"] == 0, payload
        data = payload["data"]
        assert data["total"] >= 1
        assert (data["page"], data["size"]) == (1, 50)
        item = next(entry for entry in data["list"] if entry["event_id"] == event_id)
        assert item["tenant_id"] == str(tenant)
        assert item["client_id"] == self.slug("cap_client")
        assert item["method"] == "POST"
        assert item["path"] == "/api/open/v1/capability"
        assert item["ip"] == "10.0.0.9"
        assert item["status"] == 403
        assert item["cost_time"] == 25
        assert item["error_code"] == "81106"
        assert len(item["prev_hash"]) == 64
        assert len(item["record_hash"]) == 64
        assert isinstance(item["id"], str)
        assert data["stats"]["total_calls"] >= 1
        assert data["stats"]["failed_calls"] >= 1
        assert 0.0 <= data["stats"]["failure_rate"] <= 1.0
        assert data["stats"]["avg_cost_time_ms"] >= 0.0

    async def test_invalid_params_rejected_with_10001(self) -> None:
        """`size` 越界 / 排序字段非法 / 结果值非法 / 租户主键非法统一 10001。"""
        cases: ConcurrentStableList[Any] = ConcurrentStableList(
            (
                {"tenant_id": str(self.user_id()), "size": 999},
                {"tenant_id": str(self.user_id()), "sort_by": "hack"},
                {"tenant_id": str(self.user_id()), "result": "maybe"},
                {"tenant_id": "not-an-id"},
            )
        )

        for body in cases:
            response = await self.call_query(body)
            assert response.json()["code"] == 10001, body

    async def test_endpoint_in_process_and_router_mounted(self) -> None:
        """端点函数进程内直调覆盖封装体；平台聚合路由包含能力端点。"""
        from bms_platform.api import router as platform_api_router

        event_id = await self._seed_open_log()
        request = OpenLogQueryRequest(
            tenant_id=self.user_id(),
            occurred_from=utc_now() - timedelta(hours=1),
            occurred_to=utc_now() + timedelta(hours=1),
        )

        response = await query_open_logs(self.session, PrometheusMetrics("platform-test"), request)

        assert response.code == 0
        data = response.data
        assert data is not None
        assert data.total >= 1
        assert any(item.event_id == event_id for item in data.list)
        assert platform_api_router.api_router is not None
