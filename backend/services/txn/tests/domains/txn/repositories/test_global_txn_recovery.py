"""恢复台账仓储：超期扫描、最近处置与物理删除。

台账只留痕（处置动作只驱动协议、禁止改业务数据），因此读面只有三种：按保留期扫超期、按发起方
范围收敛、按最近处置倒序；删除只走清理器的物理删除。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRecoveryRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import earlier

pytestmark = pytest.mark.kiwi_id(3495)


class TestGlobalTxnRecoveryRepository(TxnDbCase):
    """台账仓储的读面与删面。"""

    async def test_list_before_only_expired(self) -> None:
        """超期台账才进清理面（保留期内的一律保留）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        old = await self.create_recovery(global_txn_id=self.txn_id("r-old"), age_days=90)
        fresh = await self.create_recovery(global_txn_id=self.txn_id("r-fresh"), age_days=0)

        rows = await repo.list_before(cutoff=earlier(days=30), limit=500)
        ids = {row.id for row in rows}

        assert old.id in ids
        assert fresh.id not in ids

    async def test_list_before_respects_caller_scope(self) -> None:
        """发起方范围过滤生效（分批清理 / 用例隔离用）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        mine = await self.create_recovery(global_txn_id=self.txn_id("r-scope"), age_days=90)
        other = await self.create_recovery(
            global_txn_id=self.txn_id("r-other"), caller_service=self.caller_service("other"), age_days=90
        )

        rows = await repo.list_before(
            cutoff=earlier(days=30),
            limit=500,
            caller_services=ConcurrentStableList([self.caller_service()]),
        )
        ids = {row.id for row in rows}

        assert mine.id in ids
        assert other.id not in ids

    async def test_list_before_respects_limit(self) -> None:
        """单轮上限生效（清理按批处置，避免一次拉全表）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        await self.create_recovery(global_txn_id=self.txn_id("r-lim"), age_days=90)

        rows = await repo.list_before(cutoff=earlier(days=30), limit=1)

        assert len(rows) == 1

    async def test_delete_by_ids_hard_deletes(self) -> None:
        """按主键物理删除（台账自身即清理对象，不走软删）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        row = await self.create_recovery(global_txn_id=self.txn_id("r-del"), age_days=90)

        deleted = await repo.delete_by_ids(ConcurrentStableList([row.id]))

        assert deleted == 1
        remaining = await repo.list_before(cutoff=earlier(days=30), limit=500)
        assert row.id not in {item.id for item in remaining}

    async def test_delete_by_ids_empty_list_noop(self) -> None:
        """空主键清单不执行语句（返回 0）。"""
        repo = GlobalTxnRecoveryRepository(self.session)

        assert await repo.delete_by_ids(ConcurrentStableList[int]()) == 0

    async def test_list_recent_orders_by_id_desc(self) -> None:
        """最近处置按主键倒序（运维看板取最新几条）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        first = await self.create_recovery(global_txn_id=self.txn_id("r1"))
        second = await self.create_recovery(global_txn_id=self.txn_id("r2"))

        rows = await repo.list_recent(limit=1000)

        # 共享库是全仓共用的：`list_recent` 取的是**全表**最新若干条，别的用例的行也会在窗口里。
        # 故只断言「自己造的两行都在、且相对顺序为倒序」（第 85 批口径：断言只针对自己造的行）。
        mine = [row.id for row in rows if row.id in {first.id, second.id}]
        assert mine == sorted({first.id, second.id}, reverse=True)

    async def test_flush_persists_conclusion(self) -> None:
        """`flush` 推结论改动（恢复器处置后回写结论文案）。"""
        repo = GlobalTxnRecoveryRepository(self.session)
        row = await self.create_recovery(global_txn_id=self.txn_id("r-flush"), commit=False)

        row.conclusion = "驱动后状态=committed"
        await repo.flush()

        rows = await repo.list_recent(limit=1000)
        matched = [item for item in rows if item.id == row.id]
        assert matched
        assert matched[0].conclusion == "驱动后状态=committed"
