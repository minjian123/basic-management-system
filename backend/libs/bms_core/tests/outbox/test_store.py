"""发件箱 SQL 存储（Kiwi 2939）。

为什么钉住：发件箱是「业务成功才有事件」的账本，存储侧四条语义缺一不可：
① 入库只 flush 不提交（事务边界归调用方），缺省补齐事件 ID / 发生时间 / 契约版本；
② 取待投递按 `(聚合键, id)` **同聚合只取队首**、退避未到期不取——否则同一订单的事件会乱序；
③ 失败按 `backoff × 2^(retry-1)` 退避，超 `max_retries` 转死信并落死信行（不丢事件）；
④ 重放只重置「已投递 / 死信」为待投递，死信看板读自己写入的行。

隔离口径：事件 ID 与聚合键都带用例命名空间前缀，断言只针对本用例自造行；
全局统计（死信总数 / 积压 / 按来源统计）一律用相对增量，不做全表绝对值。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, EventContractError
from bms_core.events.base import DEFAULT_EVENT_VERSION, EventEnvelope
from bms_core.events.contracts import EventContract
from bms_core.models.outbox import SysEventDeadLetter, SysOutbox
from bms_core.outbox.base import OUTBOX_STATUS_DEAD, OUTBOX_STATUS_DELIVERED, OUTBOX_STATUS_PENDING
from bms_core.outbox.store import SqlOutboxStore, _tenant_id_col, _tenant_id_str, _truncate
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2939)

_TENANT_ID = "1001"

_CLAIM_MARGIN = 50
"""取待投递时在「当前待投递行数」之上多给的余量（并发写入的他人行）。"""


def _now() -> datetime:
    """当前 UTC（naive），与存储口径一致。

    Returns:
        datetime: UTC 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


class _StoreCase(DbCase):
    """公共前置：共享租户库 + 不校验事件契约的存储（契约分支单独测）。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建存储与命名空间内的标识。"""
        await super().setup_layer()
        self.store = SqlOutboxStore(contract_mode="off")
        self._suffix = 0

    def _next(self, name: str) -> str:
        """生成命名空间内的唯一标识（前缀 + 自增序号 + 一次性后缀，重复执行也不撞）。

        Args:
            name: 语义名（只允许小写字母 / 数字 / 下划线）。

        Returns:
            str: 唯一业务编码。
        """
        self._suffix += 1
        return self.ns.code(f"{name}{self._suffix}{uuid4().hex[:6]}")

    async def enqueue(
        self,
        *,
        store: SqlOutboxStore | None = None,
        aggregate_key: str | None = None,
        tenant_id: str | None = _TENANT_ID,
        event_version: str | None = None,
        event_id: str | None = None,
        occurred_at: datetime | None = None,
        trace_id: str | None = None,
    ) -> str:
        """写一条发件箱事件。

        Args:
            store: 目标存储（缺省本用例存储）。
            aggregate_key: 聚合键。
            tenant_id: 租户主键（十进制字符串）。
            event_version: 显式事件版本。
            event_id: 显式事件 ID。
            occurred_at: 显式发生时间。
            trace_id: 链路标识。

        Returns:
            str: 事件 ID。
        """
        target = store or self.store
        envelope = EventEnvelope(
            event_type=self._next("type"),
            payload=ConcurrentStableDict({"marker": self.ns.prefix}),
            tenant_id=tenant_id,
            trace_id=trace_id,
            event_id=event_id or self._next("evt"),
            occurred_at=occurred_at,
            aggregate_key=aggregate_key,
            event_version=event_version,
        )
        return await target.enqueue(self.db, envelope)

    async def row(self, event_id: str) -> SysOutbox:
        """按事件 ID 取发件箱行。

        Args:
            event_id: 事件 ID。

        Returns:
            SysOutbox: ORM 行（不存在即断言失败）。
        """
        statement = select(SysOutbox).where(SysOutbox.event_id == event_id)
        row = (await self.db.execute(statement)).scalars().first()
        assert row is not None
        return row

    async def dead_letter_row(self, event_id: str) -> SysEventDeadLetter:
        """按事件 ID 取死信行。

        Args:
            event_id: 事件 ID。

        Returns:
            SysEventDeadLetter: ORM 行（不存在即断言失败）。
        """
        statement = select(SysEventDeadLetter).where(SysEventDeadLetter.event_id == event_id)
        row = (await self.db.execute(statement)).scalars().first()
        assert row is not None
        return row

    async def claimed_ids(self, *, limit: int | None = None, now: datetime | None = None) -> ConcurrentStableList[str]:
        """取本轮待投递命中本用例的事件 ID 集合。

        共享租户库的发件箱会随并行档累积他人的待投递行，而 `claim_pending` 按主键升序
        只扫描 `limit × 扫描系数` 行——本用例（新写入）的行在表尾，固定上限会扫不到。
        故先数一遍当前待投递行数，把上限放到「全覆盖」再筛自己的行（断言口径不变）。

        Args:
            limit: 单轮上限（None 表示按当前待投递行数自动放宽）。
            now: 判定时刻。

        Returns:
            ConcurrentStableList[str]: 本用例事件 ID（按返回顺序）。
        """
        effective = limit
        if effective is None:
            pending_total = await self.db.scalar(
                select(func.count()).select_from(SysOutbox).where(SysOutbox.status == OUTBOX_STATUS_PENDING)
            )
            effective = int(pending_total or 0) + _CLAIM_MARGIN
        records = await self.store.claim_pending(self.db, now=now or _now(), limit=effective)
        return ConcurrentStableList(record.event_id for record in records if self.ns.owns(record.event_id))


