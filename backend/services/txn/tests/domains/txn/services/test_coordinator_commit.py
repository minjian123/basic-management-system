"""协调器提交核验：全票提交、否决回滚与决定点续行。

提交是 TM 的核心不变量：**全票 `prepared` 才落 `committing`**（决定点），任何一项核验失败或抛错都按
否决处理并回滚全部分支；落过决定点的事务再进来只续行驱动、不再重新核验。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_ROLLED_BACK,
    BranchSpec,
)
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, ACTION_VERIFY, RecordingBranchDriver

pytestmark = pytest.mark.kiwi_id(3500)


class TestCoordinatorCommit(TxnDbCase):
    """提交核验与决定点。"""

    async def test_commit_all_prepared_reaches_committed(self) -> None:
        """全票 `prepared`：落决定点 → 逐分支提交 → 终态 `committed`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        result = await coordinator.commit(snapshot.global_txn_id)

        assert result.state == TXN_COMMITTED
        assert result.decided_at is not None
        assert [ref.state for ref in result.branches] == ["committed"]
        assert ACTION_VERIFY in driver.actions()
        assert ACTION_COMMIT in driver.actions()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED

    async def test_commit_rejected_branch_rolls_back_all(self) -> None:
        """任一分支持有未准备（`active`）⇒ 全体回滚，不落提交决定点。"""
        driver = RecordingBranchDriver(verify_state="active")
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        result = await coordinator.commit(snapshot.global_txn_id)

        assert result.state == TXN_ROLLED_BACK
        assert result.decided_at is None
        assert ACTION_ROLLBACK in driver.actions()
        assert ACTION_COMMIT not in driver.actions()

    async def test_commit_verify_error_counts_as_rejection(self) -> None:
        """核验抛错按否决处理：留痕失败原因与重试次数，然后回滚。"""
        driver = RecordingBranchDriver(fail_actions=("verify",))
        coordinator = self.coordinator(driver)
        snapshot = await coordinator.begin(
            caller_service=self.caller_service(),
            branches=ConcurrentStableList([BranchSpec(branch_id="b1", service="identity", db_key="platform")]),
        )

        result = await coordinator.commit(snapshot.global_txn_id)

        assert result.state == TXN_ROLLED_BACK
        row = await GlobalTxnBranchRepository(self.session).get_branch(snapshot.global_txn_id, "b1")
        assert row is not None
        assert row.retry_count >= 1
        assert row.last_error is not None
        assert "verify" in row.last_error

    async def test_commit_without_branches_rolls_back(self) -> None:
        """分支行缺失（被他人清理 / 未落库）⇒ 不满足「全票就绪」，按否决回滚。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="no-branch")

        result = await coordinator.commit(row.global_txn_id)

        assert result.state == TXN_ROLLED_BACK

    async def test_commit_on_terminal_is_noop(self) -> None:
        """终态事务再提交：直接回快照，不再驱动（幂等）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="done", state=TXN_COMMITTED)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state="committed")

        result = await coordinator.commit(row.global_txn_id)

        assert result.state == TXN_COMMITTED
        assert driver.actions() == []

    async def test_commit_resumes_when_already_committing(self) -> None:
        """已过决定点（`committing`）再进来只续行驱动提交，不重新核验。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="resume", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1", state=BRANCH_PREPARED)

        result = await coordinator.commit(row.global_txn_id)

        assert result.state == TXN_COMMITTED
        assert ACTION_VERIFY not in driver.actions()
        assert ACTION_COMMIT in driver.actions()

    async def test_commit_missing_txn_raises(self) -> None:
        """提交不存在的事务回参数错误（10001）。"""
        from bms_core.core.exceptions import ParamError

        coordinator = self.coordinator(RecordingBranchDriver())

        with pytest.raises(ParamError):
            await coordinator.commit(self.txn_id("missing"))
