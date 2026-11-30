"""发件箱契约与记录值对象（Kiwi 2938）。

为什么钉住：投递器是按发件箱账本**重建事件信封**再投递的，重建必须保真幂等键（`event_id`）、
发生时间（`occurred_at`）、聚合键与契约版本——任一丢失都会让消费端去重失效或顺序错乱；
`DispatchResult.merge` 的积压取**后者**（多库汇总时以最后一次读到的全局积压为准），
若误写成相加，积压指标会随库数翻倍。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.outbox import base as base_module
from bms_core.outbox.base import (
    DEAD_LETTER_SOURCE_CONSUMER,
    DEAD_LETTER_SOURCE_OUTBOX,
    DEAD_LETTER_SOURCES,
    DEAD_LETTER_STATUS_IGNORED,
    DEAD_LETTER_STATUS_PENDING,
    DEAD_LETTER_STATUS_REPLAYED,
    DEAD_LETTER_STATUSES,
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_RETRIES,
    DEFAULT_RETRY_BACKOFF_SECONDS,
    ERROR_MSG_MAX_LENGTH,
    ORDER_SCAN_FACTOR,
    OUTBOX_STATUS_DEAD,
    OUTBOX_STATUS_DELIVERED,
    OUTBOX_STATUS_PENDING,
    OUTBOX_STATUSES,
    BaseOutboxDispatcher,
    BaseOutboxStore,
    DeadLetterRecord,
    DeadLetterStat,
    DispatchResult,
    OutboxRecord,
    get_outbox_dispatcher,
    get_outbox_store,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2938)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


def _record() -> OutboxRecord:
    """构造一条完整的发件箱记录。

    Returns:
        OutboxRecord: 记录。
    """
    return OutboxRecord(
        event_id="evt-1",
        event_type="order.paid",
        event_version="2.3.4",
        aggregate_key="order:1001",
        tenant_id="1001",
        payload=ConcurrentStableFrozenDict({"order_id": "1001"}),
        occurred_at=datetime(2026, 1, 15, 8, 30),
        status=OUTBOX_STATUS_PENDING,
        retry_count=2,
        next_retry_at=datetime(2026, 1, 15, 8, 31),
        delivered_at=None,
        error_msg="上次失败",
        trace_id="trace-9",
    )


class TestCatalogs(UnitCase):
    """状态 / 死信清单与默认预算。"""

    def test_outbox_status_catalog(self) -> None:
        """投递状态三值固定且顺序即声明序。"""
        assert (OUTBOX_STATUS_PENDING, OUTBOX_STATUS_DELIVERED, OUTBOX_STATUS_DEAD) == (
            "pending",
            "delivered",
            "dead",
        )
        assert list(OUTBOX_STATUSES) == ["pending", "delivered", "dead"]

    def test_dead_letter_catalogs(self) -> None:
        """死信处置状态与来源清单固定。"""
        assert list(DEAD_LETTER_STATUSES) == ["pending", "replayed", "ignored"]
        assert (
            DEAD_LETTER_STATUS_PENDING,
            DEAD_LETTER_STATUS_REPLAYED,
            DEAD_LETTER_STATUS_IGNORED,
        ) == ("pending", "replayed", "ignored")
        assert list(DEAD_LETTER_SOURCES) == ["outbox", "consumer"]
        assert (DEAD_LETTER_SOURCE_OUTBOX, DEAD_LETTER_SOURCE_CONSUMER) == ("outbox", "consumer")

    def test_default_budget_constants(self) -> None:
        """单轮批量 / 最大重试 / 退避基数 / 扫描放大 / 错误列宽。"""
        assert DEFAULT_BATCH_SIZE == 100
        assert DEFAULT_MAX_RETRIES == 5
        assert DEFAULT_RETRY_BACKOFF_SECONDS == 1.0
        assert ORDER_SCAN_FACTOR == 10
        assert ERROR_MSG_MAX_LENGTH == 512


class TestRecords(UnitCase):
    """记录值对象与信封重建。"""

    def test_record_rebuilds_faithful_envelope(self) -> None:
        """重建信封保真幂等键 / 发生时间 / 聚合键 / 版本 / 链路标识 / 租户位 / 负载。"""
        envelope = _record().to_envelope()

        assert envelope.event_id == "evt-1"
        assert envelope.event_type == "order.paid"
        assert envelope.event_version == "2.3.4"
        assert envelope.aggregate_key == "order:1001"
        assert envelope.tenant_id == "1001"
        assert envelope.trace_id == "trace-9"
        assert envelope.occurred_at == datetime(2026, 1, 15, 8, 30)
        assert dict(envelope.payload) == {"order_id": "1001"}

    def test_dead_letter_record_fields(self) -> None:
        """死信记录保留来源 / 消费者 / 重试次数 / 处置状态。"""
        record = DeadLetterRecord(
            id=7,
            source=DEAD_LETTER_SOURCE_CONSUMER,
            event_id="evt-2",
            event_type="order.paid",
            consumer="order-consumer",
            aggregate_key=None,
            tenant_id=None,
            payload=ConcurrentStableFrozenDict(),
            error_msg="消费失败",
            retry_count=3,
            status=DEAD_LETTER_STATUS_PENDING,
            occurred_at=datetime(2026, 1, 15, 9, 0),
        )

        assert (record.id, record.source, record.consumer) == (7, "consumer", "order-consumer")
        assert (record.retry_count, record.status) == (3, "pending")
        assert not record.payload

    def test_dead_letter_stat_oldest_is_optional(self) -> None:
        """统计的最老发生时间可空（无待处置时）。"""
        stat = DeadLetterStat(source=DEAD_LETTER_SOURCE_OUTBOX, pending=0)

        assert stat.pending == 0
        assert stat.oldest_occurred_at is None


class TestDispatchResult(UnitCase):
    """单次投递汇总与多库合并。"""

    def test_defaults_and_count_fields(self) -> None:
        """缺省全零；计数字段清单固定。"""
        result = DispatchResult()

        assert (result.published, result.failed, result.dead, result.backlog) == (0, 0, 0, 0)
        assert list(DispatchResult.COUNT_FIELDS) == ["published", "failed", "dead", "backlog"]

    def test_merge_sums_counts_and_takes_last_backlog(self) -> None:
        """成功 / 失败 / 死信相加，积压取后一次汇总（全局积压不随库数累加）。"""
        total = DispatchResult(published=2, failed=1, dead=1, backlog=9).merge(
            DispatchResult(published=3, failed=2, dead=0, backlog=4)
        )

        assert (total.published, total.failed, total.dead) == (5, 3, 1)
        assert total.backlog == 4


class TestContracts(UnitCase):
    """两个契约的抽象性与插件身份。"""

    def test_store_contract_is_abstract(self) -> None:
        """未实现十方法前不得实例化。"""
        with pytest.raises(TypeError):
            BaseOutboxStore()

        assert BaseOutboxStore.key == "outbox_store"
        assert BaseOutboxStore.plugin_key == "outbox_store"
        assert BaseOutboxStore.plugin_name == "null"

    def test_dispatcher_contract_is_abstract(self) -> None:
        """未实现 `enabled` 与两条投递方法前不得实例化。"""
        with pytest.raises(TypeError):
            BaseOutboxDispatcher()

        assert BaseOutboxDispatcher.key == "outbox_dispatcher"
        assert BaseOutboxDispatcher.plugin_key == "outbox_dispatcher"


class TestProviders(UnitCase):
    """两个依赖注入提供者。"""

    def test_store_provider_passes_config_and_version(self) -> None:
        """存储提供者把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_outbox_store(_request(settings)) is sentinel
        assert list(recorded) == [("outbox_store", settings.outbox_store.provider, BaseOutboxStore.contract_version)]

    def test_dispatcher_provider_passes_config_and_version(self) -> None:
        """投递器提供者读 `[outbox]` 段的实现名。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_outbox_dispatcher(_request(settings)) is sentinel
        assert list(recorded) == [
            ("outbox_dispatcher", settings.outbox.provider, BaseOutboxDispatcher.contract_version)
        ]
