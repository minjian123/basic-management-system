"""消息消费端（Kiwi 2679）：入组与心跳、拉取轮转与重入、确认与拒绝、分配与消息还原。

为什么这层要测：消费端跟的是「服务端主导的分配」，跟错的后果是「消息不动」或「重复消费」：

① 分配为空时直接取分区 → `ZeroDivisionError`（重平衡窗口内新成员必然遇到）；
② 成员失效不自动重入 → 分区易主后本实例永远拉到空批，看起来像「服务端不推消息」；
③ 重入后仍按旧分区号拉 → 拉的是别人的分区，服务端拒绝或拉到空；
④ 重入后无限重试 → 服务端持续拒绝时打成紧循环；
⑤ 心跳间隔自造 → 与服务端 `session_timeout_ms` 打架，成员被判定超时、分区反复易主；
⑥ 帧通道的切片没优先 → 消息体被当成 base64 再解一次，得到乱码。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
import base64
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
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.messaging.config import MessagingConfig
from bms_core.msgclient.messaging.consumer import (
    CONSUME_PATH,
    JOIN_PATH,
    LEAVE_PATH,
    MAX_FETCH_MESSAGES,
    MAX_WAIT_LIMIT_MS,
    Assignment,
    MsgConsumer,
    ReceivedMessage,
)
from bms_core.msgclient.messaging.errors import ClientAction, MsgClientError
from bms_core.msgclient.messaging.stats import ClientStats
from bms_core.msgclient.messaging.transport import ApiOutcome, ApiRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2679)

_A = "http://msg-a:8000"
_B = "http://msg-b:8000"


class _Clock:
    """虚拟时钟。"""

    def __init__(self) -> None:
        self.current = 0
        self.sleeps: ConcurrentStableList[int] = ConcurrentStableList()

    def now_ms(self) -> int:
        return self.current

    async def sleep_ms(self, ms: int) -> None:
        self.sleeps.append(ms)
        self.current += ms


class _ParkingClock(_Clock):
    """心跳任务的停靠时钟：`sleep_ms` 一直挂住，由 `close()` 取消。"""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()

    async def sleep_ms(self, ms: int) -> None:
        self.sleeps.append(ms)
        await self.gate.wait()


class _ClosingClock(_Clock):
    """心跳循环用：第一次 sleep 放行一次心跳，第二次 sleep 时标记关闭（循环随即退出）。"""

    def __init__(self, owner: MsgConsumer) -> None:
        super().__init__()
        self._owner = owner

    async def sleep_ms(self, ms: int) -> None:
        self.sleeps.append(ms)
        if len(self.sleeps) >= 2:
            self._owner._closed = True


class _Transport:
    """传输替身：按脚本依次回结果或抛错，并记录请求。"""

    def __init__(self, *script: ApiOutcome | BaseException) -> None:
        self.script: ConcurrentStableList[ApiOutcome | BaseException] = ConcurrentStableList(script)
        self.posts: ConcurrentStableList[tuple[str, ApiRequest]] = ConcurrentStableList()
        self.closed = False

    async def post(self, endpoint: str, request: ApiRequest) -> ApiOutcome:
        self.posts.append((endpoint, request))
        if not self.script and request.path == LEAVE_PATH:
            # 离组是收尾请求：不要求每个用例都为它预留脚本条目。
            return ApiOutcome(code=0)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def headers(self) -> ConcurrentStableDict[str, str]:
        return ConcurrentStableDict()

    async def close(self) -> None:
        self.closed = True


def _config(*, endpoints: tuple[str, str] = (_A, _B), clock: _Clock | None = None) -> MessagingConfig:
    """造最小合法配置（两实例地址，便于断言轮询）。"""
    return MessagingConfig(
        endpoints=ConcurrentStableFrozenList(endpoints),
        tenant="t1",
        clock=clock if clock is not None else _Clock(),
    )


def _consumer(
    transport: _Transport,
    *,
    clock: _Clock | None = None,
    endpoints: tuple[str, str] = (_A, _B),
) -> MsgConsumer:
    """造消费端（未入组）。"""
    return MsgConsumer(
        _config(endpoints=endpoints, clock=clock),
        transport,  # type: ignore[arg-type]
        ClientStats(),
        group="g1",
        namespace="ns",
        topic="demo",
        consumer_id="c-1",
    )


def _ok(
    data: ConcurrentStableDict[str, Any] | None = None,
    *,
    segments: ConcurrentStableList[bytes] | None = None,
) -> ApiOutcome:
    """造成功结果。"""
    return ApiOutcome(
        code=0,
        data=ConcurrentStableFrozenDict(data or ConcurrentStableDict()),
        payload_segments=ConcurrentStableFrozenList(segments or ConcurrentStableList()),
    )


def _fail(code: int) -> ApiOutcome:
    """造「服务端拒绝」的结果（`code` 非 0，按码表分类）。"""
    return ApiOutcome(code=code)


def _assignment(**overrides: Any) -> ConcurrentStableDict[str, Any]:
    """造入组 / 心跳的响应 data。"""
    data: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
        {
            "group": "g1",
            "topic": "demo",
            "consumer_id": "c-1",
            "generation": 1,
            "state": "stable",
            "partitions": [1, 2],
            "member_count": 1,
            "heartbeat_interval_ms": 5000,
            "session_timeout_ms": 15000,
        }
    )
    for key, value in overrides.items():
        data.set(key, value)
    return data


class TestJoin(UnitCase):
    """入组：写分配、启动心跳任务、失败映射。"""

    async def test_join_sets_assignment_and_starts_heartbeat(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()))
        consumer = _consumer(transport, clock=clock)

        assignment = await consumer.join()

        assert assignment.partitions == [1, 2]
        assert consumer.assignment is assignment
        assert consumer._heartbeat_task is not None
        assert "join_total" in consumer.stats.snapshot()
        assert transport.posts[0][1].path == JOIN_PATH
        await consumer.close()

    async def test_second_join_reuses_heartbeat_task(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok(_assignment(generation=2)))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()
        task = consumer._heartbeat_task

        again = await consumer.join()

        assert consumer._heartbeat_task is task
        assert again.generation == 2
        await consumer.close()

    async def test_join_after_close_is_rejected(self) -> None:
        consumer = _consumer(_Transport(_ok(_assignment())), clock=_ParkingClock())
        await consumer.close()

        with pytest.raises(ParamError):
            await consumer.join()

    async def test_join_failure_maps_through_code_table(self) -> None:
        consumer = _consumer(_Transport(_fail(350013)), clock=_ParkingClock())

        with pytest.raises(MsgClientError) as caught:
            await consumer.join()

        assert caught.value.code == 350013
        assert caught.value.action is ClientAction.FATAL
        assert caught.value.category is ErrorCategory.BUSINESS_REJECT


class TestPollValidation(UnitCase):
    """拉取前置校验：不入组不拉、参数越界即拒、关闭后即拒。"""

    async def test_poll_before_join_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            await _consumer(_Transport()).poll()

    async def test_poll_with_empty_assignment_is_rejected(self) -> None:
        consumer = _consumer(_Transport(_ok(_assignment(partitions=[]))), clock=_ParkingClock())
        await consumer.join()

        with pytest.raises(ParamError):
            await consumer.poll()

        await consumer.close()

    async def test_out_of_range_arguments_are_rejected(self) -> None:
        consumer = _consumer(_Transport(_ok(_assignment())), clock=_ParkingClock())
        await consumer.join()

        for kwargs in (
            {"max_messages": 0},
            {"max_messages": MAX_FETCH_MESSAGES + 1},
            {"max_wait_ms": -1},
            {"max_wait_ms": MAX_WAIT_LIMIT_MS + 1},
        ):
            with pytest.raises(ParamError):
                await consumer.poll(**kwargs)

        await consumer.close()

    async def test_poll_after_close_is_rejected(self) -> None:
        consumer = _consumer(_Transport(_ok(_assignment())), clock=_ParkingClock())
        await consumer.join()
        await consumer.close()

        with pytest.raises(ParamError):
            await consumer.poll()


class TestPoll(UnitCase):
    """拉取：多分区并发、成员失效重入一次、重平衡空分配。"""

    async def test_polls_all_assigned_partitions_concurrently(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment()),
            _ok({"messages": [{"message_id": "m-1", "offset": 1}]}),
            _ok({}),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        consume_posts = [request for _endpoint, request in transport.posts if request.path == CONSUME_PATH]
        assert sorted(request.fields["partition"] for request in consume_posts) == [1, 2]
        assert [message.message_id for message in result.messages] == ["m-1"]
        await consumer.close()

    async def test_member_lost_rejoins_once_and_uses_new_partition(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _fail(350014),
            _ok(_assignment(partitions=[7], generation=2)),
            _ok({}),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        assert result.partition == 7
        # 重入一次并改拉新分配的分区（否则拉的是别人的分区）。
        assert "rejoin_total" in consumer.stats.snapshot()
        assert len(transport.posts) == 4
        await consumer.close()

    async def test_rebalance_with_empty_assignment_returns_empty_batch(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _fail(350014),
            _ok(_assignment(partitions=[], generation=2)),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        # 重平衡窗口内新分配可能暂时为空：返回空批交给调用方退避，不能取分区（会除零）。
        assert result.messages == []
        assert result.partition == 0
        await consumer.close()

    async def test_second_member_lost_is_raised(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _fail(350014),
            _ok(_assignment(partitions=[7], generation=2)),
            _fail(350014),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        with pytest.raises(MsgClientError) as caught:
            await consumer.poll()

        assert caught.value.action is ClientAction.REFRESH
        await consumer.close()

    async def test_poll_result_carries_backpressure_facts(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])), _ok({"paused": True, "inflight_messages": 3, "inflight_bytes": 9})
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        assert (result.paused, result.inflight_messages, result.inflight_bytes) == (True, 3, 9)
        await consumer.close()

    async def test_partition_generic_error_is_raised(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            RuntimeError("网络炸了"),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        with pytest.raises(RuntimeError, match="网络炸了"):
            await consumer.poll()

        await consumer.close()

    async def test_non_refresh_client_error_is_raised(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _fail(350001),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        with pytest.raises(MsgClientError) as caught:
            await consumer.poll()

        assert caught.value.code == 350001
        await consumer.close()


class TestAckNack(UnitCase):
    """确认与拒绝：位点、批量、原因校验。"""

    async def test_ack_returns_committed_offset(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok({"committed_offset": 8}))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.ack(ReceivedMessage(message_id="m-1", topic="demo", partition=1, offset=7))

        assert result.committed_offset == 8
        request = transport.posts[1][1]
        assert (request.fields["partition"], request.fields["offset"]) == (1, 7)
        await consumer.close()

    async def test_ack_many_returns_last_offset(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok({"committed_offset": 2}), _ok({"committed_offset": 3}))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()
        messages = ConcurrentStableList(
            [
                ReceivedMessage(message_id="m-1", topic="demo", partition=1, offset=1),
                ReceivedMessage(message_id="m-2", topic="demo", partition=1, offset=2),
            ]
        )

        assert (await consumer.ack_many(messages)).committed_offset == 3
        assert (await consumer.ack_many(ConcurrentStableList())).committed_offset == 0
        assert len(transport.posts) == 3
        await consumer.close()

    async def test_nack_carries_reason(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok({"committed_offset": 5}))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        await consumer.nack(
            ReceivedMessage(message_id="m-1", topic="demo", partition=1, offset=4), reason="schema_invalid"
        )

        assert transport.posts[1][1].fields["reason"] == "schema_invalid"
        await consumer.close()

    async def test_invalid_nack_reason_is_rejected(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment())), clock=clock)
        await consumer.join()

        with pytest.raises(ParamError):
            await consumer.nack(ReceivedMessage(message_id="m-1", topic="demo", partition=1, offset=1), reason="oops")

        await consumer.close()

    async def test_ack_after_close_is_rejected(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment())), clock=clock)
        await consumer.join()
        await consumer.close()

        with pytest.raises(ParamError):
            await consumer.ack(ReceivedMessage(message_id="m-1", topic="demo", partition=1, offset=1))


class TestAssignmentParsing(UnitCase):
    """分配还原：分区列表容错与缺省回落。"""

    async def test_partitions_non_list_becomes_empty(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment(partitions="oops"))), clock=clock)

        assignment = await consumer.join()

        assert assignment.partitions == []
        await consumer.close()

    async def test_non_integer_partition_becomes_minus_one(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment(partitions=[1, "x"]))), clock=clock)

        assignment = await consumer.join()

        assert list(assignment.partitions) == [1, -1]
        await consumer.close()

    def test_default_assignment_has_no_partitions(self) -> None:
        assignment = Assignment(group="g1", topic="demo", consumer_id="c-1")

        assert assignment.partitions == []
        assert (assignment.heartbeat_interval_ms, assignment.session_timeout_ms) == (10_000, 30_000)

    async def test_identifiers_fall_back_to_self(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(
            _Transport(_ok({"partitions": [0], "heartbeat_interval_ms": "x", "session_timeout_ms": "y"})),
            clock=clock,
        )

        assignment = await consumer.join()

        assert (assignment.group, assignment.topic, assignment.consumer_id) == ("g1", "demo", "c-1")
        assert (assignment.heartbeat_interval_ms, assignment.session_timeout_ms) == (10_000, 30_000)
        await consumer.close()


class TestMessageParsing(UnitCase):
    """消息还原：帧切片优先、否则 base64；缺字段按缺省。"""

    async def test_frame_segments_take_precedence(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _ok(
                {"messages": [{"message_id": "m-1", "partition": 1, "offset": 3, "payload": "aWdnb3JlZA=="}]},
                segments=ConcurrentStableList([b"raw"]),
            ),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        # 帧通道已给原始字节：不能再按 base64 解一次（会得到乱码）。
        assert result.messages[0].payload == b"raw"
        await consumer.close()

    async def test_base64_payload_is_decoded(self) -> None:
        encoded = base64.b64encode(b"hello").decode("ascii")
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])), _ok({"messages": [{"message_id": "m-1", "payload": encoded}]})
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        message = (await consumer.poll()).messages[0]

        assert message.payload == b"hello"
        # 缺省：分区取本次拉取分区、投递次数 1、压缩 none。
        assert (message.partition, message.delivery_count, message.compression) == (1, 1, "none")
        await consumer.close()

    async def test_incomplete_message_falls_back(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _ok(
                {
                    "messages": [
                        {"partition": 2, "offset": 1, "key": "k", "headers": {"h": 1}, "compression": "gzip"},
                    ]
                }
            ),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        message = (await consumer.poll()).messages[0]

        assert (message.message_id, message.topic, message.partition) == ("", "demo", 2)
        assert message.headers == {"h": "1"}
        assert message.key == "k"
        assert message.compression == "gzip"
        await consumer.close()

    async def test_non_mapping_items_are_skipped(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])),
            _ok({"messages": ["oops", {"message_id": "m-1", "offset": 1}], "inflight_messages": 1}),
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        result = await consumer.poll()

        assert [message.message_id for message in result.messages] == ["m-1"]
        await consumer.close()

    async def test_optional_fields_keep_none(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(
            _ok(_assignment(partitions=[1])), _ok({"messages": [{"message_id": "m-1", "offset": 1}]})
        )
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        message = (await consumer.poll()).messages[0]

        assert (message.key, message.uncompressed_len, message.trace_id) == (None, None, None)
        assert message.headers == {}
        await consumer.close()


class TestHeartbeat(UnitCase):
    """心跳：间隔口径、单次心跳、循环容错。"""

    async def test_delay_defaults_to_server_interval(self) -> None:
        consumer = _consumer(_Transport())

        assert consumer.heartbeat_delay_ms() == 10_000

    async def test_delay_follows_server_interval(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment(heartbeat_interval_ms=5000))), clock=clock)
        await consumer.join()

        assert consumer.heartbeat_delay_ms() == 5_000
        await consumer.close()

    async def test_delay_has_floor(self) -> None:
        clock = _ParkingClock()
        consumer = _consumer(_Transport(_ok(_assignment(heartbeat_interval_ms=100))), clock=clock)
        await consumer.join()

        # 服务端给得再小也不低于 1 秒：避免打成紧循环。
        assert consumer.heartbeat_delay_ms() == 1_000
        await consumer.close()

    async def test_heartbeat_updates_assignment(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok(_assignment(generation=3)))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        assignment = await consumer.heartbeat()

        assert assignment.generation == 3
        assert consumer.assignment is assignment
        assert "heartbeat_total" in consumer.stats.snapshot()
        await consumer.close()

    async def test_loop_exits_when_closed(self) -> None:
        consumer = _consumer(_Transport())
        consumer._closed = True

        await consumer._heartbeat_loop()

    async def test_loop_records_failure_and_exits(self) -> None:
        transport = _Transport(_fail(350013))
        consumer = _consumer(transport)
        consumer.config = replace(consumer.config, clock=_ClosingClock(consumer))

        await asyncio.wait_for(consumer._heartbeat_loop(), timeout=2)

        assert "heartbeat_failed_total{code=350013}" in consumer.stats.snapshot()


class TestClose(UnitCase):
    """关闭：停心跳、离开组、关传输；离开失败只记计数。"""

    async def test_close_is_idempotent_and_closes_transport(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _ok({"state": "empty"}))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        await consumer.close()
        await consumer.close()

        assert transport.posts[-1][1].path == LEAVE_PATH
        assert transport.closed is True
        assert consumer._heartbeat_task is None

    async def test_leave_failure_only_counts(self) -> None:
        clock = _ParkingClock()
        transport = _Transport(_ok(_assignment()), _fail(350013))
        consumer = _consumer(transport, clock=clock)
        await consumer.join()

        await consumer.close()

        # 进程退出路径不该因为「组已不存在」抛错。
        assert "leave_failed_total{code=350013}" in consumer.stats.snapshot()
        assert transport.closed is True
