"""审计链消费性能优化（Kiwi 3545）：分段计时、非审计组直方图、批量路径与分道边界。

为什么这层要测：01_05 把「逐条事务 / 逐条指标 / 同步等待」改成「分道 + 批量事务 + 批量去重 / 指标」，
任何一处回退都会让 P95 重新掉回 15 秒以上，且下列语义最易被性能改造破坏：
① 非审计组走默认批量路径时必须保留逐条耗时直方图，而不是只记批计数；
② 分段计时的各子段必须真实采集并在开关打开时输出完整字段、关闭时保持静默；
③ 批处理结果按原拉取顺序 ack，跨链并行不能打乱同一单元的 ack 顺序；
④ 计时采集器异常 / 嵌套上下文不得泄漏到下一批。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import EventConsumerSettings, Settings
from bms_core.events import msg_consumer as mc
from bms_core.events.base import (
    BatchConsumeOutcome,
    EventConsumer,
    EventEnvelope,
    observe_batch_phase,
    record_batch_phases,
)
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.events.msg_consumer import (
    MessageConsumer,
    MsgEventConsumerGroup,
    _BatchTiming,
    _ConsumerUnit,
    _GroupRuntime,
    _phase_collector,
    _Prepared,
)
from bms_core.msgclient.messaging.config import MessagingConfig
from bms_core.msgclient.messaging.consumer import (
    CONSUME_PATH,
    JOIN_PATH,
    Assignment,
    MsgConsumer,
    PollResult,
    ReceivedMessage,
)
from bms_core.msgclient.messaging.stats import ClientStats
from bms_core.msgclient.messaging.transport import ApiOutcome, ApiRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3545)


def _body(event_id: str = "e-1", *, event_type: str = "sys.user.created") -> bytes:
    """造一条合法消息体。"""
    raw: Any = {
        "event_id": event_id,
        "event_type": event_type,
        "event_version": "2.0.0",
        "payload": {"user_id": "u-1"},
    }
    return json.dumps(raw, ensure_ascii=False).encode("utf-8")


def _message(*, message_id: str = "m-1", event_id: str = "e-1") -> ReceivedMessage:
    """造一条拉取到的消息。"""
    return ReceivedMessage(
        message_id=message_id,
        topic="bms-sys-user",
        partition=0,
        offset=0,
        payload=_body(event_id),
        headers=ConcurrentStableFrozenDict({}),
    )


class _DefaultHandler(EventConsumer):
    """只实现 `consume` 的处理器（走缺省批量路径，用来验证直方图保留与失败隔离）。"""

    def __init__(self, *, fail_ids: ConcurrentStableFrozenList[str] | None = None) -> None:
        self.fail_ids: ConcurrentStableFrozenList[str] = fail_ids or ConcurrentStableFrozenList()
        self.consumed: ConcurrentStableList[str] = ConcurrentStableList()

    @property
    def event_type(self) -> str:
        return "sys.user.created"

    async def consume(self, event: EventEnvelope) -> None:
        self.consumed.add(event.event_id or "")
        if (event.event_id or "") in self.fail_ids:
            raise RuntimeError("单条失败")


class _RecordingHandler(EventConsumer):
    """覆盖 `consume_batch` 的处理器：回调内上报 commit 相位并返回逐条结果。"""

    def __init__(self, *, commit_seconds: float = 0.01, fail: bool = False) -> None:
        self.commit_seconds = commit_seconds
        self.fail = fail
        self.batches = 0

    @property
    def event_type(self) -> str:
        return "sys.user.created"

    async def consume(self, event: EventEnvelope) -> None:
        """单条路径（重试时用）。"""

    async def consume_batch(
        self, events: ConcurrentStableList[EventEnvelope]
    ) -> ConcurrentStableList[BatchConsumeOutcome]:
        self.batches += 1
        observe_batch_phase("commit", self.commit_seconds)
        observe_batch_phase("ignored", self.commit_seconds)
        if self.fail:
            raise RuntimeError("批量失败")
        return ConcurrentStableList(
            BatchConsumeOutcome(event_id=event.event_id or "", kind="succeeded") for event in events
        )


class _DelayedHandler(EventConsumer):
    """覆盖 `consume_batch`：首链等次链完成后返回，验证 ack 仍按拉取顺序。"""

    def __init__(self) -> None:
        self.second_done = asyncio.Event()

    @property
    def event_type(self) -> str:
        return "sys.user.created"

    async def consume(self, event: EventEnvelope) -> None:
        """单条路径。"""

    async def consume_batch(
        self, events: ConcurrentStableList[EventEnvelope]
    ) -> ConcurrentStableList[BatchConsumeOutcome]:
        if events and (events[0].event_id or "") == "e-1":
            await self.second_done.wait()
        elif events:
            self.second_done.set()
        return ConcurrentStableList(
            BatchConsumeOutcome(event_id=event.event_id or "", kind="succeeded") for event in events
        )


class _Dedup:
    """幂等替身：记录批量预判 / 标记调用。"""

    def __init__(self, seen: ConcurrentStableSet[str] | None = None) -> None:
        self.seen_ids: ConcurrentStableSet[str] = ConcurrentStableSet() if seen is None else seen
        self.remembered: ConcurrentStableList[str] = ConcurrentStableList()

    async def seen(self, *, group: str, event_id: str) -> bool:
        return event_id in self.seen_ids

    async def seen_many(
        self, *, group: str, event_ids: ConcurrentStableList[str]
    ) -> ConcurrentStableFrozenDict[str, bool]:
        return ConcurrentStableFrozenDict({event_id: event_id in self.seen_ids for event_id in event_ids})

    async def remember(self, *, group: str, event_id: str) -> None:
        self.remembered.add(event_id)
        self.seen_ids.add(event_id)

    async def remember_many(self, *, group: str, event_ids: ConcurrentStableList[str]) -> None:
        for event_id in event_ids:
            self.remembered.add(event_id)
            self.seen_ids.add(event_id)


class _Metrics:
    """指标替身：记录直方图与计数器。"""

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(
        self, name: str, *, value: float = 1.0, labels: ConcurrentStableDict[str, str] | None = None
    ) -> None:
        self.counters.add((name, value, labels or ConcurrentStableDict()))

    async def histogram(self, name: str, *, value: float, labels: ConcurrentStableDict[str, str] | None = None) -> None:
        self.histograms.add((name, value, labels or ConcurrentStableDict()))


class _DeadLetters:
    """死信替身（只记条数）。"""

    def __init__(self) -> None:
        self.entries: ConcurrentStableList[object] = ConcurrentStableList()

    async def record(self, entry: object) -> None:
        self.entries.add(entry)


class _FakeConsumer:
    """消费客户端替身：按队列返回轮询结果，空时回调停止组。"""

    def __init__(self, *, results: ConcurrentStableList[Any] | None = None) -> None:
        self.results: ConcurrentStableList[Any] = ConcurrentStableList() if results is None else results
        self.acks: ConcurrentStableList[str] = ConcurrentStableList()
        self.on_empty: Any = None
        self._assignment = Assignment(group="g", topic="t", consumer_id="c", partitions=ConcurrentStableFrozenList([0]))

    @property
    def assignment(self) -> Assignment:
        return self._assignment

    async def join(self) -> Assignment:
        return self._assignment

    async def poll(self, *, max_messages: int = 20, max_wait_ms: int = 30_000) -> PollResult:
        if not self.results:
            if self.on_empty is not None:
                self.on_empty()
            return PollResult(messages=ConcurrentStableFrozenList())
        return self.results.pop(0)

    async def ack(self, message: ReceivedMessage) -> object:
        self.acks.add(message.message_id)
        return None

    async def nack(self, message: ReceivedMessage, *, reason: str = "processing_failed") -> object:
        return None

    async def close(self) -> None:
        return None


def _settings(**overrides: object) -> Settings:
    """造一份独立配置。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "enabled": True,
            "host": "in_service",
            "poll_interval_seconds": 0.001,
            "long_poll_ms": 1000,
            "max_retries": 1,
            "retry_backoff_seconds": 0.0,
            "batch_size": 10,
            "commit_batch_size": 2,
            "tenant_refresh_seconds": 10,
            "timing_enabled": False,
        }
    )
    base.update(overrides.items())
    return Settings(event_consumer=EventConsumerSettings(**base))


