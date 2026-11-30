"""发件箱轮询投递器编排（Kiwi 2940）。

为什么钉住：投递器是「至少一次」语义的落点——发布成功就标记已投递，单条失败只退避该条（不中断其余），
超限转死信；会话或取数异常必须包成投递错误（不能吞成「本轮 0 条」），多库轮询要单库隔离
（一个租户库挂了不能拖垮其它库）。后台循环的异常也用「单轮不终止」兜住，取消时必须干净退出。
指标上报是死信容量告警的唯一来源：积压按库键上报、死信按来源上报 pending 与账龄。

隔离口径：存储 / 发布端口 / 指标均用记录型业务端口替身（`auto_register = False`），
库只经共享库真引擎取会话（不建引擎、不替换会话工厂），不向账本写任何数据。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, OutboxDeliveryError, PluginError
from bms_core.db.sync import DbSession
from bms_core.events.base import EventEnvelope, EventPublisher
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.outbox.base import (
    OUTBOX_STATUS_PENDING,
    BaseOutboxStore,
    DeadLetterRecord,
    DeadLetterStat,
    DispatchResult,
    OutboxRecord,
)
from bms_core.outbox.dispatcher import (
    MsgOutboxDispatcher,
    PollOutboxDispatcher,
    outbox_dispatcher_class,
)
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter

pytestmark = pytest.mark.kiwi_id(2940)


def _record(event_id: str) -> OutboxRecord:
    """构造一条待投递记录。

    Args:
        event_id: 事件 ID。

    Returns:
        OutboxRecord: 记录。
    """
    return OutboxRecord(
        event_id=event_id,
        event_type="order.paid",
        event_version="1.0.0",
        aggregate_key=None,
        tenant_id="1001",
        payload=ConcurrentStableDict({"marker": event_id}),
        occurred_at=datetime(2026, 1, 15, 8, 0),
        status=OUTBOX_STATUS_PENDING,
        retry_count=0,
    )


class _RecordingStore(BaseOutboxStore):
    """发件箱存储替身：回预设待投递 / 标记结果并记录调用（业务端口替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        """初始化记录表与预设。"""
        self.records: ConcurrentStableList[OutboxRecord] = ConcurrentStableList()
        self.backlog_value = 0
        self.dead_letters: ConcurrentStableList[DeadLetterStat] = ConcurrentStableList()
        self.dead_on_failure = False
        self.claim_error: Exception | None = None
        self.delivered: ConcurrentStableList[str] = ConcurrentStableList()
        self.failed: ConcurrentStableList[str] = ConcurrentStableList()
        self.claimed_limits: ConcurrentStableList[int] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        """不入库（本类只承载投递编排）。"""
        raise AssertionError("投递器用例不应写发件箱")

    async def claim_pending(
        self, session: DbSession, *, now: datetime, limit: int
    ) -> ConcurrentStableList[OutboxRecord]:
        """回预设待投递（可预设异常）。"""
        del session, now
        self.claimed_limits.add(limit)
        if self.claim_error is not None:
            raise self.claim_error
        return ConcurrentStableList(self.records)

    async def mark_delivered(self, session: DbSession, event_id: str) -> None:
        """记录已投递。"""
        del session
        self.delivered.add(event_id)

    async def mark_failed(
        self, session: DbSession, event_id: str, error: str, *, max_retries: int, backoff: float
    ) -> bool:
        """记录失败并按预设决定是否转死信。"""
        del session, error, max_retries, backoff
        self.failed.add(event_id)
        return self.dead_on_failure

    async def replay(
        self,
        session: DbSession,
        *,
        event_id: str | None = None,
        event_type: str | None = None,
        aggregate_key: str | None = None,
        since: datetime | None = None,
        limit: int | None = None,
    ) -> int:
        """本类不承载重放。"""
        del session, event_id, event_type, aggregate_key, since, limit
        raise AssertionError("投递器用例不应重放")

    async def list_dead_letters(
        self,
        session: DbSession,
        *,
        status: str | None = None,
        source: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[ConcurrentStableList[DeadLetterRecord], int]:
        """本类不承载死信看板。"""
        del session, status, source, offset, limit
        raise AssertionError("投递器用例不应查死信看板")

    async def get_dead_letter(self, session: DbSession, dead_letter_id: int) -> DeadLetterRecord | None:
        """本类不承载死信详情。"""
        del session, dead_letter_id
        raise AssertionError("投递器用例不应查死信详情")

    async def set_dead_letter_status(self, session: DbSession, dead_letter_id: int, status: str) -> bool:
        """本类不承载死信处置。"""
        del session, dead_letter_id, status
        raise AssertionError("投递器用例不应改死信状态")

    async def backlog(self, session: DbSession) -> int:
        """回预设积压。"""
        del session
        return self.backlog_value

    async def dead_letter_stats(self, session: DbSession) -> ConcurrentStableList[DeadLetterStat]:
        """回预设死信统计。"""
        del session
        return ConcurrentStableList(self.dead_letters)


class _RecordingPublisher(EventPublisher):
    """事件发布端口替身：记录发布 / 抛预设异常（业务端口替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            error: 预设发布异常。
        """
        self.error = error
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    @property
    def event_type(self) -> str:
        """发布主题（本替身不区分事件类型）。"""
        return "test.recording"

    async def publish(self, event: EventEnvelope) -> None:
        """记录事件（可抛预设异常）。"""
        self.events.add(event)
        if self.error is not None:
            raise self.error

    async def publish_transactional(self, event: EventEnvelope) -> None:
        """事务发布与普通发布同口径（本用例不区分）。"""
        await self.publish(event)


class _RecordingMetrics(BaseMetrics):
    """指标器替身：记录计数与瞬时值（业务端口替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        """初始化记录表。"""
        self.counters: ConcurrentStableList[tuple[str, float, ConcurrentStableFrozenDict[str, str]]] = (
            ConcurrentStableList()
        )
        self.gauges: ConcurrentStableList[tuple[str, float, ConcurrentStableFrozenDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        self.counters.add((name, value, ConcurrentStableFrozenDict(labels or {})))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录瞬时值。"""
        self.gauges.add((name, value, ConcurrentStableFrozenDict(labels or {})))

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """本用例不产生直方图。"""
        del name, value, labels


class _ActiveKeyRouter:
    """库键路由器：委托既有真引擎，另提供活跃键视图与故障注入（非引擎 / 会话替身）。"""

    def __init__(
        self,
        engine: Any,
        *,
        keys: ConcurrentStableList[str],
        failing_keys: ConcurrentStableSet[str] | None = None,
        fail_on_active: bool = False,
    ) -> None:
        """初始化。

        Args:
            engine: 共享库已开的真引擎。
            keys: `active_keys()` 返回值。
            failing_keys: 取引擎即抛配置错的库键。
            fail_on_active: `active_keys()` 是否抛普通异常（覆盖后台循环的兜底分支）。
        """
        self._router = ExistingEngineRouter(engine)
        self._keys = keys
        self._failing_keys = failing_keys or ConcurrentStableSet()
        self._fail_on_active = fail_on_active
        self.active_called = asyncio.Event()

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """按库键取既有引擎（可选注入失败）。"""
        if db_key in self._failing_keys:
            raise ConfigError(f"注入的库键失败：{db_key}")
        return await self._router.get(db_key, read_only=read_only)

    def is_sync_only(self, db_key: str) -> bool:
        """异步库恒 False。"""
        return self._router.is_sync_only(db_key)

    async def get_sync(self, db_key: str, *, read_only: bool = False) -> Any:
        """同步路径不可用。"""
        return await self._router.get_sync(db_key, read_only=read_only)

    def active_keys(self) -> ConcurrentStableList[str]:
        """返回活跃键（可注入失败），供后台循环用例等事件。"""
        self.active_called.set()
        if self._fail_on_active:
            raise RuntimeError("活跃键读取失败")
        return self._keys


class _DispatcherCase(DbCase):
    """公共前置：共享租户库真引擎 + 三个记录型替身。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """装配替身与缺省投递器（不启用后台轮询）。"""
        await super().setup_layer()
        self.store = _RecordingStore()
        self.publisher = _RecordingPublisher()
        self.metrics = _RecordingMetrics()
        self.router: _ActiveKeyRouter = _ActiveKeyRouter(
            self.db.bind, keys=ConcurrentStableList(), failing_keys=ConcurrentStableSet()
        )

    def dispatcher(
        self,
        *,
        enabled: bool = False,
        interval: float = 5.0,
        db_keys: ConcurrentStableList[str] | None = None,
        metrics: BaseMetrics | None = None,
        batch_size: int = 100,
        max_retries: int = 5,
        publisher: EventPublisher | None = None,
    ) -> PollOutboxDispatcher:
        """构造投递器（缺省关闭后台轮询）。

        Args:
            enabled: 后台轮询开关。
            interval: 轮询间隔。
            db_keys: 轮询库键。
            metrics: 指标器（None 表示不上报）。
            batch_size: 单轮上限。
            max_retries: 转死信前重试上限。
            publisher: 发布端口（缺省用本用例替身）。

        Returns:
            PollOutboxDispatcher: 投递器。
        """
        return PollOutboxDispatcher(
            store=self.store,
            publisher=publisher or self.publisher,
            engine_registry=self.router,
            batch_size=batch_size,
            max_retries=max_retries,
            backoff=1.0,
            db_keys=db_keys or ConcurrentStableList(),
            interval=interval,
            metrics=metrics,
            enabled=enabled,
        )


class TestDispatchOnce(_DispatcherCase):
    """单库投递：成功 / 失败 / 异常包装。"""

    async def test_success_marks_each_event_delivered(self) -> None:
        """逐条发布并标记已投递，汇总成功条数与积压。"""
        self.store.records = ConcurrentStableList([_record("evt-1"), _record("evt-2")])
        self.store.backlog_value = 3

        result = await self.dispatcher().dispatch_once(db_key="platform")

        assert (result.published, result.failed, result.dead, result.backlog) == (2, 0, 0, 3)
        assert list(self.store.delivered) == ["evt-1", "evt-2"]
        assert [event.event_id for event in list(self.publisher.events)] == ["evt-1", "evt-2"]
        assert list(self.store.claimed_limits) == [100]

    async def test_failure_backs_off_and_counts_dead(self) -> None:
        """单条发布失败走退避标记；转死信时同时计失败与死信，不中断其余条。"""
        self.store.records = ConcurrentStableList([_record("evt-1"), _record("evt-2")])
        self.store.dead_on_failure = True
        publisher = _RecordingPublisher(error=RuntimeError("broker down"))

        result = await self.dispatcher(publisher=publisher).dispatch_once(db_key="platform")

        assert (result.published, result.failed, result.dead) == (0, 2, 2)
        assert list(self.store.failed) == ["evt-1", "evt-2"]
        assert not list(self.store.delivered)

    async def test_claim_error_is_wrapped(self) -> None:
        """会话 / 取数异常包装为投递错误（带库键，便于定位租户）。"""
        self.store.claim_error = RuntimeError("connection lost")

        with pytest.raises(OutboxDeliveryError) as exc:
            await self.dispatcher().dispatch_once(db_key="tenant_a")

        assert "tenant_a" in str(exc.value)

    async def test_delivery_error_passes_through(self) -> None:
        """已是投递错误时原样抛出（不二次包装）。"""
        original = OutboxDeliveryError("already wrapped")
        self.store.claim_error = original

        with pytest.raises(OutboxDeliveryError) as exc:
            await self.dispatcher().dispatch_once(db_key="platform")

        assert exc.value is original

    async def test_batch_size_comes_from_constructor(self) -> None:
        """单轮上限按构造参数传入存储（批大小由配置决定）。"""
        await self.dispatcher(batch_size=7).dispatch_once(db_key="platform")

        assert list(self.store.claimed_limits) == [7]


class TestReport(_DispatcherCase):
    """指标上报：积压 / 死信账龄。"""

    async def test_reports_counters_backlog_and_dead_age(self) -> None:
        """成功计数、积压、死信 pending 与账龄（最老发生时间参与计算）。"""
        self.store.records = ConcurrentStableList([_record("evt-1")])
        self.store.backlog_value = 4
        self.store.dead_letters = ConcurrentStableList(
            [
                DeadLetterStat(
                    source="outbox",
                    pending=2,
                    oldest_occurred_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=30),
                )
            ]
        )

        await self.dispatcher(metrics=self.metrics).dispatch_once(db_key="tenant_a")

        counters = [(name, value, dict(labels)) for name, value, labels in list(self.metrics.counters)]
        gauges = [(name, value, dict(labels)) for name, value, labels in list(self.metrics.gauges)]
        assert ("bms_outbox_delivery_total", 1.0, {"status": "delivered"}) in counters
        assert ("bms_outbox_backlog", 4.0, {"db_key": "tenant_a"}) in gauges
        assert ("bms_event_dead_letter_pending", 2.0, {"source": "outbox", "db_key": "tenant_a"}) in gauges
        age = next(value for name, value, _ in gauges if name == "bms_event_dead_letter_age_seconds")
        assert age >= 29.0

    async def test_zero_counts_are_skipped_and_missing_oldest_is_zero_age(self) -> None:
        """计数为 0 不上报；死信无最老时间时账龄记 0。"""
        self.store.dead_letters = ConcurrentStableList([DeadLetterStat(source="consumer", pending=1)])

        await self.dispatcher(metrics=self.metrics).dispatch_once(db_key="platform")

        assert not list(self.metrics.counters)
        gauges = [(name, value) for name, value, _ in list(self.metrics.gauges)]
        assert ("bms_event_dead_letter_pending", 1.0) in gauges
        assert ("bms_event_dead_letter_age_seconds", 0.0) in gauges

    async def test_no_metrics_skips_report(self) -> None:
        """未注入指标器时不上报（不抛错）。"""
        result = await self.dispatcher(metrics=None).dispatch_once(db_key="platform")

        assert result.published == 0


class TestDispatchDue(_DispatcherCase):
    """多库投递：单库隔离与活跃键回退。"""

    async def test_single_bank_failure_does_not_stop_others(self) -> None:
        """一个库开会话失败只记日志，其它库继续投递。"""
        self.store.records = ConcurrentStableList([_record("evt-1")])
        self.router = _ActiveKeyRouter(
            self.db.bind,
            keys=ConcurrentStableList(["tenant_ok"]),
            failing_keys=ConcurrentStableSet(["tenant_bad"]),
        )
        dispatcher = self.dispatcher(db_keys=ConcurrentStableList(["tenant_bad", "tenant_ok"]))

        result = await dispatcher.dispatch_due()

        assert result.published == 1
        assert list(self.store.delivered) == ["evt-1"]

    async def test_empty_db_keys_uses_active_keys(self) -> None:
        """未显式给库键时遍历引擎注册表的活跃键。"""
        self.router = _ActiveKeyRouter(
            self.db.bind, keys=ConcurrentStableList(["tenant_ok"]), failing_keys=ConcurrentStableSet()
        )

        result = await self.dispatcher(db_keys=ConcurrentStableList()).dispatch_due()

        assert result.published == 0
        assert self.router.active_called.is_set()


class TestBackgroundLoop(_DispatcherCase):
    """后台轮询：启停与单轮异常兜底。"""

    async def test_setup_without_enabled_does_not_start(self) -> None:
        """未启用时 setup 不建任务，aclose 可重复调用。"""
        dispatcher = self.dispatcher(enabled=False)

        await dispatcher.setup()
        await dispatcher.aclose()
        await dispatcher.aclose()

        assert dispatcher.enabled is False

    async def test_background_loop_exits_on_close(self) -> None:
        """启用后循环跑一轮活跃键查询，取消时干净退出。"""
        dispatcher = self.dispatcher(enabled=True, interval=0.0)

        await dispatcher.setup()
        await dispatcher.setup()
        await asyncio.wait_for(self.router.active_called.wait(), timeout=5)
        await dispatcher.aclose()

        assert dispatcher.enabled is True

    async def test_background_loop_survives_dispatch_error(self) -> None:
        """单轮抛普通异常只记日志并继续（不终止循环）。"""
        self.router = _ActiveKeyRouter(
            self.db.bind,
            keys=ConcurrentStableList(),
            failing_keys=ConcurrentStableSet(),
            fail_on_active=True,
        )
        dispatcher = self.dispatcher(enabled=True, interval=0.0)

        await dispatcher.setup()
        await asyncio.wait_for(self.router.active_called.wait(), timeout=5)
        await dispatcher.aclose()

        assert self.router.active_called.is_set()


class TestConstruction(_DispatcherCase):
    """按配置构造与实现类选择。"""

    def test_from_settings_copies_outbox_section(self) -> None:
        """按 `[outbox]` 段复制批大小 / 库键 / 开关 / 间隔。"""
        settings = Settings.model_validate(
            {
                "outbox": {
                    "enabled": True,
                    "batch_size": 7,
                    "max_retries": 2,
                    "retry_backoff_seconds": 0.5,
                    "db_keys": ["tenant_a"],
                    "poll_interval_seconds": 9.0,
                }
            }
        )

        dispatcher = PollOutboxDispatcher.from_settings(
            settings,
            store=self.store,
            publisher=self.publisher,
            engine_registry=self.router,
        )

        assert dispatcher.enabled is True
        assert dispatcher is not None
        assert dispatcher._batch_size == 7
        assert dispatcher._max_retries == 2
        assert dispatcher._interval == 9.0
        assert list(dispatcher._db_keys) == ["tenant_a"]

    def test_class_selection_rejects_unknown_provider(self) -> None:
        """poll / msg 两种实现名可解析，未知实现名装配期即拒。"""
        assert outbox_dispatcher_class("poll") is PollOutboxDispatcher
        assert outbox_dispatcher_class("msg") is MsgOutboxDispatcher
        assert MsgOutboxDispatcher.plugin_name == "msg"

        with pytest.raises(PluginError):
            outbox_dispatcher_class("ghost")


class TestMerge(_DispatcherCase):
    """多库汇总直接复用契约的合并语义。"""

    def test_merge_keeps_last_backlog(self) -> None:
        """合并后积压取最后一次投递的积压（全局读数，不随库数累加）。"""
        merged = DispatchResult(published=1, backlog=10).merge(DispatchResult(published=2, backlog=4))

        assert (merged.published, merged.backlog) == (3, 4)
