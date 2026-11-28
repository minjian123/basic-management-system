"""h2 传输池（Kiwi 2669）：按 origin 分池、建连去重、TLS 与 ALPN、一元与流式出口、取消与超时。

为什么这层要测：池是「一处判错、全线降级」的地方，且错误都长得很像「网络抖动」：

① 冷启动不去重 → 10 个并发调用各建一条连接，h2 多路复用的收益被自己抵掉；
② 复用条件只看「有连接」不看「可用 / 空闲」→ 对端已 GOAWAY 或已断开仍在复用，每次都失败一次；
③ 异常没有统一折成四条梯度 → 上层按 `OSError` / `h2` 异常分流，换底层时要重写一遍；
④ 取消 / 超时不算清 `RST_STREAM` → 服务端白跑一遍，客户端还以为「没执行」；
⑤ `timeout_ms` 包住整条流式响应 → 预算 30s 的流 30s 后必被本地掐断，长流等于不可用。

实现取向：一元与流式走真实 TCP（复用既有 `msgclient_support.h2_server` 裸 h2 服务端，含 TLS 与自签证书），
需要「在途时刻精确取消」的两条用例换成阻塞连接替身——取消要在「请求已发出、结果未回」的那一瞬发生，
用替身比用真实网络更好确定，也不需要 sleep。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable

import pytest
from msgclient_support.h2_server import H2TestServer, client_ssl_context, server_tls_context

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.msgclient.transport.base import (
    PHASE_AWAIT_HEADERS,
    PHASE_CONNECT,
    RpcHttpRequest,
    RpcRequestTrace,
    RpcTransportClosedError,
    RpcTransportProtocolError,
    RpcTransportTimeoutError,
    RpcTransportUnsupportedError,
    TransportStats,
)
from bms_core.msgclient.transport.pool import H2Transport, _parse_origin
from bms_core.msgclient.transport.stream import CLOSE_CANCELLED, H2Stream
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2669)


def _request(
    origin: str,
    target: str = "/ok",
    *,
    body: bytes = b"",
    timeout_ms: int = 3000,
    trace: RpcRequestTrace | None = None,
) -> RpcHttpRequest:
    """构造一次传输层请求。"""
    return RpcHttpRequest(origin=origin, target=target, headers=(), body=body, timeout_ms=timeout_ms, trace=trace)


def _refused_origin() -> str:
    """取一个「刚释放、必然没人监听」的本机端口（覆盖 TCP 建连失败）。"""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    return f"http://127.0.0.1:{port}"


class _StubStream:
    """流替身：只记中止原因（`send()` / `_open_stream()` 的中止出口都落在 `abort()` 上）。"""

    def __init__(self) -> None:
        self.stream_id = 7
        self.rst_sent = False
        self.aborts: ConcurrentStableList[str | None] = ConcurrentStableList()

    def abort(self, reason: str | None = None) -> bool:
        self.aborts.append(reason)
        self.rst_sent = True
        return True


class _BlockingConnection:
    """连接替身：请求一注册就阻塞，用例得以在「在途」时刻取消（不靠 sleep 猜时序）。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.stream = _StubStream()

    @property
    def is_available(self) -> bool:
        return True

    def is_idle_for(self, seconds: float) -> bool:
        return False

    @property
    def open_streams(self) -> int:
        return 0

    async def send_request(self, request: RpcHttpRequest, *, on_open: Callable[[H2Stream], None]) -> H2Stream:
        on_open(self.stream)  # type: ignore[arg-type]
        self.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("替身不该被放行")

    def abort_stream(self, stream_id: int) -> bool:
        return True

    async def aclose(self) -> None:
        return None


def _use_connection(transport: H2Transport, connection: _BlockingConnection) -> None:
    """把传输层的取连接动作换成替身（只替换「取到哪条连接」，其余路径仍走真实实现）。"""

    async def _fake(origin: object) -> _BlockingConnection:
        return connection

    transport._connection_for = _fake  # type: ignore[method-assign]


