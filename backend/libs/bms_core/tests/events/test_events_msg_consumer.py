"""msg 消费组运行时（Kiwi 2660）：装载、租户刷新、预检、幂等重试死信、批量与指标。

为什么这层要测：这是事件链路的**唯一执行体**，每条分支都对应一种「消息会不会丢」：
① 预检判错：毒消息 / 无处理器 / 版本不兼容若不转死信，会被无限重投（毒消息打满队列）；
② 幂等顺序反了：先标记后处理 → 处理失败也标记，消息永久跳过；
③ 死信落库失败仍 ack → 消息既没处理也没留痕（净丢失）；必须不 ack 并 nack 兜底；
④ 批内按链分组错：同链事件并发处理，审计链 hash 断链；
⑤ 单条异常把拉取循环打挂 → 整个单元停摆且无告警；
⑥ 指标异常不得影响消费：指标是旁路，不能反过来决定消息去留。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
import json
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
from bms_core.core.exceptions import EventConsumeError
from bms_core.events import msg_consumer as mc
from bms_core.events.base import BatchConsumeOutcome, ConsumedTally, EventConsumer, EventEnvelope
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.events.contracts import EventContract, EventContractRegistry, default_event_contract_registry
from bms_core.events.dead_letter import EventDeadLetterEntry
from bms_core.events.msg_consumer import (
    MessageConsumer,
    MsgEventConsumerGroup,
    PlatformOnlyTenantDirectory,
    _ConsumerUnit,
    _GroupRuntime,
    _header,
    _Outcome,
    _partition_key,
    _Prepared,
    _tally_of,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.messaging.consumer import Assignment, PollResult, ReceivedMessage
from bms_core.msgclient.messaging.errors import ClientAction, MsgClientError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2660)


def _body(
    event_type: str = "sys.user.created",
    event_id: str | None = "e-1",
    payload: object = None,
    *,
    aggregate_key: str | None = None,
) -> bytes:
    """造一条合法消息体。"""
    raw: Any = {
        "event_id": event_id,
        "event_type": event_type,
        "event_version": "2.0.0",
        "aggregate_key": aggregate_key,
        "payload": {"user_id": "u-1"} if payload is None else payload,
    }
    return json.dumps(raw, ensure_ascii=False).encode("utf-8")


def _message(
    *,
    message_id: str = "m-1",
    body: bytes | None = None,
    headers: ConcurrentStableDict[str, str] | None = None,
) -> ReceivedMessage:
    """造一条拉取到的消息。"""
    return ReceivedMessage(
        message_id=message_id,
        topic="bms-sys-user",
        partition=0,
        offset=0,
        payload=_body() if body is None else body,
        headers=ConcurrentStableFrozenDict(headers or {}),
    )


class _Handler(EventConsumer):
    """可编排的处理器：按时失败 / 批量失败 / 批量结果长度不符。"""

    def __init__(
        self,
        *,
        fail_times: int = 0,
        batch_error: Exception | None = None,
        batch_mismatch: bool = False,
        batch_fail_event: str | None = None,
    ) -> None:
        self.fail_times = fail_times
        self.batch_error = batch_error
        self.batch_mismatch = batch_mismatch
        self.batch_fail_event = batch_fail_event
        self.consumed: ConcurrentStableList[str] = ConcurrentStableList()
        self.batches = 0

    @property
    def event_type(self) -> str:
        return "sys.user.created"

    async def consume(self, event: EventEnvelope) -> None:
        self.consumed.add(event.event_id or "")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("处理失败")

    async def consume_batch(
        self, events: ConcurrentStableList[EventEnvelope]
    ) -> ConcurrentStableList[BatchConsumeOutcome]:
        self.batches += 1
        if self.batch_error is not None:
            raise self.batch_error
        if self.batch_mismatch:
            return ConcurrentStableList([BatchConsumeOutcome(event_id="x", kind="succeeded")])
        outcomes: ConcurrentStableList[BatchConsumeOutcome] = ConcurrentStableList()
        for event in events:
            kind = "failed" if event.event_type == self.batch_fail_event else "succeeded"
            outcomes.add(BatchConsumeOutcome(event_id=event.event_id or "", kind=kind))
        return outcomes


class _Dedup:
    """幂等替身：可指定已处理集合。"""

    def __init__(self, seen: ConcurrentStableSet[str] | None = None, fail: bool = False) -> None:
        self.seen_ids: ConcurrentStableSet[str] = ConcurrentStableSet() if seen is None else ConcurrentStableSet(seen)
        self.fail = fail
        self.remembered: ConcurrentStableList[str] = ConcurrentStableList()

    async def seen(self, *, group: str, event_id: str) -> bool:
        return event_id in self.seen_ids

    async def seen_many(
        self, *, group: str, event_ids: ConcurrentStableList[str]
    ) -> ConcurrentStableFrozenDict[str, bool]:
        return ConcurrentStableFrozenDict({event_id: event_id in self.seen_ids for event_id in event_ids})

    async def remember(self, *, group: str, event_id: str) -> None:
        if self.fail:
            raise RuntimeError("标记失败")
        self.remembered.add(event_id)
        self.seen_ids.add(event_id)

    async def remember_many(self, *, group: str, event_ids: ConcurrentStableList[str]) -> None:
        if self.fail:
            raise RuntimeError("标记失败")
        for event_id in event_ids:
            self.remembered.add(event_id)
            self.seen_ids.add(event_id)


class _DeadLetters:
    """死信替身：记录条目，可注入失败。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.entries: ConcurrentStableList[EventDeadLetterEntry] = ConcurrentStableList()

    async def record(self, entry: EventDeadLetterEntry) -> None:
        if self.fail:
            raise RuntimeError("死信落库失败")
        self.entries.add(entry)