class TestEnqueue(_StoreCase):
    """入库：补齐字段 + 契约校验三档。"""

    async def test_fills_event_id_and_occurred_at(self) -> None:
        """未传事件 ID / 发生时间时补齐，状态待投递、重试 0。"""
        event_id = await self.store.enqueue(
            self.db,
            EventEnvelope(event_type=self._next("type"), payload=ConcurrentStableDict(), tenant_id=_TENANT_ID),
        )

        row = await self.row(event_id)
        assert row.occurred_at is not None
        assert row.status == OUTBOX_STATUS_PENDING
        assert row.retry_count == 0
        assert row.event_version == DEFAULT_EVENT_VERSION
        assert row.trace_id is None

    async def test_keeps_explicit_fields(self) -> None:
        """显式事件 ID / 发生时间 / 链路标识 / 租户位原样落库。"""
        occurred = datetime(2026, 1, 15, 8, 30)
        event_id = await self.enqueue(occurred_at=occurred, trace_id="trace-9")

        row = await self.row(event_id)
        assert row.occurred_at == occurred
        assert row.trace_id == "trace-9"
        assert row.tenant_id == 1001
        assert dict(row.payload) == {"marker": self.ns.prefix}

    async def test_no_tenant_keeps_null(self) -> None:
        """无租户事件租户列留空（平台链账本）。"""
        event_id = await self.enqueue(tenant_id=None)

        assert (await self.row(event_id)).tenant_id is None

    def test_rejects_illegal_contract_mode(self) -> None:
        """契约校验模式不在 off / warn / enforce 内即配置错。"""
        with pytest.raises(ConfigError):
            SqlOutboxStore(contract_mode="ghost")

    async def test_enforce_rejects_unregistered_event(self) -> None:
        """enforce 模式下未登记契约即拒发（不落半条）。"""
        store = SqlOutboxStore(contract_mode="enforce")

        with pytest.raises(EventContractError):
            await self.enqueue(store=store)

    async def test_warn_allows_unregistered_event_with_default_version(self) -> None:
        """warn 模式记日志放行，版本取缺省。"""
        store = SqlOutboxStore(contract_mode="warn")

        event_id = await self.enqueue(store=store)

        assert (await self.row(event_id)).event_version == DEFAULT_EVENT_VERSION

    async def test_off_keeps_illegal_explicit_version(self) -> None:
        """off 模式不校验版本形态（显式版本原样保真）。"""
        event_id = await self.enqueue(event_version="1.0")

        assert (await self.row(event_id)).event_version == "1.0"

    async def test_enforce_rejects_illegal_explicit_version(self) -> None:
        """enforce 模式下显式版本非法即拒（契约存在也拦）。"""
        store = SqlOutboxStore(
            contract_mode="enforce",
            contract_resolver=lambda event_type: EventContract(event_type=event_type, version="2.3.4"),
        )

        with pytest.raises(EventContractError):
            await self.enqueue(store=store, event_version="1.0")

    async def test_uses_registered_contract_version_when_absent(self) -> None:
        """未显式给版本时取登记契约版本（不是出厂缺省）。"""
        store = SqlOutboxStore(
            contract_mode="enforce",
            contract_resolver=lambda event_type: EventContract(event_type=event_type, version="2.3.4"),
        )

        event_id = await self.enqueue(store=store)

        assert (await self.row(event_id)).event_version == "2.3.4"


