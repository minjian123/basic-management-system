"""单条 h2 连接（Kiwi 2668）：握手、读取任务分派、流表与容量、中止与关闭。

为什么这层要测：连接层是「一条读取任务 + 一张流表」的全部事实源，出错时的表现都很难在真机上复现：

① 握手少放大接收窗口 → 对端一次只能写 64 KiB，大响应偶发挂死，本地小包永远看不出来；
② 读取任务出错只唤醒「出错那条流」→ 同连接其它流永久挂住（半连接复用比整条重建危险得多）；
③ 对端 `SETTINGS_MAX_CONCURRENT_STREAMS` 调小后仍硬发 → 对端按协议直接 `GOAWAY`；
④ 已收口的流再发 `RST_STREAM` → 协议违规，一条流的事故放大成整条连接；
⑤ `aclose()` 不取消读取任务 → 关闭后仍在读，日志与对象状态对不上。

实现取向：**不用真实 socket**，用「真 `asyncio.StreamReader` + 真对端 h2 状态机」做内存回环——
对端帧由用例脚本同步生成、客户端写入同步喂给对端，因此每一步都可断言，不需要 sleep 猜时序。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio

import h2.config
import h2.connection
import h2.errors
import h2.events
import h2.exceptions
import h2.settings
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.msgclient.transport.base import (
    PHASE_AWAIT_HEADERS,
    PHASE_CONNECT,
    PHASE_READ_BODY,
    PHASE_SEND,
    RpcHttpRequest,
    RpcTransportClosedError,
)
from bms_core.msgclient.transport.connection import H2ClientConnection
from bms_core.msgclient.transport.stream import (
    CLOSE_CANCELLED,
    CLOSE_CONNECTION_ERROR,
    CLOSE_DONE,
    H2Stream,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2668)

_BAD_FRAME = bytes([0, 0, 0, 4, 0, 0, 0, 0, 1])
"""一个「看起来像帧、但违反协议」的 9 字节帧头（`SETTINGS` 的 stream_id 必须为 0）→ h2 立刻报协议错。"""


class _SignallingEvent:
    """把「有人开始等待」暴露给用例（等事件而不是 sleep 猜时序）。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self._event = asyncio.Event()
        self._is_set = False

    def set(self) -> None:
        self._is_set = True
        self._event.set()

    def clear(self) -> None:
        self._is_set = False
        self._event.clear()

    def is_set(self) -> bool:
        return self._is_set

    async def wait(self) -> bool:
        self.entered.set()
        return await self._event.wait()