class _Metrics:
    """指标替身：记录调用，可注入失败。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.counters: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(
        self, name: str, *, value: float = 1.0, labels: ConcurrentStableDict[str, str] | None = None
    ) -> None:
        if self.fail:
            raise RuntimeError("指标失败")
        self.counters.add((name, value, labels or ConcurrentStableDict()))

    async def histogram(self, name: str, *, value: float, labels: ConcurrentStableDict[str, str] | None = None) -> None:
        if self.fail:
            raise RuntimeError("指标失败")
        self.histograms.add((name, value, labels or ConcurrentStableDict()))


class _TenantDirectory:
    """租户目录替身。"""

    def __init__(self, codes: ConcurrentStableList[str] | None = None, error: Exception | None = None) -> None:
        self.codes: ConcurrentStableList[str] = ConcurrentStableList() if codes is None else codes
        self.error = error
        self.calls = 0

    async def active_tenants(self) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ConcurrentStableList(_tenant(code) for code in self.codes)


def _tenant(code: str) -> Any:
    """租户上下文替身（只取 `code`）。"""
    from types import SimpleNamespace

    return SimpleNamespace(code=code)


class _FakeConsumer:
    """消费客户端替身：按队列返回轮询结果。"""

    def __init__(
        self,
        *,
        results: ConcurrentStableList[Any] | None = None,
        join_error: Exception | None = None,
        close_error: Exception | None = None,
        ack_error: Exception | None = None,
        nack_error: Exception | None = None,
        assignment: Any = "default",
        stop_group: Any = None,
        stop_on_poll: bool = False,
    ) -> None:
        self.results: ConcurrentStableList[Any] = ConcurrentStableList() if results is None else results
        self.join_error = join_error
        self.close_error = close_error
        self.ack_error = ack_error
        self.nack_error = nack_error
        self.joined = 0
        self.closed = 0
        self.acks: ConcurrentStableList[str] = ConcurrentStableList()
        self.nacks: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        self.polls = 0
        self.stop_group: Any = stop_group
        self.stop_on_poll = stop_on_poll
        self._assignment: Any = (
            Assignment(group="g", topic="t", consumer_id="c", partitions=ConcurrentStableFrozenList([0]))
            if assignment == "default"
            else assignment
        )

    @property
    def assignment(self) -> Any:
        if self._assignment is None and self.stop_on_poll and self.stop_group is not None:
            self.stop_group._running = False
        return self._assignment

    async def join(self) -> Assignment:
        if self.join_error is not None:
            raise self.join_error
        self.joined += 1
        return self._assignment

    async def poll(self, *, max_messages: int = 20, max_wait_ms: int = 30_000) -> PollResult:
        self.polls += 1
        if self.stop_on_poll and self.stop_group is not None:
            self.stop_group._running = False
        if not self.results:
            return PollResult(messages=ConcurrentStableFrozenList())
        item = self.results[0]
        self.results.remove(item)
        if isinstance(item, Exception):
            raise item
        return item

    async def ack(self, message: ReceivedMessage) -> object:
        if self.ack_error is not None:
            raise self.ack_error
        self.acks.add(message.message_id)
        return None

    async def nack(self, message: ReceivedMessage, *, reason: str = "processing_failed") -> object:
        if self.nack_error is not None:
            raise self.nack_error
        self.nacks.add((message.message_id, reason))
        return None

    async def close(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


def _settings(**overrides: object) -> Settings:
    """造一份独立配置（构造入参，不触碰全局装配态）。"""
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
    settings: Settings | None = None,
    endpoints: ConcurrentStableList[str] | None = None,
    tenant_directory: Any = None,
    consumer_factory: Any = None,
    dedup: Any = None,
    metrics: Any = None,
    dead_letters: Any = None,
    config_factory: Any = None,
) -> MsgEventConsumerGroup:
    """造消费组（不启动）。"""
    return MsgEventConsumerGroup(
        settings=settings or _settings(),
        engine_registry=object(),
        endpoints=ConcurrentStableList(["http://msg:8000"]) if endpoints is None else endpoints,
        tenant_directory=tenant_directory,
        platform_tenant="platform",
        service="demo",
        dedup=dedup or _Dedup(),
        metrics=metrics,
        consumer_factory=consumer_factory,
        config_factory=config_factory,
        dead_letter_recorder=dead_letters or _DeadLetters(),
    )


def _record(
    *,
    consumer: str = "audit-chain",
    event_type: str = "sys.user.created",
    handler: EventConsumer | None = None,
    ordered: bool = False,
    concurrency: int | None = None,
    chain_key: Any = None,
    description: str = "",
) -> EventConsumerRecord:
    """造一条组声明。"""
    instance = handler or _Handler()
    return EventConsumerRecord(
        consumer=consumer,
        event_type=event_type,
        handler_factory=lambda: instance,
        ordered=ordered,
        concurrency=concurrency,
        chain_key=chain_key,
        description=description,
    )


def _unit(consumer: MessageConsumer, *, group: str = "bms-audit-chain", tenant: str = "platform") -> _ConsumerUnit:
    """造一个消费单元。"""
    return _ConsumerUnit(
        tenant=tenant,
        group=group,
        namespace="sys",
        topic="bms-sys-user",
        consumer=consumer,
    )


def _runtime(group: MsgEventConsumerGroup, name: str = "bms-audit-chain") -> _GroupRuntime:
    """取已装载的组运行时。"""
    runtime = group._groups.get(name)
    assert runtime is not None
    return runtime


class TestLoadAndViews(UnitCase):
    """装载声明：处理器表、主题表、链键与订阅。"""

    def test_load_builds_runtime(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        handler = _Handler()
        chain_key = lambda event: event.event_id or ""  # noqa: E731 - 用例需要任意可调用

        group.load(
            ConcurrentStableList(
                [
                    _record(handler=handler, ordered=True, chain_key=chain_key, description="审计链"),
                    _record(event_type="sys.user.updated", handler=handler, ordered=True),
                ]
            )
        )

        runtime = _runtime(group)
        assert runtime.ordered is True
        assert runtime.handlers.get("sys.user.created") is handler
        assert runtime.chain_keys.get("sys.user.created") is chain_key
        assert len(runtime.topics) == 1
        assert runtime.topics.get("bms-sys-user") == "sys"
        assert [item.event_type for item in group.subscriptions()] == ["sys.user.created", "sys.user.updated"]
        assert group.subscriptions()[0].description == "审计链"

    def test_load_qualifies_group_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)

        group.load(ConcurrentStableList([_record(consumer="audit-chain")]))

        assert group.groups.to_list() == ["bms-audit-chain"]
        assert group.subscriptions()[0].consumer == "bms-audit-chain"

    def test_load_reuses_handler_for_repeated_event(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        handler = _Handler()

        group.load(
            ConcurrentStableList(
                [
                    _record(handler=handler),
                    _record(handler=handler),
                ]
            )
        )

        runtime = _runtime(group)
        assert runtime.handlers.get("sys.user.created") is handler
        assert len(group._records) == 2

    def test_load_rejects_topic_namespace_conflict(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        monkeypatch.setattr(mc, "topic_for", lambda event_type: "same-topic")
        monkeypatch.setattr(mc, "namespace_for", lambda event_type: event_type.split(".")[0])

        with pytest.raises(EventConsumeError) as caught:
            group.load(
                ConcurrentStableList(
                    [
                        _record(event_type="sys.user.created"),
                        _record(event_type="wf.task.completed"),
                    ]
                )
            )

        assert "同一主题派生出了不同命名空间" in str(caught.value)

    def test_properties(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, metrics=None)

        assert group.enabled is True
        assert group.host == "in_service"
        assert group.groups.to_list() == []
        assert isinstance(group.dead_letter_recorder, _DeadLetters)


class TestTenantDirectory(UnitCase):
    """租户解析：只平台 / 目录异常 / 目录清单并入平台租户。"""

    async def test_platform_only_directory(self) -> None:
        directory = PlatformOnlyTenantDirectory("")
        contexts = await directory.active_tenants()

        assert contexts[0].code == "platform"
        assert contexts[0].db_key == "tenant_platform"

    async def test_missing_directory_warns_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=None)

        first = await group._active_tenant_codes()
        second = await group._active_tenant_codes()

        assert first is not None and first.to_list() == ["platform"]
        assert second is not None and second.to_list() == ["platform"]
        assert group._directory_warned is True

    async def test_directory_error_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(error=RuntimeError("清单不可用")))

        assert await group._active_tenant_codes() is None

    async def test_directory_codes_include_platform(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(ConcurrentStableList(["t1", "t2"])))

        codes = await group._active_tenant_codes()

        assert codes is not None
        assert sorted(codes.to_list()) == ["platform", "t1", "t2"]


class TestRefreshTenants(UnitCase):
    """按最新租户集合增删消费单元。"""

    async def test_initial_without_codes_falls_back_to_platform(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(error=RuntimeError("不可用")))
        group.load(ConcurrentStableList([_record()]))
        started: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        async def _start(runtime: _GroupRuntime, tenant: str, namespace: str, topic: str) -> None:
            started.add((tenant, topic))

        monkeypatch.setattr(group, "_start_unit", _start)

        await group._refresh_tenants(initial=True)

        assert started.to_list() == [("platform", "bms-sys-user")]

    async def test_non_initial_without_codes_keeps_old_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(error=RuntimeError("不可用")))
        group.load(ConcurrentStableList([_record()]))
        started: ConcurrentStableList[str] = ConcurrentStableList()

        async def _start(runtime: _GroupRuntime, tenant: str, namespace: str, topic: str) -> None:
            started.add(tenant)

        monkeypatch.setattr(group, "_start_unit", _start)

        await group._refresh_tenants(initial=False)

        assert started.to_list() == []

    async def test_removes_stale_units_and_starts_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(ConcurrentStableList(["t1"])))
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        stale = _unit(_FakeConsumer(), tenant="old")
        runtime.units.set(("old", "bms-sys-user"), stale)
        stopped: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        started: ConcurrentStableList[str] = ConcurrentStableList()

        async def _stop(runtime: _GroupRuntime, key: tuple[str, str]) -> None:
            stopped.add(key)

        async def _start(runtime: _GroupRuntime, tenant: str, namespace: str, topic: str) -> None:
            started.add(tenant)

        monkeypatch.setattr(group, "_stop_unit", _stop)
        monkeypatch.setattr(group, "_start_unit", _start)

        await group._refresh_tenants(initial=False)

        assert stopped.to_list() == [("old", "bms-sys-user")]
        assert sorted(started.to_list()) == ["platform", "t1"]

    async def test_existing_units_are_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, tenant_directory=_TenantDirectory(ConcurrentStableList(["t1"])))
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        runtime.units.set(("platform", "bms-sys-user"), _unit(_FakeConsumer()))
        started: ConcurrentStableList[str] = ConcurrentStableList()

        async def _start(runtime: _GroupRuntime, tenant: str, namespace: str, topic: str) -> None:
            started.add(tenant)

        monkeypatch.setattr(group, "_start_unit", _start)

        await group._refresh_tenants(initial=False)

        assert started.to_list() == ["t1"]


class TestStartStop(UnitCase):
    """启动 / 停止：端点校验、幂等、单元与执行器释放。"""

    async def test_start_without_groups_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)

        await group.start()

        assert group._running is False

    async def test_start_requires_endpoints(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, endpoints=ConcurrentStableList())
        group.load(ConcurrentStableList([_record()]))

        with pytest.raises(EventConsumeError) as caught:
            await group.start()

        assert "未配置消息平台实例地址" in str(caught.value)

    async def test_start_creates_lanes_and_refresh_task(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))

        async def _refresh(*, initial: bool) -> None:
            return None

        monkeypatch.setattr(group, "_refresh_tenants", _refresh)

        await group.start()
        try:
            assert group._running is True
            assert group._refresh_task is not None
            assert _runtime(group).lanes is not None
        finally:
            await group.stop()

    async def test_start_is_idempotent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))

        async def _refresh(*, initial: bool) -> None:
            return None

        monkeypatch.setattr(group, "_refresh_tenants", _refresh)

        await group.start()
        task = group._refresh_task
        await group.start()

        assert group._refresh_task is task
        await group.stop()

    async def test_stop_releases_units_and_lanes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        consumer = _FakeConsumer()
        unit = _unit(consumer)
        runtime.units.set(("platform", "bms-sys-user"), unit)

        async def _noop(*args: object, **kwargs: object) -> None:
            return None

        monkeypatch.setattr(group, "_run_unit", _noop)
        unit.task = asyncio.create_task(asyncio.Event().wait())

        await group.stop()

        assert runtime.units.to_list() == []
        assert runtime.lanes is None
        assert consumer.closed == 1
        assert group._running is False

        # 二次 stop 幂等：lanes 已释放（None）走跳过关闭分支（stop 循环继续收敛）。
        await group.stop()
        assert runtime.lanes is None
        assert consumer.closed == 1

    async def test_aclose_delegates_to_stop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _stop() -> None:
            calls.add("stop")

        monkeypatch.setattr(group, "stop", _stop)

        await group.aclose()

        assert calls.to_list() == ["stop"]

    async def test_setup_starts_only_in_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _start() -> None:
            calls.add("start")

        monkeypatch.setattr(group, "start", _start)

        await group.setup()
        assert calls.to_list() == ["start"]

        group._settings = _settings(host="worker")
        await group.setup()
        assert calls.to_list() == ["start"]

    async def test_setup_skips_when_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _start() -> None:
            calls.add("start")

        monkeypatch.setattr(group, "start", _start)
        monkeypatch.setattr(group._settings.event_consumer, "enabled", False)

        await group.setup()

        assert calls.to_list() == []


class TestTenantLoop(UnitCase):
    """租户刷新循环：单轮异常不终止消费，取消即退出。"""

    async def test_loop_survives_refresh_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        monkeypatch.setattr(group._settings.event_consumer, "tenant_refresh_seconds", 0.001)
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _refresh(*, initial: bool) -> None:
            calls.add("refresh")
            group._running = False
            raise RuntimeError("刷新失败")

        monkeypatch.setattr(group, "_refresh_tenants", _refresh)
        group._running = True
        await asyncio.wait_for(group._tenant_loop(), timeout=1)

        assert calls.to_list()


class TestStartUnit(UnitCase):
    """建立消费单元：join 失败关闭并跳过。"""

    async def test_join_failure_closes_consumer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        consumer = _FakeConsumer(join_error=RuntimeError("主题不存在"))
        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)

        await group._start_unit(runtime, "platform", "sys", "bms-sys-user")

        assert runtime.units.to_list() == []
        assert consumer.closed == 1

    async def test_join_success_registers_unit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        consumer = _FakeConsumer()

        async def _noop(*args: object, **kwargs: object) -> None:
            return None

        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)
        monkeypatch.setattr(group, "_run_unit", _noop)

        await group._start_unit(runtime, "platform", "sys", "bms-sys-user")
        try:
            unit = runtime.units.get(("platform", "bms-sys-user"))
            assert unit is not None
            assert unit.task is not None
        finally:
            await group._stop_unit(runtime, ("platform", "bms-sys-user"))


class TestStopUnit(UnitCase):
    """释放消费单元：缺失即返回、关闭失败不阻断。"""

    async def test_missing_unit_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))

        await group._stop_unit(_runtime(group), ("nope", "bms-sys-user"))

    async def test_close_failure_is_logged_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        consumer = _FakeConsumer(close_error=RuntimeError("关闭失败"))
        runtime.units.set(("platform", "bms-sys-user"), _unit(consumer))

        await group._stop_unit(runtime, ("platform", "bms-sys-user"))

        assert runtime.units.to_list() == []
        assert consumer.closed == 1


class TestPrepareAndProcess(UnitCase):
    """预检与单条处理：毒消息 / 无处理器 / 版本不兼容 / 幂等 / 重试 / 死信。"""

    def _setup(self, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> tuple[MsgEventConsumerGroup, _ConsumerUnit]:
        dead = kwargs.pop("dead_letters", None) or _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead, **kwargs)
        group.load(ConcurrentStableList([_record(handler=_Handler())]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        return group, _unit(_FakeConsumer())

    async def test_poison_message_goes_to_dead_letter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record()]))
        unit = _unit(_FakeConsumer())
        message = _message(body=b"{not-json", headers=ConcurrentStableDict({"event_type": "sys.user.created"}))

        outcome = await group._prepare(_runtime(group), unit, message)

        assert isinstance(outcome, _Outcome)
        assert outcome.kind == "dead"
        assert dead.entries[0].event_type == "sys.user.created"
        assert dead.entries[0].event_id == "m-1"

    async def test_unhandled_event_goes_to_dead_letter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record(event_type="sys.user.created")]))
        unit = _unit(_FakeConsumer())
        message = _message(body=_body(event_type="sys.user.updated"))

        outcome = await group._prepare(_runtime(group), unit, message)

        assert isinstance(outcome, _Outcome)
        assert "无处理器" in dead.entries[0].error_msg

    async def test_incompatible_version_goes_to_dead_letter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import bms_core.events.contracts as contracts_module

        contract = EventContract(event_type="demo.compat.created", version="2.0.0")
        monkeypatch.setattr(contracts_module, "_DEFAULT_REGISTRY", EventContractRegistry())
        default_event_contract_registry().register(contract)
        dead = _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record(event_type="demo.compat.created")]))
        unit = _unit(_FakeConsumer())
        message = _message(
            body=json.dumps(
                {"event_id": "e-1", "event_type": "demo.compat.created", "event_version": "1.0.0", "payload": {}}
            ).encode("utf-8")
        )

        outcome = await group._prepare(_runtime(group), unit, message)

        assert isinstance(outcome, _Outcome)
        assert "不支持该契约版本" in dead.entries[0].error_msg

    async def test_prepare_returns_prepared(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group, unit = self._setup(monkeypatch)

        prepared = await group._prepare(_runtime(group), unit, _message())

        assert isinstance(prepared, _Prepared)
        assert prepared.event.event_id == "e-1"

    async def test_process_message_honours_dedup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dedup = _Dedup(ConcurrentStableSet({"e-1"}))
        group, unit = self._setup(monkeypatch, dedup=dedup)

        outcome = await group._process_message(_runtime(group), unit, _message())

        assert outcome == _Outcome("skipped", True)
        assert dedup.remembered.to_list() == []

    async def test_process_message_success_remembers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dedup = _Dedup()
        group, unit = self._setup(monkeypatch, dedup=dedup)

        outcome = await group._process_message(_runtime(group), unit, _message())

        assert outcome == _Outcome("succeeded", True)
        assert dedup.remembered.to_list() == ["e-1"]

    async def test_retry_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler(fail_times=1)
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        unit = _unit(_FakeConsumer())

        outcome = await group._process_message(runtime, unit, _message())

        assert outcome == _Outcome("retried", True)
        assert len(handler.consumed) == 2

    async def test_retry_exhausted_goes_to_dead_letter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        handler = _Handler(fail_times=5)
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        unit = _unit(_FakeConsumer())

        outcome = await group._process_message(runtime, unit, _message())

        assert outcome == _Outcome("dead", True)
        assert "重试 1 次仍失败" in dead.entries[0].error_msg
        assert dead.entries[0].retry_count == 1

    async def test_zero_retries_goes_straight_to_dead_letter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        handler = _Handler(fail_times=5)
        group = _group(monkeypatch, settings=_settings(max_retries=0), dead_letters=dead)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        unit = _unit(_FakeConsumer())

        outcome = await group._process_message(runtime, unit, _message())

        assert outcome == _Outcome("dead", True)
        assert dead.entries[0].retry_count == 0

    async def test_dead_letter_failure_nacks_without_ack(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters(fail=True)
        consumer = _FakeConsumer()
        handler = _Handler(fail_times=5)
        group = _group(monkeypatch, settings=_settings(max_retries=0), dead_letters=dead)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        unit = _unit(consumer)
        message = _message()

        outcome = await group._process_message(runtime, unit, message)

        assert outcome == _Outcome("dead", False)
        assert consumer.nacks.to_list() == [("m-1", "processing_failed")]

    async def test_schema_invalid_nack_reason(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters(fail=True)
        consumer = _FakeConsumer()
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record()]))
        unit = _unit(consumer)
        message = _message(body=b"{bad")

        await group._prepare(_runtime(group), unit, message)

        assert consumer.nacks.to_list() == [("m-1", "schema_invalid")]

    async def test_nack_failure_is_logged_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters(fail=True)
        consumer = _FakeConsumer(nack_error=RuntimeError("nack 失败"))
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record()]))
        unit = _unit(consumer)

        outcome = await group._prepare(_runtime(group), unit, _message(body=b"{bad"))

        assert isinstance(outcome, _Outcome)
        assert outcome.ack is False

    async def test_dead_letter_uses_header_event_type(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead)
        group.load(ConcurrentStableList([_record()]))
        unit = _unit(_FakeConsumer())
        message = _message(body=b"{bad", headers=ConcurrentStableDict({"event_type": "sys.user.created"}))

        await group._prepare(_runtime(group), unit, message)

        assert dead.entries[0].event_type == "sys.user.created"


class TestSettleBatch(UnitCase):
    """批量处理：按链分组、幂等预判、批量结果异常与 ack 分支。"""

    def _setup(
        self, monkeypatch: pytest.MonkeyPatch, handler: EventConsumer, **kwargs: Any
    ) -> tuple[MsgEventConsumerGroup, _GroupRuntime, _ConsumerUnit, _FakeConsumer]:
        dead = kwargs.pop("dead_letters", None) or _DeadLetters()
        group = _group(monkeypatch, dead_letters=dead, **kwargs)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        consumer = _FakeConsumer()
        return group, runtime, _unit(consumer), consumer

    async def test_mixed_batch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler()
        dedup = _Dedup(ConcurrentStableSet({"e-skip"}))
        group, runtime, unit, consumer = self._setup(monkeypatch, handler, dedup=dedup)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList(
            [
                _message(message_id="m-1", body=_body(event_id="e-1")),
                _message(message_id="m-2", body=_body(event_id="e-skip")),
            ]
        )

        timing = await group._settle_batch(runtime, unit, messages)

        assert timing.ack_seconds >= 0
        assert sorted(consumer.acks.to_list()) == ["m-1", "m-2"]
        assert dedup.remembered.to_list() == ["e-1"]

    async def test_ack_failure_does_not_stop_batch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler()
        group, runtime, unit, consumer = self._setup(monkeypatch, handler)
        consumer.ack_error = RuntimeError("ack 失败")
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList(
            [_message(message_id="m-1"), _message(message_id="m-2", body=_body(event_id="e-2"))]
        )

        timing = await group._settle_batch(runtime, unit, messages)

        assert timing.ack_seconds == 0.0

    async def test_batch_error_falls_back_to_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler(batch_error=RuntimeError("批失败"))
        group, runtime, unit, consumer = self._setup(monkeypatch, handler)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert consumer.acks.to_list() == ["m-1"]

    async def test_batch_length_mismatch_is_retryable_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler(batch_mismatch=True)
        group, runtime, unit, consumer = self._setup(monkeypatch, handler)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert consumer.acks.to_list() == ["m-1"]

    async def test_batch_failed_outcome_goes_to_dead_letter_when_not_retryable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handler = _Handler(batch_fail_event="sys.user.created")
        dead = _DeadLetters()
        group, runtime, unit, consumer = self._setup(monkeypatch, handler, dead_letters=dead)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        class _NonRetryable(_Handler):
            async def consume_batch(self, events: ConcurrentStableList[EventEnvelope]) -> Any:
                return ConcurrentStableList(
                    [BatchConsumeOutcome(event_id="e-1", kind="failed", retryable=False, error="毒消息")]
                )

        runtime.handlers.set("sys.user.created", _NonRetryable())
        messages = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert dead.entries[0].error_msg == "毒消息"
        assert consumer.acks.to_list() == ["m-1"]

    async def test_pre_dead_letter_success_acks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters()
        group, runtime, unit, consumer = self._setup(monkeypatch, _Handler(), dead_letters=dead)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message(body=b"{bad")])

        await group._settle_batch(runtime, unit, messages)

        assert consumer.acks.to_list() == ["m-1"]
        assert dead.entries[0].event_id == "m-1"

    async def test_pre_dead_letter_failure_does_not_ack(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters(fail=True)
        group, runtime, unit, consumer = self._setup(monkeypatch, _Handler(), dead_letters=dead)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message(body=b"{bad")])

        await group._settle_batch(runtime, unit, messages)

        assert consumer.acks.to_list() == []
        assert consumer.nacks.to_list() == [("m-1", "schema_invalid")]

    async def test_metrics_recorded_for_batch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        metrics = _Metrics()
        group, runtime, unit, _consumer = self._setup(monkeypatch, _Handler(), metrics=metrics)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert any(item[0] == mc._METRIC_CONSUME for item in metrics.counters)
        assert any(item[0] == mc._METRIC_CONSUME_SECONDS for item in metrics.counters)

    async def test_metrics_failure_is_suppressed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        metrics = _Metrics(fail=True)
        group, runtime, unit, _consumer = self._setup(monkeypatch, _Handler(), metrics=metrics)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert _consumer.acks.to_list() == ["m-1"]


class TestConsumeGroup(UnitCase):
    """链键组内批量：预判、批量调用、结果记账。"""

    def _items(
        self, *event_ids: str, handler: EventConsumer | None = None
    ) -> ConcurrentStableList[tuple[int, _Prepared]]:
        actor = handler or _Handler()
        items: ConcurrentStableList[tuple[int, _Prepared]] = ConcurrentStableList()
        for index, event_id in enumerate(event_ids):
            message = _message(message_id=f"m-{event_id}", body=_body(event_id=event_id))
            prepared = _Prepared(
                message=message,
                event=EventEnvelope(event_type="sys.user.created", event_id=event_id),
                handler=actor,
            )
            items.add((index, prepared))
        return items

    async def test_all_success_remembers_ids(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dedup = _Dedup()
        group = _group(monkeypatch, dedup=dedup)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)

        outcomes = await group._consume_group(runtime, _unit(_FakeConsumer()), self._items("e-1", "e-2"))

        assert [item.kind for item in outcomes.to_list()] == ["succeeded", "succeeded"]
        assert sorted(dedup.remembered.to_list()) == ["e-1", "e-2"]

    async def test_seen_items_are_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dedup = _Dedup(ConcurrentStableSet({"e-1"}))
        group = _group(monkeypatch, dedup=dedup)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)

        outcomes = await group._consume_group(runtime, _unit(_FakeConsumer()), self._items("e-1", "e-2"))

        assert [item.kind for item in outcomes.to_list()] == ["skipped", "succeeded"]

    async def test_batch_exception_marks_all_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler(batch_error=RuntimeError("批失败"))
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        items = self._items("e-1", "e-2", handler=handler)

        outcomes = await group._consume_group(runtime, _unit(_FakeConsumer()), items)

        assert [item.kind for item in outcomes.to_list()] == ["failed", "failed"]
        assert all(item.retryable for item in outcomes.to_list())

    async def test_length_mismatch_marks_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler(batch_mismatch=True)
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        items = self._items("e-1", "e-2", handler=handler)

        outcomes = await group._consume_group(runtime, _unit(_FakeConsumer()), items)

        assert [item.error for item in outcomes.to_list()] == [
            "批量处理结果数量与入参不一致",
            "批量处理结果数量与入参不一致",
        ]

    async def test_empty_items_returns_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))

        outcomes = await group._consume_group(_runtime(group), _unit(_FakeConsumer()), ConcurrentStableList())

        assert outcomes.to_list() == []


class TestRunUnit(UnitCase):
    """拉取循环各分支：无分配 / 暂停 / 空批 / 客户端错误 / 通用异常 / 分批处理。"""

    async def _run_once(
        self,
        monkeypatch: pytest.MonkeyPatch,
        consumer: _FakeConsumer,
        *,
        settings: Settings | None = None,
    ) -> None:
        group = _group(monkeypatch, settings=settings)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        unit = _unit(consumer)
        group._running = True
        consumer.stop_group = group
        consumer.stop_on_poll = True

        async def _settle(*args: object, **kwargs: object) -> object:
            return mc._BatchTiming()

        monkeypatch.setattr(group, "_settle_batch", _settle)
        await asyncio.wait_for(group._run_unit(runtime, unit), timeout=1)

    async def test_without_assignment_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        consumer = _FakeConsumer(assignment=None)

        await self._run_once(monkeypatch, consumer)

        assert consumer.polls == 0

    async def test_paused_result_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult(paused=True)]))

        await self._run_once(monkeypatch, consumer)

        assert consumer.polls >= 1

    async def test_empty_result_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult()]))

        await self._run_once(monkeypatch, consumer)

        assert consumer.polls >= 1

    async def test_client_error_backs_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        consumer = _FakeConsumer(
            results=ConcurrentStableList(
                [
                    MsgClientError(
                        code=0,
                        category=ErrorCategory.TRANSIENT,
                        action=ClientAction.RETRY,
                        message="网络错误",
                    )
                ]
            )
        )

        await self._run_once(monkeypatch, consumer)

        assert consumer.polls >= 1

    async def test_generic_error_backs_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        consumer = _FakeConsumer(results=ConcurrentStableList([RuntimeError("解析失败")]))

        await self._run_once(monkeypatch, consumer)

        assert consumer.polls >= 1

    async def test_messages_are_chunked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        messages = ConcurrentStableFrozenList(
            [_message(message_id=f"m-{index}", body=_body(event_id=f"e-{index}")) for index in range(3)]
        )
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult(messages=messages)]))
        settings = _settings(commit_batch_size=2, timing_enabled=True)
        group = _group(monkeypatch, settings=settings)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        unit = _unit(consumer)
        group._running = True
        chunks: ConcurrentStableList[int] = ConcurrentStableList()

        async def _settle(runtime_arg: _GroupRuntime, unit_arg: _ConsumerUnit, chunk: Any) -> object:
            chunks.add(len(chunk))
            if len(chunks) == 2:
                group._running = False
            return mc._BatchTiming()

        monkeypatch.setattr(group, "_settle_batch", _settle)
        await asyncio.wait_for(group._run_unit(runtime, unit), timeout=1)

        assert chunks.to_list() == [2, 1]


class TestConsumeOnceAndPoll(UnitCase):
    """诊断入口与单轮拉取。"""

    async def test_consume_once_without_groups(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)

        assert (await group.consume_once()).received == 0

    async def test_consume_once_closes_lanes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)

        async def _poll(*args: object, **kwargs: object) -> ConsumedTally:
            return ConsumedTally(received=1, succeeded=1)

        monkeypatch.setattr(group, "_poll_once", _poll)

        tally = await group.consume_once()

        assert tally.received == 1
        assert runtime.lanes is None

    async def test_poll_once_join_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        consumer = _FakeConsumer(join_error=RuntimeError("主题不存在"))
        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)

        tally = await group._poll_once(_runtime(group), "platform", "sys", "bms-sys-user", max_messages=10)

        assert tally.received == 0
        assert consumer.closed == 1

    async def test_poll_once_without_assignment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        consumer = _FakeConsumer(assignment=None)
        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)

        tally = await group._poll_once(_runtime(group), "platform", "sys", "bms-sys-user", max_messages=10)

        assert tally.received == 0
        assert consumer.closed == 1

    async def test_poll_once_processes_and_acks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        consumer = _FakeConsumer(
            results=ConcurrentStableList(
                [PollResult(messages=ConcurrentStableFrozenList([_message(body=_body(event_id="e-1"))]))]
            )
        )
        consumer.ack_error = RuntimeError("ack 失败")
        runtime = _runtime(group)

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            return _Outcome("succeeded", True)

        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)
        monkeypatch.setattr(group, "_process_message", _process)

        tally = await group._poll_once(runtime, "platform", "sys", "bms-sys-user", max_messages=10)

        assert (tally.received, tally.succeeded) == (1, 1)
        assert consumer.closed == 1

    async def test_poll_once_close_failure_is_suppressed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        consumer = _FakeConsumer(close_error=RuntimeError("关闭失败"))
        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)

        tally = await group._poll_once(_runtime(group), "platform", "sys", "bms-sys-user", max_messages=10)

        assert tally.received == 0


class TestConsumerConstruction(UnitCase):
    """消费客户端构造与配置。"""

    def test_make_consumer_uses_factory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sentinel = _FakeConsumer()
        captured: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        group = _group(
            monkeypatch,
            consumer_factory=lambda config, **kwargs: captured.set("kwargs", kwargs) or sentinel,
            config_factory=lambda tenant: f"config-{tenant}",
        )

        result = group._make_consumer(tenant="t1", group="g", namespace="sys", topic="bms-sys-user")

        assert result is sentinel
        kwargs: Any = captured.get("kwargs")
        assert kwargs["group"] == "g"
        assert kwargs["namespace"] == "sys"
        assert kwargs["topic"] == "bms-sys-user"
        assert kwargs["consumer_id"].startswith("demo-")

    def test_make_consumer_default_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sentinel = object()
        group = _group(monkeypatch)
        monkeypatch.setattr(mc, "build_transport", lambda config: "transport")
        monkeypatch.setattr(mc, "MsgConsumer", lambda *args, **kwargs: sentinel)

        result = group._make_consumer(tenant="t1", group="g", namespace="sys", topic="bms-sys-user")

        assert result is sentinel

    def test_config_for_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)

        config = group._config_for("t1")

        assert config.tenant == "t1"
        assert config.endpoints.to_list() == ["http://msg:8000"]
        assert config.request_timeout_ms == group._settings.event_consumer.long_poll_ms + 5000

    def test_config_for_uses_factory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, config_factory=lambda tenant: f"config-{tenant}")

        assert group._config_for("t1") == "config-t1"

    def test_consumer_id_is_sanitized_and_bounded(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)

        consumer_id = group._consumer_id("主题" + "x" * 200)

        assert len(consumer_id) <= 128
        assert all(char.isalnum() or char in "._:-" for char in consumer_id)
        assert consumer_id.startswith("demo-")


class TestHelpers(UnitCase):
    """模块级小工具：分区键、消息头、单条汇总。"""

    def test_partition_key_prefers_aggregate(self) -> None:
        event = EventEnvelope(event_type="sys.user.created", event_id="e-1", tenant_id="t-1", aggregate_key="a-1")

        assert _partition_key(event) == "a-1"

    def test_partition_key_falls_back_to_tenant_then_id(self) -> None:
        assert _partition_key(EventEnvelope(event_type="sys.user.created", event_id="e-1", tenant_id="t-1")) == "t-1"
        assert _partition_key(EventEnvelope(event_type="sys.user.created", event_id="e-1")) == "e-1"
        assert _partition_key(EventEnvelope(event_type="sys.user.created")) == ""

    def test_header_missing_and_present(self) -> None:
        message = _message(headers=ConcurrentStableDict({"event_type": "sys.user.created"}))

        assert _header(message, "event_type") == "sys.user.created"
        assert _header(message, "missing") is None

    def test_tally_of(self) -> None:
        assert _tally_of("succeeded") == ConsumedTally(received=1, succeeded=1)
        assert _tally_of("skipped") == ConsumedTally(received=1, skipped=1)
        assert _tally_of("retried") == ConsumedTally(received=1, retried=1)
        assert _tally_of("dead") == ConsumedTally(received=1, dead=1)


class TestMetrics(UnitCase):
    """指标上报：无指标器跳过、按批计数、失败抑制。"""

    async def test_count_without_metrics(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, metrics=None)

        await group._count("g", "succeeded")
        await group._count_many("g", "succeeded", 1)
        await group._dead_count("g")
        await group._observe_batch("g", 0.1, ConcurrentStableDict({"succeeded": 1}))
        await group._observe("g", "success", 0.1)

    async def test_count_with_metrics(self, monkeypatch: pytest.MonkeyPatch) -> None:
        metrics = _Metrics()
        group = _group(monkeypatch, metrics=metrics)

        await group._count("g", "succeeded")
        await group._count_many("g", "succeeded", 2)
        await group._count_many("g", "succeeded", 0)
        await group._dead_count("g")
        await group._observe_batch("g", 0.1, ConcurrentStableDict({"retried": 1}))
        await group._observe_batch("g", 0.1, ConcurrentStableDict({"succeeded": 1}))
        await group._observe("g", "success", 0.1)
        await group._observe("g", "failure", 0.1)

        assert len(metrics.counters) == 5
        assert len(metrics.histograms) == 2
        assert metrics.counters[1][1] == 2.0
        partial = metrics.counters[3][2]
        assert partial.get("result") == "partial"

    async def test_metric_failure_is_suppressed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch, metrics=_Metrics(fail=True))

        await group._count("g", "succeeded")
        await group._count_many("g", "succeeded", 1)
        await group._dead_count("g")
        await group._observe_batch("g", 0.1, ConcurrentStableDict())
        await group._observe("g", "success", 0.1)


class TestInvoke(UnitCase):
    """处理器调用：成功 / 失败都上报耗时，失败原样上抛。"""

    async def test_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        metrics = _Metrics()
        group = _group(monkeypatch, metrics=metrics)
        handler = _Handler()

        await group._invoke("g", handler, EventEnvelope(event_type="sys.user.created", event_id="e-1"))

        assert metrics.histograms[0][2].get("result") == "success"

    async def test_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        metrics = _Metrics()
        group = _group(monkeypatch, metrics=metrics)
        handler = _Handler(fail_times=1)

        with pytest.raises(RuntimeError):
            await group._invoke("g", handler, EventEnvelope(event_type="sys.user.created", event_id="e-1"))

        assert metrics.histograms[0][2].get("result") == "failure"


class TestRuntimeLaneModes(UnitCase):
    """组级执行器：有序组走动态道，其余组按并发固定道。"""

    def test_ordered_runtime_uses_dynamic_lanes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(ordered=True)]))

        lanes = _runtime(group).lanes_or_create()

        assert lanes._dynamic is True
        assert lanes.lanes == 0

    def test_plain_runtime_uses_fixed_lanes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(concurrency=3)]))

        lanes = _runtime(group).lanes_or_create()

        assert lanes._dynamic is False
        assert lanes.lanes == 3


class TestRunUnitBreakAndTiming(UnitCase):
    """拉取循环：chunk 中途停止即 break；不记计时也要回到循环。"""

    async def test_break_when_stopped_mid_chunks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        messages = ConcurrentStableFrozenList(
            [_message(message_id=f"m-{index}", body=_body(event_id=f"e-{index}")) for index in range(4)]
        )
        consumer = _FakeConsumer(results=ConcurrentStableList([PollResult(messages=messages)]))
        group = _group(monkeypatch, settings=_settings(commit_batch_size=2, timing_enabled=False))
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        unit = _unit(consumer)
        group._running = True
        chunks: ConcurrentStableList[int] = ConcurrentStableList()

        async def _settle(runtime_arg: _GroupRuntime, unit_arg: _ConsumerUnit, chunk: Any) -> object:
            chunks.add(len(chunk))
            group._running = False
            return mc._BatchTiming()

        monkeypatch.setattr(group, "_settle_batch", _settle)

        await asyncio.wait_for(group._run_unit(runtime, unit), timeout=1)

        assert chunks.to_list() == [2]


class TestSettleBatchEdges(UnitCase):
    """批量收尾的 ack 边缘：预检死信的 ack 失败、非 ack 结果继续下一条。"""

    async def test_pre_dead_ack_failure_is_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        consumer = _FakeConsumer(ack_error=RuntimeError("ack 失败"))
        unit = _unit(consumer)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message(body=b"{bad")])

        timing = await group._settle_batch(runtime, unit, messages)

        assert timing.ack_seconds == 0.0
        assert consumer.acks.to_list() == []

    async def test_non_ack_outcome_skips_ack(self, monkeypatch: pytest.MonkeyPatch) -> None:
        dead = _DeadLetters(fail=True)
        handler = _Handler(batch_fail_event="sys.user.created")
        group = _group(monkeypatch, settings=_settings(max_retries=0), dead_letters=dead)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        consumer = _FakeConsumer()
        unit = _unit(consumer)
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([_message()])

        await group._settle_batch(runtime, unit, messages)

        assert consumer.acks.to_list() == []
        assert consumer.nacks.to_list() == [("m-1", "processing_failed")]

    async def test_same_chain_groups_messages(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = _Handler()
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record(handler=handler)]))
        runtime = _runtime(group)
        consumer = _FakeConsumer()
        unit = _unit(consumer)
        first = _message(message_id="m-1", body=_body(event_id="e-1", aggregate_key="chain-1"))
        second = _message(message_id="m-2", body=_body(event_id="e-2", aggregate_key="chain-1"))
        messages: ConcurrentStableList[ReceivedMessage] = ConcurrentStableList([first, second])

        await group._settle_batch(runtime, unit, messages)

        assert sorted(consumer.acks.to_list()) == ["m-1", "m-2"]
        assert handler.batches == 1


class TestSettleMessage(UnitCase):
    """单条收尾入口：成功 / 不 ack / ack 失败 / 处理异常兜底。"""

    def _setup(self, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> tuple[MsgEventConsumerGroup, Any, Any, Any]:
        group = _group(monkeypatch, **kwargs)
        group.load(ConcurrentStableList([_record()]))
        runtime = _runtime(group)
        runtime.lanes_or_create()
        consumer = _FakeConsumer()
        return group, runtime, _unit(consumer), consumer

    async def test_success_counts_and_acks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group, runtime, unit, consumer = self._setup(monkeypatch)

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            return _Outcome("succeeded", True)

        monkeypatch.setattr(group, "_process_message", _process)

        seconds = await group._settle_message(runtime, unit, _message())

        assert seconds >= 0
        assert consumer.acks.to_list() == ["m-1"]

    async def test_non_ack_outcome_returns_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group, runtime, unit, consumer = self._setup(monkeypatch)

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            return _Outcome("dead", False)

        monkeypatch.setattr(group, "_process_message", _process)

        assert await group._settle_message(runtime, unit, _message()) == 0.0
        assert consumer.acks.to_list() == []

    async def test_ack_failure_returns_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group, runtime, unit, consumer = self._setup(monkeypatch)
        consumer.ack_error = RuntimeError("ack 失败")

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            return _Outcome("succeeded", True)

        monkeypatch.setattr(group, "_process_message", _process)

        assert await group._settle_message(runtime, unit, _message()) == 0.0

    async def test_process_exception_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group, runtime, unit, consumer = self._setup(monkeypatch)

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            raise RuntimeError("处理炸了")

        monkeypatch.setattr(group, "_process_message", _process)

        assert await group._settle_message(runtime, unit, _message()) == 0.0
        assert consumer.acks.to_list() == []


class TestProcessMessagePreparedOutcome(UnitCase):
    """`_process_message` 预检直接判死信时不进执行器。"""

    async def test_poison_returns_outcome(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        unit = _unit(_FakeConsumer())

        outcome = await group._process_message(_runtime(group), unit, _message(body=b"{bad"))

        assert outcome.kind == "dead"


class TestPollOnceAckBranch(UnitCase):
    """单轮拉取：结果不要求 ack 时跳过确认。"""

    async def test_skips_ack_for_non_ack_outcome(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        group.load(ConcurrentStableList([_record()]))
        consumer = _FakeConsumer(
            results=ConcurrentStableList([PollResult(messages=ConcurrentStableFrozenList([_message()]))])
        )
        monkeypatch.setattr(group, "_make_consumer", lambda **kwargs: consumer)

        async def _process(*args: object, **kwargs: object) -> _Outcome:
            return _Outcome("dead", False)

        monkeypatch.setattr(group, "_process_message", _process)

        tally = await group._poll_once(_runtime(group), "platform", "sys", "bms-sys-user", max_messages=10)

        assert tally.dead == 1
        assert consumer.acks.to_list() == []


class TestTenantLoopExit(UnitCase):
    """刷新循环：刷新期间被停机时从 while 正常退出（不走 return）。"""

    async def test_exits_after_refresh_sets_stopped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        group = _group(monkeypatch)
        monkeypatch.setattr(group._settings.event_consumer, "tenant_refresh_seconds", 0.001)
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _refresh(*, initial: bool) -> None:
            calls.add("refresh")
            group._running = False

        monkeypatch.setattr(group, "_refresh_tenants", _refresh)
        group._running = True

        await asyncio.wait_for(group._tenant_loop(), timeout=1)

        assert calls.to_list() == ["refresh"]