def _group(
    monkeypatch: pytest.MonkeyPatch,
    *,
    handler: EventConsumer,
    settings: Settings | None = None,
    dedup: Any = None,
    metrics: Any = None,
    chain_key: Any = None,
) -> tuple[MsgEventConsumerGroup, _GroupRuntime]:
    """造已装载单组的消费运行时。"""
    del monkeypatch
    group = MsgEventConsumerGroup(
        settings=settings or _settings(),
        engine_registry=object(),
        endpoints=ConcurrentStableList(["http://msg:8000"]),
        tenant_directory=None,
        platform_tenant="platform",
        service="demo",
        dedup=dedup or _Dedup(),
        metrics=metrics,
        dead_letter_recorder=_DeadLetters(),
    )
    record = EventConsumerRecord(
        consumer="audit-chain",
        event_type=handler.event_type,
        handler_factory=lambda: handler,
        ordered=True,
        chain_key=chain_key,
        description="用例",
    )
    group.load(ConcurrentStableList([record]))
    runtime = group._groups.get("bms-audit-chain")
    assert runtime is not None
    return group, runtime


def _unit(consumer: MessageConsumer) -> _ConsumerUnit:
    """造一个消费单元。"""
    return _ConsumerUnit(
        tenant="platform", group="bms-audit-chain", namespace="sys", topic="bms-sys-user", consumer=consumer
    )


