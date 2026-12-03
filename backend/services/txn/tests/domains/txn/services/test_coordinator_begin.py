"""协调器开启全局事务：分支校验、`xid` 派生与落库。

`begin` 只做三件事：校验分支声明、落主记录与分支、回快照。它是「决定点之前」的唯一写入口，
因此校验必须前置（否则会留下无法驱动的空事务）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.transaction.base import BRANCH_ACTIVE, TXN_ACTIVE, BranchSpec
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, ACTION_VERIFY, RecordingBranchDriver, RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3498)


def _spec(branch_id: str, *, service: str = "identity", db_key: str = "platform") -> BranchSpec:
    """构造一条分支声明。

    Args:
        branch_id: 分支标识。
        service: 参与方服务键。
        db_key: 库键。

    Returns:
        BranchSpec: 分支声明。
    """
    return BranchSpec(branch_id=branch_id, service=service, db_key=db_key)


class TestCoordinatorBegin(TxnDbCase):
    """开启全局事务。"""

    async def test_begin_persists_txn_and_branches(self) -> None:
        """合法声明落一条主记录 + 每条分支一行，状态均为 `active`。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        branches = ConcurrentStableList([_spec("b1"), _spec("b2", service="file", db_key="tenant:1001")])

        snapshot = await coordinator.begin(caller_service=self.caller_service(), branches=branches)

        assert snapshot.state == TXN_ACTIVE
        assert snapshot.caller_service == self.caller_service()
        assert [ref.branch_id for ref in snapshot.branches] == ["b1", "b2"]
        assert [ref.state for ref in snapshot.branches] == [BRANCH_ACTIVE, BRANCH_ACTIVE]

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ACTIVE
        rows = await GlobalTxnBranchRepository(self.session).list_by_txn(snapshot.global_txn_id)
        assert [row.db_key for row in rows] == ["platform", "tenant:1001"]

    async def test_branch_xid_follows_gtrid_bqual_form(self) -> None:
        """分支 `xid` 由 TM 按 `gtrid|bqual` 派生（参与方原样透传，不自造）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        snapshot = await coordinator.begin(
            caller_service=self.caller_service(), branches=ConcurrentStableList([_spec("b7")])
        )

        assert snapshot.branches[0].xid == f"{snapshot.global_txn_id}|b7"

    async def test_empty_branches_rejected(self) -> None:
        """空分支清单直接拒（10001），不落任何行。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError) as exc:
            await coordinator.begin(caller_service=self.caller_service(), branches=ConcurrentStableList[BranchSpec]())

        assert exc.value.code == 10001
        assert "至少需要一个分支" in str(exc.value)

    async def test_duplicate_branch_id_rejected(self) -> None:
        """同一事务内分支标识重复即拒（`bqual` 冲突会让驱动幂等失效）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError) as exc:
            await coordinator.begin(
                caller_service=self.caller_service(),
                branches=ConcurrentStableList([_spec("b1"), _spec("b1", service="file")]),
            )

        assert exc.value.code == 10001
        assert "分支标识重复" in str(exc.value)

    async def test_overlong_branch_id_rejected(self) -> None:
        """分支标识超过 XA `bqual` 上限即拒（长度校验统一在 `build_branch_xid`）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError) as exc:
            await coordinator.begin(
                caller_service=self.caller_service(),
                branches=ConcurrentStableList([_spec("b" * 17)]),
            )

        assert exc.value.code == 10001
        assert "分支标识过长" in str(exc.value)

    async def test_deadline_uses_explicit_timeout(self) -> None:
        """显式超时优先于配置缺省。"""
        coordinator = self.coordinator(RecordingBranchDriver(), deadline_seconds=3600.0)
        before = datetime.now(UTC)

        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([_spec("b1")]),
            timeout_seconds=30.0,
        )

        assert snapshot.deadline_at is not None
        assert timedelta(seconds=25) < snapshot.deadline_at - before < timedelta(seconds=35)

    async def test_deadline_falls_back_to_configured_value(self) -> None:
        """未显式给超时时取协调器的 `deadline_seconds`。"""
        coordinator = self.coordinator(RecordingBranchDriver(), deadline_seconds=120.0)
        before = datetime.now(UTC)

        snapshot = await coordinator.begin(
            caller_service=self.caller_service(), branches=ConcurrentStableList([_spec("b1")])
        )

        assert snapshot.deadline_at is not None
        assert timedelta(seconds=115) < snapshot.deadline_at - before < timedelta(seconds=125)

    async def test_begin_reports_state_metric(self) -> None:
        """状态迁移上报 `bms_txn_global_total{state=active}`。"""
        metrics = RecordingMetrics()
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=metrics)

        await coordinator.begin(caller_service=self.caller_service(), branches=ConcurrentStableList([_spec("b1")]))

        assert metrics.counter_names() == ["bms_txn_global_total"]
        assert metrics.counter_labels("bms_txn_global_total")[0]["state"] == TXN_ACTIVE

    async def test_begin_does_not_touch_driver(self) -> None:
        """开启阶段不驱动分支（驱动只发生在决定点前后）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)

        await coordinator.begin(caller_service=self.caller_service(), branches=ConcurrentStableList([_spec("b1")]))

        assert driver.actions() == []
        assert {ACTION_VERIFY, ACTION_COMMIT, ACTION_ROLLBACK}.isdisjoint(driver.actions())
