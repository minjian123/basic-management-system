"""跨服务事务管理器真库档：恢复器在**真实账本库**上完成一轮对账。

与 `domains/txn/services/test_recovery.py` 的分工：那份验证「三种决定与留痕」的逻辑分支；
这份只在真库档（`txn-2pc` job）跑一次「真账本读写 + 状态落终态」，证明建表结构、主键/软删条件
与方言侧 SQL 在真实库上一致（结构与播种由 pytest 初始化阶段完成，用例不得自建库 / 建表）。

分支驱动仍用记录型替身（`RecordingBranchDriver`）：本档要证的是**账本与恢复器**，不是各参与方
的 XA 执行链（后者由 `libs/bms_core/tests/integration/test_cross_db_2pc.py` 连真库验证）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.base import TXN_ACTIVE, TXN_COMMITTED, TXN_COMMITTING, TXN_ROLLED_BACK
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, RecordingBranchDriver

pytestmark = [pytest.mark.kiwi_id(3512), pytest.mark.integration]


class TestRecoveryTrueDb(TxnDbCase):
    """真库账本 + 恢复器单轮对账（已过决定点提交 / 决定点前回滚）。"""

    async def test_committing_txn_driven_to_commit(self) -> None:
        """已过决定点（`committing`）⇒ 驱动提交并在真库落 `committed`。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="true-db-commit", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(self.coordinator(driver))

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled >= 1
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED
        assert ACTION_COMMIT in driver.actions()

    async def test_active_txn_driven_to_rollback(self) -> None:
        """决定点前（`active`）⇒ 驱动回滚并在真库落 `rolled_back`。"""
        driver = RecordingBranchDriver()
        row = await self.create_txn(suffix="true-db-rollback", state=TXN_ACTIVE)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(self.coordinator(driver))

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled >= 1
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK
        assert ACTION_ROLLBACK in driver.actions()