class _CaptureLogger:
    """日志替身：记录 `info` 结构化字段，其余级别忽略。"""

    def __init__(self) -> None:
        self.infos: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        self.infos.add((event, ConcurrentStableDict(fields)))

    def warning(self, *args: object, **kwargs: object) -> None:
        return None

    def error(self, *args: object, **kwargs: object) -> None:
        return None

    def debug(self, *args: object, **kwargs: object) -> None:
        return None


class TestBatchPhaseHook(UnitCase):
    """相位采集钩子：未启用空操作、启用后收集、上下文结束复位。"""

    def test_observe_without_recorder_is_noop(self) -> None:
        observe_batch_phase("commit", 1.0)

    def test_record_collects_and_resets(self) -> None:
        captured: ConcurrentStableList[tuple[str, float]] = ConcurrentStableList()

        with record_batch_phases(lambda name, seconds: captured.add((name, seconds))):
            observe_batch_phase("commit", 0.25)
            observe_batch_phase("other", 0.5)
        observe_batch_phase("commit", 1.0)

        assert captured.to_list() == [("commit", 0.25), ("other", 0.5)]


class TestDefaultBatchPath(UnitCase):
    """非审计组缺省批量路径：逐条调用 consume 并保留耗时直方图。"""

    async def test_default_path_keeps_histograms_and_isolates_failures(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _DefaultHandler(fail_ids=ConcurrentStableFrozenList(["e-1"]))
        metrics = _Metrics()
        dedup = _Dedup()
        group, runtime = _group(
            monkeypatch, handler=handler, settings=_settings(max_retries=0), dedup=dedup, metrics=metrics
        )
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList(
            [_message(message_id="m-1", event_id="e-1"), _message(message_id="m-2", event_id="e-2")]
        )
        consumer = _FakeConsumer()

        timing = await group._settle_batch(runtime, _unit(consumer), messages)

        assert timing.handler_seconds >= 0
        assert sorted(consumer.acks.to_list()) == ["m-1", "m-2"]
        assert dedup.remembered.to_list() == ["e-2"]
        results = sorted(str(item[2].get("result")) for item in metrics.histograms)
        assert results == ["failure", "success"]
        assert all(item[0] == mc._METRIC_DURATION for item in metrics.histograms)

    async def test_default_batch_helper_without_timing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _DefaultHandler()
        group, runtime = _group(monkeypatch, handler=handler)
        event = EventEnvelope(event_type="sys.user.created", event_id="e-1")

        outcomes = await group._run_default_batch(runtime, handler, ConcurrentStableList([event]), None)

        assert [item.kind for item in outcomes.to_list()] == ["succeeded"]


class TestSegmentedTiming(UnitCase):
    """分段计时：完整字段采集、相位收集与日志输出。"""

    async def test_settle_batch_accumulates_all_segments(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _RecordingHandler(commit_seconds=0.02)
        group, runtime = _group(
            monkeypatch,
            handler=handler,
            chain_key=lambda event: event.event_id or "",
        )
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList(
            [_message(message_id="m-1", event_id="e-1"), _message(message_id="m-2", event_id="e-2")]
        )

        timing = await group._settle_batch(runtime, _unit(_FakeConsumer()), messages)

        assert timing.decode_seconds >= 0
        assert timing.dedup_seconds >= 0
        assert timing.lane_wait_seconds >= 0
        assert timing.handler_seconds > 0
        assert timing.commit_seconds == pytest.approx(0.04, abs=0.03)
        assert timing.ack_seconds >= 0
        assert sorted(timing.lanes) == ["e-1", "e-2"]
        assert handler.batches == 2

    async def test_override_batch_failure_records_handler_time(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _RecordingHandler(fail=True)
        group, runtime = _group(monkeypatch, handler=handler)
        message = _message()
        prepared = _Prepared(
            message=message,
            event=EventEnvelope(event_type="sys.user.created", event_id="e-1"),
            handler=handler,
        )
        timing = _BatchTiming()

        outcomes = await group._consume_group(
            runtime,
            _unit(_FakeConsumer()),
            ConcurrentStableList([(0, prepared)]),
            timing=timing,
        )

        assert [item.kind for item in outcomes.to_list()] == ["failed"]
        assert timing.handler_seconds >= 0
        assert timing.commit_seconds == pytest.approx(0.02, abs=0.01)

    def test_phase_collector_ignores_non_commit(self) -> None:
        timing = _BatchTiming()
        collector = _phase_collector(timing)

        collector("other", 0.5)
        collector("commit", 0.25)

        assert timing.commit_seconds == 0.25

    async def test_run_unit_logs_full_segment_fields(self, monkeypatch: pytest.MonkeyPatch) -> None:
        logger = _CaptureLogger()
        monkeypatch.setattr(mc, "_LOGGER", SimpleNamespace(info=logger.info, warning=logger.warning))
        handler = _RecordingHandler()
        group, runtime = _group(
            monkeypatch,
            handler=handler,
            settings=_settings(commit_batch_size=1, timing_enabled=True),
            chain_key=lambda event: event.event_id or "",
        )
        messages = ConcurrentStableFrozenList(
            [_message(message_id="m-1", event_id="e-1"), _message(message_id="m-2", event_id="e-2")]
        )
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult(messages=messages)]))
        group._running = True
        consumer.on_empty = lambda: setattr(group, "_running", False)

        await asyncio.wait_for(group._run_unit(runtime, _unit(consumer)), timeout=2)

        events = [fields for event, fields in logger.infos if event == "event_consumer_batch_timing"]
        assert len(events) == 1
        fields = events[0]
        for key in (
            "records",
            "lanes",
            "poll_ms",
            "decode_ms",
            "dedup_ms",
            "lane_wait_ms",
            "handler_ms",
            "commit_ms",
            "ack_ms",
            "total_ms",
        ):
            assert key in fields
        assert fields["records"] == 2
        assert fields["lanes"] == 2
        assert float(str(fields["commit_ms"])) > 0