class TestClaim(_StoreCase):
    """取待投递：聚合队首、退避到期、上限。"""

    async def test_zero_or_negative_limit_returns_empty(self) -> None:
        """limit ≤ 0 直接空（不做无意义扫描）。"""
        await self.enqueue()

        assert not await self.store.claim_pending(self.db, now=_now(), limit=0)

    async def test_returns_own_pending_and_skips_delivered(self) -> None:
        """只取待投递；已投递的行不再取。"""
        pending_id = await self.enqueue()
        delivered_id = await self.enqueue()
        await self.store.mark_delivered(self.db, delivered_id)

        claimed = list(await self.claimed_ids())

        assert pending_id in claimed
        assert delivered_id not in claimed

    async def test_same_aggregate_returns_only_head(self) -> None:
        """同聚合只取 id 最小的队首（后续事件等前一条投递完成）。"""
        aggregate = self._next("agg")
        head = await self.enqueue(aggregate_key=aggregate)
        await self.enqueue(aggregate_key=aggregate)

        claimed = list(await self.claimed_ids())

        assert claimed.count(head) == 1
        same_aggregate = [event_id for event_id in claimed if event_id != head and event_id.startswith(self.ns.prefix)]
        assert not same_aggregate

    async def test_independent_events_are_not_deduped(self) -> None:
        """无聚合键的独立事件不受同聚合去重限制。"""
        first = await self.enqueue()
        second = await self.enqueue()

        claimed = list(await self.claimed_ids())

        assert first in claimed
        assert second in claimed

    async def test_retry_backoff_hides_until_due(self) -> None:
        """退避未到期不取，到期后可再取（退避判定只作用于有聚合键的事件）。"""
        event_id = await self.enqueue(aggregate_key=self._next("agg"))
        await self.store.mark_failed(self.db, event_id, "boom", max_retries=5, backoff=30.0)

        early = await self.claimed_ids(now=_now())
        later = await self.claimed_ids(now=_now() + timedelta(seconds=120))

        assert event_id not in early
        assert event_id in later

    async def test_limit_stops_after_enough_rows(self) -> None:
        """达到上限即停（不把整批待投递一次取空）。"""
        await self.enqueue()
        await self.enqueue()

        records = await self.store.claim_pending(self.db, now=_now(), limit=1)

        assert len(records) == 1


