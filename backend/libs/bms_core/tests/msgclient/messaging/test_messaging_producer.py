"""消息生产端（Kiwi 2678）：校验与组装、本地幂等、重试改投与退避、批量窗口。

为什么这层要测：生产端决定「一条消息发几次、发到哪个节点」，判错的后果都在业务侧：

① 本地幂等表不生效 → 同一条消息重投变两条（服务端没有发布幂等）；
② 幂等表命中却仍发请求 → 去重只是记账，防不住重复；
③ 结果未知（提交超时）默认重试 → 服务端可能已落盘，重试即重复写；
④ `350033` 不换地址 → 一直打非 leader 节点，重试再多也没用；
⑤ 改投不限次 / 不设最小间隔 → 视图抖动时打成循环；
⑥ 批量不按原下标归位 → 调用方拿到的成功 / 失败与入参对不上。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.msgclient.messaging.codes import rule_for_publish
from bms_core.msgclient.messaging.config import MessagingConfig
from bms_core.msgclient.messaging.errors import ClientAction, MsgClientError
from bms_core.msgclient.messaging.producer import (
    ACKS_VALUES,
    KEY_MAX_LENGTH,
    PUBLISH_PATH,
    MsgProducer,
    OutgoingMessage,
    PublishAck,
)
from bms_core.msgclient.messaging.stats import ClientStats
from bms_core.msgclient.messaging.transport import ApiOutcome, ApiRequest
from bms_core.msgclient.retry import JitterMode, RetryPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2678)

_A = "http://msg-a:8000"
_B = "http://msg-b:8000"


class _Clock:
    """虚拟时钟：`sleep_ms` 只推进时刻并记序列（退避不真等）。"""

    def __init__(self) -> None:
        self.current = 0
        self.sleeps: ConcurrentStableList[int] = ConcurrentStableList()

    def now_ms(self) -> int:
        return self.current

    async def sleep_ms(self, ms: int) -> None:
        self.sleeps.append(ms)
        self.current += ms


class _Jitter:
    """抖动源替身：恒返回下界。"""

    def uniform(self, low: int, high: int) -> int:
        return low


class _Transport:
    """传输替身：按脚本依次回结果或抛错，并记录「发到哪个地址、发了什么」。"""

    def __init__(self, *script: ApiOutcome | BaseException) -> None:
        self.script: ConcurrentStableList[ApiOutcome | BaseException] = ConcurrentStableList(script)
        self.posts: ConcurrentStableList[tuple[str, ApiRequest]] = ConcurrentStableList()
        self.closed = False

    async def post(self, endpoint: str, request: ApiRequest) -> ApiOutcome:
        self.posts.append((endpoint, request))
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def headers(self) -> ConcurrentStableDict[str, str]:
        return ConcurrentStableDict()

    async def close(self) -> None:
        self.closed = True


def _config() -> MessagingConfig:
    """造最小合法配置（并发窗口 2、一次重试、无抖动）。"""
    return MessagingConfig(
        endpoints=ConcurrentStableFrozenList([_A]),
        tenant="t1",
        publish_concurrency=2,
        retry=RetryPolicy(max_retries=1, base_ms=10, multiplier=2, cap_ms=100, jitter=JitterMode.NONE),
        jitter=_Jitter(),
    )


def _producer(transport: _Transport, *, clock: _Clock | None = None, **overrides: Any) -> MsgProducer:
    """造生产端（配置按需覆盖）。"""
    config = replace(_config(), clock=clock if clock is not None else _Clock(), **overrides)
    return MsgProducer(config, transport, ClientStats())  # type: ignore[arg-type]


def _message(**overrides: Any) -> OutgoingMessage:
    """造一条待发布消息。"""
    fields: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
        {"namespace": "ns", "topic": "demo", "payload": b"hi"}
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return OutgoingMessage(**dict(fields.items()))


def _ok(**data: Any) -> ApiOutcome:
    """造成功结果。"""
    return ApiOutcome(code=0, data=ConcurrentStableFrozenDict(data))


def _error(
    code: int, *, retry_after_ms: int | None = None, data: ConcurrentStableDict[str, Any] | None = None
) -> MsgClientError:
    """按发布端码表造一个错误（动作与类别取自码表，不手写判定）。"""
    rule = rule_for_publish(code)
    return MsgClientError(
        code=code,
        category=rule.category,
        action=rule.action,
        message="服务端提示",
        data=ConcurrentStableFrozenDict(data if data is not None else ConcurrentStableDict()),
        outcome_unknown=rule.outcome_unknown,
        retry_after_ms=retry_after_ms,
    )


class TestValidation(UnitCase):
    """发布前校验：明显的错在本地先暴露。"""

    async def test_empty_namespace_or_topic_is_rejected(self) -> None:
        producer = _producer(_Transport())

        for field in ("namespace", "topic"):
            with pytest.raises(ParamError):
                await producer.publish(_message(**{field: "  "}))

    async def test_invalid_acks_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            await _producer(_Transport()).publish(_message(acks="0"))

    async def test_too_long_key_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            await _producer(_Transport()).publish(_message(key="k" * (KEY_MAX_LENGTH + 1)))

    def test_ack_values_are_closed_set(self) -> None:
        assert list(ACKS_VALUES) == ["1", "all"]


class TestRequestAssembly(UnitCase):
    """请求组装：必填四项 + 可选六项按有无出现。"""

    def test_minimal_fields(self) -> None:
        request = _producer(_Transport()).request(_message())

        assert (request.path, request.frame_type) == (PUBLISH_PATH, 1)
        assert set(request.fields) == {"namespace", "topic", "headers", "acks"}
        assert request.fields["acks"] == "1"
        assert request.payload == b"hi"

    def test_optional_fields_are_copied(self) -> None:
        request = _producer(_Transport()).request(
            _message(
                key="k1",
                delay_level="1s",
                content_type="text/plain",
                trace_id="t-1",
                span_id="s-1",
                trace_flags="1",
            )
        )

        assert request.fields["key"] == "k1"
        assert request.fields["delay_level"] == "1s"
        assert (request.fields["trace_id"], request.fields["span_id"]) == ("t-1", "s-1")

    def test_idempotency_key_goes_into_message_headers(self) -> None:
        request = _producer(_Transport()).request(
            _message(idempotency_key="idem-1", headers=ConcurrentStableFrozenDict({"k": "v"}))
        )

        # 幂等键放消息头（随消息落库、消费侧能读到），不放 HTTP 头。
        headers = request.fields["headers"]
        assert isinstance(headers, ConcurrentStableDict)
        assert headers["x-msg-idem-key"] == "idem-1"
        assert headers["k"] == "v"


class TestPublishSuccess(UnitCase):
    """成功路径：回执还原与计数。"""

    async def test_ack_is_taken_from_response(self) -> None:
        transport = _Transport(_ok(message_id="m-1", log_id="l-1", topic="demo", partition=4, offset=9, deliver_at="t"))
        producer = _producer(transport)

        ack = await producer.publish(_message())

        assert (ack.message_id, ack.log_id, ack.partition, ack.offset) == ("m-1", "l-1", 4, 9)
        assert ack.deliver_at == "t"
        assert ack.deduplicated is False
        assert producer.stats.snapshot() == {"requests_total{op=publish}": 1}

    async def test_ack_falls_back_to_message_topic(self) -> None:
        ack = await _producer(_Transport(_ok())).publish(_message(topic="mine"))

        assert (ack.message_id, ack.log_id, ack.topic, ack.partition) == ("", "", "mine", 0)
        assert ack.offset is None

    async def test_non_integer_partition_falls_back_to_zero(self) -> None:
        ack = await _producer(_Transport(_ok(partition="4"))).publish(_message())

        assert ack.partition == 0


class TestErrorOutcome(UnitCase):
    """错误结果（`code` 非 0）也要按码表分类抛出，而不是当成空回执。"""

    async def test_error_outcome_is_raised_with_code_table(self) -> None:
        transport = _Transport(ApiOutcome(code=350005, message="限流", retry_after_ms=300))
        producer = _producer(transport, retry=RetryPolicy(max_retries=0, jitter=JitterMode.NONE))

        with pytest.raises(MsgClientError) as caught:
            await producer.publish(_message())

        assert caught.value.code == 350005
        assert caught.value.action is ClientAction.RETRY
        assert caught.value.retry_after_ms == 300


class TestIdempotency(UnitCase):
    """本地幂等表：命中不发请求、过期重发、超容量淘汰。"""

    async def test_second_publish_is_deduplicated(self) -> None:
        transport = _Transport(_ok(message_id="m-1", topic="demo", partition=1))
        clock = _Clock()
        producer = _producer(transport, clock=clock)
        message = _message(idempotency_key="idem-1")

        first = await producer.publish(message)
        second = await producer.publish(message)

        assert len(transport.posts) == 1
        assert first.deduplicated is False
        assert second.deduplicated is True
        assert second.message_id == "m-1"
        assert "dedup_hits_total" in producer.stats.snapshot()

    async def test_expired_entry_is_published_again(self) -> None:
        transport = _Transport(_ok(message_id="m-1"), _ok(message_id="m-2"))
        clock = _Clock()
        producer = _producer(transport, clock=clock, idempotency_ttl_ms=100)
        message = _message(idempotency_key="idem-1")

        await producer.publish(message)
        clock.current = 100
        second = await producer.publish(message)

        assert len(transport.posts) == 2
        assert second.message_id == "m-2"

    async def test_capacity_evicts_oldest_entry(self) -> None:
        transport = _Transport(_ok(message_id="m-1"), _ok(message_id="m-2"), _ok(message_id="m-3"))
        producer = _producer(transport, idempotency_capacity=1)

        await producer.publish(_message(idempotency_key="idem-1"))
        await producer.publish(_message(idempotency_key="idem-2"))
        await producer.publish(_message(idempotency_key="idem-1"))

        # 容量 1：第一个键已被淘汰，第三次必须真发。
        assert len(transport.posts) == 3

    async def test_without_key_is_never_deduplicated(self) -> None:
        transport = _Transport(_ok(), _ok())
        producer = _producer(transport)

        await producer.publish(_message())
        await producer.publish(_message())

        assert len(transport.posts) == 2


class TestFailureHandling(UnitCase):
    """失败处置：重试 / 改投 / 抛出的判定与等待计算。"""

    async def test_retryable_error_retries_then_succeeds(self) -> None:
        transport = _Transport(_error(350005), _ok(message_id="m-1"))
        clock = _Clock()
        producer = _producer(transport, clock=clock)

        ack = await producer.publish(_message())

        assert ack.message_id == "m-1"
        assert clock.sleeps == [10]
        assert "retries_total{op=publish,reason=350005}" in producer.stats.snapshot()

    async def test_retries_exhausted_raises(self) -> None:
        transport = _Transport(_error(350005), _error(350005))
        producer = _producer(transport)

        with pytest.raises(MsgClientError) as caught:
            await producer.publish(_message())

        assert caught.value.code == 350005
        assert "errors_total{code=350005}" in producer.stats.snapshot()

    async def test_leader_change_redirects_to_mapped_address(self) -> None:
        transport = _Transport(_error(350033, data=ConcurrentStableDict({"leader": "msg-2"})), _ok(message_id="m-1"))
        producer = _producer(
            transport,
            endpoints=ConcurrentStableFrozenList([_A]),
            node_addresses=ConcurrentStableFrozenDict({"msg-2": _B}),
        )

        await producer.publish(_message())

        assert [endpoint for endpoint, _ in transport.posts] == [_A, _B]
        assert "redirects_total{reason=350033}" in producer.stats.snapshot()

    async def test_redirect_limit_is_enforced(self) -> None:
        transport = _Transport(_error(350033), _error(350033))
        producer = _producer(transport, max_redirects=1)

        with pytest.raises(MsgClientError):
            await producer.publish(_message())

        assert len(transport.posts) == 2

    async def test_leader_without_address_mapping_falls_back_to_polling(self) -> None:
        transport = _Transport(_error(350033, data=ConcurrentStableDict({"leader": "unknown"})), _ok(message_id="m-1"))
        producer = _producer(transport, endpoints=ConcurrentStableFrozenList([_A]))

        await producer.publish(_message())

        # 没有节点地址表：改投仍走轮询（不能因为 leader 不认识就不发）。
        assert [endpoint for endpoint, _ in transport.posts] == [_A, _A]

    async def test_outcome_unknown_retries_only_when_enabled(self) -> None:
        transport = _Transport(_error(350032), _ok(message_id="m-1"))

        with pytest.raises(MsgClientError):
            await _producer(transport).publish(_message())

        assert len(transport.posts) == 1

        retrying = _Transport(_error(350032), _ok(message_id="m-1"))
        ack = await _producer(retrying, retry_ambiguous=True).publish(_message())

        assert ack.message_id == "m-1"
        assert len(retrying.posts) == 2

    async def test_retry_after_is_capped(self) -> None:
        transport = _Transport(_error(350005, retry_after_ms=5_000), _ok(message_id="m-1"))
        clock = _Clock()

        await _producer(transport, clock=clock).publish(_message())

        # 建议间隔不能超过退避封顶（100ms）：否则一次限流把客户端按在地上五秒。
        assert clock.sleeps == [100]

    async def test_redirect_delay_respects_min_interval(self) -> None:
        transport = _Transport(_error(350033), _ok(message_id="m-1"))
        clock = _Clock()

        await _producer(transport, clock=clock, refresh_min_interval_ms=200).publish(_message())

        assert clock.sleeps == [200]


class TestBatch(UnitCase):
    """批量发布：按原下标归位、独立成败、快速失败。"""

    async def test_all_succeed(self) -> None:
        transport = _Transport(_ok(message_id="m-1"), _ok(message_id="m-2"))
        producer = _producer(transport)

        result = await producer.publish_many(
            ConcurrentStableList([_message(idempotency_key="a"), _message(idempotency_key="b")])
        )

        assert [item.index for item in result.succeeded] == [0, 1]
        assert result.failed == []
        assert result.requested == 2

    async def test_one_failure_does_not_stop_others(self) -> None:
        transport = _Transport(_ok(message_id="m-1"), _error(350001), _ok(message_id="m-3"))
        producer = _producer(transport, publish_concurrency=1)

        result = await producer.publish_many(ConcurrentStableList([_message(), _message(), _message()]))

        assert [item.index for item in result.succeeded] == [0, 2]
        assert [item.index for item in result.failed] == [1]
        assert result.failed[0].error is not None
        assert result.failed[0].cancelled is False

    async def test_fail_fast_cancels_remaining_items(self) -> None:
        transport = _Transport(_ok(message_id="m-1"), _error(350001))
        producer = _producer(transport, publish_concurrency=1)

        result = await producer.publish_many(ConcurrentStableList([_message(), _message(), _message()]), fail_fast=True)

        assert [item.index for item in result.succeeded] == [0]
        cancelled = [item for item in result.failed if item.cancelled]
        # 未开始的条目要显式标「取消」，不能悄悄消失。
        assert [item.index for item in cancelled] == [2]
        assert cancelled[0].error is None

    async def test_empty_batch(self) -> None:
        result = await _producer(_Transport()).publish_many(ConcurrentStableList())

        assert (result.requested, result.succeeded, result.failed) == (0, [], [])


class TestClose(UnitCase):
    """关闭传输层。"""

    async def test_close_closes_transport(self) -> None:
        transport = _Transport()
        producer = _producer(transport)

        await producer.close()

        assert transport.closed is True

    def test_ack_type_is_value_object(self) -> None:
        ack = PublishAck(message_id="m", log_id="l", topic="t", partition=0)

        assert (ack.offset, ack.deliver_at, ack.deduplicated) == (None, None, False)


class TestActionClassification(UnitCase):
    """动作分类是重试 / 改投判定的唯一来源（这里固定一条最容易错的）。"""

    async def test_storage_watermark_is_not_retried(self) -> None:
        # 350022 类别是瞬时，但动作是人工：退避解决不了存储水位，重试只会放大写入。
        transport = _Transport(_error(350022))

        with pytest.raises(MsgClientError) as caught:
            await _producer(transport).publish(_message())

        assert caught.value.action is ClientAction.FATAL
        assert len(transport.posts) == 1
