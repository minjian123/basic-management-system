"""平台开放调用日志只读能力客户端测试（阶段十 03_02；Kiwi 3626）。

覆盖：
- 能力常量 / 使用声明 / `resolve_capability` 定位（domain=log、kind=read、目标服务 platform）；
- `OpenLogQueryClient.query`：请求体参数（必填 / 可选空值不写 / 时间 ISO / 排序 / 分页）、
  值对象解析（雪花 ID 字符串转整数、可空字段、统计数值）；
- fail-closed：调用异常 / 非 200 / 响应体非映射 / 业务码非 0 / `data` 非映射 / `list` 非列表 /
  元素或字段类型非法 / 时间非法 统一 `ServiceUnavailableError`（10007/503）。
"""

from __future__ import annotations

from datetime import datetime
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
from bms_open.domains.open.services.open_log_query import (
    OpenLogItemValue,
    OpenLogQueryClient,
    OpenLogQueryOutcome,
)
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3626)

_QUERY_PATH = "/api/v1/platform/internal/audit/open-logs/query"
_FROM = datetime(2026, 12, 23, 0, 0, 0)
_TO = datetime(2026, 12, 23, 23, 59, 59)


def _item(**overrides: object) -> Any:
    """合法明细行（可按字段覆盖）。"""
    values: Any = {
        "id": "1790000000000000001",
        "event_id": "evt-1",
        "tenant_id": "1001",
        "client_id": "client-a",
        "method": "GET",
        "path": "/api/open/v1/demo",
        "ip": "10.0.0.1",
        "status": 200,
        "cost_time": 12,
        "error_code": None,
        "error_msg": None,
        "occurred_at": "2026-12-23T08:00:00",
        "prev_hash": "0" * 64,
        "record_hash": "1" * 64,
        "created_at": "2026-12-23T08:00:01",
    }
    values.update(overrides)
    return values


def _stats(**overrides: object) -> Any:
    """合法统计块。"""
    values: Any = {"total_calls": 1, "failed_calls": 0, "failure_rate": 0.5, "avg_cost_time_ms": 12.5}
    values.update(overrides)
    return values


def _data(**overrides: object) -> Any:
    """合法响应 data（明细分页 + 统计）。"""
    values: Any = {"list": [_item()], "total": 1, "page": 1, "size": 20, "stats": _stats()}
    values.update(overrides)
    return values


def _client_with(data: Any) -> tuple[OpenLogQueryClient, ScriptedServiceClient]:
    """构造脚本化客户端与响应 data。"""
    client = ScriptedServiceClient()
    client.respond(_QUERY_PATH, body={"code": 0, "data": data})
    return OpenLogQueryClient(client=client), client


class TestCapabilityDeclaration(ServiceUnitCase):
    """能力声明与解析定位。"""

    async def test_usage_and_resolution(self) -> None:
        """使用声明含平台开放调用日志查询（degrade=none），能力解析指向目标端点。"""
        _ = self.app
        assert CAPABILITY_PLATFORM_LOG_OPEN_QUERY == "platform.log.open-log-query"
        assert [usage.name for usage in OPEN_CAPABILITY_USAGES] == [
            CAPABILITY_IDENTITY_CLIENT_VERIFY,
            CAPABILITY_IDENTITY_CLIENT_CONFIG,
            CAPABILITY_PLATFORM_LOG_OPEN_QUERY,
        ]
        assert [usage.degrade for usage in OPEN_CAPABILITY_USAGES] == [DEGRADE_NONE, DEGRADE_NONE, DEGRADE_NONE]
        endpoint = resolve_capability(CAPABILITY_PLATFORM_LOG_OPEN_QUERY)

        assert endpoint.path == _QUERY_PATH
        assert endpoint.domain == "log"
        assert endpoint.kind == "read"
        assert endpoint.target.service_key == "platform"


