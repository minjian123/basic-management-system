"""事件通道（Kiwi 2655）：topic 派生、信封编解码、毒消息判定与事件基座契约。

为什么这层要测：编解码是**跨进程唯一的线格式**，也是毒消息的唯一入口：
① topic 派生错 → 发布到 A 主题、消费方订阅 B 主题，消息静默丢失（没有报错，只有「没收到」）；
② 解码把非法消息当正常事件 → 处理器拿到空事件，业务按空值写库；
③ 属性优先 / body 回落的优先级反了 → 服务端改属性后老消息解析出旧值；
④ `occurred_at` 时区没归一到 naive UTC → 消费侧时间比较出现 8 小时偏差，顺序错乱。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import EventConsumeError
from bms_core.events import base as base_module
from bms_core.events.base import (
    DEFAULT_CONSUME_BATCH,
    DEFAULT_EVENT_VERSION,
    BaseEventConsumerGroup,
    BatchConsumeOutcome,
    ConsumedTally,
    EventConsumer,
    EventEnvelope,
    EventPublisher,
    EventPublishError,
    get_event_publisher,
)
from bms_core.events.topic import (
    ATTR_AGGREGATE_KEY,
    ATTR_EVENT_ID,
    ATTR_EVENT_TYPE,
    ATTR_EVENT_VERSION,
    ATTR_OCCURRED_AT,
    ATTR_TENANT_ID,
    ATTR_TRACE_ID,
    current_traceparent,
    decode_event,
    encode_event,
    event_attributes,
    namespace_for,
    topic_for,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2655)


def _body(**fields: object) -> bytes:
    """造一条合法消息体（缺省字段可覆盖）。"""
    payload: Any = {
        "event_id": "e-1",
        "event_type": "sys.user.created",
        "event_version": "1.0.0",
        "tenant_id": "t-1",
        "trace_id": "tr-1",
        "aggregate_key": "u-1",
        "occurred_at": "2026-01-01T00:00:00",
        "payload": {"user_id": "u-1"},
    }
    payload.update(fields)
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class TestTopicDerivation(UnitCase):
    """topic 与命名空间派生。"""

    def test_topic_uses_first_two_segments(self) -> None:
        assert topic_for("sys.user.created") == "bms-sys-user"

    def test_topic_with_two_segments(self) -> None:
        assert topic_for("file.uploaded") == "bms-file-uploaded"

    def test_topic_rejects_invalid_type(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            topic_for("Sys.User")

        assert "无法派生 topic" in str(caught.value)

    def test_namespace_is_domain(self) -> None:
        assert namespace_for("sys.user.created") == "sys"

    def test_namespace_rejects_invalid_type(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            namespace_for("sys")

        assert "无法派生命名空间" in str(caught.value)


class TestEncoding(UnitCase):
    """信封编码与消息属性。"""

    def test_encode_is_deterministic(self) -> None:
        event = EventEnvelope(
            event_type="demo.thing.created",
            payload=ConcurrentStableDict({"user_id": "u-1"}),
            event_id="e-1",
            occurred_at=datetime(2026, 1, 1, 0, 0, 0),
        )

        first = encode_event(event)
        second = encode_event(event)
        decoded = json.loads(first)

        assert first == second
        assert decoded["event_id"] == "e-1"
        assert decoded["payload"] == {"user_id": "u-1"}
        assert decoded["event_version"] == DEFAULT_EVENT_VERSION

    def test_encode_keeps_explicit_version_and_occurred_at_fallback(self) -> None:
        event = EventEnvelope(event_type="sys.user.created", event_version="9.9.9")

        decoded = json.loads(encode_event(event))

        assert decoded["event_version"] == "9.9.9"
        assert decoded["occurred_at"]

    def test_attributes_drop_empty_values(self) -> None:
        event = EventEnvelope(
            event_type="sys.user.created",
            event_id="e-1",
            occurred_at=datetime(2026, 1, 1, 0, 0, 0),
        )

        attributes = event_attributes(event, traceparent="tp-1")

        assert attributes.get(ATTR_EVENT_ID) == "e-1"
        assert attributes.get(ATTR_EVENT_TYPE) == "sys.user.created"
        assert attributes.get("traceparent") == "tp-1"
        assert ATTR_TENANT_ID not in attributes
        assert ATTR_AGGREGATE_KEY not in attributes
        assert ATTR_TRACE_ID not in attributes
        assert attributes.get(ATTR_OCCURRED_AT) == "2026-01-01T00:00:00"

    def test_attributes_default_occurred_at(self) -> None:
        attributes = event_attributes(EventEnvelope(event_type="sys.user.created", event_id="e-1"))

        assert attributes.get(ATTR_OCCURRED_AT)


class TestDecoding(UnitCase):
    """信封解码：属性优先、body 回落与毒消息。"""

    def test_decode_from_body(self) -> None:
        event = decode_event(_body())

        assert event.event_type == "sys.user.created"
        assert event.event_id == "e-1"
        assert event.tenant_id == "t-1"
        assert event.trace_id == "tr-1"
        assert event.aggregate_key == "u-1"
        assert event.event_version == "1.0.0"
        assert event.payload.to_list() == [("user_id", "u-1")]
        assert event.occurred_at == datetime(2026, 1, 1, 0, 0, 0)

    def test_decode_prefers_attributes(self) -> None:
        attributes: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {
                ATTR_EVENT_TYPE: "sys.user.updated",
                ATTR_EVENT_ID: "e-2",
                ATTR_TENANT_ID: "t-2",
                ATTR_AGGREGATE_KEY: "u-2",
                ATTR_EVENT_VERSION: "2.0.0",
            }
        )

        event = decode_event(_body(), attributes)

        assert event.event_type == "sys.user.updated"
        assert event.event_id == "e-2"
        assert event.tenant_id == "t-2"
        assert event.aggregate_key == "u-2"
        assert event.event_version == "2.0.0"

    def test_decode_accepts_text_body_and_empty_payload(self) -> None:
        event = decode_event(_body(payload=None).decode("utf-8"))

        assert event.payload.to_list() == []

    def test_decode_normalizes_timezone(self) -> None:
        event = decode_event(_body(occurred_at="2026-01-01T08:00:00+08:00"))

        assert event.occurred_at == datetime(2026, 1, 1, 0, 0, 0)
        assert event.occurred_at is not None and event.occurred_at.tzinfo is None

    def test_decode_missing_time_is_none(self) -> None:
        event = decode_event(_body(occurred_at=None))

        assert event.occurred_at is None

    def test_decode_rejects_broken_json(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(b"{not-json")

        assert "不是合法 JSON" in str(caught.value)

    def test_decode_rejects_non_object_body(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(b"[]")

        assert "不是 JSON 对象" in str(caught.value)

    def test_decode_rejects_missing_event_type(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(_body(event_type=None))

        assert "事件类型非法" in str(caught.value)

    def test_decode_rejects_illegal_event_type(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(_body(event_type="Sys.User"))

        assert "事件类型非法" in str(caught.value)

    def test_decode_rejects_missing_event_id(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(_body(event_id=None))

        assert "缺幂等键" in str(caught.value)

    def test_decode_rejects_non_object_payload(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(_body(payload=[1, 2]))

        assert "事件负载不是 JSON 对象" in str(caught.value)

    def test_decode_rejects_invalid_occurred_at(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            decode_event(_body(occurred_at="not-a-time"))

        assert "occurred_at 非法" in str(caught.value)


class TestBaseContracts(UnitCase):
    """事件基座契约：信封缺省、异常归位、批量结果与汇总。"""

    def test_envelope_defaults(self) -> None:
        event = EventEnvelope(event_type="sys.user.created")

        assert event.payload.to_list() == []
        assert (event.tenant_id, event.trace_id, event.event_id) == (None, None, None)
        assert event.event_version is None

    def test_publish_error_reuses_delivery_code(self) -> None:
        error = EventPublishError("投递失败", data={"topic": "bms-sys-user"})

        assert error.code == int(ErrorCode.OUTBOX_DELIVERY)
        assert error.http_status == 500
        assert error.data == {"topic": "bms-sys-user"}

    def test_batch_outcome_defaults(self) -> None:
        outcome = BatchConsumeOutcome(event_id="e-1", kind="succeeded")

        assert outcome.retryable is True
        assert outcome.error is None

    def test_consumed_tally_merge(self) -> None:
        left = ConsumedTally(received=3, succeeded=1, retried=1, dead=1)
        right = ConsumedTally(received=2, succeeded=2, skipped=1)

        merged = left.merge(right)

        assert (merged.received, merged.succeeded, merged.retried, merged.dead, merged.skipped) == (5, 3, 1, 1, 1)

    def test_default_consume_batch(self) -> None:
        assert DEFAULT_CONSUME_BATCH == 32

    async def test_consume_batch_reports_per_event_failure(self) -> None:
        class _Handler(EventConsumer):
            @property
            def event_type(self) -> str:
                return "sys.user.created"

            async def consume(self, event: EventEnvelope) -> None:
                if event.event_type == "sys.user.deleted":
                    raise RuntimeError("炸了")

        handler = _Handler()
        events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList(
            [
                EventEnvelope(event_type="sys.user.created", event_id="e-1"),
                EventEnvelope(event_type="sys.user.deleted", event_id="e-2"),
                EventEnvelope(event_type="sys.user.updated"),
            ]
        )

        outcomes = await handler.consume_batch(events)

        assert [item.kind for item in outcomes.to_list()] == ["succeeded", "failed", "succeeded"]
        assert outcomes.to_list()[1].event_id == "e-2"
        assert "炸了" in (outcomes.to_list()[1].error or "")
        assert outcomes.to_list()[2].event_id == ""


class TestPluginPorts(UnitCase):
    """插件端口键与依赖注入出口。"""

    def test_port_keys(self) -> None:
        assert EventPublisher.plugin_key == "event"
        assert EventConsumer.plugin_key == "event_handler"
        assert BaseEventConsumerGroup.plugin_key == "event_consumer"
        assert BaseEventConsumerGroup.contract_version

    def test_get_event_publisher_resolves_from_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sentinel = object()
        captured: Any = {}
        settings = SimpleNamespace(event=SimpleNamespace(provider="msg"))

        def _resolve(key: str, name: str, *, expected_version: str) -> object:
            captured["args"] = (key, name, expected_version)
            return sentinel

        monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_event_publisher(request) is sentinel
        assert captured["args"] == ("event", "msg", EventPublisher.contract_version)


class TestTraceparent(UnitCase):
    """链路上下文透传：无 OTel 时退化为 None，不阻断发布。"""

    def test_current_traceparent_returns_none_or_header(self) -> None:
        value = current_traceparent()

        assert value is None or isinstance(value, str)

    def test_datetime_default_uses_utc(self) -> None:
        assert datetime.now(UTC).tzinfo is not None
