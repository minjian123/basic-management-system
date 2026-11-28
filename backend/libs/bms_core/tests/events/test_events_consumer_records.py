"""消费组声明（Kiwi 2657）：组名限定、合并去重与异值即拒、启动期校验。

为什么这层要测：消费组声明是「哪个服务替哪个组处理哪些事件」的唯一来源，
合并与校验都在**启动期**，错了就是拒启或静默漏消费：
① 同 (组, 事件) 换了处理器却静默取一侧 → 两段逻辑一个生效，另一段永远不跑；
② 组名前缀没补齐 → 同一逻辑组在两个服务里变成两个组，各消费一份（重复处理）；
③ 有序组声明并发 >1 / 链键用在无序组 → 顺序保证被悄悄取消，审计链 hash 衔接断裂；
④ 订阅了未登记契约的事件 → 生产端根本不发，消费端永远等不到（死等）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import functools
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import EventContractError
from bms_core.events.base import EventConsumer, EventEnvelope
from bms_core.events.consumer_records import (
    CONSUMER_NAME_RE,
    DEFAULT_GROUP_PREFIX,
    EventConsumerRecord,
    merge_event_consumer_records,
    qualify_consumer,
    validate_event_consumer_records,
)
from bms_core.events.contracts import EventContract, EventContractRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2657)


class _Handler(EventConsumer):
    """最小处理器（声明只需要工厂，不实际消费）。"""

    @property
    def event_type(self) -> str:
        return "sys.user.created"

    async def consume(self, event: EventEnvelope) -> None:
        return None


def _factory() -> EventConsumer:
    """处理器工厂（模块级函数：同一声明去重靠 `__qualname__`）。"""
    return _Handler()


def _other_factory() -> EventConsumer:
    """另一个处理器工厂。"""
    return _Handler()


def _record(**fields: object) -> EventConsumerRecord:
    """造一条消费组声明（默认合法）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "consumer": "audit-chain",
            "event_type": "sys.user.created",
            "handler_factory": _factory,
        }
    )
    base.update(fields.items())
    return EventConsumerRecord(**base)


def _registry(*event_types: str) -> EventContractRegistry:
    """造一个只含指定契约的注册表。"""
    registry = EventContractRegistry()
    for event_type in event_types or ("sys.user.created",):
        registry.register(EventContract(event_type=event_type))
    return registry


class TestQualifyConsumer(UnitCase):
    """组名前缀补齐。"""

    def test_adds_default_prefix(self) -> None:
        assert qualify_consumer("audit-chain") == f"{DEFAULT_GROUP_PREFIX}-audit-chain"

    def test_keeps_existing_prefix(self) -> None:
        assert qualify_consumer("bms-audit-chain") == "bms-audit-chain"

    def test_keeps_multi_segment_name_with_other_prefix(self) -> None:
        assert qualify_consumer("bms-x", group_prefix="other") == "other-bms-x"

    def test_empty_name_unchanged(self) -> None:
        assert qualify_consumer("") == ""

    def test_name_equal_to_prefix_unchanged(self) -> None:
        assert qualify_consumer("bms") == "bms"

    def test_blank_prefix_keeps_name(self) -> None:
        assert qualify_consumer("audit-chain", group_prefix="  ") == "audit-chain"

    def test_prefix_is_stripped(self) -> None:
        assert qualify_consumer("audit-chain", group_prefix=" bms. ") == "bms-audit-chain"


