"""分支驱动与指标：只驱动未确认分支、失败绝不落终态。

`_drive` 是决定点之后的唯一推进器：已确认分支跳过（幂等），任一分支失败就**保持当前状态**并留痕，
由恢复器下轮重驱动——如果失败也落终态，「决定点后只提交」的续行会被终态掩盖。
"""

# 本文件直调协调器的私有驱动助手（覆盖「失败不落终态」这类非端点路径），故放开私有访问。
# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.base import (
    BRANCH_COMMITTED,
    BRANCH_PREPARED,
    BRANCH_ROLLED_BACK,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_ROLLED_BACK,
    TXN_ROLLING_BACK,
    BranchSpec,
)
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, RecordingBranchDriver, RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3502)


class TestCoordinatorDrive(TxnDbCase):
    """驱动到终态与指标上报。"""

    async def test_drive_commits_pending_branches(self) -> None:
        """全部待确认分支驱动成功后落 `committed`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList(
                [
                    BranchSpec(branch_id="b1", service="identity", db_key="platform"),
                    BranchSpec(branch_id="b2", service="file", db_key="tenant:1001"),
                ]
            ),
        )

        await coordinator._drive(snapshot.global_txn_id, commit=True)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED

    async def test_drive_skips_confirmed_branch(self) -> None:
        """已确认的分支不重复驱动（只驱动未确认的那条）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="skip", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_COMMITTED)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b2", state=BRANCH_PREPARED)

        await coordinator._drive(row.global_txn_id, commit=True)

        assert len(driver.calls) == 1
        assert driver.calls[0]["xid"].endswith("|b2")

    async def test_drive_failure_keeps_state_and_records_error(self) -> None:
        """驱动失败：保持 `committing`、记重试次数与原因（截断 512），不落终态。"""
        driver = RecordingBranchDriver(fail_actions=("commit",), error_message="分支提交失败：" + "x" * 900)
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="fail", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        await coordinator._drive(row.global_txn_id, commit=True)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTING
        branch = await GlobalTxnBranchRepository(self.session).get_branch(row.global_txn_id, "b1")
        assert branch is not None
        assert branch.retry_count == 1
        assert branch.last_error is not None
        assert len(branch.last_error) == 512

    async def test_drive_metrics_report_results(self) -> None:
        """成功与失败分别上报 `bms_txn_branch_drive_total{result}`。"""
        metrics = RecordingMetrics()
        driver = RecordingBranchDriver(fail_actions=("commit",))
        coordinator = self.coordinator(driver, metrics=metrics)
        row = await self.create_txn(suffix="metric", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        await coordinator._drive(row.global_txn_id, commit=True)

        results = [labels["result"] for labels in metrics.counter_labels("bms_txn_branch_drive_total")]
        assert results == ["error"]

    async def test_drive_metrics_report_ok(self) -> None:
        """全部分支驱动成功上报 `result=ok`。"""
        metrics = RecordingMetrics()
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=metrics)
        row = await self.create_txn(suffix="metric-ok", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        await coordinator._drive(row.global_txn_id, commit=True)

        results = [labels["result"] for labels in metrics.counter_labels("bms_txn_branch_drive_total")]
        assert results == ["ok"]

    async def test_drive_without_metrics_does_not_raise(self) -> None:
        """未装配指标出口时驱动照常完成（指标缺省为空操作）。"""
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=None)
        row = await self.create_txn(suffix="no-metric")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")

        await coordinator._drive(row.global_txn_id, commit=False)

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK

    async def test_drive_rollback_marks_branches(self) -> None:
        """回滚驱动把分支置 `rolled_back` 并落终态。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="rb", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        await coordinator._drive(row.global_txn_id, commit=False)

        branch = await GlobalTxnBranchRepository(self.session).get_branch(row.global_txn_id, "b1")
        assert branch is not None
        assert branch.state == BRANCH_ROLLED_BACK
        assert ACTION_ROLLBACK in driver.actions()
        assert ACTION_COMMIT not in driver.actions()