class TestAckOrderAndChunking(UnitCase):
    """批量收尾：ack 顺序、跨块计时累加与计时关闭时不输出日志。"""

    async def test_acks_follow_fetch_order(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _DelayedHandler()
        group, runtime = _group(monkeypatch, handler=handler, chain_key=lambda event: event.event_id or "")
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList(
            [_message(message_id="m-1", event_id="e-1"), _message(message_id="m-2", event_id="e-2")]
        )
        consumer = _FakeConsumer()

        await group._settle_batch(runtime, _unit(consumer), messages)

        assert consumer.acks.to_list() == ["m-1", "m-2"]

    async def test_absorb_merges_chunks_and_lanes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        first = _BatchTiming(decode_seconds=0.1, dedup_seconds=0.2, lane_wait_seconds=0.3)
        first.lanes.add("lane-1")
        second = _BatchTiming(
            decode_seconds=0.4,
            dedup_seconds=0.5,
            lane_wait_seconds=0.6,
            handler_seconds=0.7,
            commit_seconds=0.8,
            ack_seconds=0.9,
        )
        second.lanes.add("lane-2")
        second.lanes.add("lane-1")

        first.absorb(second)

        assert first.decode_seconds == pytest.approx(0.5)
        assert first.dedup_seconds == pytest.approx(0.7)
        assert first.lane_wait_seconds == pytest.approx(0.9)
        assert first.handler_seconds == pytest.approx(0.7)
        assert first.commit_seconds == pytest.approx(0.8)
        assert first.ack_seconds == pytest.approx(0.9)
        assert sorted(first.lanes) == ["lane-1", "lane-2"]

    async def test_timing_disabled_emits_no_timing_log(self, monkeypatch: pytest.MonkeyPatch) -> None:
        logger = _CaptureLogger()
        monkeypatch.setattr(mc, "_LOGGER", SimpleNamespace(info=logger.info, warning=logger.warning))
        handler = _RecordingHandler()
        group, runtime = _group(
            monkeypatch,
            handler=handler,
            settings=_settings(commit_batch_size=1, timing_enabled=False),
        )
        messages = ConcurrentStableFrozenList([_message()])
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult(messages=messages)]))
        group._running = True
        consumer.on_empty = lambda: setattr(group, "_running", False)

        await asyncio.wait_for(group._run_unit(runtime, _unit(consumer)), timeout=2)

        assert [event for event, _ in logger.infos if event == "event_consumer_batch_timing"] == []