class TestMerge(UnitCase):
    """合并：同值去重、异值即拒、插入序稳定。"""

    def test_same_value_is_deduped(self) -> None:
        record = _record()

        merged = merge_event_consumer_records(ConcurrentStableList([record, record]))

        assert len(merged) == 1
        assert merged[0].consumer == "bms-audit-chain"

    def test_conflict_raises(self) -> None:
        records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList(
            [_record(), _record(handler_factory=_other_factory)]
        )

        with pytest.raises(EventContractError) as caught:
            merge_event_consumer_records(records)

        assert "消费组声明冲突" in str(caught.value)

    def test_order_is_preserved(self) -> None:
        records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList(
            [
                _record(consumer="b-group"),
                _record(consumer="a-group"),
                _record(consumer="b-group", event_type="sys.user.updated"),
            ]
        )

        merged = merge_event_consumer_records(records)

        assert [item.consumer for item in merged] == ["bms-b-group", "bms-a-group", "bms-b-group"]
        assert [item.event_type for item in merged] == [
            "sys.user.created",
            "sys.user.created",
            "sys.user.updated",
        ]

    def test_factory_repr_fallback_dedupes(self) -> None:
        first = functools.partial(_factory)
        second = functools.partial(_factory)
        records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList(
            [
                _record(handler_factory=first),
                _record(handler_factory=second),
            ]
        )

        merged = merge_event_consumer_records(records)

        assert len(merged) == 1


class TestValidation(UnitCase):
    """启动期校验（fail-closed）。"""

    def _errors(self, *records: EventConsumerRecord, **kwargs: Any) -> ConcurrentStableList[str]:
        return validate_event_consumer_records(ConcurrentStableList(records), **kwargs)

    def test_empty_list_passes(self) -> None:
        assert self._errors() == []

    def test_valid_record_passes(self) -> None:
        assert self._errors(_record(), registry=_registry()) == []

    def test_invalid_consumer_name(self) -> None:
        errors = self._errors(_record(consumer="AuditChain"), registry=_registry())

        assert any("消费组名非法" in item for item in errors)

    def test_single_segment_consumer_name(self) -> None:
        assert CONSUMER_NAME_RE.fullmatch("audit") is None
        assert CONSUMER_NAME_RE.fullmatch("bms-audit") is not None

    def test_invalid_event_type(self) -> None:
        errors = self._errors(_record(event_type="Sys.User"), registry=_registry())

        assert any("订阅事件类型非法" in item for item in errors)

    def test_unregistered_contract(self) -> None:
        errors = self._errors(_record(), registry=_registry("sys.user.updated"))

        assert any("订阅的事件未登记契约" in item for item in errors)

    def test_non_callable_factory(self) -> None:
        errors = self._errors(_record(handler_factory="not-callable"), registry=_registry())

        assert any("处理器工厂不可调用" in item for item in errors)

    def test_concurrency_must_be_positive(self) -> None:
        errors = self._errors(_record(concurrency=0), registry=_registry())

        assert any("并发数非法" in item for item in errors)

    def test_ordered_group_cannot_run_parallel(self) -> None:
        errors = self._errors(_record(ordered=True, concurrency=2), registry=_registry())

        assert any("有序组不得并行" in item for item in errors)

    def test_chain_key_requires_ordered(self) -> None:
        errors = self._errors(_record(chain_key=lambda event: event.event_id or ""), registry=_registry())

        assert any("链键派生只允许用于有序组" in item for item in errors)

    def test_ordered_declaration_must_be_consistent(self) -> None:
        records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList(
            [
                _record(event_type="sys.user.created", ordered=True),
                _record(event_type="sys.user.updated", ordered=False),
            ]
        )

        errors = validate_event_consumer_records(records, registry=_registry("sys.user.created", "sys.user.updated"))

        assert any("同组内 ordered 声明不一致" in item for item in errors)

    def test_chain_key_must_be_consistent(self) -> None:
        first = lambda event: event.event_id or ""  # noqa: E731 - 用例要两个不同对象
        second = lambda event: event.event_id or ""  # noqa: E731 - 同上
        records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList(
            [
                _record(event_type="sys.user.created", ordered=True, chain_key=first),
                _record(event_type="sys.user.updated", ordered=True, chain_key=second),
            ]
        )

        errors = validate_event_consumer_records(records, registry=_registry("sys.user.created", "sys.user.updated"))

        assert any("同组内链键派生不一致" in item for item in errors)

    def test_default_registry_used_when_omitted(self) -> None:
        errors = self._errors(_record(event_type="demo.thing.created"))

        assert any("未登记契约" in item for item in errors)
