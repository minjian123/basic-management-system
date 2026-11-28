"""单条流状态（Kiwi 2667）：收口原因、逐块读、单次响应、中止幂等。

为什么这层要测：它是「一元与流式共用的一套事实」，两套状态漂移的表现极难排查：
① 先判收口再看队列 → `END_STREAM` 前到达的最后一块被丢，末帧永远缺一段；
② 对已收口的流再发 `RST_STREAM` → 协议违规，对端可能直接 `GOAWAY`（一条流的事故放大到整条连接）；
③ 对端 reset / 连接故障不以错误收口 → 句柄层把「故障」当成「对方没写收尾帧」；
④ 取消与超时用同一个 reason → 服务端分不清「人不等了」和「等超了」。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.msgclient.transport.base import (
    PHASE_AWAIT_HEADERS,
    PHASE_CONNECT,
    PHASE_READ_BODY,
    PHASE_RESET,
    RpcTransportClosedError,
    RpcTransportProtocolError,
)
from bms_core.msgclient.transport.stream import (
    CLOSE_CANCELLED,
    CLOSE_CONNECTION_ERROR,
    CLOSE_DONE,
    CLOSE_ERROR,
    CLOSE_PEER_RESET,
    CLOSE_TIMEOUT,
    H2Stream,
    abort_reason_of,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2667)


class _Connection:
    """连接替身：记录中止请求并按开关返回「是否真的发了 RST」。"""

    def __init__(self, sent: bool = True) -> None:
        self.sent = sent
        self.aborted: ConcurrentStableList[int] = ConcurrentStableList()

    def abort_stream(self, stream_id: int) -> bool:
        self.aborted.append(stream_id)
        return self.sent


class _SignallingEvent:
    """把「有人开始等待」暴露给用例（避免用 sleep 猜时序）。"""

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


def _stream(*, sent: bool = True) -> tuple[H2Stream, _Connection]:
    """造一条流与它的连接替身。"""
    connection = _Connection(sent=sent)
    return H2Stream(connection, 1), connection


class TestAbortReason(UnitCase):
    """异常 → 中止原因（取消优先于超时）。"""

    def test_cancelled(self) -> None:
        assert abort_reason_of(asyncio.CancelledError()) == CLOSE_CANCELLED

    def test_timeout(self) -> None:
        assert abort_reason_of(TimeoutError()) == CLOSE_TIMEOUT

    def test_other(self) -> None:
        assert abort_reason_of(RuntimeError("x")) == CLOSE_ERROR


class TestCloseFacts(UnitCase):
    """收口事实：正常结束 / 对端 reset / 连接故障。"""

    def test_initial_state(self) -> None:
        stream, _ = _stream()

        assert stream.close_reason is None
        assert stream.rst_sent is False

    def test_done(self) -> None:
        stream, _ = _stream()

        stream.on_end()

        assert stream.close_reason == CLOSE_DONE
        assert stream.rst_sent is False

    def test_peer_reset_before_headers(self) -> None:
        stream, _ = _stream()

        stream.on_reset(8)

        assert stream.close_reason == CLOSE_PEER_RESET
        assert stream._error is not None
        assert stream._error.phase == PHASE_AWAIT_HEADERS

    def test_peer_reset_after_headers(self) -> None:
        stream, _ = _stream()
        stream.on_headers(200, ())

        stream.on_reset(8)

        assert stream._error is not None
        assert stream._error.phase == PHASE_READ_BODY

    def test_connection_error_rewraps_closed_error_with_phase(self) -> None:
        stream, _ = _stream()
        stream.on_headers(200, ())

        stream.on_connection_error(RpcTransportClosedError("断了", phase=PHASE_CONNECT))

        assert stream.close_reason == CLOSE_CONNECTION_ERROR
        assert stream._error is not None
        assert isinstance(stream._error, RpcTransportClosedError)
        assert stream._error.phase == PHASE_READ_BODY

    def test_connection_error_keeps_other_error_types(self) -> None:
        stream, _ = _stream()
        error = RpcTransportProtocolError("协议错")

        stream.on_connection_error(error)

        assert stream._error is error
        assert stream.close_reason == CLOSE_CONNECTION_ERROR


class TestWaitResponse(UnitCase):
    """一元路径：等到收口后返回整段响应。"""

    async def test_returns_joined_body(self) -> None:
        stream, _ = _stream()
        stream.on_headers(200, (("a", "b"),))
        stream.on_data(b"he")
        stream.on_data(b"llo")
        stream.on_end()

        response = await stream.wait_response()

        assert response.status == 200
        assert response.body == b"hello"
        assert response.headers == (("a", "b"),)
        assert response.stream_id == 1

    async def test_raises_closed_error(self) -> None:
        stream, _ = _stream()
        stream.on_reset(8)

        with pytest.raises(RpcTransportClosedError):
            await stream.wait_response()

    async def test_waits_for_close(self) -> None:
        stream, _ = _stream()
        event = _SignallingEvent()
        stream._event = event  # type: ignore[assignment]
        stream.on_headers(200, ())

        task = asyncio.create_task(stream.wait_response())
        await asyncio.wait_for(event.entered.wait(), timeout=1)
        stream.on_data(b"late")
        stream.on_end()

        response = await asyncio.wait_for(task, timeout=1)
        assert response.body == b"late"


class TestWaitHeaders(UnitCase):
    """打开阶段：只等头。"""

    async def test_returns_status_immediately(self) -> None:
        stream, _ = _stream()
        stream.on_headers(201, ())

        assert await stream.wait_headers() == 201

    async def test_waits_until_headers_arrive(self) -> None:
        stream, _ = _stream()
        event = _SignallingEvent()
        stream._event = event  # type: ignore[assignment]

        task = asyncio.create_task(stream.wait_headers())
        await asyncio.wait_for(event.entered.wait(), timeout=1)
        stream.on_headers(200, ())

        assert await asyncio.wait_for(task, timeout=1) == 200

    async def test_raises_when_closed_before_headers(self) -> None:
        stream, _ = _stream()
        stream.on_reset(8)

        with pytest.raises(RpcTransportClosedError):
            await stream.wait_headers()

    async def test_returns_zero_when_ended_without_headers(self) -> None:
        stream, _ = _stream()
        stream.on_end()

        assert await stream.wait_headers() == 0


class TestReadChunk(UnitCase):
    """流式路径：先交队列再判收口。"""

    async def test_delivers_chunks_then_none(self) -> None:
        stream, _ = _stream()
        stream.on_data(b"a")
        stream.on_data(b"b")
        stream.on_end()

        assert await stream.read_chunk() == b"a"
        assert await stream.read_chunk() == b"b"
        assert await stream.read_chunk() is None

    async def test_empty_data_is_ignored(self) -> None:
        stream, _ = _stream()
        stream.on_data(b"")
        stream.on_end()

        assert await stream.read_chunk() is None

    async def test_raises_on_error_close(self) -> None:
        stream, _ = _stream()
        stream.on_reset(8)

        with pytest.raises(RpcTransportClosedError):
            await stream.read_chunk()

    async def test_waits_for_next_chunk(self) -> None:
        stream, _ = _stream()
        event = _SignallingEvent()
        stream._chunk_event = event  # type: ignore[assignment]

        task = asyncio.create_task(stream.read_chunk())
        await asyncio.wait_for(event.entered.wait(), timeout=1)
        stream.on_data(b"chunk")

        assert await asyncio.wait_for(task, timeout=1) == b"chunk"


class TestAbort(UnitCase):
    """本地中止：发 RST、置原因、幂等、唤醒读者。"""

    async def test_abort_sends_rst(self) -> None:
        stream, connection = _stream()

        assert stream.abort(CLOSE_CANCELLED) is True
        assert connection.aborted == [1]
        assert stream.rst_sent is True
        assert stream.close_reason == CLOSE_CANCELLED

    async def test_abort_makes_stream_unreadable(self) -> None:
        stream, _ = _stream()
        stream.abort(CLOSE_TIMEOUT)

        with pytest.raises(RpcTransportClosedError) as caught:
            await stream.read_chunk()

        assert caught.value.phase == PHASE_RESET

    async def test_second_abort_does_not_rewrite_reason(self) -> None:
        stream, connection = _stream()
        stream.abort(CLOSE_CANCELLED)
        connection.sent = False

        assert stream.abort(CLOSE_TIMEOUT) is False
        assert stream.close_reason == CLOSE_CANCELLED
        assert stream.rst_sent is True

    async def test_abort_without_reason_keeps_reason_none(self) -> None:
        stream, _ = _stream()

        assert stream.abort() is True
        assert stream.close_reason is None
        assert stream.rst_sent is True

    async def test_abort_wakes_blocked_reader(self) -> None:
        stream, _ = _stream()
        event = _SignallingEvent()
        stream._chunk_event = event  # type: ignore[assignment]

        task = asyncio.create_task(stream.read_chunk())
        await asyncio.wait_for(event.entered.wait(), timeout=1)
        stream.abort(CLOSE_CANCELLED)

        with pytest.raises(RpcTransportClosedError):
            await asyncio.wait_for(task, timeout=1)


class TestConstants(UnitCase):
    """收口原因常量（与日志 reason 同源）。"""

    def test_values(self) -> None:
        assert CLOSE_DONE == "done"
        assert CLOSE_PEER_RESET == "peer_reset"
        assert CLOSE_CONNECTION_ERROR == "connection_error"
        assert CLOSE_CANCELLED == "cancelled"
        assert CLOSE_TIMEOUT == "timeout"
        assert CLOSE_ERROR == "error"
