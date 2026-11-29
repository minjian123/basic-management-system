"""配额投影只读装载（Kiwi 2827）：逐源取数 / 单源失败隔离 / 失败不冒充 0。

为什么钉住：平台侧**不做第二份配额值**——每次展示都实时问产品一次，取不到就标「不可用」。这条口径
一旦退化成「失败回旧值」或「失败当 0」，运营会看到「用量 0、一切正常」，而实际是配额早已打满。
另一个关键点是**单源失败不影响其它源**：一个产品不可达不能把整张配额视图带崩。
"""

# pyright: reportArgumentType=false, reportPrivateUsage=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.datasource.registry import DataSourceRecord
from bms_core.quota.reader import QuotaProjectionReader, _as_datetime
from bms_core.quota.schemas import QuotaProjectionItem, QuotaProjectionState
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2827)

_TENANT_ID = 1001
"""租户主键（取数查询参数）。"""


class _RecordingServiceClient(BaseServiceClient):
    """服务间调用替身：记录请求并回预设响应 / 抛预设异常（业务端口替身，非引擎 / 会话替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self, *, response: ServiceResponse | None = None, error: Exception | None = None) -> None:
        """初始化。

        Args:
            response: 预设响应。
            error: 预设异常（非空则调用即抛）。
        """
        self.response = response
        self.error = error
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并回预设结果。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            Exception: 预设异常（若有）。
        """
        self.calls.add(request)
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def _record(key: str = "alpha_quota") -> DataSourceRecord:
    """构造配额数据源声明。

    Args:
        key: 数据源标识。

    Returns:
        DataSourceRecord: 数据源声明。
    """
    return DataSourceRecord(
        data_source_key=key,
        name="配额投影",
        data_source="alpha.quota",
        kind="quota",
        origin="product",
        product_key="alpha",
        path="/api/v1/quota/projection",
        quota_dimensions=ConcurrentStableFrozenList(("topic_count", "storage_bytes")),
        quota_unit="count",
        quota_period="month",
        quota_soft_limit=80,
        quota_hard_limit=100,
    )


def _response(payload: object, *, status: int = 200) -> ServiceResponse:
    """构造服务间调用响应。

    Args:
        payload: JSON 载荷。
        status: HTTP 状态码。

    Returns:
        ServiceResponse: 响应。
    """
    return ServiceResponse(status_code=status, content=json.dumps(payload).encode())


def _reader(client: BaseServiceClient, *, timeout: float = 1.5) -> QuotaProjectionReader:
    """构造只读取数器。

    Args:
        client: 服务间调用客户端。
        timeout: 单次取数超时（秒）。

    Returns:
        QuotaProjectionReader: 取数器。
    """
    return QuotaProjectionReader(lambda: client, timeout=timeout)


class TestProjection(UnitCase):
    """正常投影与请求形状。"""

    async def test_projects_declared_dimensions_in_order(self) -> None:
        """按声明顺序投影；限额 / 用量 / 软硬限 / 资源标识 / 时间 / 来源逐项落到条目。"""
        client = _RecordingServiceClient(
            response=_response(
                {
                    "items": [
                        {
                            "quota_key": "topic_count",
                            "usage": 5,
                            "limit": 10,
                            "soft_limit": 70,
                            "hard_limit": 90,
                            "resource_type": "topic",
                            "resource_key": "t-1",
                            "updated_at": "2026-01-02T03:04:05Z",
                        },
                        {"quota_key": "storage_bytes", "usage": 100},
                    ]
                }
            )
        )

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert [item.quota_key for item in items] == ["topic_count", "storage_bytes"]
        first = items[0]
        assert (first.limit, first.usage, first.soft_limit, first.hard_limit) == (10, 5, 70, 90)
        assert (first.resource_type, first.resource_key) == ("topic", "t-1")
        assert first.updated_at is not None and first.updated_at.tzinfo is not None
        assert (first.unit, first.period, first.source, first.module_key) == (
            "count",
            "month",
            "alpha.alpha_quota",
            "alpha",
        )
        assert first.state is QuotaProjectionState.OK
        assert items[1].state is QuotaProjectionState.EXCEEDED
        assert items[1].soft_limit == 80

    async def test_request_carries_tenant_and_no_retry(self) -> None:
        """请求指向声明路径、带租户查询参数、不重试（失败即降级，不拖长响应）。"""
        client = _RecordingServiceClient(response=_response({"items": []}))

        await _reader(client, timeout=2.5).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        request = client.calls[0]
        assert (request.service, request.method, request.path) == ("alpha", "GET", "/api/v1/quota/projection")
        assert dict(request.query or {}) == {"tenant_id": str(_TENANT_ID)}
        assert request.tenant_id == str(_TENANT_ID)
        assert (request.policy.timeout, request.policy.max_retries) == (2.5, 0)

    async def test_unprovided_dimension_is_default(self) -> None:
        """产品只回一个维度时，另一个按 `default`（缺省无限制，硬软限取声明值）。"""
        client = _RecordingServiceClient(response=_response({"items": [{"quota_key": "topic_count", "usage": 1}]}))

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        missing = items[1]
        assert missing.state is QuotaProjectionState.DEFAULT
        assert (missing.usage, missing.limit) == (None, None)
        assert (missing.soft_limit, missing.hard_limit) == (80, 100)

    async def test_usage_without_value_is_unavailable(self) -> None:
        """提供了维度但没有用量 → `unavailable`（不用 0 冒充）。"""
        client = _RecordingServiceClient(response=_response({"items": [{"quota_key": "topic_count"}]}))

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert items[0].state is QuotaProjectionState.UNAVAILABLE

    async def test_unknown_and_missing_dimensions_are_dropped(self) -> None:
        """未声明维度丢弃；缺维度键的条目同样丢弃（都按未提供处理）。"""
        client = _RecordingServiceClient(
            response=_response({"items": [{"quota_key": "other", "usage": 1}, {"usage": 2}]})
        )

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert [item.state for item in items] == [QuotaProjectionState.DEFAULT, QuotaProjectionState.DEFAULT]

    async def test_multiple_sources_are_isolated(self) -> None:
        """单源失败不影响其它源（先成功后失败，顺序保持）。"""
        ok_client = _RecordingServiceClient(response=_response({"items": [{"quota_key": "topic_count", "usage": 1}]}))
        records = ConcurrentStableList((_record("alpha_quota"), _record("broken_quota")))

        good = await _reader(ok_client).read(ConcurrentStableList((records[0],)), tenant_id=_TENANT_ID)
        bad = await _reader(_RecordingServiceClient(error=RuntimeError("down"))).read(
            ConcurrentStableList((records[1],)), tenant_id=_TENANT_ID
        )

        assert good[0].state is QuotaProjectionState.OK
        assert {item.state for item in bad} == {QuotaProjectionState.UNAVAILABLE}


