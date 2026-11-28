"""消息数据面传输（Kiwi 2676）：httpx 公共件、异常翻译、JSON 承载与通道工厂。

为什么这层要测：两条通道共用同一份契约，共用件一错就是「同一个网络错误，帧通道可重试、JSON 通道不可」：

① 建连失败当成「已发出」→ 明明没发，却把消息标成「结果未知」，调用方白做去重；
② 读超时当成「未发出」→ 服务端可能已落盘，客户端重试写出两条；
③ 响应解析不看 `code` 类型 → 网关改写的 HTML / 空体被当成业务成功；
④ 请求头组装顺序反了 → 自定义头盖掉 `Authorization`，令牌轮换失效；
⑤ 序列化边界没有统一摊平 → `json.dumps` 遇到并发集合直接抛，错误现场变成「编码失败」。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.messaging.config import MessagingConfig, TransportChannel
from bms_core.msgclient.messaging.errors import CLIENT_ERROR_CODE, ClientAction, MsgClientError
from bms_core.msgclient.messaging.transport import (
    ApiOutcome,
    ApiRequest,
    HttpxChannel,
    _translate,
    encode_payload,
    freeze_data,
    to_wire,
)
from bms_core.msgclient.messaging.transport_factory import build_transport
from bms_core.msgclient.messaging.transport_frame import FrameTransport
from bms_core.msgclient.messaging.transport_json import JsonTransport
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2676)

_BASE = "http://msg:8000"


def _endpoints(*items: str) -> ConcurrentStableFrozenList[str]:
    """造地址池。"""
    return ConcurrentStableFrozenList(items)


def _config(
    *,
    channel: TransportChannel = TransportChannel.JSON,
    headers_provider: Callable[[], ConcurrentStableDict[str, str]] | None = None,
    auth_provider: Callable[[], str] | None = None,
) -> MessagingConfig:
    """造最小合法配置（JSON 通道缺省：本文件直接用 JSON 承载验公共件）。"""
    return MessagingConfig(
        endpoints=_endpoints(_BASE),
        tenant="t1",
        channel=channel,
        headers_provider=headers_provider,
        auth_provider=auth_provider,
    )


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    """造注入用 httpx 客户端（`MockTransport` 接管，不碰真实网络）。"""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _response(**body: object) -> httpx.Response:
    """造统一响应体。"""
    return httpx.Response(200, json=body)


class TestSerializationBoundary(UnitCase):
    """稳定集合 → 内置结构（`json.dumps` / `msgpack.packb` 的边界）。"""

    def test_nested_collections_are_flattened(self) -> None:
        value = ConcurrentStableDict(
            {
                "headers": ConcurrentStableDict({"k": "v"}),
                "items": ConcurrentStableList([1, ConcurrentStableList(["a"])]),
            }
        )

        flattened = to_wire(value)

        assert isinstance(flattened, dict)
        assert flattened == {"headers": {"k": "v"}, "items": [1, ["a"]]}
        # 摊平后的嵌套映射必须是内置 dict（`json.dumps` 只认内置结构）。
        assert isinstance(flattened["headers"], dict)

    def test_tuple_becomes_list(self) -> None:
        assert to_wire(("a", 1)) == ["a", 1]

    def test_keys_become_strings(self) -> None:
        assert to_wire({1: "one"}) == {"1": "one"}

    def test_scalars_pass_through(self) -> None:
        assert to_wire(b"raw") == b"raw"
        assert to_wire(3) == 3
        assert to_wire(None) is None

    def test_freeze_data_keeps_mapping(self) -> None:
        frozen = freeze_data({"leader": "msg-2"})

        assert frozen == {"leader": "msg-2"}
        assert isinstance(frozen, ConcurrentStableFrozenDict)

    def test_freeze_data_of_non_mapping_is_empty(self) -> None:
        assert freeze_data(["a"]) == {}
        assert freeze_data(None) == {}

    def test_encode_payload_is_base64(self) -> None:
        assert encode_payload(b"hi") == "aGk="


class TestExceptionTranslation(UnitCase):
    """httpx 异常 → 「未发出可重试」/「已发出结果未知」。"""

    def test_unsent_errors_are_retryable(self) -> None:
        for exc in (httpx.ConnectError("x"), httpx.ConnectTimeout("x"), httpx.PoolTimeout("x")):
            error = _translate(exc)

            assert error.code == CLIENT_ERROR_CODE, type(exc).__name__
            assert (error.category, error.action) == (ErrorCategory.TRANSIENT, ClientAction.RETRY)
            assert error.outcome_unknown is False
            assert "请求未发出" in str(error.message)

    def test_ambiguous_errors_are_outcome_unknown(self) -> None:
        errors = (
            httpx.ReadTimeout("x"),
            httpx.WriteTimeout("x"),
            httpx.ReadError("x"),
            httpx.WriteError("x"),
            httpx.RemoteProtocolError("x"),
        )
        for exc in errors:
            error = _translate(exc)

            assert (error.category, error.action) == (ErrorCategory.UNKNOWN, ClientAction.FATAL)
            assert error.outcome_unknown is True, type(exc).__name__
            assert "未取得结果" in str(error.message)

    def test_unknown_http_error_is_also_outcome_unknown(self) -> None:
        error = _translate(httpx.HTTPError("其它"))

        assert error.outcome_unknown is True
        assert "无法判定" in str(error.message)


class TestHttpxChannel(UnitCase):
    """公共件：客户端持有、请求头、关闭、两条发送出口、响应解析。"""

    def test_injected_client_is_kept(self) -> None:
        client = _client(lambda request: _response(code=0))

        channel = HttpxChannel(_config(), client=client)

        assert channel.client is client

    def test_headers_default_to_tenant_only(self) -> None:
        channel = HttpxChannel(_config(), client=_client(lambda request: _response(code=0)))

        assert channel.headers() == {"X-Tenant-ID": "t1"}

    def test_headers_provider_and_auth_override(self) -> None:
        def extra() -> ConcurrentStableDict[str, str]:
            return ConcurrentStableDict({"X-Extra": "1", "Authorization": "from-headers"})

        channel = HttpxChannel(
            _config(headers_provider=extra, auth_provider=lambda: "Bearer token"),
            client=_client(lambda request: _response(code=0)),
        )

        headers = channel.headers()

        assert headers["X-Extra"] == "1"
        # 鉴权最后写入：令牌轮换的结果不能被自定义头盖掉。
        assert headers["Authorization"] == "Bearer token"

    async def test_close_closes_client(self) -> None:
        client = _client(lambda request: _response(code=0))
        channel = HttpxChannel(_config(), client=client)

        await channel.close()

        assert client.is_closed is True

    async def test_post_json_returns_response(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return _response(code=0)

        channel = HttpxChannel(_config(), client=_client(handler))
        response = await channel._post_json(f"{_BASE}/msg/publish", {"a": 1}, channel.headers())

        assert response.status_code == 200
        assert json.loads(seen[0].content) == {"a": 1}
        assert seen[0].headers["X-Tenant-ID"] == "t1"
        await channel.close()

    async def test_post_json_translates_transport_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("拒绝连接", request=request)

        channel = HttpxChannel(_config(), client=_client(handler))

        with pytest.raises(MsgClientError) as caught:
            await channel._post_json(f"{_BASE}/msg/publish", {"a": 1}, channel.headers())

        assert caught.value.action is ClientAction.RETRY
        await channel.close()

    async def test_post_bytes_returns_response(self) -> None:
        seen: ConcurrentStableList[bytes] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.content)
            return _response(code=0)

        channel = HttpxChannel(_config(), client=_client(handler))
        response = await channel._post_bytes(f"{_BASE}/msg/publish", b"frame", channel.headers())

        assert response.status_code == 200
        assert seen[0] == b"frame"
        await channel.close()

    async def test_post_bytes_translates_transport_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("读超时", request=request)

        channel = HttpxChannel(_config(), client=_client(handler))

        with pytest.raises(MsgClientError) as caught:
            await channel._post_bytes(f"{_BASE}/msg/publish", b"frame", channel.headers())

        assert caught.value.outcome_unknown is True
        await channel.close()


class TestResponseParsing(UnitCase):
    """统一响应体解析：合法体、三类非法体、建议间隔。"""

    def test_valid_body(self) -> None:
        outcome = HttpxChannel._parse_json(
            httpx.Response(200, json={"code": 0, "message": "ok", "data": {"leader": "msg-2"}}),
            hint="提示",
        )

        assert (outcome.code, outcome.message) == (0, "ok")
        assert outcome.data == {"leader": "msg-2"}
        assert outcome.payload_segments == []

    def test_outcome_defaults(self) -> None:
        outcome = ApiOutcome(code=0)

        # 缺省即空映射 / 空列表：调用方不必判 None。
        assert outcome.data == {}
        assert outcome.payload_segments == []
        assert outcome.message == ""

    def test_retry_after_prefers_header(self) -> None:
        response = httpx.Response(
            200,
            json={"code": 350005, "data": {"retry_after_ms": 500}},
            headers={"Retry-After": "2"},
        )

        assert HttpxChannel._parse_json(response, hint="提示").retry_after_ms == 2000

    def test_retry_after_falls_back_to_data(self) -> None:
        response = httpx.Response(200, json={"code": 350005, "data": {"retry_after_ms": 500}})

        assert HttpxChannel._parse_json(response, hint="提示").retry_after_ms == 500

    def test_invalid_json_is_rejected(self) -> None:
        with pytest.raises(MsgClientError) as caught:
            HttpxChannel._parse_json(httpx.Response(200, text="<html>网关</html>"), hint="不是合法 JSON")

        assert caught.value.category is ErrorCategory.SERVER_BUG
        assert "HTTP 200" in str(caught.value.message)

    def test_non_object_body_is_rejected(self) -> None:
        with pytest.raises(MsgClientError) as caught:
            HttpxChannel._parse_json(httpx.Response(200, json=[1, 2]), hint="不是合法 JSON")

        assert "不是对象" in str(caught.value.message)

    def test_missing_integer_code_is_rejected(self) -> None:
        with pytest.raises(MsgClientError) as caught:
            HttpxChannel._parse_json(httpx.Response(200, json={"code": "0"}), hint="不是合法 JSON")

        assert "整型 code" in str(caught.value.message)

    def test_null_message_becomes_empty(self) -> None:
        outcome = HttpxChannel._parse_json(httpx.Response(200, json={"code": 0, "message": None}), hint="提示")

        assert outcome.message == ""


class TestJsonTransport(UnitCase):
    """JSON 承载：请求体组装、URL 拼接、错误翻译。"""

    def test_body_keeps_fields_and_encodes_payload(self) -> None:
        request = ApiRequest(
            frame_type=1,
            path="/msg/publish",
            fields=ConcurrentStableFrozenDict({"topic": "demo"}),
            payload=b"hi",
        )

        assert JsonTransport.body(request) == {"topic": "demo", "payload": "aGk="}

    def test_body_omits_empty_payload(self) -> None:
        request = ApiRequest(frame_type=1, path="/msg/consume")

        assert JsonTransport.body(request) == {}

    async def test_post_joins_url_and_parses(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"code": 0, "message": "ok", "data": {"acked": 1}})

        transport = JsonTransport(_config(), client=_client(handler))
        request = ApiRequest(
            frame_type=1,
            path="/msg/publish",
            fields=ConcurrentStableFrozenDict({"topic": "demo"}),
            payload=b"hi",
        )

        outcome = await transport.post(_BASE, request)

        assert isinstance(outcome, ApiOutcome)
        assert outcome.data == {"acked": 1}
        assert str(seen[0].url) == f"{_BASE}/msg/publish"
        assert json.loads(seen[0].content) == {"topic": "demo", "payload": "aGk="}
        await transport.close()

    async def test_post_translates_transport_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("拒绝连接", request=request)

        transport = JsonTransport(_config(), client=_client(handler))

        with pytest.raises(MsgClientError):
            await transport.post(_BASE, ApiRequest(frame_type=1, path="/msg/publish"))

        await transport.close()


class TestFactory(UnitCase):
    """通道工厂：只按配置选实现，不做运行期切换。"""

    def test_json_channel(self) -> None:
        transport = build_transport(_config(), client=_client(lambda request: _response(code=0)))

        assert isinstance(transport, JsonTransport)

    def test_frame_channel(self) -> None:
        transport = build_transport(
            _config(channel=TransportChannel.FRAME), client=_client(lambda request: _response(code=0))
        )

        assert isinstance(transport, FrameTransport)