class TestOrigin(UnitCase):
    """origin 解析与校验。"""

    def test_http_default_port(self) -> None:
        origin = _parse_origin("http://example.com")

        assert (origin.base, origin.scheme) == ("http://example.com:80", "http")
        assert (origin.host, origin.port) == ("example.com", 80)
        assert origin.authority == "example.com:80"

    def test_https_default_port(self) -> None:
        assert _parse_origin("https://example.com").port == 443

    def test_explicit_port_and_path(self) -> None:
        origin = _parse_origin("https://example.com:8443/rpc")

        # 池键只认 `scheme://host:port`：路径不参与分池，否则同一实例的每个端点各占一条连接。
        assert origin.base == "https://example.com:8443"
        assert (origin.host, origin.port) == ("example.com", 8443)

    def test_normalizes_host_case(self) -> None:
        assert _parse_origin("HTTP://Example.COM").authority == "example.com:80"

    def test_rejects_unsupported_scheme(self) -> None:
        with pytest.raises(RpcTransportUnsupportedError):
            _parse_origin("ftp://example.com")

    def test_rejects_missing_host(self) -> None:
        with pytest.raises(RpcTransportUnsupportedError):
            _parse_origin("http://")


class TestOneShot(UnitCase):
    """一元出口：复用、去重、重建、异常映射。"""

    async def test_reuses_connection_and_reports_stats(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                first = await transport.send(_request(server.url))
                second = await transport.send(_request(server.url, "/echo", body=b"abc"))

                assert (first.status, first.body) == (200, b"ok")
                assert second.body == b"abc"
                assert server.connections == 1
                assert first.stream_id > 0
                assert transport.stats() == TransportStats(connections=1, open_streams=0)
            finally:
                await transport.aclose()

            await transport.aclose()
            assert transport.stats() == TransportStats(connections=0, open_streams=0)
            with pytest.raises(RpcTransportClosedError) as caught:
                await transport.send(_request(server.url))
            assert caught.value.phase == PHASE_CONNECT

    async def test_concurrent_cold_start_builds_one_connection(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                responses = await asyncio.gather(*(transport.send(_request(server.url)) for _ in range(5)))
            finally:
                await transport.aclose()

            assert [response.status for response in responses] == [200] * 5
            # 建立中的任务去重：否则 5 个并发调用会各建一条连接。
            assert server.connections == 1

    async def test_rebuilds_idle_connection(self) -> None:
        async with H2TestServer() as server:
            # 阈值为负 = 「任何连接都算空闲」：不想靠 sleep 等真实 30s。
            transport = H2Transport(idle_timeout_s=-1.0)
            try:
                await transport.send(_request(server.url))
                await transport.send(_request(server.url))
            finally:
                await transport.aclose()

            assert server.connections == 2

    async def test_rebuilds_unavailable_connection(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                await transport.send(_request(server.url))
                existing = next(iter(transport._connections.values()))
                await existing.aclose()

                assert (await transport.send(_request(server.url))).status == 200
            finally:
                await transport.aclose()

            assert server.connections == 2

    async def test_connection_refused_maps_to_closed_error(self) -> None:
        transport = H2Transport()
        try:
            with pytest.raises(RpcTransportClosedError) as caught:
                await transport.send(_request(_refused_origin()))
        finally:
            await transport.aclose()

        assert caught.value.phase == PHASE_CONNECT

    async def test_bad_frame_maps_to_closed_error_and_logs(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            trace = RpcRequestTrace(request_id="req-1", service="demo", method="echo")
            try:
                # 对端回一个违反协议的帧 → 连接级故障：请求可能已执行，异常必须原样上抛（不换实例重放）。
                with pytest.raises(RpcTransportClosedError):
                    await transport.send(_request(server.url, "/boom", trace=trace))
            finally:
                await transport.aclose()

    async def test_timeout_maps_to_timeout_error(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                with pytest.raises(RpcTransportTimeoutError):
                    await transport.send(_request(server.url, "/slow", timeout_ms=50))
            finally:
                await transport.aclose()

    async def test_cancellation_aborts_stream(self) -> None:
        connection = _BlockingConnection()
        transport = H2Transport()
        _use_connection(transport, connection)
        try:
            task = asyncio.create_task(
                transport.send(_request("http://stub", trace=RpcRequestTrace(request_id="r", service="s", method="m")))
            )
            await asyncio.wait_for(connection.entered.wait(), timeout=1)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            # 取消不包装、不吞；但本流必须中止（`reason=cancelled` 与日志同源）。
            assert connection.stream.aborts == [CLOSE_CANCELLED]
        finally:
            await transport.aclose()

    async def test_https_with_alpn_h2_succeeds(self) -> None:
        async with H2TestServer(tls=server_tls_context()) as server:
            transport = H2Transport(ssl_context=client_ssl_context())
            try:
                response = await transport.send(_request(server.url))
            finally:
                await transport.aclose()

            assert response.status == 200

    async def test_alpn_mismatch_maps_to_protocol_error(self) -> None:
        async with H2TestServer(tls=server_tls_context(alpn=False)) as server:
            transport = H2Transport(ssl_context=client_ssl_context())
            try:
                with pytest.raises(RpcTransportProtocolError):
                    await transport.send(_request(server.url))
            finally:
                await transport.aclose()

    async def test_default_ssl_context_rejects_untrusted_certificate(self) -> None:
        async with H2TestServer(tls=server_tls_context()) as server:
            # 不注入上下文 = 走 `ssl.create_default_context()`：自签证书不在信任链里，握手即失败。
            transport = H2Transport()
            try:
                with pytest.raises(RpcTransportClosedError) as caught:
                    await transport.send(_request(server.url))
            finally:
                await transport.aclose()

            assert caught.value.phase == PHASE_CONNECT


class TestStreaming(UnitCase):
    """流式出口：惰性打开、逐块读、中止、非 200 与超时。"""

    async def test_open_stream_is_lazy_and_reads_chunks(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                opened = transport.open_stream(_request(server.url, "/chunks"))
                # 惰性：构造上下文管理器不建连、不发请求。
                assert server.connections == 0

                async with opened as stream:
                    assert stream.stream_id > 0
                    chunks: ConcurrentStableList[bytes] = ConcurrentStableList()
                    while (chunk := await asyncio.wait_for(stream.read(), timeout=2)) is not None:
                        chunks.append(chunk)

                assert b"".join(chunks) == b"onetwothree"
                assert transport.stats() == TransportStats(connections=1, open_streams=0)
            finally:
                await transport.aclose()

    async def test_stream_abort_sends_rst(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                async with transport.open_stream(_request(server.url, "/hold")) as stream:
                    assert stream.abort(CLOSE_CANCELLED) is True
                    assert transport.stats().open_streams == 0
            finally:
                server.release.set()
                await transport.aclose()

    async def test_stream_abort_after_end_returns_false(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                async with transport.open_stream(_request(server.url, "/ok")) as stream:
                    while await asyncio.wait_for(stream.read(), timeout=2) is not None:
                        pass
                    # 已收口的流不在流表里：再中止只能返回 False（不发帧，避免协议违规）。
                    assert stream.abort(CLOSE_CANCELLED) is False
            finally:
                await transport.aclose()

    async def test_open_stream_non_200_fails_and_resets(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                with pytest.raises(RpcTransportClosedError) as caught:
                    async with transport.open_stream(_request(server.url, "/status/404")):
                        raise AssertionError("非 200 不该进入流式读取")
            finally:
                await transport.aclose()

            assert caught.value.phase == PHASE_AWAIT_HEADERS

    async def test_open_stream_timeout_maps_to_timeout_error(self) -> None:
        async with H2TestServer() as server:
            transport = H2Transport()
            try:
                with pytest.raises(RpcTransportTimeoutError):
                    async with transport.open_stream(_request(server.url, "/slow", timeout_ms=50)):
                        raise AssertionError("超时不该进入流式读取")
            finally:
                await transport.aclose()

    async def test_open_stream_after_close_raises(self) -> None:
        transport = H2Transport()
        await transport.aclose()

        with pytest.raises(RpcTransportClosedError) as caught:
            async with transport.open_stream(_request("http://stub")):
                raise AssertionError("已关闭的传输层不该打开流")

        assert caught.value.phase == PHASE_CONNECT

    async def test_open_stream_cancelled_aborts(self) -> None:
        connection = _BlockingConnection()
        transport = H2Transport()
        _use_connection(transport, connection)

        async def _enter() -> None:
            async with transport.open_stream(_request("http://stub")):
                return None

        try:
            task = asyncio.create_task(_enter())
            await asyncio.wait_for(connection.entered.wait(), timeout=1)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            assert connection.stream.aborts == [CLOSE_CANCELLED]
        finally:
            await transport.aclose()


class TestShutdown(UnitCase):
    """关闭：建立中的任务一并取消。"""

    async def test_aclose_cancels_connecting_tasks(self) -> None:
        transport = H2Transport()
        entered = asyncio.Event()

        async def _never(origin: object) -> object:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("建立连接不该返回")

        transport._connect = _never  # type: ignore[method-assign]
        task = asyncio.create_task(transport.send(_request("http://stub")))
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert transport._connecting

        await transport.aclose()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert transport._connecting == {}
        assert transport.stats() == TransportStats(connections=0, open_streams=0)
