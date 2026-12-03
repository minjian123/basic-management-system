"""公告应读人数读取：平台启用用户数（不可达 / 非法一律 70206）。

应读人数用于「已读 / 未读」分母，**不允许返回猜测值**：下游异常时宁可让统计端点失败，
也不能把分母猜成 0 或推算值——那会让运营看到「100% 已读」的假象。
"""

# 本文件断言下游请求体的可选字段（`json_body` 可空），故放开下标判定。
# pyright: reportOptionalSubscript=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import NoticeAudienceUnavailableError, ServiceUnavailableError
from bms_notification.domains.notification.services.notice_audience import (
    USER_QUERY_PATH,
    NoticeAudienceReader,
)
from tests_support.notification import StubServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3434)


def _reader(**kwargs: object) -> NoticeAudienceReader:
    """构造读取器（包一个固定响应的服务调用客户端）。

    Args:
        **kwargs: 传给 `StubServiceClient` 的参数。

    Returns:
        NoticeAudienceReader: 读取器。
    """
    return NoticeAudienceReader(StubServiceClient(**kwargs))  # pyright: ignore[reportArgumentType]


class TestSuccess(ServiceUnitCase):
    """正常读面。"""

    async def test_returns_total_and_sends_expected_request(self) -> None:
        """回 `total`，并按「启用用户 + 首页 1 条」取数（只要总数）。"""
        client = StubServiceClient(payload={"code": 0, "data": {"total": 12}})
        reader = NoticeAudienceReader(client)  # pyright: ignore[reportArgumentType]

        assert await reader.count_enabled() == 12
        request = client.requests[0]
        assert request.service == "platform"
        assert request.path == USER_QUERY_PATH
        assert request.json_body["status"] == "enabled"


class TestFailures(ServiceUnitCase):
    """五类失败（客户端异常 / 非 2xx / 非对象 / 业务码 / data 与 total 非法）。"""

    async def test_client_unavailable_wrapped(self) -> None:
        """用户服务不可用包成 70206（保留原始原因）。"""
        reader = _reader(error=ServiceUnavailableError("平台不可达"))

        with pytest.raises(NoticeAudienceUnavailableError) as exc:
            await reader.count_enabled()

        assert exc.value.code == 70206

    async def test_non_2xx_rejected(self) -> None:
        """非 2xx 按 70206。"""
        with pytest.raises(NoticeAudienceUnavailableError):
            await _reader(status_code=500).count_enabled()

    async def test_payload_not_object(self) -> None:
        """响应不是 JSON 对象按 70206。"""
        with pytest.raises(NoticeAudienceUnavailableError):
            await _reader(payload=["oops"]).count_enabled()

    async def test_business_code_non_zero(self) -> None:
        """信封业务码非 0 按 70206（消息带下游原因）。"""
        with pytest.raises(NoticeAudienceUnavailableError) as exc:
            await _reader(payload={"code": 30001, "message": "缺权限"}).count_enabled()

        assert "缺权限" in str(exc.value)

    async def test_missing_data_object(self) -> None:
        """缺 `data` 对象按 70206。"""
        with pytest.raises(NoticeAudienceUnavailableError):
            await _reader(payload={"code": 0}).count_enabled()

    async def test_invalid_total(self) -> None:
        """`total` 非整数或为负按 70206（不夹取成 0）。"""
        with pytest.raises(NoticeAudienceUnavailableError):
            await _reader(payload={"code": 0, "data": {"total": "12"}}).count_enabled()
        with pytest.raises(NoticeAudienceUnavailableError):
            await _reader(payload={"code": 0, "data": {"total": -1}}).count_enabled()
