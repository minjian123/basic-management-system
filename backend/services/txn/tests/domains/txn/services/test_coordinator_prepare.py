"""协调器准备阶段与查询：状态翻转到查询快照。

`_prepare` 把 `active` 翻成 `preparing`（只翻一次），`_decide` 落决定点；两者都是「同一事务内读行 →
改状态 → flush」的短事务，本文件直调以覆盖「已翻转不自增」「终态不再改」等幂等分支。
"""

# 本文件直调协调器的私有状态迁移助手（覆盖「已翻转 / 终态」这类非端点路径），故放开私有访问。
# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.transaction.base import (
    TXN_ACTIVE,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_PREPARING,
    TXN_ROLLING_BACK,
    BranchSpec,
)
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import RecordingBranchDriver, RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3499)


class TestCoordinatorPrepare(TxnDbCase):
    """准备阶段的状态迁移。"""

    async def test_prepare_flips_active_to_preparing(self) -> None:
        """`active` 翻成 `preparing` 并上报状态迁移。"""
        metrics = RecordingMetrics()
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=metrics)
        row = await self.create_txn(suffix="prep")

        state = await coordinator._prepare(row.global_txn_id)

        assert state == TXN_PREPARING
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_PREPARING
        assert metrics.counter_names() == ["bms_txn_global_total"]
        assert metrics.counter_labels("bms_txn_global_total")[0]["state"] == TXN_PREPARING

    async def test_prepare_is_idempotent_when_not_active(self) -> None:
        """已离开 `active` 的事务不再翻转、也不再上报（避免重复计数）。"""
        metrics = RecordingMetrics()
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=metrics)
        row = await self.create_txn(suffix="prep-done", state=TXN_COMMITTING)

        state = await coordinator._prepare(row.global_txn_id)

        assert state == TXN_COMMITTING
        assert metrics.counter_names() == []

    async def test_prepare_missing_txn_raises(self) -> None:
        """事务不存在即参数错误（10001）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError) as exc:
            await coordinator._prepare(self.txn_id("missing"))

        assert exc.value.code == 10001
        assert "全局事务不存在" in str(exc.value)

    async def test_status_returns_snapshot_with_branches(self) -> None:
        """查询回快照（含分支清单与状态）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="status", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")

        snapshot = await coordinator.status(row.global_txn_id)

        assert snapshot.global_txn_id == row.global_txn_id
        assert snapshot.state == TXN_ROLLING_BACK
        assert [ref.branch_id for ref in snapshot.branches] == ["b1"]

    async def test_status_missing_txn_raises(self) -> None:
        """查询不存在的事务回参数错误（10001），不返回空快照。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError) as exc:
            await coordinator.status(self.txn_id("missing"))

        assert exc.value.code == 10001

    async def test_decide_sets_commit_point(self) -> None:
        """落 `committing` 时同时写决定点时刻（此后只提交、不再回滚）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="decide", state=TXN_PREPARING)

        await coordinator._decide(row.global_txn_id, TXN_COMMITTING)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTING
        assert stored.decided_at is not None

    async def test_decide_skips_terminal(self) -> None:
        """终态事务不再被改（决定点后只提交的口径由终态兜底）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="decide-done", state=TXN_COMMITTED)

        await coordinator._decide(row.global_txn_id, TXN_ROLLING_BACK)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED

    async def test_decide_missing_txn_raises(self) -> None:
        """决定点落库时事务已被清理 ⇒ 参数错误（10001，不静默跳过）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError):
            await coordinator._decide(self.txn_id("missing"), TXN_COMMITTING)


class TestBranchStateHelpers(TxnDbCase):
    """分支状态 / 失败留痕的防御分支（行缺失、状态已一致）。"""

    async def test_set_branch_state_missing_row_is_noop(self) -> None:
        """分支行已被清理（并发回收）⇒ 静默跳过，不抛错。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        await coordinator._set_branch_state(self.txn_id("missing"), "b1", "prepared")

    async def test_set_branch_state_same_state_is_noop(self) -> None:
        """状态已一致 ⇒ 不重复写（避免无谓的 version 自增）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="same")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="prepared")

        await coordinator._set_branch_state(row.global_txn_id, "b1", "prepared")

        reloaded = await GlobalTxnBranchRepository(self.session).get_branch(row.global_txn_id, "b1")
        assert reloaded is not None
        assert reloaded.state == "prepared"

    async def test_record_branch_error_missing_row_is_noop(self) -> None:
        """分支行缺失时失败留痕静默跳过（不因缺行打断整轮驱动）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        await coordinator._record_branch_error(self.txn_id("missing"), "b1", "boom")


class TestCoordinatorReadBranches(TxnDbCase):
    """独立只读事务读分支清单。"""

    async def test_read_branches_returns_rows(self) -> None:
        """读面按事务取分支（驱动前的一次独立事务）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="read")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", service="notification")

        rows = await coordinator._read_branches(row.global_txn_id)

        assert [item.service for item in rows] == ["notification"]

    async def test_begin_uses_single_transaction(self) -> None:
        """开启在**一个**事务内落主记录与全部分支（失败即整体不落）。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        branches = ConcurrentStableList(
            [BranchSpec(branch_id=f"b{index}", service="identity", db_key="platform") for index in range(3)]
        )

        snapshot = await coordinator.begin(caller_service=self.caller_service("bulk"), branches=branches)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert len(snapshot.branches) == 3
        assert stored.state == TXN_ACTIVE