class _PollTransport:
    """消息传输替身：按分区返回消息或永久挂起（模拟空分区的长轮询等待）。"""

    def __init__(self, *, hanging_partition: int | None = None, paused: bool = False) -> None:
        self.hanging_partition = hanging_partition
        self.paused = paused
        self.posts: ConcurrentStableList[ApiRequest] = ConcurrentStableList()
        self.cancelled = 0
        self.closed = False

    async def post(self, endpoint: str, request: ApiRequest) -> ApiOutcome:
        self.posts.add(request)
        if request.path == JOIN_PATH:
            data: Any = {
                "group": "g1",
                "topic": "demo",
                "consumer_id": "c-1",
                "partitions": [1, 2],
                "heartbeat_interval_ms": 10_000,
                "session_timeout_ms": 30_000,
            }
            return ApiOutcome(
                code=0,
                data=ConcurrentStableFrozenDict(data),
                payload_segments=ConcurrentStableFrozenList(),
            )
        if request.path != CONSUME_PATH:
            return ApiOutcome(code=0)
        partition = request.fields.get("partition")
        if partition == self.hanging_partition:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        message = {"message_id": f"m-{partition}", "partition": partition, "offset": 1}
        data = {"messages": [message], "paused": self.paused, "inflight_messages": 1, "inflight_bytes": 2}
        return ApiOutcome(
            code=0,
            data=ConcurrentStableFrozenDict(data),
            payload_segments=ConcurrentStableFrozenList([b"payload"]),
        )

    def headers(self) -> ConcurrentStableDict[str, str]:
        return ConcurrentStableDict()

    async def close(self) -> None:
        self.closed = True