class _Peer:
    """对端（服务端视角）h2 状态机：收客户端帧、按脚本回帧，全部同步完成。"""

    def __init__(self) -> None:
        self.reader = asyncio.StreamReader()
        self.h2 = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=False))
        self.requests: ConcurrentStableList[str] = ConcurrentStableList()
        self.headers: ConcurrentStableDict[int, ConcurrentStableList[tuple[bytes, bytes]]] = ConcurrentStableDict()
        self.bodies: ConcurrentStableDict[int, bytes] = ConcurrentStableDict()
        self.resets: ConcurrentStableList[tuple[int, int]] = ConcurrentStableList()
        self.unacked: ConcurrentStableDict[int, int] = ConcurrentStableDict()
        self.settings_ack = asyncio.Event()
        self.auto_respond = True
        self.ack_data = True
        self.payload = b"ok"
        self.status = 200
        self.closed = False
        self.h2.initiate_connection()
        # 服务端 SETTINGS 先就位：客户端 `start()` 之前就能读到，不必额外一轮往返。
        self.reader.feed_data(self.h2.data_to_send())

    def feed(self, data: bytes) -> None:
        """接收客户端写出的一批字节并按事件更新状态。"""
        if self.closed:
            return
        try:
            events = self.h2.receive_data(data)
        except h2.exceptions.ProtocolError:
            # 客户端没握手就写帧（用例直接 `aclose()` 的那条路径）：对端状态机不可再解析，按「连接已停」处理。
            self.closed = True
            return
        for event in events:
            self._handle(event)
        self._flush()

    def respond(self, stream_id: int, *, payload: bytes | None = None, status: int | None = None) -> None:
        """回一个完整响应（头 + 体 + `END_STREAM`）。"""
        body = self.payload if payload is None else payload
        code = self.status if status is None else status
        self.h2.send_headers(
            stream_id,
            [(b":status", str(code).encode("ascii")), (b"content-length", str(len(body)).encode("ascii"))],
            end_stream=not body,
        )
        if body:
            self.h2.send_data(stream_id, body, end_stream=True)
        self._flush()

    def respond_headers(self, stream_id: int, status: int = 200) -> None:
        """只回响应头（把流留在「已收头、未收尾」）。"""
        self.h2.send_headers(stream_id, [(b":status", str(status).encode("ascii"))])
        self._flush()

    def send_body(self, stream_id: int, payload: bytes, *, end: bool = True) -> None:
        """发一块响应体（按最大帧长切片，`end` 决定最后一片是否同时收尾）。"""
        view = memoryview(payload)
        limit = self.h2.max_outbound_frame_size
        while view:
            chunk = view[:limit]
            view = view[len(chunk) :]
            self.h2.send_data(stream_id, bytes(chunk), end_stream=end and not view)
        self._flush()

    def end_stream(self, stream_id: int) -> None:
        """只发收尾（空 DATA + `END_STREAM`）。"""
        self.h2.end_stream(stream_id)
        self._flush()

    def reset(self, stream_id: int, code: int = h2.errors.ErrorCodes.INTERNAL_ERROR) -> None:
        """对端中止一条流。"""
        self.h2.reset_stream(stream_id, error_code=code)
        self._flush()

    def goaway(self, last_stream_id: int) -> None:
        """发 `GOAWAY`（对端状态机随之进入收尾）。"""
        self.h2.close_connection(error_code=h2.errors.ErrorCodes.NO_ERROR, last_stream_id=last_stream_id)
        self._flush()

    def limit_streams(self, value: int) -> None:
        """下发新的并发流上限（先清 Ack 事件，供调用方等本次生效）。"""
        self.settings_ack.clear()
        self.h2.update_settings({h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: value})
        self._flush()

    def change_other_settings(self) -> None:
        """下发一份「不含并发流上限」的设置项（覆盖该分支）。"""
        self.settings_ack.clear()
        self.h2.update_settings({h2.settings.SettingCodes.MAX_FRAME_SIZE: 16384})
        self._flush()

    def grant_window(self, stream_id: int) -> None:
        """回补该流未确认的字节（放行客户端剩余请求体）。"""
        self.h2.acknowledge_received_data(self.unacked.get(stream_id, 0), stream_id)
        self.unacked[stream_id] = 0
        self._flush()

    def close_socket(self) -> None:
        """模拟对端直接关连接（客户端读到 EOF）。"""
        self.reader.feed_eof()

    def _handle(self, event: h2.events.Event) -> None:
        if isinstance(event, h2.events.RequestReceived):
            self.requests.append(dict(event.headers).get(b":path", b"").decode("latin-1"))
            self.headers[event.stream_id] = ConcurrentStableList(event.headers)
        elif isinstance(event, h2.events.DataReceived):
            self.bodies[event.stream_id] = self.bodies.get(event.stream_id, b"") + event.data
            if self.ack_data:
                self.h2.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            else:
                self.unacked[event.stream_id] = self.unacked.get(event.stream_id, 0) + event.flow_controlled_length
        elif isinstance(event, h2.events.StreamEnded):
            if self.auto_respond:
                self.respond(event.stream_id)
        elif isinstance(event, h2.events.StreamReset):
            self.resets.append((event.stream_id, int(event.error_code)))
        elif isinstance(event, h2.events.SettingsAcknowledged):
            self.settings_ack.set()

    def _flush(self) -> None:
        data = self.h2.data_to_send()
        if data:
            self.reader.feed_data(data)


