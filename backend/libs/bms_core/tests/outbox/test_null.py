"""发件箱缺省实现（Kiwi 2942）。

为什么钉住：占位存储与占位投递器必须**零副作用**——入库不回显假事件 ID 之外的任何东西、
取待投递与死信恒空、标记与重放空操作、投递恒空结果。一旦占位版开始「看起来在工作」，
未接入消息平台的部署会把「没有发件箱」误认成「投递正常」。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.db.sync import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.outbox.null import NullOutboxDispatcher, NullOutboxStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2942)


def _session() -> DbSession:
    """占位存储忽略会话，这里只提供一个占位对象。

    Returns:
        DbSession: 占位会话。
    """
    return cast("DbSession", object())


class TestNullOutboxStore(UnitCase):
    """占位发件箱存储：不落库、恒空。"""

    async def test_enqueue_echoes_event_id(self) -> None:
        """入库只回显事件 ID（缺省空串），不写任何表。"""
        store = NullOutboxStore()

        assert await store.enqueue(_session(), EventEnvelope(event_type="e", event_id="evt-1")) == "evt-1"
        assert await store.enqueue(_session(), EventEnvelope(event_type="e")) == ""

    async def test_claim_and_dead_letters_are_empty(self) -> None:
        """取待投递与死信列表 / 详情恒空。"""
        store = NullOutboxStore()

        assert not await store.claim_pending(_session(), now=datetime(2026, 1, 15), limit=10)
        records, total = await store.list_dead_letters(_session(), status="pending", source="outbox")
        assert not records
        assert total == 0
        assert await store.get_dead_letter(_session(), 1) is None

    async def test_marks_and_replay_are_noops(self) -> None:
        """标记成功 / 失败 / 死信状态与重放均无变更。"""
        store = NullOutboxStore()
        session = _session()

        await store.mark_delivered(session, "evt-1")
        assert await store.mark_failed(session, "evt-1", "boom", max_retries=1, backoff=1.0) is False
        assert await store.replay(session, event_id="evt-1") == 0
        assert await store.set_dead_letter_status(session, 1, "ignored") is False

    async def test_backlog_and_stats_are_zero(self) -> None:
        """积压与死信统计恒零 / 空。"""
        store = NullOutboxStore()
        session = _session()

        assert await store.backlog(session) == 0
        assert not await store.dead_letter_stats(session)
        assert isinstance(store, BaseNullObject)


class TestNullOutboxDispatcher(UnitCase):
    """占位投递器：不轮询、不投递。"""

    async def test_never_enabled_and_results_are_empty(self) -> None:
        """后台轮询恒关，两条投递入口恒空结果。"""
        dispatcher = NullOutboxDispatcher()

        assert dispatcher.enabled is False
        once = await dispatcher.dispatch_once(db_key="platform")
        due = await dispatcher.dispatch_due()
        assert (once.published, once.failed, once.dead, once.backlog) == (0, 0, 0, 0)
        assert (due.published, due.failed, due.dead, due.backlog) == (0, 0, 0, 0)

    async def test_lifecycle_hooks_are_noops(self) -> None:
        """启停空操作（可被资源统一回收重复调用）。"""
        dispatcher = NullOutboxDispatcher()

        await dispatcher.setup()
        await dispatcher.aclose()
        await dispatcher.aclose()

        assert isinstance(dispatcher, BaseNullObject)
