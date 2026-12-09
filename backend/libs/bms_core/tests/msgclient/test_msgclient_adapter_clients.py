"""消息平台端口实现（Kiwi 2682）：服务间调用与事件发布适配。

为什么这层要测：两个端口实现是「业务代码看到的全部」，错在这里的表现都像「对方服务有问题」：

① 端口校验被绕开 → 调到未登记服务 / 非公开路径，现场只看到 404；
② 入站 `Authorization` 被透传 → 上游的用户令牌流到下游，越权且难追溯；
③ 帧错误没分派 → 业务代码拿到 `RpcCallError`（协议包类型），端口抽象漏了；
④ 熔断作用域没复位 → 后续调用继续沿用「关闭熔断」的开关，熔断永久失效；
⑤ 事件发布把 topic / 命名空间写错 → 消费端订阅收不到，且没有任何报错。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from bms_core.api.base import API_PREFIX
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError, RateLimitError
from bms_core.events.base import EventEnvelope, EventPublishError
from bms_core.events.topic import namespace_for, topic_for
from bms_core.msgclient.adapter import policy as policy_module
from bms_core.msgclient.adapter.event_publisher import DEFAULT_PUBLISH_TIMEOUT, PUBLISH_PATH, MsgEventPublisher
from bms_core.msgclient.adapter.service_client import MsgServiceClient
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.rpc import RpcCallError
from bms_core.msgclient.values import RpcReply
from bms_core.ratelimit.base import RateLimitRule
from bms_core.servicecall.base import ServiceCallPolicy, ServiceRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2682)

_BASE = "http://msg:8000"


class _Rpc:
    """`RpcClient` 替身：记录调用参数，按配置回结果或抛错。"""

    def __init__(
        self,
        *,
        reply: RpcReply | None = None,
        error: RpcCallError | None = None,
    ) -> None:
        self._reply = reply if reply is not None else RpcReply(payload=b"pong")
        self._error = error
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, Any]] = ConcurrentStableList()
        self.closed = False

    async def call(
        self, service: str, method: str, payload: bytes = b"", headers: Any = None, **kwargs: Any
    ) -> RpcReply:
        record: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
            {"service": service, "method": method, "payload": payload, "headers": headers}
        )
        for key, value in kwargs.items():
            record.set(key, value)
        self.calls.append(record)
        if self._error is not None:
            raise self._error
        return self._reply

    async def aclose(self) -> None:
        self.closed = True


class _Limiter:
    """限流器替身：记录 key 与规则，可配超限。"""

    def __init__(self, *, limited: bool = False) -> None:
        self._limited = limited
        self.calls: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()

    async def require(self, key: str, rule: object) -> None:
        self.calls.append((key, rule))
        if self._limited:
            raise RateLimitError("调用侧限流超限")


class _Issuer:
    """服务 JWT 签发替身：记录签发请求，回固定令牌。"""

    def __init__(self, *, access_token: str = "jwt-token") -> None:
        self._access_token = access_token
        self.specs: ConcurrentStableList[object] = ConcurrentStableList()

    async def issue(self, spec: object) -> Any:
        self.specs.append(spec)
        return SimpleNamespace(access_token=self._access_token)


def _client(
    *,
    rpc: _Rpc | None = None,
    limiter: _Limiter | None = None,
    issuer: _Issuer | None = None,
    attach: bool = False,
    caller: str = "",
    tenant: str | None = None,
) -> MsgServiceClient:
    """造服务间调用实现（依赖全用替身）。"""
    return MsgServiceClient(
        rpc_client=(rpc if rpc is not None else _Rpc()),  # type: ignore[arg-type]
        rate_limiter=(limiter if limiter is not None else _Limiter()),  # type: ignore[arg-type]
        token_issuer=issuer,  # type: ignore[arg-type]
        attach_service_token=attach,
        caller=caller,
        tenant=tenant,
    )


def _request(
    *,
    path: str = f"{API_PREFIX}/sys/user",
    headers: ConcurrentStableFrozenDict[str, str] | None = None,
    query: ConcurrentStableFrozenDict[str, str] | None = None,
    json_body: ConcurrentStableFrozenDict[str, object] | None = None,
    tenant_id: str | None = None,
    policy: ServiceCallPolicy | None = None,
) -> ServiceRequest:
    """造一次服务间调用请求。"""
    return ServiceRequest(
        service="platform",
        method="POST",
        path=path,
        headers=headers,
        query=query,
        json_body=json_body,
        tenant_id=tenant_id,
        policy=policy if policy is not None else ServiceCallPolicy(),
    )


class TestServiceClientCall(UnitCase):
    """服务间调用：字段翻译、响应回填、校验与限流。"""

    async def test_success_translates_every_field(self) -> None:
        rpc = _Rpc(reply=RpcReply(payload=b"ok", headers=ConcurrentStableDict({"h": "1"})))
        client = _client(rpc=rpc, tenant="t-default")
        request = _request(
            headers=ConcurrentStableFrozenDict({"X-Extra": "1"}),
            query=ConcurrentStableFrozenDict({"page": "2"}),
            json_body=ConcurrentStableFrozenDict({"b": 1, "a": 2}),
            tenant_id="t-1",
            policy=ServiceCallPolicy(timeout=1.5, max_retries=2),
        )

        response = await client.call(request)

        assert (response.status_code, response.content) == (200, b"ok")
        assert response.headers == {"h": "1"}
        call = rpc.calls[0]
        assert (call["service"], call["method"]) == ("platform", "sys.user")
        assert json.loads(call["payload"]) == {"a": 2, "b": 1}
        headers = call["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        # 查询串走前缀透传；租户与预算逐调用生效。
        assert (headers["query.page"], headers["X-Extra"]) == ("2", "1")
        assert (call["deadline_ms"], call["tenant"]) == (1500, "t-1")
        assert call["policy"].max_retries == 2

    async def test_tenant_falls_back_to_default(self) -> None:
        rpc = _Rpc()
        client = _client(rpc=rpc, tenant="t-default")

        await client.call(_request())

        assert rpc.calls[0]["tenant"] == "t-default"

    async def test_validation_rejects_before_any_call(self) -> None:
        rpc = _Rpc()
        client = _client(rpc=rpc)

        with pytest.raises(ParamError):
            await client.call(_request(path="/internal/secret"))

        assert rpc.calls == []

    async def test_catalog_provider_view_is_used_for_addressing(self) -> None:
        """应用装配视图由 provider 提供：空视图即判目标未登记（不回落静态常量）。"""
        rpc = _Rpc()
        client = _client(rpc=rpc)
        client.catalog_provider = lambda: ConcurrentStableList()

        with pytest.raises(ParamError, match="未登记或未启用"):
            await client.call(_request())

        assert rpc.calls == []

    async def test_rate_limit_rule_is_applied(self) -> None:
        limiter = _Limiter()
        client = _client(limiter=limiter)
        policy = ServiceCallPolicy(rate_limit=RateLimitRule(limit=5), rate_limit_key="k-1")

        await client.call(_request(policy=policy))

        assert limiter.calls[0][0] == "k-1"

    async def test_rate_limit_exceeded_propagates(self) -> None:
        rpc = _Rpc()
        client = _client(rpc=rpc, limiter=_Limiter(limited=True))
        policy = ServiceCallPolicy(rate_limit=RateLimitRule(limit=1))

        with pytest.raises(RateLimitError):
            await client.call(_request(policy=policy))

        assert rpc.calls == []

    async def test_rpc_error_is_dispatched_and_scope_released(self) -> None:
        rpc = _Rpc(error=RpcCallError(10001, "参数错", layer="protocol", category=ErrorCategory.PARAM_ERROR))
        client = _client(rpc=rpc)

        with pytest.raises(ParamError):
            await client.call(_request(policy=ServiceCallPolicy(circuit_breaker=False)))

        # 熔断作用域必须在 finally 复位：否则后续调用一直沿用「关闭熔断」。
        assert policy_module._CIRCUIT_ENABLED.get() is True

    async def test_aclose_closes_rpc(self) -> None:
        rpc = _Rpc()
        client = _client(rpc=rpc)

        await client.aclose()

        assert rpc.closed is True


class TestOutboundHeaders(UnitCase):
    """出站帧头：剥离入站授权头、查询透传、服务 JWT 三态。"""

    async def test_authorization_header_is_stripped(self) -> None:
        rpc = _Rpc()
        client = _client(rpc=rpc)

        await client.call(_request(headers=ConcurrentStableFrozenDict({"Authorization": "Bearer user", "X-A": "1"})))

        headers = rpc.calls[0]["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        assert "Authorization" not in headers
        assert headers["X-A"] == "1"

    async def test_service_token_is_attached_when_enabled(self) -> None:
        rpc = _Rpc()
        issuer = _Issuer()
        client = _client(rpc=rpc, issuer=issuer, attach=True, caller="platform", tenant="t-1")

        await client.call(_request())

        headers = rpc.calls[0]["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        assert headers["Authorization"] == "Bearer jwt-token"
        # 令牌按「调用方」签发（目标服务按 require_service("<调用方>") 白名单判定）。
        spec = issuer.specs[0]
        assert (spec.service, spec.tenant_id) == ("platform", "t-1")

    async def test_token_not_attached_when_disabled(self) -> None:
        rpc = _Rpc()
        issuer = _Issuer()
        client = _client(rpc=rpc, issuer=issuer, attach=False, caller="platform")

        await client.call(_request())

        assert issuer.specs == []
        headers = rpc.calls[0]["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        assert "Authorization" not in headers

    async def test_empty_token_is_not_attached(self) -> None:
        rpc = _Rpc()
        issuer = _Issuer(access_token="")
        client = _client(rpc=rpc, issuer=issuer, attach=True, caller="platform")

        await client.call(_request())

        headers = rpc.calls[0]["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        assert "Authorization" not in headers

    async def test_token_not_attached_without_issuer_or_caller(self) -> None:
        for kwargs in ({"attach": True, "caller": "platform"}, {"attach": True, "caller": ""}):
            rpc = _Rpc()
            client = _client(rpc=rpc, issuer=None if kwargs["caller"] == "platform" else _Issuer(), **kwargs)

            await client.call(_request())

            headers = rpc.calls[0]["headers"]
            assert isinstance(headers, ConcurrentStableDict)
            assert "Authorization" not in headers


class TestEventPublisher(UnitCase):
    """事件发布：请求体字段、成功与两类失败、事务发布、生命周期。"""

    def test_event_type(self) -> None:
        publisher = MsgEventPublisher(base_url=_BASE, namespace="")

        assert publisher.event_type == "msg"

    async def test_publish_body_fields(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"code": 0})

        event = EventEnvelope(event_type="sys.user.created", aggregate_key="u-1", tenant_id="t-1", trace_id="tr-1")
        publisher = MsgEventPublisher(
            base_url=_BASE, namespace="", transport=httpx.MockTransport(handler), tenant="t-default"
        )

        await publisher.publish(event)

        request = seen[0]
        assert str(request.url) == f"{_BASE}{PUBLISH_PATH}"
        assert request.headers["X-Tenant-ID"] == "t-1"
        body = json.loads(request.content)
        # 命名空间缺省取事件域、topic 按信封派生；消息体是信封编码后的 base64。
        assert (body["namespace"], body["topic"]) == (namespace_for("sys.user.created"), topic_for("sys.user.created"))
        # 消息体是信封编码后的 base64（`occurred_at` 由编码时补当前时刻，故按字段比对而非逐字节）。
        envelope = json.loads(base64.b64decode(body["payload"]))
        assert (envelope["event_type"], envelope["aggregate_key"], envelope["tenant_id"]) == (
            "sys.user.created",
            "u-1",
            "t-1",
        )
        assert body["key"] == "u-1"
        assert body["trace_id"] == "tr-1"
        assert isinstance(body["headers"], dict)
        await publisher.aclose()

    async def test_explicit_namespace_and_no_key(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"code": 0})

        publisher = MsgEventPublisher(base_url=f"{_BASE}/", namespace="custom", transport=httpx.MockTransport(handler))

        await publisher.publish(EventEnvelope(event_type="sys.user.created"))

        body = json.loads(seen[0].content)
        assert body["namespace"] == "custom"
        assert "key" not in body
        # 无租户时不下发租户头（空串会被数据面判 350010）。
        assert "X-Tenant-ID" not in seen[0].headers
        await publisher.aclose()

    async def test_transport_error_becomes_publish_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("拒绝连接", request=request)

        publisher = MsgEventPublisher(base_url=_BASE, namespace="", transport=httpx.MockTransport(handler))

        with pytest.raises(EventPublishError) as caught:
            await publisher.publish(EventEnvelope(event_type="sys.user.created"))

        assert "sys.user.created" in str(caught.value)
        await publisher.aclose()

    async def test_non_200_becomes_publish_error(self) -> None:
        publisher = MsgEventPublisher(
            base_url=_BASE, namespace="", transport=httpx.MockTransport(lambda request: httpx.Response(502))
        )

        with pytest.raises(EventPublishError) as caught:
            await publisher.publish(EventEnvelope(event_type="sys.user.created"))

        assert "HTTP 502" in str(caught.value)
        await publisher.aclose()

    async def test_transactional_publish_uses_same_path(self) -> None:
        seen: ConcurrentStableList[httpx.Request] = ConcurrentStableList()

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"code": 0})

        publisher = MsgEventPublisher(base_url=_BASE, namespace="", transport=httpx.MockTransport(handler))

        await publisher.publish_transactional(EventEnvelope(event_type="sys.user.created"))
        await publisher.publish(EventEnvelope(event_type="sys.user.created"))

        # 第二次发布复用同一个客户端（惰性建连只发生一次）。
        assert len(seen) == 2
        assert str(seen[0].url).endswith(PUBLISH_PATH)
        await publisher.aclose()

    async def test_client_is_lazy_and_close_is_idempotent(self) -> None:
        publisher = MsgEventPublisher(base_url=_BASE, namespace="")

        assert publisher._client is None
        await publisher.aclose()
        assert publisher._client is None

    def test_default_timeout(self) -> None:
        assert DEFAULT_PUBLISH_TIMEOUT == 5.0
