"""出站集成能力域 · 真实 httpx 实现（`http_client` / `webhook_sender` 的 `httpx` provider）。

- `HttpxHttpClient`：真实出站 HTTP 客户端（单次尝试 + 请求级超时 + 熔断依赖 `external_api`；
  重试由调用方按业务语义编排，不在通用客户端内叠加即时重试）；
- `HttpxWebhookSender`：真实 Webhook 发送器（出站 URL 安全复算 + `serialize_webhook_body` 稳定正文 +
  `SignatureCodec.sign_body` 签名头 + 投递）；**不抛业务异常**，失败返回 `WebhookResult(delivered=False, error=...)`；
- 工厂：`HttpxHttpClientFactory` / `HttpxWebhookSenderFactory`（装配期与作业 worker 侧共用登记）。
"""

from __future__ import annotations

from typing import NoReturn, cast

import httpx

from bms_core.circuit.base import BaseCircuitBreaker
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.core.plugin import resolve_plugin
from bms_core.core.security import SIGNATURE_ALGORITHM, SignatureCodec
from bms_core.fallback.base import BaseFallbackPolicy, FallbackAction
from bms_core.fallback.null import NullFallbackPolicy
from bms_core.outbound.http import DEFAULT_TIMEOUT, BaseHttpClient, HttpResponse
from bms_core.outbound.safety import validate_outbound_url
from bms_core.outbound.webhook import BaseWebhookSender, WebhookResult, serialize_webhook_body

__all__ = [
    "WEBHOOK_DELIVERY_HEADER",
    "WEBHOOK_EVENT_HEADER",
    "WEBHOOK_PROVIDER_NAME",
    "WEBHOOK_SIGNATURE_HEADER",
    "HttpxHttpClient",
    "HttpxHttpClientFactory",
    "HttpxWebhookSender",
    "HttpxWebhookSenderFactory",
]

WEBHOOK_PROVIDER_NAME = "httpx"
"""真实出站 provider 实现名（`[http_client]` / `[webhook_sender]` 共用）。"""

WEBHOOK_SIGNATURE_HEADER = "X-Webhook-Signature"
"""推送签名头（值 `sha256=<HMAC-SHA256 hex 小写>`）。"""

WEBHOOK_EVENT_HEADER = "X-Webhook-Event"
"""推送事件名头。"""

WEBHOOK_DELIVERY_HEADER = "X-Webhook-Delivery"
"""推送事件标识头（`event_id`）。"""

EXTERNAL_API_DEPENDENCY = "external_api"
"""熔断依赖标识（与降级矩阵依赖清单一致）。"""

_LOGGER = get_logger("bms")

_RESPONSE_SNIPPET_LIMIT = 200
"""非 2xx 响应体摘要截断长度（落库前仍由调用方统一脱敏截断）。"""

_FORBIDDEN_REDIRECT_STATUS = 300
"""重定向起始状态码（不跟随；3xx 视为失败）。"""