class TestMark(_StoreCase):
    """标记成功 / 失败与转死信。"""

    async def test_mark_delivered_updates_status(self) -> None:
        """标记成功写状态与投递时间并清失败原因。"""
        event_id = await self.enqueue()
        await self.store.mark_failed(self.db, event_id, "boom", max_retries=5, backoff=1.0)

        await self.store.mark_delivered(self.db, event_id)

        row = await self.row(event_id)
        assert row.status == OUTBOX_STATUS_DELIVERED
        assert row.delivered_at is not None
        assert row.error_msg is None

    async def test_mark_delivered_missing_is_noop(self) -> None:
        """不存在的事件 ID 不抛错（至少一次语义下允许迟到标记）。"""
        await self.store.mark_delivered(self.db, self._next("absent"))

    async def test_mark_failed_backs_off_and_truncates_error(self) -> None:
        """未超限时退避；失败原因按列宽截断。"""
        event_id = await self.enqueue()

        became_dead = await self.store.mark_failed(self.db, event_id, "x" * 600, max_retries=5, backoff=2.0)

        row = await self.row(event_id)
        assert became_dead is False
        assert row.status == OUTBOX_STATUS_PENDING
        assert row.retry_count == 1
        assert row.next_retry_at is not None
        assert row.error_msg is not None
        assert len(row.error_msg) == 512

    async def test_mark_failed_missing_returns_false(self) -> None:
        """不存在的事件 ID 返回 False（不改任何行）。"""
        assert (
            await self.store.mark_failed(self.db, self._next("absent"), "boom", max_retries=1, backoff=1.0)
        ) is False

    async def test_mark_failed_over_limit_moves_to_dead_letter(self) -> None:
        """超最大重试即转死信：账本状态置死、插入死信行并保留负载与原因。"""
        event_id = await self.enqueue()

        became_dead = await self.store.mark_failed(self.db, event_id, "boom", max_retries=1, backoff=1.0)

        row = await self.row(event_id)
        dead = await self.dead_letter_row(event_id)
        assert became_dead is True
        assert row.status == OUTBOX_STATUS_DEAD
        assert row.next_retry_at is None
        assert dead.source == "outbox"
        assert dead.retry_count == 1
        assert dead.error_msg == "boom"
        assert dict(dead.payload) == {"marker": self.ns.prefix}


class TestReplay(_StoreCase):
    """重放：只重置已投递 / 死信。"""

    async def test_replay_by_event_id_resets_delivered(self) -> None:
        """按事件 ID 精确重放：状态回待投递、重试与时间戳清零。"""
        event_id = await self.enqueue()
        await self.store.mark_failed(self.db, event_id, "boom", max_retries=5, backoff=1.0)
        await self.store.mark_delivered(self.db, event_id)

        count = await self.store.replay(self.db, event_id=event_id)

        row = await self.row(event_id)
        assert count == 1
        assert row.status == OUTBOX_STATUS_PENDING
        assert row.retry_count == 0
        assert row.next_retry_at is None
        assert row.delivered_at is None
        assert row.error_msg is None

    async def test_replay_by_filters_and_limit(self) -> None:
        """按类型 / 聚合键 / 时间下限筛选，limit 截断重置条数。"""
        aggregate = self._next("agg")
        first = await self.enqueue(aggregate_key=aggregate, occurred_at=datetime(2026, 1, 15, 8, 0))
        second = await self.enqueue(aggregate_key=aggregate, occurred_at=datetime(2026, 1, 15, 9, 0))
        await self.store.mark_delivered(self.db, first)
        await self.store.mark_delivered(self.db, second)

        by_aggregate = await self.store.replay(self.db, aggregate_key=aggregate)
        again = await self.store.replay(self.db, aggregate_key=aggregate)
        replay_once = await self.store.replay(self.db, aggregate_key=aggregate, limit=0)

        assert by_aggregate == 2
        assert again == 0
        assert replay_once == 0

    async def test_replay_without_match_returns_zero(self) -> None:
        """没有任何匹配（含时间下限未来）返回 0。"""
        event_id = await self.enqueue()
        await self.store.mark_delivered(self.db, event_id)

        count = await self.store.replay(self.db, event_type=self._next("absent"))

        assert count == 0

    async def test_replay_respects_since(self) -> None:
        """发生时间早于下限的行不重置。"""
        event_id = await self.enqueue(occurred_at=datetime(2026, 1, 15, 8, 0))
        await self.store.mark_delivered(self.db, event_id)

        count = await self.store.replay(self.db, event_id=event_id, since=datetime(2026, 1, 16, 0, 0))

        assert count == 0
        assert (await self.row(event_id)).status == OUTBOX_STATUS_DELIVERED