class TestQueryClient(ServiceUnitCase):
    """能力客户端成功解析与 fail-closed。"""

    async def test_full_params_and_parsed_outcome(self) -> None:
        """带全部参数调用：请求体字段齐备、响应解析为不可变值对象。"""
        _ = self.app
        data = _data()
        query_client, client = _client_with(data)

        outcome = await query_client.query(
            tenant_id="1001",
            client_id="client-a",
            path="/api/open/v1/demo",
            method="GET",
            result="failed",
            status=403,
            occurred_from=_FROM,
            occurred_to=_TO,
            sort_by="cost_time",
            sort_order="asc",
            page=2,
            size=10,
        )

        assert isinstance(outcome, OpenLogQueryOutcome)
        assert isinstance(outcome.items, ConcurrentStableFrozenList)
        assert outcome.total == 1
        assert (outcome.page, outcome.size) == (1, 20)
        assert outcome.stats.total_calls == 1
        assert outcome.stats.failure_rate == 0.5
        assert outcome.stats.avg_cost_time_ms == 12.5
        item = outcome.items[0]
        assert isinstance(item, OpenLogItemValue)
        assert item.id == 1790000000000000001
        assert item.tenant_id == 1001
        assert item.event_id == "evt-1"
        assert item.client_id == "client-a"
        assert (item.method, item.path, item.ip) == ("GET", "/api/open/v1/demo", "10.0.0.1")
        assert (item.status, item.cost_time) == (200, 12)
        assert item.occurred_at == datetime(2026, 12, 23, 8, 0, 0)
        assert item.created_at == datetime(2026, 12, 23, 8, 0, 1)
        assert len(client.requests) == 1
        request = client.requests[0]
        assert request.path == _QUERY_PATH
        assert request.method == "POST"
        body = dict(request.json_body or {})
        assert body["tenant_id"] == "1001"
        assert body["client_id"] == "client-a"
        assert body["path"] == "/api/open/v1/demo"
        assert body["method"] == "GET"
        assert body["result"] == "failed"
        assert body["status"] == 403
        assert body["occurred_from"] == "2026-12-23T00:00:00"
        assert body["occurred_to"] == "2026-12-23T23:59:59"
        assert (body["sort_by"], body["sort_order"]) == ("cost_time", "asc")
        assert (body["page"], body["size"]) == (2, 10)

    async def test_optional_empty_values_omitted(self) -> None:
        """可选参数为空 / 空串不写请求体；默认排序与分页写入。"""
        _ = self.app
        query_client, client = _client_with(_data(list=[], total=0))

        await query_client.query(tenant_id="1001", client_id="", path=None, method="")

        body = dict(client.requests[0].json_body or {})
        assert body == {
            "tenant_id": "1001",
            "sort_by": "occurred_at",
            "sort_order": "desc",
            "page": 1,
            "size": 20,
        }

    async def test_nullable_fields_and_int_stats_parsed(self) -> None:
        """可空字段 None 与整数统计（整型转浮点）、整数 ID 均合法解析。"""
        _ = self.app
        nullable_item = _item(
            id=1790000000000000002,
            tenant_id=None,
            ip=None,
            cost_time=None,
            error_code=None,
            error_msg=None,
        )
        data = _data(
            list=[nullable_item],
            stats=_stats(total_calls=1, failed_calls=0, failure_rate=0, avg_cost_time_ms=0),
        )
        query_client, _ = _client_with(data)

        outcome = await query_client.query(tenant_id="1001")

        item = outcome.items[0]
        assert item.id == 1790000000000000002
        assert (item.tenant_id, item.ip, item.cost_time) == (None, None, None)
        assert (item.error_code, item.error_msg) == (None, None)
        assert (outcome.stats.failure_rate, outcome.stats.avg_cost_time_ms) == (0.0, 0.0)

    async def test_transport_failures_fail_closed(self) -> None:
        """能力不可达 / 非 200 / 响应体非映射 / 业务码非 0 / data 非映射 统一 10007。"""
        _ = self.app
        raise_client = ScriptedServiceClient()
        raise_client.raise_error = True
        bad_status = ScriptedServiceClient()
        bad_status.respond(_QUERY_PATH, status_code=500, body={"code": 0, "data": _data()})
        non_mapping = ScriptedServiceClient()
        non_mapping.respond(_QUERY_PATH, body=[1, 2])
        bad_code = ScriptedServiceClient()
        bad_code.respond(_QUERY_PATH, body={"code": 1, "data": _data()})
        bad_data = ScriptedServiceClient()
        bad_data.respond(_QUERY_PATH, body={"code": 0, "data": []})

        for backend in (raise_client, bad_status, non_mapping, bad_code, bad_data):
            query_client = OpenLogQueryClient(client=backend)
            with pytest.raises(ServiceUnavailableError):
                await query_client.query(tenant_id="1001")

    async def test_non_list_payload_and_bad_item_rejected(self) -> None:
        """`list` 非列表 / 列表元素非映射均按响应非法拒绝。"""
        _ = self.app
        for data in (_data(list="bad"), _data(list=[1])):
            query_client, _ = _client_with(data)
            with pytest.raises(ServiceUnavailableError):
                await query_client.query(tenant_id="1001")

    @pytest.mark.parametrize(
        ("field", "bad_value"),
        [
            ("id", True),
            ("id", "not-number"),
            ("tenant_id", 123.5),
            ("event_id", 123),
            ("client_id", None),
            ("method", None),
            ("path", None),
            ("ip", 123),
            ("status", True),
            ("status", "200"),
            ("cost_time", "12"),
            ("error_code", 1),
            ("error_msg", 1),
            ("occurred_at", "bad-date"),
            ("occurred_at", 123),
            ("prev_hash", None),
            ("record_hash", None),
            ("created_at", "bad-date"),
        ],
    )
    async def test_invalid_item_fields_rejected(self, field: str, bad_value: object) -> None:
        """明细字段类型 / 时间非法即 fail-closed。"""
        _ = self.app
        query_client, _ = _client_with(_data(list=[_item(**{field: bad_value})]))

        with pytest.raises(ServiceUnavailableError):
            await query_client.query(tenant_id="1001")

    @pytest.mark.parametrize(
        ("stats_overrides",),
        [
            ({"total_calls": "x"},),
            ({"failed_calls": None},),
            ({"failure_rate": True},),
            ({"avg_cost_time_ms": "x"},),
        ],
    )
    async def test_invalid_stats_rejected(self, stats_overrides: Any) -> None:
        """统计字段类型非法即 fail-closed。"""
        _ = self.app
        query_client, _ = _client_with(_data(stats=_stats(**stats_overrides)))

        with pytest.raises(ServiceUnavailableError):
            await query_client.query(tenant_id="1001")

    async def test_invalid_stats_mapping_and_paging_rejected(self) -> None:
        """`stats` 非映射、分页字段类型非法均 fail-closed。"""
        _ = self.app
        cases = (
            _data(stats=[]),
            _data(total="1"),
            _data(page=None),
            _data(size="x"),
        )
        for data in cases:
            query_client, _ = _client_with(data)
            with pytest.raises(ServiceUnavailableError):
                await query_client.query(tenant_id="1001")
