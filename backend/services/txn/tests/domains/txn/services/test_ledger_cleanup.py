"""账本保留期清理：只删终态超期，分支随主记录同批硬删。

清理是唯一会「物理删除」账本的地方，因此守三条：**只删终态**（在途事务必须留给恢复器）、
**主记录与其分支同批删**（不留孤儿）、**台账自身也是清理对象**（不写台账、只以指标与日志留痕）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.transaction.base import TXN_ACTIVE, TXN_COMMITTED, TXN_ROLLED_BACK
from bms_txn.domains.txn.repositories.ledger import (
    GlobalTxnBranchRepository,
    GlobalTxnRecoveryRepository,
    GlobalTxnRepository,
)
from bms_txn.domains.txn.services.ledger_cleanup import METRIC_CLEANED
from tests_support.service_cases import TxnDbCase
from tests_support.txn import RecordingMetrics, earlier

pytestmark = pytest.mark.kiwi_id(3508)


class TestLedgerCleanup(TxnDbCase):
    """清理的删面与计面。"""

    async def test_dry_run_counts_without_deleting(self) -> None:
        """`dry_run` 只统计：主记录、分支、台账三类都计数，库内一行不少。"""
        row = await self.create_txn(suffix="dry", state=TXN_COMMITTED, age_days=90)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b2")
        await self.create_recovery(global_txn_id=row.global_txn_id, age_days=90)

        stats = await self.cleanup().run_once(dry_run=True, caller_services=self.scope())

        assert stats.globals == 1
        assert stats.branches == 2
        assert stats.recoveries == 1
        assert stats.total == 4
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is not None

    async def test_cleanup_deletes_expired_terminal_with_branches(self) -> None:
        """终态超期：主记录与其分支同批删除，台账同时清理。"""
        row = await self.create_txn(suffix="purge", state=TXN_ROLLED_BACK, age_days=90)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        await self.create_recovery(global_txn_id=row.global_txn_id, age_days=90)

        stats = await self.cleanup().run_once(caller_services=self.scope())

        assert stats.globals == 1
        assert stats.branches == 1
        assert stats.recoveries == 1
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is None
        assert list(await GlobalTxnBranchRepository(self.session).list_by_txn(row.global_txn_id)) == []

    async def test_cleanup_keeps_in_flight_txn(self) -> None:
        """在途事务即使早已超过保留期也不清（守「决定点后必须提交」的不变量）。"""
        row = await self.create_txn(suffix="inflight", state=TXN_ACTIVE, age_days=400)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")

        stats = await self.cleanup().run_once(caller_services=self.scope())

        assert stats.globals == 0
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is not None

    async def test_cleanup_keeps_within_retention(self) -> None:
        """保留期内的终态不清（刚提交的事务要留着给调用方查询）。"""
        row = await self.create_txn(suffix="fresh", state=TXN_COMMITTED, age_days=0)

        stats = await self.cleanup().run_once(caller_services=self.scope())

        assert stats.globals == 0
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is not None

    async def test_cleanup_respects_caller_scope(self) -> None:
        """发起方范围外的行不动（分批清理 / 用例隔离依据）。"""
        mine = await self.create_txn(suffix="mine", state=TXN_COMMITTED, age_days=90)
        theirs = await self.create_txn(
            suffix="theirs", caller_service=self.caller_service("other"), state=TXN_COMMITTED, age_days=90
        )

        await self.cleanup().run_once(caller_services=self.scope())

        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(mine.global_txn_id) is None
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(theirs.global_txn_id) is not None

    async def test_cleanup_reports_rows_by_scope(self) -> None:
        """删除行数按 `global` / `branch` / `recovery` 三个 scope 上报。"""
        metrics = RecordingMetrics()
        row = await self.create_txn(suffix="metric", state=TXN_COMMITTED, age_days=90)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")
        await self.create_recovery(global_txn_id=row.global_txn_id, age_days=90)

        await self.cleanup(metrics=metrics).run_once(caller_services=self.scope())

        scopes = [labels["scope"] for labels in metrics.counter_labels(METRIC_CLEANED)]
        assert scopes == ["global", "branch", "recovery"]

    async def test_cleanup_reports_only_nonzero_scopes(self) -> None:
        """某类计数为 0 时跳过该 scope（主记录有、分支与台账无 ⇒ 只报 `global`）。"""
        metrics = RecordingMetrics()
        await self.create_txn(suffix="only-global", state=TXN_COMMITTED, age_days=90)

        stats = await self.cleanup(metrics=metrics).run_once(caller_services=self.scope())

        assert stats.branches == 0
        assert stats.recoveries == 0
        assert [labels["scope"] for labels in metrics.counter_labels(METRIC_CLEANED)] == ["global"]

    async def test_cleanup_without_rows_reports_nothing(self) -> None:
        """无删除不发指标（避免零值噪声）。"""
        metrics = RecordingMetrics()

        stats = await self.cleanup(metrics=metrics).run_once(caller_services=self.scope())

        assert stats.total == 0
        assert METRIC_CLEANED not in metrics.counter_names()

    async def test_cleanup_without_metrics_does_not_raise(self) -> None:
        """未装配指标时照常清理（指标缺省为空操作）。"""
        row = await self.create_txn(suffix="no-metric", state=TXN_COMMITTED, age_days=90)

        stats = await self.cleanup(metrics=None).run_once(caller_services=self.scope())

        assert stats.globals == 1
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is None

    async def test_custom_retention_window(self) -> None:
        """保留期可配：7 天窗口下 10 天前的终态即被清。"""
        row = await self.create_txn(suffix="window", state=TXN_COMMITTED, age_days=10)

        stats = await self.cleanup(retention_days=7).run_once(caller_services=self.scope())

        assert stats.globals == 1
        assert await GlobalTxnRepository(self.session).get_by_global_txn_id(row.global_txn_id) is None

    async def test_recovery_ledger_kept_within_retention(self) -> None:
        """台账按 `detected_at` 判保留期：期内不动。"""
        await self.create_txn(suffix="ledger-keep", state=TXN_COMMITTED, age_days=90)
        fresh = await self.create_recovery(global_txn_id=self.txn_id("ledger-keep"))

        stats = await self.cleanup().run_once(caller_services=self.scope())

        assert stats.recoveries == 0
        rows = await GlobalTxnRecoveryRepository(self.session).list_recent(limit=500)
        assert fresh.id in {item.id for item in rows}

    async def test_run_once_requires_non_empty_caller_scope(self) -> None:
        """通用清理必须带非空范围：漏传 / 空清单立即报错（全表须显式 run_all）。"""
        cleanup = self.cleanup()
        with pytest.raises(TypeError):
            await cleanup.run_once()  # pyright: ignore[reportCallIssue]
        with pytest.raises(ConfigError):
            await cleanup.run_once(caller_services=ConcurrentStableList[str]())

    async def test_run_all_purges_whole_ledger_across_scopes(self) -> None:
        """`run_all` 专用全表入口：跨发起方清理终态超期，保留有效行与在途行。

        注入较早的 `now` 令截止时刻落在 3 年前，避免误删并行用例近期的账本行。
        """
        mine = await self.create_txn(suffix="all-mine", state=TXN_COMMITTED, age_days=1200)
        other = await self.create_txn(
            suffix="all-other",
            caller_service=self.caller_service("other"),
            state=TXN_ROLLED_BACK,
            age_days=1200,
        )
        fresh_other = await self.create_txn(
            suffix="all-fresh",
            caller_service=self.caller_service("other"),
            state=TXN_COMMITTED,
            age_days=0,
        )
        old_active = await self.create_txn(suffix="all-active", state=TXN_ACTIVE, age_days=1200)

        stats = await self.cleanup().run_all(now=earlier(days=1000))

        repo = GlobalTxnRepository(self.session)
        assert stats.globals >= 2
        assert await repo.get_by_global_txn_id(mine.global_txn_id) is None
        assert await repo.get_by_global_txn_id(other.global_txn_id) is None
        assert await repo.get_by_global_txn_id(fresh_other.global_txn_id) is not None
        assert await repo.get_by_global_txn_id(old_active.global_txn_id) is not None