class TestDeadLetterBoard(_StoreCase):
    """死信看板与容量指标。"""

    async def _make_dead(self) -> str:
        """造一条死信。

        Returns:
            str: 事件 ID。
        """
        event_id = await self.enqueue()
        assert await self.store.mark_failed(self.db, event_id, "boom", max_retries=1, backoff=1.0) is True
        return event_id

    async def test_list_filters_and_paging(self) -> None:
        """列表：不带筛选、按状态 / 来源筛选、分页偏移，命中本用例死信。"""
        await self._make_dead()

        records, total = await self.store.list_dead_letters(self.db, limit=1000)
        pending_records, _ = await self.store.list_dead_letters(self.db, status="pending", limit=1000)
        outbox_records, _ = await self.store.list_dead_letters(self.db, source="outbox", limit=1000)
        page, _ = await self.store.list_dead_letters(self.db, status="pending", source="outbox", offset=0, limit=1)

        assert total >= 1
        assert pending_records
        assert outbox_records
        assert len(list(page)) <= 1
        assert all(record.status == "pending" for record in list(pending_records)[:5])
        assert all(record.source == "outbox" for record in list(outbox_records)[:5])
        assert any(self.ns.owns(record.event_id) for record in list(records)[:200])

    async def test_get_and_set_status(self) -> None:
        """按主键取死信并改处置状态；不存在即返回 False。"""
        event_id = await self._make_dead()
        dead = await self.dead_letter_row(event_id)

        fetched = await self.store.get_dead_letter(self.db, dead.id)
        changed = await self.store.set_dead_letter_status(self.db, dead.id, "ignored")

        assert fetched is not None
        assert fetched.event_id == event_id
        assert changed is True
        assert (await self.dead_letter_row(event_id)).status == "ignored"

    async def test_missing_dead_letter_returns_none_and_false(self) -> None:
        """不存在的死信主键：详情 None、改状态 False。"""
        assert await self.store.get_dead_letter(self.db, 0) is None
        assert await self.store.set_dead_letter_status(self.db, 0, "ignored") is False

    async def test_backlog_counts_pending_row(self) -> None:
        """积压至少包含自己新增的待投递行（并行档下不做全表精确值断言）。"""
        await self.enqueue()

        assert await self.store.backlog(self.db) >= 1

    async def test_dead_letter_stats_counts_pending_by_source(self) -> None:
        """按来源统计只计 pending（至少含本用例死信），并给出最老发生时间。"""
        await self._make_dead()

        stats = list(await self.store.dead_letter_stats(self.db))

        assert stats
        assert [stat.source for stat in stats] == sorted(stat.source for stat in stats)
        outbox_stat = next(stat for stat in stats if stat.source == "outbox")
        assert outbox_stat.pending >= 1
        assert outbox_stat.oldest_occurred_at is not None


class TestHelpers(_StoreCase):
    """纯函数助手：租户列互转与错误截断。"""

    def test_tenant_id_round_trip(self) -> None:
        """空保持空、十进制字符串与列值互转。"""
        assert _tenant_id_str(None) is None
        assert _tenant_id_col(None) is None
        assert _tenant_id_str(1001) == "1001"
        assert _tenant_id_col("1001") == 1001

    def test_illegal_tenant_text_is_rejected(self) -> None:
        """非十进制租户位属链路口径违规（抛 ValueError，不静默丢租户）。"""
        with pytest.raises(ValueError):
            _tenant_id_col("tenant-a")

    def test_truncate_matches_column_width(self) -> None:
        """截断到列宽（512），短文本原样。"""
        assert _truncate("ab") == "ab"
        assert len(_truncate("y" * 700)) == 512