class HttpxHttpClient(BaseHttpClient):
    """真实出站 HTTP 客户端：惰性建连、请求级超时、熔断放行 / 记录、单次尝试。"""

    plugin_name: str = WEBHOOK_PROVIDER_NAME

    def __init__(
        self,
        *,
        circuit_breaker: BaseCircuitBreaker,
        fallback_policy: BaseFallbackPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """初始化。

        Args:
            circuit_breaker: 熔断器（放行 / 记录；依赖标识 `external_api`）。
            fallback_policy: 降级策略（可选；缺省 `NullFallbackPolicy` 恒不降级，保持向后兼容）。
            transport: httpx 传输（测试注入 `MockTransport`；缺省真实网络）。
        """
        self._circuit = circuit_breaker
        self._fallback = fallback_policy if fallback_policy is not None else NullFallbackPolicy()
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        """释放 httpx 连接（幂等）。"""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: ConcurrentStableDict[str, str] | None = None,
        content: bytes | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        """发起单次出站请求（超时 / 熔断由本方法处理）。

        Args:
            method: HTTP 方法（GET / POST / ...）。
            url: 目标地址。
            headers: 请求头（可选）。
            content: 请求体字节（可选）。
            timeout: 超时（秒，默认 `DEFAULT_TIMEOUT`）。

        Returns:
            HttpResponse: 响应（状态码 / 头 / 字节内容）。

        Raises:
            ServiceUnavailableError: 熔断断开或传输层失败（10007 / 503）。
        """
        if not await self._circuit.allow(EXTERNAL_API_DEPENDENCY):
            await self._raise_unavailable("出站请求熔断", reason="circuit_open")
        client = self._ensure_client()
        try:
            response = await client.request(
                method.upper(),
                url,
                headers=dict(headers) if headers is not None else None,
                content=content,
                timeout=timeout if timeout is not None else DEFAULT_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            await self._circuit.record_failure(EXTERNAL_API_DEPENDENCY)
            await self._raise_unavailable("出站请求失败", reason="transport", exc=exc)
        if response.status_code >= 500:
            await self._circuit.record_failure(EXTERNAL_API_DEPENDENCY)
        else:
            await self._circuit.record_success(EXTERNAL_API_DEPENDENCY)
        return HttpResponse(
            status_code=response.status_code,
            headers=ConcurrentStableFrozenDict(dict(response.headers)),
            content=response.content,
        )

    async def _resolve_fallback(self, dependency: str, exc: BaseException | None = None) -> FallbackAction:
        """解析降级动作（策略自身异常按不降级处理并脱敏告警）。

        Args:
            dependency: 依赖标识。
            exc: 触发降级的异常（可选）。

        Returns:
            FallbackAction: 降级动作。
        """
        try:
            return await self._fallback.resolve(dependency, exc=exc)
        except Exception as error:
            _LOGGER.warning(
                "fallback_policy_error",
                dependency=dependency,
                error_type=type(error).__name__,
            )
            return FallbackAction.RAISE

    async def _raise_unavailable(
        self,
        message: str,
        *,
        reason: str,
        exc: BaseException | None = None,
    ) -> NoReturn:
        """解析降级动作并抛服务不可用（动作随 `data` 回传，不把失败伪装成成功）。

        Args:
            message: 异常消息（不含敏感信息）。
            reason: 失败原因（`circuit_open` / `transport`）。
            exc: 触发降级的异常（可选）。

        Raises:
            ServiceUnavailableError: 出站调用不可用（10007 / 503）。
        """
        action = await self._resolve_fallback(EXTERNAL_API_DEPENDENCY, exc)
        raise ServiceUnavailableError(
            message,
            data={
                "dependency": EXTERNAL_API_DEPENDENCY,
                "reason": reason,
                "fallback": action.value,
            },
        ) from exc

    def _ensure_client(self) -> httpx.AsyncClient:
        """惰性创建 httpx 客户端（不跟随重定向）。

        Returns:
            httpx.AsyncClient: 客户端实例。
        """
        if self._client is None:
            self._client = httpx.AsyncClient(transport=self._transport, follow_redirects=False)
        return self._client


class HttpxWebhookSender(BaseWebhookSender):
    """真实 Webhook 发送器：URL 安全复算 → 稳定正文 → 签名头 → 单次投递。"""

    plugin_name: str = WEBHOOK_PROVIDER_NAME

    def __init__(
        self,
        *,
        http_client: BaseHttpClient,
        signature_codec: SignatureCodec | None = None,
        allow_private_hosts: bool = False,
        default_timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """初始化。

        Args:
            http_client: 出站 HTTP 客户端（单次请求）。
            signature_codec: 签名原语（None 新建默认实现）。
            allow_private_hosts: 是否允许私网 / 回环回调地址（部署级放行开关）。
            default_timeout: 未显式传超时时的默认秒数。
        """
        self._http = http_client
        self._codec = signature_codec or SignatureCodec()
        self._allow_private_hosts = allow_private_hosts
        self._default_timeout = default_timeout

    async def send(
        self,
        url: str,
        payload: ConcurrentStableDict[str, object],
        *,
        secret: str | None = None,
        timeout: int | None = None,
    ) -> WebhookResult:
        """签名并投递一次 Webhook（失败返回结果，不外抛）。

        Args:
            url: 目标地址。
            payload: 事件信封载荷（固定五字段）。
            secret: 签名密钥明文（缺失按失败返回，不外呼）。
            timeout: 单次请求超时（秒；None 取默认）。

        Returns:
            WebhookResult: 投递结果（失败带失败摘要原文）。
        """
        if not secret:
            return WebhookResult(delivered=False, attempts=1, error="缺少签名密钥")
        try:
            target = validate_outbound_url(url, allow_private_hosts=self._allow_private_hosts)
        except ValueError as exc:
            return WebhookResult(delivered=False, attempts=1, error=str(exc))
        body = serialize_webhook_body(payload)
        signature = self._codec.sign_body(secret, body)
        headers = ConcurrentStableDict[str, str]()
        headers.set("Content-Type", "application/json; charset=utf-8")
        headers.set(WEBHOOK_SIGNATURE_HEADER, f"{SIGNATURE_ALGORITHM}={signature}")
        headers.set(WEBHOOK_EVENT_HEADER, _header_value(payload.get("type")))
        headers.set(WEBHOOK_DELIVERY_HEADER, _header_value(payload.get("event_id")))
        try:
            response = await self._http.request(
                "POST",
                target,
                headers=headers,
                content=body.encode("utf-8"),
                timeout=timeout if timeout is not None else self._default_timeout,
            )
        except Exception as exc:  # 出站异常（传输 / 熔断 / 未知）一律折算为投递失败
            return WebhookResult(delivered=False, attempts=1, error=_error_text(exc))
        if 200 <= response.status_code < _FORBIDDEN_REDIRECT_STATUS:
            return WebhookResult(delivered=True, status_code=response.status_code, attempts=1)
        return WebhookResult(
            delivered=False,
            status_code=response.status_code,
            attempts=1,
            error=_http_error(response.status_code, response.content),
        )


def _header_value(value: object) -> str:
    """把信封字段转成请求头值（非字符串取空串）。

    Args:
        value: 信封字段值。

    Returns:
        str: 头值字符串。
    """
    return value if isinstance(value, str) else ""


def _error_text(exc: BaseException) -> str:
    """异常转失败摘要文本（不含密钥与正文）。

    Args:
        exc: 异常实例。

    Returns:
        str: 失败摘要。
    """
    message = str(exc).strip()
    return message or type(exc).__name__


def _http_error(status_code: int, content: bytes) -> str:
    """非 2xx 响应转失败摘要（附响应体前 200 字符）。

    Args:
        status_code: HTTP 状态码。
        content: 响应体字节。

    Returns:
        str: 失败摘要。
    """
    base = f"HTTP {status_code}"
    if not content:
        return base
    snippet = content.decode("utf-8", errors="replace")[:_RESPONSE_SNIPPET_LIMIT].strip()
    return f"{base}: {snippet}" if snippet else base


class HttpxHttpClientFactory(BasePluginFactory[HttpxHttpClient]):
    """真实出站 HTTP 客户端工厂（`http_client:httpx`）。"""

    plugin_key: str = "http_client"
    plugin_name: str = WEBHOOK_PROVIDER_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（解析熔断实现）。
        """
        self._settings = settings

    def create(self, options: None = None) -> HttpxHttpClient:
        """构造真实出站 HTTP 客户端。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpxHttpClient: 客户端实例。
        """
        _ = options
        circuit = cast(
            "BaseCircuitBreaker",
            resolve_plugin(
                "circuit_breaker",
                self._settings.circuit_breaker.provider,
                expected_version=BaseCircuitBreaker.contract_version,
            ),
        )
        fallback = cast(
            "BaseFallbackPolicy",
            resolve_plugin(
                "fallback",
                self._settings.fallback.provider,
                expected_version=BaseFallbackPolicy.contract_version,
            ),
        )
        return HttpxHttpClient(circuit_breaker=circuit, fallback_policy=fallback)


class HttpxWebhookSenderFactory(BasePluginFactory[HttpxWebhookSender]):
    """真实 Webhook 发送器工厂（`webhook_sender:httpx`）。"""

    plugin_key: str = "webhook_sender"
    plugin_name: str = WEBHOOK_PROVIDER_NAME

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置（解析 HTTP 客户端与私网放行开关）。
        """
        self._settings = settings

    def create(self, options: None = None) -> HttpxWebhookSender:
        """构造真实 Webhook 发送器。

        Args:
            options: 未使用（零参口径）。

        Returns:
            HttpxWebhookSender: 发送器实例。
        """
        _ = options
        client = cast(
            "BaseHttpClient",
            resolve_plugin(
                "http_client",
                self._settings.http_client.provider,
                expected_version=BaseHttpClient.contract_version,
            ),
        )
        return HttpxWebhookSender(
            http_client=client,
            signature_codec=SignatureCodec(),
            allow_private_hosts=self._settings.open.webhook_allow_private_hosts,
            default_timeout=self._settings.open.webhook_timeout_seconds,
        )