class TestFailures(UnitCase):
    """失败口径：整源不可用，不返回旧值、不用 0 冒充。"""

    async def test_call_failure_marks_source_unavailable(self) -> None:
        """下游不可达 / 超时 / 熔断 → 整源不可用（条目全为 `unavailable`）。"""
        client = _RecordingServiceClient(error=RuntimeError("timeout"))

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert [item.state for item in items] == [
            QuotaProjectionState.UNAVAILABLE,
            QuotaProjectionState.UNAVAILABLE,
        ]
        assert all(item.usage is None for item in items)

    async def test_bad_status_marks_source_unavailable(self) -> None:
        """非 2xx 同样整源不可用。"""
        client = _RecordingServiceClient(response=_response({"items": []}, status=503))

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert {item.state for item in items} == {QuotaProjectionState.UNAVAILABLE}

    @pytest.mark.parametrize("payload", [[], {"items": "not-a-list"}, {"items": [1, 2]}, "text"])
    async def test_invalid_payload_marks_source_unavailable(self, payload: object) -> None:
        """结构非法（非对象 / items 非列表 / 条目非对象）一律整源不可用。"""
        client = _RecordingServiceClient(response=_response(payload))

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert {item.state for item in items} == {QuotaProjectionState.UNAVAILABLE}


class TestValueNormalization(UnitCase):
    """宽松取值：脏类型不炸、不冒充。"""

    async def test_usage_types_are_normalized(self) -> None:
        """布尔与数字串按「非数值」处理，浮点截断，非法串为空。"""
        client = _RecordingServiceClient(
            response=_response(
                {
                    "items": [
                        {"quota_key": "topic_count", "usage": True},
                        {"quota_key": "storage_bytes", "usage": "7"},
                    ]
                }
            )
        )

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert items[0].usage is None
        assert items[0].state is QuotaProjectionState.UNAVAILABLE
        assert items[1].usage == 7

    async def test_float_and_bad_text_values(self) -> None:
        """浮点用量截断；非法文本用量为空、非法时间为空。"""
        client = _RecordingServiceClient(
            response=_response(
                {
                    "items": [
                        {
                            "quota_key": "topic_count",
                            "usage": 3.9,
                            "updated_at": "not-a-time",
                            "resource_type": "",
                            "resource_key": 5,
                        },
                        {"quota_key": "storage_bytes", "usage": "abc"},
                    ]
                }
            )
        )

        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert items[0].usage == 3
        assert items[0].updated_at is None
        assert (items[0].resource_type, items[0].resource_key) == (None, "5")
        assert items[1].usage is None

    async def test_datetime_payload_passes_through(self) -> None:
        """取值函数三种形态：时间对象原样返回、ISO 文本解析、非法文本归空。"""
        moment = datetime(2026, 5, 6, 7, 8, 9, tzinfo=UTC)

        assert _as_datetime(moment) is moment
        assert _as_datetime(moment.isoformat()) == moment
        assert _as_datetime(None) is None
        assert _as_datetime("bad-time") is None

        client = _RecordingServiceClient(
            response=_response({"items": [{"quota_key": "topic_count", "usage": 1, "updated_at": moment.isoformat()}]})
        )
        items = await _reader(client).read(ConcurrentStableList((_record(),)), tenant_id=_TENANT_ID)

        assert isinstance(items[0], QuotaProjectionItem)
        assert items[0].updated_at == moment
