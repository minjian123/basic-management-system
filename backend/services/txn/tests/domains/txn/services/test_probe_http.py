"""参与端点可达性探测：404 / 连接失败判不存在，其余归存在或不确定（不误判）。"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_txn.domains.txn.services.probe import EndpointVerdict, HttpEndpointProbe
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3523)


class TestHttpEndpointProbe(ServiceUnitCase):
    """无令牌 GET 参与端点的分类与请求形状。"""

    async def test_404_marks_endpoint_missing(self) -> None:
        """HTTP 404 = 路由未挂载（端点明确不存在）。"""
        probe = _probe(lambda request: httpx.Response(404))
        try:
            result = await probe.probe(service="msg", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.MISSING
        assert result.status_code == 404
        assert "404" in result.detail

    async def test_2xx_marks_endpoint_present(self) -> None:
        """2xx = 端点存在（分支状态可查，不代表协议动作能成功）。"""
        probe = _probe(lambda request: httpx.Response(200, json={"code": 0}))
        try:
            result = await probe.probe(service="identity", db_key="platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.PRESENT
        assert result.status_code == 200

    @pytest.mark.parametrize("status", ConcurrentStableList([401, 403]))
    async def test_auth_status_marks_endpoint_present(self, status: int) -> None:
        """401 / 403 = 路由已匹配、仅缺服务身份（端点存在）。"""
        probe = _probe(lambda request: httpx.Response(status))
        try:
            result = await probe.probe(service="mdm", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.PRESENT
        assert result.status_code == status

    async def test_5xx_marks_endpoint_present(self) -> None:
        """5xx = 路由已匹配（下游失败），不满足「端点明确不存在」。"""
        probe = _probe(lambda request: httpx.Response(500))
        try:
            result = await probe.probe(service="tenant", db_key="tenant_platform_demo", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.PRESENT
        assert result.status_code == 500

    async def test_connect_error_marks_endpoint_missing(self) -> None:
        """连接失败（拒绝连接 / 域名不可解析）= 端点明确不存在。"""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused", request=request)

        probe = _probe(handler)
        try:
            result = await probe.probe(service="msg", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.MISSING
        assert result.status_code is None
        assert "连接失败" in result.detail

    async def test_timeout_is_unknown(self) -> None:
        """超时无法区分网络抖动与端点缺失，归「不确定」。"""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("read timeout", request=request)

        probe = _probe(handler)
        try:
            result = await probe.probe(service="msg", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.UNKNOWN
        assert "超时" in result.detail

    async def test_other_transport_error_is_unknown(self) -> None:
        """其它传输异常归「不确定」，不参与判定。"""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.RemoteProtocolError("broken", request=request)

        probe = _probe(handler)
        try:
            result = await probe.probe(service="msg", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert result.verdict is EndpointVerdict.UNKNOWN
        assert "传输异常" in result.detail

    async def test_request_shape_has_db_key_and_no_authorization(self) -> None:
        """探测请求：分支状态路径、`db_key` 查询串、不带授权头。"""
        captured: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            captured.add(request)
            return httpx.Response(404)

        probe = _probe(handler)
        try:
            await probe.probe(service="msg", db_key="platform_platform", xid="gt|b1")
        finally:
            await probe.aclose()

        assert len(captured) == 1
        request = captured[0]
        assert request.method == "GET"
        assert request.url.path == "/api/v1/txn/branches/gt|b1"
        assert request.url.params["db_key"] == "platform_platform"
        assert request.headers.get("authorization") is None


def _probe(handler: Callable[[httpx.Request], httpx.Response]) -> HttpEndpointProbe:
    """构造注入 `MockTransport` 的探测实现。

    Args:
        handler: `httpx.MockTransport` 的处理函数。

    Returns:
        HttpEndpointProbe: 探测实例。
    """
    transport = httpx.MockTransport(handler)
    return HttpEndpointProbe(base_url_template="http://{service}:8000", transport=transport)
