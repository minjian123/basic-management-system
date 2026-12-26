"""真实出站 httpx 实现与正文签名测试（阶段十 04_02，共享 Kiwi 用例 3634）。

覆盖：`SignatureCodec.sign_body` / `verify_body`（str / bytes / 前缀 / 错误签名）、
`serialize_webhook_body` 稳定序列化、`HttpxHttpClient`（成功 / 5xx / 传输异常 / 熔断拒绝 /
惰性建连与释放 / 超时透传）、`HttpxWebhookSender`（缺密钥 / 非法 URL / 成功签名验签 /
非 2xx 摘要 / 异常摘要 / 头字段兜底 / 超时透传）与两个工厂的插件解析口径。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from bms_core.circuit.base import BaseCircuitBreaker, CircuitState
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.core.security import SignatureCodec
from bms_core.fallback.base import BaseFallbackPolicy
from bms_core.outbound.http import BaseHttpClient, HttpResponse
from bms_core.outbound.httpx_client import (
    WEBHOOK_DELIVERY_HEADER,
    WEBHOOK_EVENT_HEADER,
    WEBHOOK_SIGNATURE_HEADER,
    HttpxHttpClient,
    HttpxHttpClientFactory,
    HttpxWebhookSender,
    HttpxWebhookSenderFactory,
)
from bms_core.outbound.webhook import WebhookResult, serialize_webhook_body
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3634)

_SECRET = "whsec_test_secret"
_PAYLOAD: ConcurrentStableDict[str, object] = ConcurrentStableDict(
    {
        "event_id": "evt-1",
        "type": "wf.task.completed",
        "tenant_id": "1001",
        "occurred_at": "2026-12-24T00:00:00Z",
        "payload": {"task_id": "1"},
    }
)


class _CircuitProbe(BaseCircuitBreaker):
    """熔断器替身：记录放行与结果。"""

    auto_register = False

    def __init__(self, *, allow: bool = True) -> None:
        self.allowed = allow
        self.events: ConcurrentStableList[str] = ConcurrentStableList()

    async def allow(self, dependency: str) -> bool:
        """记录放行判定。"""
        self.events.add(f"allow:{dependency}")
        return self.allowed

    async def record_success(self, dependency: str) -> None:
        """记录成功。"""
        self.events.add(f"success:{dependency}")

    async def record_failure(self, dependency: str) -> None:
        """记录失败。"""
        self.events.add(f"failure:{dependency}")

    async def state(self, dependency: str) -> CircuitState:
        """当前状态。"""
        del dependency
        return CircuitState.CLOSED


class _StubHttpClient(BaseHttpClient):
    """出站 HTTP 客户端替身：记录请求并可脚本化响应或异常。"""

    auto_register = False

    def __init__(
        self,
        *,
        status_code: int = 200,
        content: bytes = b"",
        raises: BaseException | None = None,
    ) -> None:
        self.status_code = status_code
        self.content = content
        self.raises = raises
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: ConcurrentStableDict[str, str] | None = None,
        content: bytes | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        """记录调用并按脚本返回或抛错。"""
        record = ConcurrentStableDict[str, object]()
        record.set("method", method)
        record.set("url", url)
        record.set("headers", headers)
        record.set("content", content)
        record.set("timeout", timeout)
        self.calls.add(record)
        if self.raises is not None:
            raise self.raises
        return HttpResponse(
            status_code=self.status_code,
            headers=ConcurrentStableFrozenDict({"content-type": "application/json"}),
            content=self.content,
        )


class TestSignatureBody(UnitCase):
    """正文签名与验签：`sha256(secret, body)`。"""

    def test_sign_and_verify_str_and_bytes(self) -> None:
        """str 与 bytes 正文签名一致且可带 / 不带 `sha256=` 前缀验签。"""
        codec = SignatureCodec()
        text_digest = codec.sign_body(_SECRET, '{"a":1}')

        assert text_digest == codec.sign_body(_SECRET, b'{"a":1}')
        assert len(text_digest) == 64
        assert codec.verify_body(_SECRET, '{"a":1}', text_digest) is True
        assert codec.verify_body(_SECRET, b'{"a":1}', f"sha256={text_digest}") is True
        assert codec.verify_body(_SECRET, '{"a":1}', f"SHA256={text_digest.upper()}") is True

    def test_verify_rejects_wrong_secret_or_body(self) -> None:
        """密钥或正文不一致验签失败。"""
        codec = SignatureCodec()
        digest = codec.sign_body(_SECRET, "body")

        assert codec.verify_body("other", "body", digest) is False
        assert codec.verify_body(_SECRET, "body2", digest) is False


class TestSerializeBody(UnitCase):
    """推送正文稳定序列化。"""

    def test_compact_stable_order_and_non_ascii(self) -> None:
        """紧凑 JSON、保持键序、中文直出、集合对象自动规整。"""
        payload = ConcurrentStableDict[str, object]()
        payload.set("b", "中文")
        payload.set("a", ConcurrentStableList([1, 2]))

        assert serialize_webhook_body(payload) == '{"b":"中文","a":[1,2]}'


class TestHttpxHttpClient(UnitCase):
    """真实出站 HTTP 客户端：超时 / 熔断 / 单次请求。"""

    async def test_success_returns_response_and_records_success(self) -> None:
        """2xx 返回字节响应并记录熔断成功；惰性建连后 `aclose` 释放。"""
        circuit = _CircuitProbe()

        def _handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            assert request.read() == b"x"
            return httpx.Response(201, headers={"x-test": "1"}, content=b"ok")

        transport = httpx.MockTransport(_handler)
        client = HttpxHttpClient(circuit_breaker=cast("Any", circuit), transport=transport)
        headers = ConcurrentStableDict[str, str]()
        headers.set("X-A", "1")
        try:
            response = await client.request(
                "post", "https://example.test/hook", headers=headers, content=b"x", timeout=7
            )
            assert response.status_code == 201
            assert response.content == b"ok"
            assert dict(response.headers)["x-test"] == "1"
            assert list(circuit.events) == ["allow:external_api", "success:external_api"]
        finally:
            await client.aclose()
            await client.aclose()

    async def test_5xx_records_failure_without_raising(self) -> None:
        """5xx 原样返回响应并记录失败；无头 / 无体 / 默认超时分支可走通。"""
        circuit = _CircuitProbe()
        client = HttpxHttpClient(
            circuit_breaker=cast("Any", circuit),
            transport=httpx.MockTransport(lambda _request: httpx.Response(502, content=b"bad")),
        )
        try:
            response = await client.request("GET", "https://example.test/hook")
        finally:
            await client.aclose()

        assert response.status_code == 502
        assert list(circuit.events) == ["allow:external_api", "failure:external_api"]

    async def test_transport_error_records_failure_and_raises(self) -> None:
        """传输异常折算 `ServiceUnavailableError` 并记录失败。"""

        def _boom(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom")

        circuit = _CircuitProbe()
        client = HttpxHttpClient(circuit_breaker=cast("Any", circuit), transport=httpx.MockTransport(_boom))
        try:
            with pytest.raises(ServiceUnavailableError, match="出站请求失败"):
                await client.request("GET", "https://example.test/hook")
        finally:
            await client.aclose()

        assert list(circuit.events) == ["allow:external_api", "failure:external_api"]

    async def test_circuit_open_fails_fast(self) -> None:
        """熔断断开时不发起请求直接失败。"""
        circuit = _CircuitProbe(allow=False)
        client = HttpxHttpClient(
            circuit_breaker=cast("Any", circuit), transport=httpx.MockTransport(lambda _r: httpx.Response(200))
        )

        with pytest.raises(ServiceUnavailableError, match="出站请求熔断"):
            await client.request("GET", "https://example.test/hook")

        assert list(circuit.events) == ["allow:external_api"]
        await client.aclose()


class TestHttpxWebhookSender(UnitCase):
    """真实 Webhook 发送器：安全校验 / 签名头 / 结果摘要。"""

    async def test_missing_secret_and_invalid_url_fail_without_call(self) -> None:
        """缺密钥与非法 URL 直接失败，不调用出站客户端。"""
        http = _StubHttpClient()
        sender = HttpxWebhookSender(http_client=http)

        missing = await sender.send("https://example.test/hook", _PAYLOAD, secret=None)
        invalid = await sender.send("ftp://example.test/hook", _PAYLOAD, secret=_SECRET)

        assert missing.delivered is False and missing.error == "缺少签名密钥"
        assert invalid.delivered is False and invalid.error
        assert list(http.calls) == []

    async def test_success_signs_body_and_sets_headers(self) -> None:
        """2xx 成功：正文与签名头可被外部验签，事件 / 投递头齐全，超时透传。"""
        http = _StubHttpClient(status_code=201)
        sender = HttpxWebhookSender(http_client=http, allow_private_hosts=False)

        result = await sender.send("https://example.test/hook", _PAYLOAD, secret=_SECRET, timeout=9)

        assert result.delivered is True
        assert result.status_code == 201
        assert result.attempts == 1
        assert len(http.calls) == 1
        call = http.calls[0]
        headers = cast("ConcurrentStableDict[str, str]", call.get("headers"))
        body = cast("bytes", call.get("content"))
        assert headers.get("Content-Type") == "application/json; charset=utf-8"
        assert headers.get(WEBHOOK_EVENT_HEADER) == "wf.task.completed"
        assert headers.get(WEBHOOK_DELIVERY_HEADER) == "evt-1"
        signature = headers.get(WEBHOOK_SIGNATURE_HEADER)
        assert signature is not None and signature.startswith("sha256=")
        assert SignatureCodec().verify_body(_SECRET, body, signature) is True
        assert body == serialize_webhook_body(_PAYLOAD).encode("utf-8")
        assert call.get("timeout") == 9

    async def test_non_2xx_error_summary_variants(self) -> None:
        """非 2xx 失败：响应体非空附摘要，空体重只带状态码；默认超时与头字段兜底。"""
        with_body = _StubHttpClient(status_code=500, content=b"internal error")
        result = await HttpxWebhookSender(http_client=with_body).send(
            "https://example.test/hook", _PAYLOAD, secret=_SECRET
        )
        assert result.delivered is False
        assert result.status_code == 500
        assert result.error == "HTTP 500: internal error"
        assert with_body.calls[0].get("timeout") == 10

        empty_body = _StubHttpClient(status_code=404, content=b"")
        empty_result = await HttpxWebhookSender(http_client=empty_body).send(
            "https://example.test/hook", ConcurrentStableDict({"payload": {}}), secret=_SECRET
        )
        assert empty_result.error == "HTTP 404"
        blank_body = _StubHttpClient(status_code=404, content=b"   ")
        blank_result = await HttpxWebhookSender(http_client=blank_body).send(
            "https://example.test/hook", ConcurrentStableDict({"payload": {}}), secret=_SECRET
        )
        assert blank_result.error == "HTTP 404"
        headers = cast("ConcurrentStableDict[str, str]", empty_body.calls[0].get("headers"))
        assert headers.get(WEBHOOK_EVENT_HEADER) == ""
        assert headers.get(WEBHOOK_DELIVERY_HEADER) == ""

    async def test_sender_exception_and_empty_message_error(self) -> None:
        """出站客户端抛错折算失败；异常无消息时以类型名兜底。"""
        result = await HttpxWebhookSender(http_client=_StubHttpClient(raises=RuntimeError("down"))).send(
            "https://example.test/hook", _PAYLOAD, secret=_SECRET
        )
        assert result.delivered is False and result.error == "down"

        empty = await HttpxWebhookSender(http_client=_StubHttpClient(raises=RuntimeError(""))).send(
            "https://example.test/hook", _PAYLOAD, secret=_SECRET
        )
        assert empty.delivered is False and empty.error == "RuntimeError"

    async def test_private_host_gate_and_timeout_override(self) -> None:
        """默认不放行私网地址；放行开关开启后可投递到本机地址。"""
        blocked = await HttpxWebhookSender(http_client=_StubHttpClient()).send(
            "http://127.0.0.1:8080/hook", _PAYLOAD, secret=_SECRET
        )
        assert blocked.delivered is False

        allowed_http = _StubHttpClient(status_code=200)
        allowed = await HttpxWebhookSender(http_client=allowed_http, allow_private_hosts=True).send(
            "http://127.0.0.1:8080/hook", _PAYLOAD, secret=_SECRET, timeout=3
        )
        assert allowed.delivered is True
        assert allowed_http.calls[0].get("timeout") == 3


class TestFactories(UnitCase):
    """真实出站工厂：插件解析参数与实例装配。"""

    def _settings(self, *, allow_private: bool = False, timeout: int = 5) -> Settings:
        """构造工厂所需的配置替身（不改写全局配置对象）。"""
        return cast(
            "Settings",
            SimpleNamespace(
                circuit_breaker=SimpleNamespace(provider="null"),
                fallback=SimpleNamespace(provider="matrix"),
                http_client=SimpleNamespace(provider="httpx"),
                webhook_sender=SimpleNamespace(provider="httpx"),
                open=SimpleNamespace(webhook_allow_private_hosts=allow_private, webhook_timeout_seconds=timeout),
            ),
        )

    def test_http_client_factory_resolves_circuit(self) -> None:
        """HTTP 客户端工厂按 `[circuit_breaker].provider` / `[fallback].provider` 解析熔断与降级。"""
        settings = self._settings()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        circuit = _CircuitProbe()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return circuit

        self.monkeypatch.setattr("bms_core.outbound.httpx_client.resolve_plugin", _resolve)
        client = HttpxHttpClientFactory(settings).create()
        client_again = HttpxHttpClientFactory(settings)()

        assert isinstance(client, HttpxHttpClient)
        assert isinstance(client_again, HttpxHttpClient)
        assert list(recorded) == [
            ("circuit_breaker", "null", BaseCircuitBreaker.contract_version),
            ("fallback", "matrix", BaseFallbackPolicy.contract_version),
            ("circuit_breaker", "null", BaseCircuitBreaker.contract_version),
            ("fallback", "matrix", BaseFallbackPolicy.contract_version),
        ]

    def test_webhook_sender_factory_resolves_http_client(self) -> None:
        """Webhook 发送器工厂解析出站 HTTP 客户端并带入私网开关 / 默认超时。"""
        settings = self._settings(allow_private=True, timeout=7)
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        stub = _StubHttpClient()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return stub

        self.monkeypatch.setattr("bms_core.outbound.httpx_client.resolve_plugin", _resolve)
        sender = HttpxWebhookSenderFactory(settings).create()
        again = HttpxWebhookSenderFactory(settings)()

        assert isinstance(sender, HttpxWebhookSender)
        assert isinstance(again, HttpxWebhookSender)
        assert list(recorded) == [
            ("http_client", "httpx", BaseHttpClient.contract_version),
            ("http_client", "httpx", BaseHttpClient.contract_version),
        ]

    async def test_sender_factory_settings_wired(self) -> None:
        """工厂构造的发送器按设置放行私网并使用配置的默认超时。"""
        settings = self._settings(allow_private=True, timeout=8)
        stub = _StubHttpClient(status_code=200)

        def _resolve(*_args: object, **_kwargs: object) -> object:
            return stub

        self.monkeypatch.setattr("bms_core.outbound.httpx_client.resolve_plugin", _resolve)
        sender = HttpxWebhookSenderFactory(settings).create()

        result = await sender.send("http://127.0.0.1:9000/hook", _PAYLOAD, secret=_SECRET)
        assert isinstance(result, WebhookResult)
        assert result.delivered is True
        assert stub.calls[0].get("timeout") == 8


class TestProviderConfig(UnitCase):
    """配置默认开关与请求替身不参与装配说明。"""

    def test_config_defaults_to_httpx(self) -> None:
        """`config.toml` 默认把 `[http_client]` / `[webhook_sender]` 置 `httpx`。"""
        from pathlib import Path

        backend_root = Path(__file__).resolve().parents[4]
        content = (backend_root / "config.toml").read_text(encoding="utf-8")
        assert "[http_client]" in content
        assert "[webhook_sender]" in content
        assert 'provider = "httpx"' in content


class TestRequestShape(UnitCase):
    """请求形状边界。"""

    async def test_sender_rejects_non_string_header_values(self) -> None:
        """信封事件 / 投递字段非字符串时头值为空串（不抛错）。"""
        http = _StubHttpClient(status_code=200)
        payload = ConcurrentStableDict[str, object]({"type": 123, "event_id": None})
        result = await HttpxWebhookSender(http_client=http).send("https://example.test/hook", payload, secret=_SECRET)

        assert result.delivered is True
        headers = cast("ConcurrentStableDict[str, str]", http.calls[0].get("headers"))
        assert headers.get(WEBHOOK_EVENT_HEADER) == ""
        assert headers.get(WEBHOOK_DELIVERY_HEADER) == ""