class _Writer:
    """输出流替身：把字节交给对端状态机，并记录关闭事实、支持注入写失败。"""

    def __init__(self, peer: _Peer) -> None:
        self._peer = peer
        self.close_calls = 0
        self.wait_closed_calls = 0
        self.fail_on_write: int | None = None
        self.fail_wait_closed = False
        self._writes = 0

    def write(self, data: bytes) -> None:
        self._writes += 1
        if self.fail_on_write == self._writes:
            raise OSError("写入失败（用例注入）")
        self._peer.feed(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.close_calls += 1

    async def wait_closed(self) -> None:
        self.wait_closed_calls += 1
        if self.fail_wait_closed:
            raise OSError("关闭失败（用例注入）")


def _request(
    *,
    target: str = "/rpc/demo/echo",
    body: bytes = b"",
    headers: ConcurrentStableList[tuple[str, str]] | None = None,
) -> RpcHttpRequest:
    """构造一次传输层请求。"""
    pairs = () if headers is None else tuple(headers)
    return RpcHttpRequest(origin="http://peer", target=target, headers=pairs, body=body, timeout_ms=1000)


async def _open(*, authority: str = "peer:80", scheme: str = "http") -> tuple[H2ClientConnection, _Peer, _Writer]:
    """造一条已握手的连接（内存回环，无真实 socket）。"""
    peer = _Peer()
    writer = _Writer(peer)
    connection = H2ClientConnection(
        origin="http://peer",
        authority=authority,
        scheme=scheme,
        reader=peer.reader,
        writer=writer,
    )
    await connection.start()
    return connection, peer, writer


class TestHandshake(UnitCase):
    """握手与初始状态。"""

    async def test_start_sends_preface_and_settings(self) -> None:
        connection, peer, _ = await _open()

        try:
            assert connection.is_available is True
            # 本端接收窗口一次放大到 16 MiB：对端可用发送窗口随之变大（否则大响应只能走 64 KiB 往返）。
            assert peer.h2.outbound_flow_control_window > 65535
        finally:
            await connection.aclose()

    async def test_idle_and_open_streams(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            assert connection.open_streams == 0
            assert connection.is_idle_for(-1.0) is True
            assert connection.is_idle_for(3600.0) is False

            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            # 有在途流就不算空闲：否则池会把「正在跑请求」的连接当成空闲回收掉。
            assert connection.is_idle_for(-1.0) is False
            assert connection.abort_stream(stream.stream_id) is True
        finally:
            await connection.aclose()


class TestRequests(UnitCase):
    """请求头构造与请求体发送。"""

    async def test_pseudo_headers_and_content_length(self) -> None:
        connection, peer, _ = await _open(authority="peer:8080", scheme="https")

        try:
            stream = await connection.send_request(
                _request(body=b'{"a":1}', headers=ConcurrentStableList([("X-Trace-Id", "t-1")])),
                on_open=lambda _stream: None,
            )
            response = await asyncio.wait_for(stream.wait_response(), timeout=1)

            assert (response.status, response.body) == (200, b"ok")
            sent = dict(peer.headers[stream.stream_id])
            assert sent[b":method"] == b"POST"
            assert sent[b":authority"] == b"peer:8080"
            assert sent[b":scheme"] == b"https"
            assert sent[b":path"] == b"/rpc/demo/echo"
            assert sent[b"content-length"] == b"7"
            # 普通头一律小写（h2 要求头名小写，不转交对端自己猜）。
            assert sent[b"x-trace-id"] == b"t-1"
        finally:
            await connection.aclose()

    async def test_bodyless_request_ends_stream_with_headers(self) -> None:
        connection, peer, _ = await _open()

        try:
            stream = await connection.send_request(_request(body=b""), on_open=lambda _stream: None)
            response = await asyncio.wait_for(stream.wait_response(), timeout=1)

            assert response.body == b"ok"
            assert peer.bodies.get(stream.stream_id, b"") == b""
            assert peer.requests == ["/rpc/demo/echo"]
        finally:
            await connection.aclose()


class TestStreamLifecycle(UnitCase):
    """流事件落到流上：收尾、数据确认、对端重置。"""

    async def test_response_end_retires_stream(self) -> None:
        connection, _, _ = await _open()

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            assert connection.open_streams == 1

            await asyncio.wait_for(stream.wait_response(), timeout=1)

            assert connection.open_streams == 0
            assert stream.close_reason == CLOSE_DONE
        finally:
            await connection.aclose()

    async def test_data_event_acknowledges_window(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            peer.respond_headers(stream.stream_id)
            assert await asyncio.wait_for(stream.wait_headers(), timeout=1) == 200

            # 一块 40 KiB（超过流窗口一半）：h2 只在这种量级才回 `WINDOW_UPDATE`，几字节的小块不会回。
            # 收尾必须另起一批：`END_STREAM` 与数据同批到达时，h2 解析完就已把流判为关闭，
            # 「不给已关闭流补窗口」的规则会让这条路径看不到效果。
            peer.send_body(stream.stream_id, b"z" * 40000, end=False)
            window_after_send = peer.h2.local_flow_control_window(stream.stream_id)

            first = await asyncio.wait_for(stream.read_chunk(), timeout=1)
            assert first is not None
            # 收到 DATA 就回 `WINDOW_UPDATE`：不确认的话对端流窗口只减不增，多发几次就写不动了。
            assert peer.h2.local_flow_control_window(stream.stream_id) > window_after_send

            peer.end_stream(stream.stream_id)
            received = len(first)
            while (chunk := await asyncio.wait_for(stream.read_chunk(), timeout=1)) is not None:
                received += len(chunk)
            assert received == 40000
        finally:
            await connection.aclose()

    async def test_peer_reset_before_headers(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            peer.reset(stream.stream_id)

            with pytest.raises(RpcTransportClosedError) as caught:
                await asyncio.wait_for(stream.wait_headers(), timeout=1)

            assert caught.value.phase == PHASE_AWAIT_HEADERS
            assert connection.open_streams == 0
        finally:
            await connection.aclose()

    async def test_peer_reset_after_headers(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            peer.respond_headers(stream.stream_id)
            assert await asyncio.wait_for(stream.wait_headers(), timeout=1) == 200

            peer.reset(stream.stream_id)
            with pytest.raises(RpcTransportClosedError) as caught:
                await asyncio.wait_for(stream.wait_response(), timeout=1)

            # 头已到 → 失败阶段是「读体中断」，不是「等头」。
            assert caught.value.phase == PHASE_READ_BODY
        finally:
            await connection.aclose()


class TestAbortStream(UnitCase):
    """本地中止单条流。"""

    async def test_abort_in_flight_stream_sends_rst(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)

            assert connection.abort_stream(stream.stream_id) is True

            assert connection.open_streams == 0
            assert peer.resets[0][0] == stream.stream_id
            assert peer.resets[0][1] == int(h2.errors.ErrorCodes.CANCEL)
        finally:
            await connection.aclose()

    async def test_abort_unknown_stream_returns_false(self) -> None:
        connection, _, _ = await _open()

        try:
            # 流不在表里 = 已被读取任务收口；此时发 RST 属协议违规，只能返回 False。
            assert connection.abort_stream(99) is False
        finally:
            await connection.aclose()


class TestCapacity(UnitCase):
    """并发流上限：等容量、按对端设置调整。"""

    async def test_waits_until_capacity_frees(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            # 先等客户端处理完握手 SETTINGS（对端缺省会下发 100），再把上限压到 1，否则会被覆盖。
            await asyncio.wait_for(peer.settings_ack.wait(), timeout=1)
            connection._max_streams = 1
            first = await connection.send_request(_request(), on_open=lambda _stream: None)
            signal = _SignallingEvent()
            connection._capacity_event = signal  # type: ignore[assignment]

            second_task = asyncio.create_task(connection.send_request(_request(), on_open=lambda _stream: None))
            await asyncio.wait_for(signal.entered.wait(), timeout=1)

            assert connection.open_streams == 1
            assert connection.abort_stream(first.stream_id) is True
            second = await asyncio.wait_for(second_task, timeout=1)
            peer.respond(second.stream_id)
            assert (await asyncio.wait_for(second.wait_response(), timeout=1)).body == b"ok"
        finally:
            await connection.aclose()

    async def test_remote_settings_limits_streams(self) -> None:
        connection, peer, _ = await _open()

        try:
            peer.limit_streams(2)
            await asyncio.wait_for(peer.settings_ack.wait(), timeout=1)
            assert connection._max_streams == 2

            # 对端放到比缺省更大：本端仍不超过 100（不跟着对端放开爆炸式并发）。
            peer.limit_streams(500)
            await asyncio.wait_for(peer.settings_ack.wait(), timeout=1)
            assert connection._max_streams == 100

            peer.limit_streams(0)
            await asyncio.wait_for(peer.settings_ack.wait(), timeout=1)
            assert connection._max_streams == 1
        finally:
            await connection.aclose()

    async def test_settings_without_limit_keeps_default(self) -> None:
        connection, peer, _ = await _open()

        try:
            peer.change_other_settings()
            await asyncio.wait_for(peer.settings_ack.wait(), timeout=1)

            assert connection._max_streams == 100
        finally:
            await connection.aclose()


class TestRequestBody(UnitCase):
    """请求体：按窗口切片、取消中止、写失败映射。"""

    async def test_send_body_slices_by_window(self) -> None:
        connection, peer, _ = await _open()
        peer.ack_data = False
        signal = _SignallingEvent()
        connection._window_event = signal  # type: ignore[assignment]
        body = b"x" * (100 * 1024)

        try:
            opened: ConcurrentStableList[H2Stream] = ConcurrentStableList()
            task = asyncio.create_task(connection.send_request(_request(body=body), on_open=opened.append))
            # 首窗（64 KiB）发完就必须等 `WINDOW_UPDATE`，否则「1 MiB 参数」这类请求永远发不出去。
            await asyncio.wait_for(signal.entered.wait(), timeout=1)
            stream_id = opened[0].stream_id
            peer.grant_window(stream_id)

            stream = await asyncio.wait_for(task, timeout=2)
            assert (await asyncio.wait_for(stream.wait_response(), timeout=2)).body == b"ok"
            assert peer.bodies.get(stream_id, b"") == body
        finally:
            await connection.aclose()

    async def test_cancel_during_body_send_aborts_stream(self) -> None:
        connection, peer, _ = await _open()
        peer.ack_data = False
        signal = _SignallingEvent()
        connection._window_event = signal  # type: ignore[assignment]
        opened: ConcurrentStableList[H2Stream] = ConcurrentStableList()

        try:
            task = asyncio.create_task(
                connection.send_request(_request(body=b"y" * (200 * 1024)), on_open=opened.append)
            )
            await asyncio.wait_for(signal.entered.wait(), timeout=1)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            # 请求体没发完就被取消：流必须自己中止（`rst_sent` 由流记，绕过去会「RST 发了、流说没收口」）。
            assert opened[0].rst_sent is True
            assert opened[0].close_reason == CLOSE_CANCELLED
            assert connection.open_streams == 0
            assert peer.resets[0][0] == opened[0].stream_id
        finally:
            await connection.aclose()

    async def test_write_failure_maps_to_send_phase(self) -> None:
        connection, _, writer = await _open()
        # 写入次序：① 握手（preface + SETTINGS）② 请求头 ③ 请求体——只让请求体那次失败。
        writer.fail_on_write = 3

        try:
            with pytest.raises(RpcTransportClosedError) as caught:
                await connection.send_request(_request(body=b"payload"), on_open=lambda _stream: None)

            assert caught.value.phase == PHASE_SEND
            assert connection.open_streams == 0
        finally:
            await connection.aclose()


class TestConnectionFailure(UnitCase):
    """整条连接故障：EOF、坏帧、阶段标注。"""

    async def test_peer_close_fails_inflight_streams(self) -> None:
        connection, peer, writer = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)

            peer.close_socket()
            reader_task = connection._reader_task
            assert reader_task is not None
            await asyncio.wait_for(reader_task, timeout=1)

            assert connection.is_available is False
            assert writer.close_calls == 1
            assert connection.open_streams == 0
            with pytest.raises(RpcTransportClosedError) as caught:
                await asyncio.wait_for(stream.wait_response(), timeout=1)
            assert caught.value.phase == PHASE_AWAIT_HEADERS
        finally:
            await connection.aclose()

    async def test_invalid_frame_fails_connection(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)

            peer.reader.feed_data(_BAD_FRAME)
            reader_task = connection._reader_task
            assert reader_task is not None
            await asyncio.wait_for(reader_task, timeout=1)

            with pytest.raises(RpcTransportClosedError) as caught:
                await asyncio.wait_for(stream.wait_response(), timeout=1)
            assert caught.value.phase == PHASE_AWAIT_HEADERS
        finally:
            await connection.aclose()

    async def test_failure_after_headers_reports_read_body_phase(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            stream = await connection.send_request(_request(), on_open=lambda _stream: None)
            peer.respond_headers(stream.stream_id)
            assert await asyncio.wait_for(stream.wait_headers(), timeout=1) == 200

            peer.reader.feed_data(_BAD_FRAME)
            reader_task = connection._reader_task
            assert reader_task is not None
            await asyncio.wait_for(reader_task, timeout=1)

            with pytest.raises(RpcTransportClosedError) as caught:
                await asyncio.wait_for(stream.wait_response(), timeout=1)
            assert caught.value.phase == PHASE_READ_BODY
        finally:
            await connection.aclose()


class TestGoaway(UnitCase):
    """`GOAWAY`：按 `last_stream_id` 决定哪些流还允许跑完。"""

    async def test_goaway_rejects_streams_above_last(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            first = await connection.send_request(_request(), on_open=lambda _stream: None)
            second = await connection.send_request(_request(), on_open=lambda _stream: None)
            assert connection.open_streams == 2

            peer.goaway(0)

            # 两条流都 > last_stream_id：对端明确没受理，必须立刻失败而不是挂着等。
            for stream in (first, second):
                with pytest.raises(RpcTransportClosedError):
                    await asyncio.wait_for(stream.wait_response(), timeout=1)

            assert connection.is_available is False
            assert connection.open_streams == 0
        finally:
            await connection.aclose()

    async def test_goaway_keeps_streams_within_last(self) -> None:
        connection, peer, _ = await _open()
        peer.auto_respond = False

        try:
            kept = await connection.send_request(_request(), on_open=lambda _stream: None)
            dropped = await connection.send_request(_request(), on_open=lambda _stream: None)

            peer.goaway(kept.stream_id)
            # 上面那条流（号更大）失败即证明 GOAWAY 已被处理，此时再看被受理的那条。
            with pytest.raises(RpcTransportClosedError):
                await asyncio.wait_for(dropped.wait_response(), timeout=1)

            # 本流号 ≤ last_stream_id：对端承诺受理过，允许跑完，不能提前判失败。
            # （此时连接已被对端判定关闭，不能再发 RST，只能由收尾的 `aclose()` 统一唤醒。）
            assert connection.open_streams == 1
            assert kept.close_reason is None
            assert connection.is_available is False
        finally:
            await connection.aclose()


class TestClose(UnitCase):
    """关闭：唤醒在途流、关 socket、幂等。"""

    async def test_aclose_fails_inflight_stream_and_closes_writer(self) -> None:
        connection, peer, writer = await _open()
        peer.auto_respond = False
        stream = await connection.send_request(_request(), on_open=lambda _stream: None)

        await connection.aclose()

        assert connection.is_available is False
        assert connection.open_streams == 0
        assert writer.close_calls == 1
        assert writer.wait_closed_calls == 1
        assert stream.close_reason == CLOSE_CONNECTION_ERROR
        with pytest.raises(RpcTransportClosedError):
            await stream.wait_response()

        await connection.aclose()
        assert writer.close_calls == 1

    async def test_aclose_without_start(self) -> None:
        peer = _Peer()
        writer = _Writer(peer)
        connection = H2ClientConnection(
            origin="http://peer",
            authority="peer:80",
            scheme="http",
            reader=peer.reader,
            writer=writer,
        )

        await connection.aclose()

        # 没握过手就没有读取任务可取消，但 socket 仍要关。
        assert writer.close_calls == 1
        assert connection.is_available is False

    async def test_aclose_suppresses_writer_os_error(self) -> None:
        connection, _, writer = await _open()
        writer.fail_wait_closed = True

        await connection.aclose()

        assert writer.close_calls == 1
        assert writer.wait_closed_calls == 1

    async def test_send_after_close_raises(self) -> None:
        connection, _, _ = await _open()
        await connection.aclose()

        with pytest.raises(RpcTransportClosedError) as caught:
            await connection.send_request(_request(), on_open=lambda _stream: None)

        assert caught.value.phase == PHASE_CONNECT