async def _park_heartbeat(_ms: int) -> None:
    """停靠心跳时钟：让心跳循环挂起，避免测试替身被心跳请求干扰。"""
    await asyncio.Event().wait()


def _msg_consumer(transport: _PollTransport) -> MsgConsumer:
    """造真实消息客户端（接替身传输）。"""
    config = MessagingConfig(
        endpoints=ConcurrentStableFrozenList(["http://msg-a:8000"]),
        tenant="t1",
        clock=SimpleNamespace(now_ms=lambda: 0, sleep_ms=_park_heartbeat),
    )
    return MsgConsumer(
        config,
        transport,  # type: ignore[arg-type]
        ClientStats(),
        group="g1",
        namespace="ns",
        topic="demo",
        consumer_id="c-1",
    )


class TestConcurrentPartitionPoll(UnitCase):
    """多分区并发拉取：空分区挂起不阻塞有消息的分区，返回后取消其余挂起请求。"""

    async def test_message_returns_without_waiting_for_empty_partition(self) -> None:
        transport = _PollTransport(hanging_partition=1)
        consumer = _msg_consumer(transport)
        await consumer.join()

        result = await asyncio.wait_for(consumer.poll(max_wait_ms=60_000), timeout=2)
        assert [message.message_id for message in result.messages] == ["m-2"]
        assert result.partition == 2
        consume_partitions = sorted(
            int(str(request.fields.get("partition"))) for request in transport.posts if request.path == CONSUME_PATH
        )
        assert consume_partitions == [1, 2]
        # 返回时保留空分区的在途长轮询（不取消），关闭才清理，避免服务端挂起连接累积。
        assert transport.cancelled == 0
        await consumer.close()
        assert transport.cancelled == 1

    async def test_messages_from_multiple_partitions_are_merged(self) -> None:
        transport = _PollTransport(paused=True)
        consumer = _msg_consumer(transport)
        await consumer.join()

        result = await asyncio.wait_for(consumer.poll(max_wait_ms=60_000), timeout=2)
        await consumer.close()

        assert sorted(message.message_id for message in result.messages) == ["m-1", "m-2"]
        assert result.paused is True
        assert (result.inflight_messages, result.inflight_bytes) == (2, 4)

    async def test_reuses_pending_task_and_drops_stale_partition(self) -> None:
        transport = _PollTransport(hanging_partition=1)
        consumer = _msg_consumer(transport)
        await consumer.join()

        first = await asyncio.wait_for(consumer.poll(max_wait_ms=60_000), timeout=2)
        second = await asyncio.wait_for(consumer.poll(max_wait_ms=60_000), timeout=2)
        partition1_posts = sum(
            1
            for request in transport.posts
            if request.path == CONSUME_PATH and int(str(request.fields.get("partition"))) == 1
        )
        assert [message.message_id for message in first.messages] == ["m-2"]
        assert [message.message_id for message in second.messages] == ["m-2"]
        assert partition1_posts == 1
        assert consumer._assignment is not None
        consumer._assignment = replace(consumer._assignment, partitions=ConcurrentStableFrozenList([2]))
        third = await asyncio.wait_for(consumer.poll(max_wait_ms=60_000), timeout=2)
        assert [message.message_id for message in third.messages] == ["m-2"]
        assert transport.cancelled == 1
        await consumer.close()
