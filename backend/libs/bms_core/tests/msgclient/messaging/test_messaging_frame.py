"""帧承载（Kiwi 2677）：请求编码、响应解码三条路径、拉取切片与错误帧还原。

为什么这层要测：帧承载把「业务字段放帧头、消息体放 payload 段」，两侧约定一旦漂就是「消息发出去、
消费端收到空体」这类最难查的事故：

① 帧头里放消息体 → `msg` 仓闸门直接判 `350018`（帧头不放 payload 键）；
② 每帧不带 `request_id` → 协议层拒绝，且日志无法与服务端对账；
③ 响应只按帧解 → 被反代拒掉（429 / 502 回 JSON）时把「限流」读成「对端不是本服务」；
④ 拉取结果按整包重排 → 多分区 / 多消息时消息体整体错位；
⑤ 错误帧的 `detail` 没转成 `data` → 调用方拿不到 `leader`，改投永远打同一节点。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.frame import (
    FRAME_CONTENT_TYPE,
    FrameFlags,
    FrameType,
    decode_frames,
    encode_frame,
)
from bms_core.msgclient.messaging.config import MessagingConfig, TransportChannel
from bms_core.msgclient.messaging.errors import ClientAction, MsgClientError
from bms_core.msgclient.messaging.transport import ApiRequest
from bms_core.msgclient.messaging.transport_frame import FrameTransport
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2677)

_BASE = "http://msg:8000"


def _config() -> MessagingConfig:
    """造最小合法配置（帧通道）。"""
    return MessagingConfig(endpoints=ConcurrentStableFrozenList([_BASE]), tenant="t1", channel=TransportChannel.FRAME)


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    """造注入用 httpx 客户端。"""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _frame_bytes(
    frame_type: int,
    *,
    header: ConcurrentStableDict[str, Any] | None = None,
    payload: bytes = b"",
    flags: FrameFlags = FrameFlags.RESPONSE,
) -> bytes:
    """造一帧响应字节。"""
    return encode_frame(
        frame_type=frame_type,
        flags=flags,
        header=header if header is not None else ConcurrentStableDict(),
        payload=payload,
    )


def _request(frame_type: int = int(FrameType.PUBLISH), *, payload: bytes = b"hi") -> ApiRequest:
    """造一次发布请求。"""
    return ApiRequest(
        frame_type=frame_type,
        path="/msg/publish",
        fields=ConcurrentStableFrozenDict({"namespace": "ns", "topic": "demo"}),
        payload=payload,
    )


class TestEncode(UnitCase):
    """请求编码：`request_id` 必填、字段进帧头、消息体进 payload 段。"""

    def test_request_id_and_fields_are_in_header(self) -> None:
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200)))
        request = ApiRequest(
            frame_type=int(FrameType.PUBLISH),
            path="/msg/publish",
            fields=ConcurrentStableFrozenDict({"namespace": "ns", "nested": ConcurrentStableDict({"k": "v"})}),
            payload=b"hi",
        )

        frame = decode_frames(transport._encode(request)).frames[0]

        assert isinstance(frame.header.get("request_id"), str)
        assert frame.header["namespace"] == "ns"
        # 嵌套稳定集合已摊平：帧头里只能是内置结构。
        assert frame.header["nested"] == {"k": "v"}
        assert frame.payload.tobytes() == b"hi"
        assert frame.flags & FrameFlags.NEED_RESPONSE == FrameFlags.NEED_RESPONSE
        # 帧头不得出现消息体（服务端闸门见到 payload 键直接判 350018）。
        assert "payload" not in frame.header

    def test_encode_failure_is_param_error(self) -> None:
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200)))

        with pytest.raises(MsgClientError) as caught:
            transport._encode(_request(payload=b"x" * (1024 * 1024 + 1)))

        assert caught.value.category is ErrorCategory.PARAM_ERROR
        assert caught.value.action is ClientAction.FATAL
        assert "无法编码" in str(caught.value.message)


class TestDecode(UnitCase):
    """响应解码：帧优先、非帧兜底、两者都不成立即拒。"""

    async def test_frame_result_is_parsed(self) -> None:
        frame = _frame_bytes(int(FrameType.PUBLISH), header={"message_id": "m-1", "partition": 2, "offset": 7})
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=frame)))

        outcome = await transport.post(_BASE, _request())

        assert outcome.code == 0
        assert outcome.data["message_id"] == "m-1"
        assert outcome.data["partition"] == 2

    async def test_json_fallback_when_body_is_not_frame(self) -> None:
        # 反代拒掉时回的是统一响应体（不是帧）：兜底按 JSON 解析，而不是判「对端不是本服务」。
        response = httpx.Response(429, json={"code": 350005, "message": "限流"})
        transport = FrameTransport(_config(), client=_client(lambda request: response))

        outcome = await transport.post(_BASE, _request())

        assert outcome.code == 350005
        assert outcome.message == "限流"

    async def test_empty_body_is_rejected_with_hint(self) -> None:
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=b"")))

        with pytest.raises(MsgClientError) as caught:
            await transport.post(_BASE, _request())

        assert caught.value.category is ErrorCategory.SERVER_BUG
        assert "既不是帧也不是统一响应体" in str(caught.value.message)

    async def test_mismatched_frame_type_is_rejected(self) -> None:
        frame = _frame_bytes(int(FrameType.CONSUME), header={})
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=frame)))

        with pytest.raises(MsgClientError) as caught:
            await transport.post(_BASE, _request())

        assert "响应帧类型与请求不一致" in str(caught.value.message)

    async def test_error_frame_becomes_outcome_with_data(self) -> None:
        frame = _frame_bytes(
            int(FrameType.ERROR),
            header={"code": 350033, "message": "非 leader", "detail": {"leader": "msg-2"}, "retry_after_ms": 300},
        )
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=frame)))

        outcome = await transport.post(_BASE, _request())

        assert outcome.code == 350033
        assert outcome.message == "非 leader"
        # `detail` 必须转成 `data`：改投要读 leader。
        assert outcome.data == {"leader": "msg-2"}
        assert outcome.retry_after_ms == 300

    async def test_error_frame_falls_back_to_retry_after_header(self) -> None:
        frame = _frame_bytes(int(FrameType.ERROR), header={"code": 350005, "message": ""})
        response = httpx.Response(200, content=frame, headers={"Retry-After": "2"})
        transport = FrameTransport(_config(), client=_client(lambda request: response))

        outcome = await transport.post(_BASE, _request())

        assert outcome.message == ""
        assert outcome.retry_after_ms == 2000

    async def test_error_frame_without_integer_code_is_rejected(self) -> None:
        frame = _frame_bytes(int(FrameType.ERROR), header={"code": "350005"})
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=frame)))

        with pytest.raises(MsgClientError) as caught:
            await transport.post(_BASE, _request())

        assert "错误帧缺少整型 code" in str(caught.value.message)


class TestResultByFrameType(UnitCase):
    """按请求帧类型还原结果（发布 / 拉取 / 成员 / 离开 / 确认）。"""

    async def _outcome(self, frame_type: int, body: bytes) -> Any:
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200, content=body)))

        return await transport.post(_BASE, _request(frame_type, payload=b""))

    async def test_publish_result_keys(self) -> None:
        frame = _frame_bytes(
            int(FrameType.PUBLISH),
            header={"message_id": "m-1", "log_id": "l-1", "topic": "demo", "partition": 1, "offset": None},
        )

        data = (await self._outcome(int(FrameType.PUBLISH), frame)).data

        assert data["message_id"] == "m-1"
        assert data["offset"] is None
        assert data["deliver_at"] is None

    async def test_consume_result_splits_payload(self) -> None:
        frame = _frame_bytes(
            int(FrameType.CONSUME),
            header={
                "messages": [{"length": 2, "offset": 1}, {"length": 3, "offset": 2}],
                "paused": True,
                "inflight_messages": 5,
                "inflight_bytes": 9,
            },
            payload=b"abcde",
        )

        outcome = await self._outcome(int(FrameType.CONSUME), frame)

        # 消息体按长度表切分，不做整包重排。
        assert list(outcome.payload_segments) == [b"ab", b"cde"]
        # `count` 是帧里的业务字段（本次响应内的消息条数），不是库表口径。
        assert outcome.data.get("count") == 2
        assert outcome.data["paused"] is True
        assert (outcome.data["inflight_messages"], outcome.data["inflight_bytes"]) == (5, 9)

    async def test_consume_without_messages_is_empty(self) -> None:
        frame = _frame_bytes(int(FrameType.CONSUME), header={}, payload=b"")

        outcome = await self._outcome(int(FrameType.CONSUME), frame)

        assert outcome.data.get("count") == 0
        assert list(outcome.payload_segments) == []

    async def test_join_and_heartbeat_share_member_keys(self) -> None:
        header = {
            "group": "g1",
            "topic": "demo",
            "consumer_id": "c-1",
            "generation": 3,
            "state": "stable",
            "partitions": [0, 1],
            "member_count": 2,
            "heartbeat_interval_ms": 5000,
            "session_timeout_ms": 15000,
        }
        for frame_type in (int(FrameType.JOIN), int(FrameType.MEMBER_HEARTBEAT)):
            data = (await self._outcome(frame_type, _frame_bytes(frame_type, header=header))).data

            assert data["partitions"] == [0, 1]
            assert data["generation"] == 3
            assert data["consumer_id"] == "c-1"

    async def test_leave_result_keys(self) -> None:
        frame = _frame_bytes(
            int(FrameType.LEAVE),
            header={"group": "g1", "topic": "demo", "consumer_id": "c-1", "generation": 4, "state": "empty"},
        )

        data = (await self._outcome(int(FrameType.LEAVE), frame)).data

        assert data == {"group": "g1", "topic": "demo", "consumer_id": "c-1", "generation": 4, "state": "empty"}

    async def test_ack_and_nack_return_committed_offset(self) -> None:
        for frame_type in (int(FrameType.ACK), int(FrameType.NACK)):
            frame = _frame_bytes(frame_type, header={"committed_offset": 12})

            data = (await self._outcome(frame_type, frame)).data

            assert data == {"committed_offset": 12}


class TestConsumeSlicing(UnitCase):
    """拉取切片的三类装配错误。"""

    def _decode(self, header: ConcurrentStableDict[str, Any], payload: bytes) -> Any:
        transport = FrameTransport(_config(), client=_client(lambda request: httpx.Response(200)))
        frame = decode_frames(_frame_bytes(int(FrameType.CONSUME), header=header, payload=payload)).frames[0]

        return transport._result(frame, int(FrameType.CONSUME))

    def test_missing_length_is_rejected(self) -> None:
        with pytest.raises(MsgClientError) as caught:
            self._decode(ConcurrentStableDict({"messages": [{"offset": 1}]}), b"ab")

        assert "缺少整型 length" in str(caught.value.message)

    def test_non_mapping_item_is_rejected(self) -> None:
        with pytest.raises(MsgClientError):
            self._decode(ConcurrentStableDict({"messages": ["oops"]}), b"")

    def test_length_mismatch_is_rejected(self) -> None:
        with pytest.raises(MsgClientError) as caught:
            self._decode(ConcurrentStableDict({"messages": [{"length": 3}]}), b"ab")

        assert "与元数据不一致" in str(caught.value.message)


class TestPostWiring(UnitCase):
    """发送接线：媒体类型、地址拼接、传输异常。"""

    async def test_request_carries_frame_content_type(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, content=_frame_bytes(int(FrameType.PUBLISH), header={"message_id": "m-1"}))

        transport = FrameTransport(_config(), client=_client(handler))
        await transport.post(_BASE, _request())

        assert str(seen[0].url) == f"{_BASE}/msg/publish"
        assert seen[0].headers["content-type"] == FRAME_CONTENT_TYPE
        await transport.close()

    async def test_transport_error_is_translated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("拒绝连接", request=request)

        transport = FrameTransport(_config(), client=_client(handler))

        with pytest.raises(MsgClientError) as caught:
            await transport.post(_BASE, _request())

        assert caught.value.action is ClientAction.RETRY
        await transport.close()
