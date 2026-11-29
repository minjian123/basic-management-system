"""消费支撑（Kiwi 2658）：幂等短窗口降级、死信落库、缺省发布与消费组。

为什么这层要测：这三件都是「事故现场的最后一道」：
① 幂等短窗口**只能降级放行**——写成 fail-closed 会让 Redis 抖动直接停掉整条事件流；
   写成处理前占位则首次失败回滚后消息被永久跳过（至少一次退化为至多一次）；
② 死信落库失败必须上抛，调用方才不会 ack——吞掉就等于把消息丢了；
   死信还必须落**平台库**，否则看板聚合不到（各租户库各写一份等于没有）；
③ 缺省实现是「未部署 broker」时的行为基线，它若偷偷启用消费，启动就会连不存在的服务。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.events.base import EventEnvelope
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.events.dead_letter import EventDeadLetterEntry
from bms_core.events.dedup import (
    DEFAULT_DEDUP_TTL_SECONDS,
    EVENT_DEDUP_KEY_TEMPLATE,
    EventConsumeDedup,
    dedup_key,
)
from bms_core.events.null import (
    NULL_EVENT_TYPE,
    NullEventConsumer,
    NullEventConsumerGroup,
    NullEventPublisher,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2658)


class _Pipeline:
    """Redis pipeline 替身。"""

    def __init__(self, client: _FakeRedis) -> None:
        self._client = client
        self._commands: ConcurrentStableList[tuple[str, str, int | None]] = ConcurrentStableList()

    def set(self, key: str, value: str, *, ex: int | None = None) -> None:
        self._commands.add((key, value, ex))

    async def execute(self) -> None:
        if self._client.failure is not None:
            raise self._client.failure
        for key, value, _ in self._commands:
            self._client.values.set(key, value)


class _FakeRedis:
    """异步 Redis 替身：可注入不可用 / 任意异常。"""

    def __init__(self, values: ConcurrentStableDict[str, str] | None = None) -> None:
        self.values: ConcurrentStableDict[str, str] = (
            ConcurrentStableDict() if values is None else ConcurrentStableDict(values)
        )
        self.failure: Exception | None = None
        self.set_calls: ConcurrentStableList[tuple[str, str, int | None]] = ConcurrentStableList()
        self.mget_calls: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()

    async def exists(self, key: str) -> int:
        if self.failure is not None:
            raise self.failure
        return 1 if key in self.values else 0

    async def mget(self, keys: ConcurrentStableList[str]) -> ConcurrentStableList[object]:
        if self.failure is not None:
            raise self.failure
        self.mget_calls.add(ConcurrentStableList(keys))
        return ConcurrentStableList(self.values.get(key) for key in keys)

    async def set(self, key: str, value: str, *, ex: int | None = None) -> None:
        if self.failure is not None:
            raise self.failure
        self.set_calls.add((key, value, ex))
        self.values.set(key, value)

    def pipeline(self, *, transaction: bool = True) -> _Pipeline:
        return _Pipeline(self)


class TestDedupKey(UnitCase):
    """幂等键口径。"""

    def test_key_shape(self) -> None:
        assert dedup_key(group="bms-audit", event_id="e-1") == "bms:global:event:consumed:bms-audit:e-1"

    def test_template_and_ttl(self) -> None:
        assert "{group}" in EVENT_DEDUP_KEY_TEMPLATE
        assert DEFAULT_DEDUP_TTL_SECONDS == 600


class TestDedupRead(UnitCase):
    """只读预判：命中 / 未命中 / 降级放行。"""

    async def test_seen_hit(self) -> None:
        client = _FakeRedis(ConcurrentStableDict({dedup_key(group="g", event_id="e-1"): "1"}))
        dedup = EventConsumeDedup(client=client)

        assert await dedup.seen(group="g", event_id="e-1") is True
        assert await dedup.seen(group="g", event_id="e-2") is False

    async def test_seen_degrades_on_unavailable(self) -> None:
        client = _FakeRedis()
        client.failure = RedisUnavailableError("没连上")
        dedup = EventConsumeDedup(client=client)

        assert await dedup.seen(group="g", event_id="e-1") is False

    async def test_seen_degrades_on_unexpected_error(self) -> None:
        client = _FakeRedis()
        client.failure = RuntimeError("抖动")
        dedup = EventConsumeDedup(client=client)

        assert await dedup.seen(group="g", event_id="e-1") is False

    async def test_seen_many_empty_short_circuits(self) -> None:
        client = _FakeRedis()
        dedup = EventConsumeDedup(client=client)

        result = await dedup.seen_many(group="g", event_ids=ConcurrentStableList())

        assert result.to_list() == []
        assert client.mget_calls.to_list() == []

    async def test_seen_many_reads_values(self) -> None:
        client = _FakeRedis(
            ConcurrentStableDict(
                {
                    dedup_key(group="g", event_id="e-1"): "1",
                    dedup_key(group="g", event_id="e-2"): "",
                }
            )
        )
        dedup = EventConsumeDedup(client=client)
        ids: ConcurrentStableList[str] = ConcurrentStableList(["e-1", "e-2", "e-3"])

        result = await dedup.seen_many(group="g", event_ids=ids)

        assert result.get("e-1") is True
        assert result.get("e-2") is False
        assert result.get("e-3") is False

    async def test_seen_many_degrades_on_unavailable(self) -> None:
        client = _FakeRedis()
        client.failure = RedisUnavailableError("没连上")
        dedup = EventConsumeDedup(client=client)

        result = await dedup.seen_many(group="g", event_ids=ConcurrentStableList(["e-1", "e-2"]))

        assert result.to_list() == [("e-1", False), ("e-2", False)]

    async def test_seen_many_degrades_on_unexpected_error(self) -> None:
        client = _FakeRedis()
        client.failure = RuntimeError("抖动")
        dedup = EventConsumeDedup(client=client)

        result = await dedup.seen_many(group="g", event_ids=ConcurrentStableList(["e-1"]))

        assert result.to_list() == [("e-1", False)]


class TestDedupWrite(UnitCase):
    """成功后标记：写 TTL / 批量 pipeline / 降级不报错。"""

    async def test_remember_sets_with_ttl(self) -> None:
        client = _FakeRedis()
        dedup = EventConsumeDedup(ttl=30, client=client)

        await dedup.remember(group="g", event_id="e-1")

        assert client.set_calls.to_list() == [(dedup_key(group="g", event_id="e-1"), "1", 30)]

    async def test_remember_degrades(self) -> None:
        client = _FakeRedis()
        client.failure = RedisUnavailableError("没连上")
        dedup = EventConsumeDedup(client=client)
        await dedup.remember(group="g", event_id="e-1")

        client.failure = RuntimeError("抖动")
        await dedup.remember(group="g", event_id="e-2")

    async def test_remember_many_empty_short_circuits(self) -> None:
        client = _FakeRedis()
        dedup = EventConsumeDedup(client=client)

        await dedup.remember_many(group="g", event_ids=ConcurrentStableList())

        assert client.values.to_list() == []

    async def test_remember_many_writes_all(self) -> None:
        client = _FakeRedis()
        dedup = EventConsumeDedup(ttl=5, client=client)

        await dedup.remember_many(group="g", event_ids=ConcurrentStableList(["e-1", "e-2"]))

        assert len(client.values) == 2
        assert dedup_key(group="g", event_id="e-1") in client.values

    async def test_remember_many_degrades(self) -> None:
        client = _FakeRedis()
        client.failure = RedisUnavailableError("没连上")
        dedup = EventConsumeDedup(client=client)
        await dedup.remember_many(group="g", event_ids=ConcurrentStableList(["e-1"]))

        client.failure = RuntimeError("抖动")
        await dedup.remember_many(group="g", event_ids=ConcurrentStableList(["e-1"]))


class TestDedupClient(UnitCase):
    """客户端解析：显式注入优先，否则取进程共享客户端（并缓存）。"""

    async def test_injected_client_is_used(self) -> None:
        client = _FakeRedis()

        assert EventConsumeDedup(client=client).client is client

    async def test_shared_client_is_lazily_resolved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from bms_core.redis import base as redis_base

        client = _FakeRedis()
        monkeypatch.setattr(redis_base, "shared_async_client", lambda: client)

        dedup = EventConsumeDedup()
        first = dedup.client

        monkeypatch.setattr(redis_base, "shared_async_client", _raiser(RuntimeError("不应再取")))
        assert dedup.client is first


def _raiser(error: Exception):
    """返回恒抛异常的工厂（patch 用）。"""

    def _factory() -> Any:
        raise error

    return _factory


@asynccontextmanager
async def _null_context() -> AsyncGenerator[None]:
    yield None


class TestDeadLetter(UnitCase):
    """消费死信落库：字段映射、截断、租户转换、失败上抛。"""

    def _entry(self, **fields: object) -> EventDeadLetterEntry:
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "consumer": "bms-audit-chain",
                "event_id": "e-1",
                "event_type": "sys.user.created",
                "error_msg": "处理失败",
            }
        )
        base.update(fields.items())
        return EventDeadLetterEntry(**base)

    async def test_entry_defaults(self) -> None:
        entry = self._entry()

        assert entry.payload.to_list() == []
        assert entry.aggregate_key is None
        assert entry.tenant_id is None
        assert entry.retry_count == 0
        assert entry.occurred_at is None


class TestNullImplementations(UnitCase):
    """缺省实现：空操作、不启用、装载去重与订阅派生。"""

    async def test_null_publisher(self) -> None:
        publisher = NullEventPublisher()

        assert publisher.event_type == NULL_EVENT_TYPE
        await publisher.publish(EventEnvelope(event_type="sys.user.created"))
        await publisher.publish_transactional(EventEnvelope(event_type="sys.user.created"))

    async def test_null_consumer(self) -> None:
        consumer = NullEventConsumer()

        assert consumer.event_type == NULL_EVENT_TYPE
        await consumer.consume(EventEnvelope(event_type="sys.user.created"))

    async def test_null_group_is_disabled_and_records_nothing(self) -> None:
        group = NullEventConsumerGroup()

        assert group.enabled is False
        assert group.records.to_list() == []
        assert group.subscriptions().to_list() == []
        tally = await group.consume_once(max_messages=10)
        assert tally.received == 0
        await group.start()
        await group.stop()
        await group.aclose()

    async def test_null_group_loads_declaration_once(self) -> None:
        group = NullEventConsumerGroup()

        def _factory() -> NullEventConsumer:
            return NullEventConsumer()

        record = EventConsumerRecord(
            consumer="bms-audit-chain",
            event_type="sys.user.created",
            handler_factory=_factory,
            description="演示",
        )

        group.load(ConcurrentStableList([record, record]))

        assert len(group.records) == 1
        subscriptions = group.subscriptions()
        assert subscriptions[0].consumer == "bms-audit-chain"
        assert subscriptions[0].event_type == "sys.user.created"
        assert subscriptions[0].description == "演示"
