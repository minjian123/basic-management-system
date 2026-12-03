"""恢复器单轮对账：按决定点驱动至终态并逐事务留痕。

恢复器只做「一轮对账」：读非终态事务 → 按状态决定驱动提交还是回滚 → 落台账 → 计数。它不改业务
数据、不做领导者选举（那是常驻任务的事），所以本文件只验证「给定一次会话的一轮逻辑」。
"""

# 本文件直调恢复器的私有留痕助手（覆盖「事务记录已被清理」这类不可达路径），故放开私有访问。
# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.base import (
    TXN_ACTIVE,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_PREPARING,
    TXN_ROLLED_BACK,
    TXN_ROLLING_BACK,
    BranchSpec,
)
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRecoveryRepository, GlobalTxnRepository
from bms_txn.domains.txn.services.recovery import ACTION_DRIVE_COMMIT, ACTION_DRIVE_ROLLBACK, ACTOR_RECOVERER
from tests_support.service_cases import TxnDbCase
from tests_support.txn import ACTION_COMMIT, ACTION_ROLLBACK, RecordingBranchDriver, RecordingMetrics, earlier

pytestmark = pytest.mark.kiwi_id(3505)


class TestTransactionRecovery(TxnDbCase):
    """单轮对账的三种决定与留痕。"""

    async def test_committing_txn_is_driven_to_commit(self) -> None:
        """已过决定点（`committing`）⇒ 驱动提交并落 `committed`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="commit", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 1
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTED
        assert ACTION_COMMIT in driver.actions()

    async def test_active_txn_is_driven_to_rollback(self) -> None:
        """决定点前（`active`）⇒ 驱动回滚并落 `rolled_back`。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="rollback", state=TXN_ACTIVE)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 1
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK
        assert ACTION_ROLLBACK in driver.actions()

    async def test_expired_active_txn_rolls_back(self) -> None:
        """到期未提交的 `active`（调用方不再提交）⇒ 置回滚。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        row = await self.create_txn(suffix="expired", state=TXN_ACTIVE, deadline_at=earlier(seconds=600))
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK

    async def test_preparing_and_rolling_back_roll_back(self) -> None:
        """`preparing` / `rolling_back` 同属决定点前，一律驱动回滚。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        preparing = await self.create_txn(suffix="prep", state=TXN_PREPARING)
        await self.create_branch(global_txn_id=preparing.global_txn_id, branch_id="b1")
        rolling = await self.create_txn(suffix="rolling", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=rolling.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 2
        for global_txn_id in (preparing.global_txn_id, rolling.global_txn_id):
            stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(global_txn_id)
            assert stored is not None
            assert stored.state == TXN_ROLLED_BACK

    async def test_terminal_txn_not_scanned(self) -> None:
        """终态事务不进扫描面（本轮处置数为 0）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        await self.create_txn(suffix="done", state=TXN_COMMITTED)
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 0
        assert driver.actions() == []

    async def test_caller_scope_limits_scan(self) -> None:
        """发起方范围外的事务不被处置（分批恢复 / 用例隔离的依据）。"""
        driver = RecordingBranchDriver()
        coordinator = self.coordinator(driver)
        mine = await self.create_txn(suffix="mine")
        await self.create_branch(global_txn_id=mine.global_txn_id, branch_id="b1")
        theirs = await self.create_txn(suffix="theirs", caller_service=self.caller_service("other"))
        await self.create_branch(global_txn_id=theirs.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service("other")]))

        assert handled == 1
        assert len(driver.actions()) == 1

    async def test_recovery_ledger_records_action(self) -> None:
        """每次处置落一条台账：动作、处置方、发起方与结论齐备。"""
        coordinator = self.coordinator(RecordingBranchDriver())
        row = await self.create_txn(suffix="ledger", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator)

        await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        rows = await GlobalTxnRecoveryRepository(self.session).list_recent(limit=500)
        mine = [item for item in rows if item.global_txn_id == row.global_txn_id]
        assert len(mine) == 1
        assert mine[0].action == ACTION_DRIVE_COMMIT
        assert mine[0].actor == ACTOR_RECOVERER
        assert mine[0].caller_service == self.caller_service()
        assert mine[0].branch_id is None
        assert "驱动后状态=committed" in str(mine[0].conclusion)

    async def test_recovery_metrics_report_hung_and_action(self) -> None:
        """悬挂计数按本轮扫描数上报，恢复计数按动作上报。"""
        metrics = RecordingMetrics()
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=metrics)
        row = await self.create_txn(suffix="metric", state=TXN_ACTIVE)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator, metrics=metrics)

        await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert metrics.gauge_names() == ["bms_txn_hung"]
        assert metrics.gauges[0]["value"] == 1.0
        labels = metrics.counter_labels("bms_txn_recovery_total")
        assert [item["action"] for item in labels] == [ACTION_DRIVE_ROLLBACK]

    async def test_recovery_without_metrics_does_not_raise(self) -> None:
        """未装配指标出口时照常处置（指标缺省为空操作）。"""
        coordinator = self.coordinator(RecordingBranchDriver(), metrics=None)
        row = await self.create_txn(suffix="no-metric")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        recovery = self.recovery(coordinator, metrics=None)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 1

    async def test_record_conclusion_when_txn_missing(self) -> None:
        """处置后事务记录已被清理 ⇒ 台账结论写「事务记录缺失」（留痕不因缺行中断）。"""
        recovery = self.recovery(self.coordinator(RecordingBranchDriver()))
        missing = self.txn_id("gone")

        await recovery._record(missing, None, ACTION_DRIVE_ROLLBACK, earlier(days=0))

        rows = await GlobalTxnRecoveryRepository(self.session).list_recent(limit=500)
        mine = [item for item in rows if item.global_txn_id == missing]
        assert len(mine) == 1
        assert mine[0].conclusion == "事务记录缺失"
        assert mine[0].caller_service is None

    async def test_round_skips_non_actionable_rows(self) -> None:
        """扫描面里出现终态 / 未知状态行时：二次过滤与「无动作即跳过」都要生效。

        正常路径下 `list_unsettled` 已排除终态，但「读完行、状态被他人改写」是真实竞态；这里用
        只实现 `list_unsettled` 的读面替身把两类行喂进去，断言恢复器既不处置也不抛错。
        """
        from bms_core.core.concurrent import ConcurrentStableList as StableList
        from bms_core.transaction.base import TXN_COMMITTED, TXN_ROLLED_BACK
        from bms_txn.domains.txn.services.recovery import _action_for

        coordinator = self.coordinator(RecordingBranchDriver())
        recovery = self.recovery(coordinator)
        terminal = await self.create_txn(suffix="terminal", state=TXN_COMMITTED)
        unknown = await self.create_txn(suffix="unknown", state="mystery")
        recovery._txns = _ScriptedTxnSource(StableList([terminal, unknown]))  # pyright: ignore[reportPrivateUsage]

        handled = await recovery.run_once(caller_services=self.scope())

        assert handled == 0
        assert _action_for(terminal) is None
        rolled = await self.create_txn(suffix="rolled", state=TXN_ROLLED_BACK)
        assert _action_for(rolled) is None

    async def test_begin_then_recover_full_cycle(self) -> None:
        """完整链路：开启后不提交 ⇒ 恢复器回滚（分支与主记录都到终态）。"""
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
        recovery = self.recovery(coordinator)

        handled = await recovery.run_once(caller_services=ConcurrentStableList([self.caller_service()]))

        assert handled == 1
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(snapshot.global_txn_id)
        assert stored is not None
        assert stored.state == TXN_ROLLED_BACK
        assert len([action for action in driver.actions() if action == ACTION_ROLLBACK]) == 2


class _ScriptedTxnSource:
    """只实现 `list_unsettled` 的读面替身（把指定行喂给恢复器，覆盖二次过滤与无动作跳过）。"""

    def __init__(self, rows: object) -> None:
        """初始化。

        Args:
            rows: 要返回的行清单（插入序集合类）。
        """
        self._rows = rows

    async def list_unsettled(self, *, limit: int = 200, caller_services: object = None) -> object:
        """返回预置行（不查库）。

        Args:
            limit: 单轮上限（忽略）。
            caller_services: 范围（忽略）。

        Returns:
            object: 预置行清单。
        """
        return self._rows
