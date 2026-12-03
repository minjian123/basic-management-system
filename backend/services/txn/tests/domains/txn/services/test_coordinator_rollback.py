"""协调器回滚与幂等吸收：决定点前有效、之后只提交。

回滚请求只在**决定点之前**有效；一旦账本落过 `committing`，调用方再请求回滚也只能被幂等吸收
（改为驱动提交）——否则「决定点后所有分支最终必须 commit」的不变量会被打破。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    TXN_COMMITTING,
    TXN_ROLLED_BACK,
    TXN_ROLLING_BACK,
    BranchSpec,
)
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, RecordingBranchDriver

pytestmark = pytest.mark.kiwi_id(3501)


class TestCoordinatorRollback(TxnDbCase):
    """回滚路径与幂等吸收。"""

    async def test_rollback_before_decision_point(self) -> None:
        """决定点前回滚：全部分支回滚、终态 `rolled_back`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        result = await coordinator.rollback(snapshot.global_txn_id)

        assert result.state == TXN_ROLLED_BACK
        assert [ref.state for ref in result.branches] == ["rolled_back"]
        assert ACTION_ROLLBACK in driver.actions()
        assert ACTION_COMMIT not in driver.actions()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK

    async def test_rollback_after_decision_point_commits(self) -> None:
        """已过决定点：回滚请求被幂等吸收，改为驱动提交并落 `committed`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="post-point", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        result = await coordinator.rollback(row.global_txn_id)

        assert result.state == "committed"
        assert ACTION_COMMIT in driver.actions()
        assert ACTION_ROLLBACK not in driver.actions()

    async def test_rollback_on_terminal_is_noop(self) -> None:
        """终态事务再回滚：直接回快照，不再驱动。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="done", state=TXN_ROLLED_BACK)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="rolled_back")

        result = await coordinator.rollback(row.global_txn_id)

        assert result.state == TXN_ROLLED_BACK
        assert driver.actions() == []

    async def test_rollback_drive_failure_keeps_pending_state(self) -> None:
        """回滚驱动失败：保持 `rolling_back`、记重试次数，交由恢复器重驱动（不落终态）。"""
        driver = RecordingBranchDriver(fail_actions=("rollback",))
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        result = await coordinator.rollback(snapshot.global_txn_id)

        assert result.state == TXN_ROLLING_BACK
        row = await GlobalTxnBranchRepository(self.session).get_branch(snapshot.global_txn_id, "b1")
        assert row is not None
        assert row.retry_count >= 1
        assert row.last_error is not None

    async def test_repeated_rollback_accumulates_retries(self) -> None:
        """未落终态时重复回滚会一直重驱动，重试次数只增不减（可观测的悬挂信号）。"""
        driver = RecordingBranchDriver(fail_actions=("rollback",))
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        await coordinator.rollback(snapshot.global_txn_id)
        await coordinator.rollback(snapshot.global_txn_id)
        third = await coordinator.rollback(snapshot.global_txn_id)

        row = await GlobalTxnBranchRepository(self.session).get_branch(snapshot.global_txn_id, "b1")
        assert row is not None
        assert row.retry_count == 3
        assert third.state == TXN_ROLLING_BACK

    async def test_rollback_missing_txn_raises(self) -> None:
        """回滚不存在的事务回参数错误（10001）。"""
        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError):
            await coordinator.rollback(self.txn_id("missing"))

    async def test_rollback_skips_already_confirmed_branch(self) -> None:
        """已回滚的分支不重复驱动（驱动幂等由分支状态承担）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="partial")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="rolled_back")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b2")

        result = await coordinator.rollback(row.global_txn_id)

        assert result.state == TXN_ROLLED_BACK
        assert len([action for action in driver.actions() if action == ACTION_ROLLBACK]) == 1
