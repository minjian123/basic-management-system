"""客户端流式消费（Kiwi 2671）：惰性打开、增量切帧、结束三态、取消与租约。

为什么这层要测：流式是「一半的字节 + 一半的帧」两套状态拼起来的，拼错的表现都像「服务端没推完」：

① 构造即发请求 → 调用方拿到句柄却没消费，服务端白跑一条流（04-2 的病根）；
② 切帧缓冲放在 `__anext__` 局部 → 一帧横跨两次读时尾部半帧被丢，末帧永远缺一段；
③ 末帧不先入队就置「结束」→ `async for` 少拿最后一帧；
④ 错误帧立刻抛 → 已产出的结果被吞掉（调用方看到错误，却没看到前几帧的数据）；
⑤ 取消 / 空闲超时不发 `RST_STREAM` → 服务端一直推到预算耗尽；
⑥ 打开失败不还租约 → 在途计数泄漏，实例被自己的计数永久摘除。

实现取向：传输层与选择器都用脚本替身（按块吐字节 / 发租约），空闲超时把模块常量压到 0
（`asyncio.timeout(0)` 在第一次 `await` 就到期），取消靠事件对齐「读已挂住」——都不需要 sleep。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.msgclient import stream as stream_module
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.frame import FrameFlags, FrameType, encode_frame
from bms_core.msgclient.instances import InstanceLease, InstanceOutcome, InstanceUnavailable
from bms_core.msgclient.rpc import InstanceUnavailableError, RpcCallError, RpcCallTimeoutError
from bms_core.msgclient.stream import RpcStream
from bms_core.msgclient.transport import (
    RpcHttpRequest,
    RpcTransportClosedError,
    RpcTransportProtocolError,
    RpcTransportTimeoutError,
    TransportStats,
    TransportStream,
)
from bms_core.msgclient.transport.stream import CLOSE_CANCELLED, CLOSE_ERROR, CLOSE_TIMEOUT
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2671)

_REQUEST_ID = "req-1"


def _frame(
    seq: int,
    *,
    payload: bytes = b"x",
    flags: FrameFlags = FrameFlags.RESPONSE,
    request_id: str = _REQUEST_ID,
    frame_type: int = int(FrameType.RPC),
    headers: ConcurrentStableDict[str, Any] | None = None,
) -> bytes:
    """造一帧流式响应（默认带 response 位、request_id 与 seq）。"""
    header: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    header.set("request_id", request_id)
    header.set("seq", seq)
    if headers is not None:
        header.set("headers", dict(headers.items()))
    return encode_frame(frame_type=frame_type, flags=flags, header=header, payload=payload)


def _end(seq: int, *, payload: bytes = b"last", headers: ConcurrentStableDict[str, Any] | None = None) -> bytes:
    """造末帧（`END_OF_STREAM`）。"""
    return _frame(seq, payload=payload, flags=FrameFlags.RESPONSE | FrameFlags.END_OF_STREAM, headers=headers)


def _corrupted() -> bytes:
    """造一段「magic 不符」的完整帧头（`decode_frames` 立刻拒绝，而不是当成不完整尾包等下一块）。"""
    frame = bytearray(_frame(0))
    frame[0:4] = b"BAD!"
    return bytes(frame)


def _error(seq: int, *, code: int = 350001, message: str = "坏了") -> bytes:
    """造流内错误帧（终止帧）。"""
    return encode_frame(
        frame_type=int(FrameType.ERROR),
        flags=0,
        header={
            "request_id": _REQUEST_ID,
            "seq": seq,
            "code": code,
            "message": message,
            "layer": "business",
            "category": "param_error",
            "retryable": False,
        },
    )


class _TransportStream:
    """传输流替身：按脚本逐块返回，脚本用尽即挂住（供超时 / 取消用例使用）。"""

    def __init__(self, *chunks: bytes | None) -> None:
        self.stream_id = 11
        self.chunks: ConcurrentStableList[bytes | None] = ConcurrentStableList(chunks)
        self.aborts: ConcurrentStableList[str | None] = ConcurrentStableList()
        self.rst_sent = False
        self.entered = asyncio.Event()
        self._block = asyncio.Event()

    async def read(self) -> bytes | None:
        if self.chunks:
            return self.chunks.pop(0)
        self.entered.set()
        await self._block.wait()
        raise AssertionError("替身不该被放行")

    def abort(self, reason: str | None = None) -> bool:
        self.aborts.append(reason)
        self.rst_sent = True
        return True


class _Opener:
    """打开动作替身：进入时返回流，或按脚本抛出传输层异常。"""

    def __init__(self, outcome: TransportStream | BaseException) -> None:
        self._outcome = outcome
        self.exited = False

    async def __aenter__(self) -> TransportStream:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    async def __aexit__(self, *_: object) -> None:
        self.exited = True


class _Transport:
    """传输替身：只实现流式出口（一元的 `send` 在本模块不该被调用）。"""

    def __init__(self, outcome: TransportStream | BaseException) -> None:
        self._outcome = outcome
        self.opened: ConcurrentStableList[RpcHttpRequest] = ConcurrentStableList()
        self.opener: _Opener | None = None

    def open_stream(self, request: RpcHttpRequest) -> _Opener:
        self.opened.append(request)
        self.opener = _Opener(self._outcome)
        return self.opener

    async def send(self, request: RpcHttpRequest) -> Any:
        raise AssertionError("流式句柄不该走一元出口")

    async def aclose(self) -> None:
        return None

    def stats(self) -> TransportStats:
        return TransportStats(connections=0, open_streams=0)


class _Selector:
    """选择器替身：发一个租约，并记录反馈（打开阶段的健康与在途释放）。"""

    def __init__(self, origin: str = "http://a") -> None:
        self.origin = origin
        self.acquires: ConcurrentStableList[str] = ConcurrentStableList()
        self.releases: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.reports: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.unavailable: InstanceUnavailable | None = None

    def acquire(self, service: str, *, exclude: Iterable[str] = (), preferred: str | None = None) -> InstanceLease:
        del exclude, preferred
        self.acquires.append(service)
        if self.unavailable is not None:
            raise self.unavailable
        return InstanceLease(pool_key="pool", origin=self.origin, revision=0)

    def release(self, lease: InstanceLease, outcome: InstanceOutcome | None = None) -> None:
        self.releases.append((lease.origin, outcome))

    def report(self, lease: InstanceLease, outcome: InstanceOutcome) -> None:
        self.reports.append((lease.origin, outcome))


def _request(origin: str) -> RpcHttpRequest:
    """按实例基址组装一个流式请求。"""
    return RpcHttpRequest(
        origin=origin,
        target="/rpc/demo/ticker/stream",
        headers=(),
        body=b"",
        timeout_ms=1000,
    )


def _handle(
    outcome: TransportStream | BaseException,
    *,
    selector: _Selector | None = None,
) -> tuple[RpcStream, _Transport, _Selector]:
    """造一个句柄与它的替身（构造不发请求）。"""
    resolved = selector if selector is not None else _Selector()
    transport = _Transport(outcome)
    handle = RpcStream(
        transport=transport,  # type: ignore[arg-type]
        selector=resolved,  # type: ignore[arg-type]
        request_factory=_request,
        request_id=_REQUEST_ID,
        service="demo",
        method="ticker",
        budget_ms=1500,
    )
    return handle, transport, resolved


class TestOpen(UnitCase):
    """惰性打开：构造不发请求，进入 / 首帧才发；失败映射与租约反馈。"""

    async def test_construction_does_not_open(self) -> None:
        handle, transport, selector = _handle(_TransportStream(_end(0)))

        assert transport.opened == []
        assert selector.acquires == []
        assert handle._budget_ms == 1500

    async def test_enter_opens_and_reports_success(self) -> None:
        handle, transport, selector = _handle(_TransportStream(_end(0)))

        async with handle as entered:
            assert entered is handle
            assert transport.opened[0].target == "/rpc/demo/ticker/stream"

        assert selector.reports == [("http://a", InstanceOutcome.SUCCESS)]

    async def test_open_is_idempotent(self) -> None:
        stream = _TransportStream(_frame(0), _end(1))
        handle, transport, selector = _handle(stream)

        await handle._open()
        await handle._open()

        # 选实例与建流各只发生一次：重复打开不能重复发请求。
        assert len(transport.opened) == 1
        assert len(selector.acquires) == 1

    async def test_open_after_close_raises(self) -> None:
        handle, _, _ = _handle(_TransportStream(_end(0)))
        await handle.aclose()

        with pytest.raises(RpcCallError) as caught:
            await handle._open()

        assert caught.value.layer == "transport"

    async def test_no_instance_maps_to_public_error(self) -> None:
        selector = _Selector()
        selector.unavailable = InstanceUnavailable("空了", pool_key="msg", reason="all_evicted")
        handle, _, _ = _handle(_TransportStream(_end(0)), selector=selector)

        with pytest.raises(InstanceUnavailableError) as caught:
            await handle._open()

        assert caught.value.reason == "all_evicted"
        assert caught.value.pool_key == "msg"

    async def test_open_timeout_maps_and_releases_failure(self) -> None:
        handle, _, selector = _handle(RpcTransportTimeoutError("超了"))

        with pytest.raises(RpcCallTimeoutError) as caught:
            await handle._open()

        assert caught.value.budget_ms == 1500
        assert "demo.ticker" in str(caught.value.message)
        assert selector.releases == [("http://a", InstanceOutcome.FAILURE)]

    async def test_open_protocol_error_maps_and_releases_neutral(self) -> None:
        handle, _, selector = _handle(RpcTransportProtocolError("帧坏了"))

        with pytest.raises(RpcCallError) as caught:
            await handle._open()

        assert caught.value.layer == "protocol"
        assert selector.releases == [("http://a", InstanceOutcome.NEUTRAL)]

    async def test_open_transport_error_maps_and_releases_failure(self) -> None:
        handle, _, selector = _handle(RpcTransportClosedError("断了", phase="connect"))

        with pytest.raises(RpcCallError) as caught:
            await handle._open()

        assert caught.value.layer == "transport"
        assert selector.releases == [("http://a", InstanceOutcome.FAILURE)]

    async def test_open_cancelled_releases_lease(self) -> None:
        handle, _, selector = _handle(asyncio.CancelledError())

        with pytest.raises(asyncio.CancelledError):
            await handle._open()

        # 打开期间被取消：租约必须归还，否则在途计数泄漏。
        assert selector.releases == [("http://a", InstanceOutcome.FAILURE)]


class TestIteration(UnitCase):
    """逐帧产出：增量切帧、末帧先给再停、错误帧延后抛。"""

    async def test_yields_frames_in_order(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0, payload=b"a") + _frame(1, payload=b"b"), _end(2)))

        replies = [reply async for reply in handle]

        assert [reply.payload for reply in replies] == [b"a", b"b", b"last"]

    async def test_frame_spanning_two_chunks(self) -> None:
        frame = _end(0, payload=b"split")
        handle, _, _ = _handle(_TransportStream(frame[:3], frame[3:]))

        async with handle:
            reply = await handle.__anext__()

        assert reply.payload == b"split"

    async def test_multiple_frames_in_one_chunk(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0) + _frame(1) + _end(2)))

        async with handle:
            first = await handle.__anext__()
            second = await handle.__anext__()
            third = await handle.__anext__()

            assert (first.payload, second.payload, third.payload) == (b"x", b"x", b"last")
            with pytest.raises(StopAsyncIteration):
                await handle.__anext__()

    async def test_end_frame_is_delivered_before_stop(self) -> None:
        handle, _, _ = _handle(_TransportStream(_end(0, payload=b"only")))

        async with handle:
            assert (await handle.__anext__()).payload == b"only"
            assert handle._ended is True
            with pytest.raises(StopAsyncIteration):
                await handle.__anext__()

    async def test_result_headers_are_parsed(self) -> None:
        handle, _, _ = _handle(_TransportStream(_end(0, headers=ConcurrentStableDict({"k": "v"}))))

        async with handle:
            reply = await handle.__anext__()

        assert reply.headers == {"k": "v"}

    async def test_pending_results_are_delivered_before_error(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0, payload=b"data") + _error(1)))

        async with handle:
            assert (await handle.__anext__()).payload == b"data"
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert caught.value.code == 350001
        # 错误帧是终止帧：已产出的结果先交付，错误等它们吐完再抛。
        assert handle._failed is True

    async def test_error_frame_with_deadline_maps_to_timeout(self) -> None:
        handle, _, _ = _handle(_TransportStream(_error(0, code=350004, message="预算耗尽")))

        async with handle:
            with pytest.raises(RpcCallTimeoutError) as caught:
                await handle.__anext__()

        assert caught.value.budget_ms == 1500

    async def test_wrong_frame_type_is_protocol_error(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0, frame_type=int(FrameType.PUBLISH))))

        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert caught.value.layer == "protocol"
        assert "帧类型不符" in str(caught.value.message)

    async def test_missing_response_flag_is_protocol_error(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0, flags=FrameFlags(0))))

        async with handle:
            with pytest.raises(RpcCallError):
                await handle.__anext__()

    async def test_request_id_mismatch_is_protocol_error(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(0, request_id="other")))

        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert "request_id 不符" in str(caught.value.message)

    async def test_seq_mismatch_is_protocol_error(self) -> None:
        handle, _, _ = _handle(_TransportStream(_frame(3)))

        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert "seq 不符" in str(caught.value.message)

    async def test_non_integer_seq_is_protocol_error(self) -> None:
        body = encode_frame(
            frame_type=int(FrameType.RPC),
            flags=FrameFlags.RESPONSE,
            header={"request_id": _REQUEST_ID, "seq": "0"},
            payload=b"x",
        )
        handle, _, _ = _handle(_TransportStream(body))

        async with handle:
            with pytest.raises(RpcCallError):
                await handle.__anext__()

    async def test_eof_without_end_frame_is_protocol_error(self) -> None:
        stream = _TransportStream(_frame(0), None)
        handle, _, _ = _handle(stream)

        async with handle:
            assert (await handle.__anext__()).payload == b"x"
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        # 提前 EOF 是「断流」，不能当成「正常跑完」。
        assert "异常中断" in str(caught.value.message)
        assert stream.aborts == [CLOSE_ERROR]

    async def test_undecodable_bytes_is_protocol_error(self) -> None:
        stream = _TransportStream(_corrupted())
        handle, _, _ = _handle(stream)

        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert "帧不可解析" in str(caught.value.message)
        assert stream.aborts == [CLOSE_ERROR]


class TestReadGuards(UnitCase):
    """读取兜底：空闲超时、取消、传输层错误都先中止再映射。"""

    async def test_idle_timeout_aborts_and_raises(self) -> None:
        stream = _TransportStream(_frame(0))
        handle, _, _ = _handle(stream)
        self.monkeypatch.setattr(stream_module, "RPC_STREAM_CLIENT_IDLE_MS", 0)

        async with handle:
            assert (await handle.__anext__()).payload == b"x"
            with pytest.raises(RpcCallTimeoutError) as caught:
                await handle.__anext__()

        assert caught.value.budget_ms == 1500
        assert stream.aborts == [CLOSE_TIMEOUT]

    async def test_cancellation_aborts_and_propagates(self) -> None:
        stream = _TransportStream(_frame(0))
        handle, _, _ = _handle(stream)

        async with handle:
            assert (await handle.__anext__()).payload == b"x"
            task = asyncio.create_task(handle.__anext__())
            await asyncio.wait_for(stream.entered.wait(), timeout=1)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        assert stream.aborts == [CLOSE_CANCELLED]

    async def test_transport_protocol_error_maps(self) -> None:
        stream = _TransportStream()
        handle, _, _ = _handle(stream)

        async def _raise_protocol() -> bytes | None:
            raise RpcTransportProtocolError("连接级协议错")

        stream.read = _raise_protocol  # type: ignore[method-assign]
        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert caught.value.layer == "protocol"
        assert stream.aborts == [CLOSE_ERROR]

    async def test_transport_error_maps(self) -> None:
        stream = _TransportStream()
        handle, _, _ = _handle(stream)

        async def _raise_closed() -> bytes | None:
            raise RpcTransportClosedError("对端 reset", phase="reset")

        stream.read = _raise_closed  # type: ignore[method-assign]
        async with handle:
            with pytest.raises(RpcCallError) as caught:
                await handle.__anext__()

        assert caught.value.layer == "transport"
        assert caught.value.category is ErrorCategory.SERVER_BUG
        assert stream.aborts == [CLOSE_ERROR]


class TestClose(UnitCase):
    """收尾：中止在途流、释放租约、幂等；已结束 / 未打开不发帧。"""

    async def test_aclose_aborts_inflight_and_releases(self) -> None:
        stream = _TransportStream(_frame(0))
        handle, transport, selector = _handle(stream)
        await handle._open()

        await handle.aclose()

        assert stream.aborts == [CLOSE_CANCELLED]
        assert transport.opener is not None
        assert transport.opener.exited is True
        assert selector.releases == [("http://a", None)]

    async def test_aclose_is_idempotent(self) -> None:
        stream = _TransportStream(_frame(0))
        handle, _, selector = _handle(stream)
        await handle._open()

        await handle.aclose()
        await handle.aclose()

        assert stream.aborts == [CLOSE_CANCELLED]
        assert len(selector.releases) == 1

    async def test_aclose_before_open_does_nothing(self) -> None:
        handle, transport, selector = _handle(_TransportStream(_end(0)))

        await handle.aclose()

        # 惰性句柄从未打开：没有流可中止、没有连接要还，只有「已关闭」这个事实。
        assert transport.opened == []
        assert selector.releases == []
        assert handle._closed is True

    async def test_aclose_after_end_does_not_abort(self) -> None:
        stream = _TransportStream(_end(0))
        handle, _, selector = _handle(stream)

        async with handle:
            assert (await handle.__anext__()).payload == b"last"

        # 末帧已收口：不再发 RST（对已关闭的流发 RST 属协议违规），租约在收口时已释放。
        assert stream.aborts == []
        assert selector.releases == [("http://a", None)]

    async def test_aclose_after_failure_does_not_abort_twice(self) -> None:
        stream = _TransportStream(_corrupted())
        handle, _, _ = _handle(stream)

        async with handle:
            with pytest.raises(RpcCallError):
                await handle.__anext__()

        assert stream.aborts == [CLOSE_ERROR]

    def test_aiter_returns_self(self) -> None:
        handle, _, _ = _handle(_TransportStream(_end(0)))

        assert handle.__aiter__() is handle
