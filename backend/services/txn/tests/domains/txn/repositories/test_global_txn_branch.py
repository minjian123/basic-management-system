"""全局事务分支仓储：按事务取行、未确认扫描与按事务物理删除。

分支是「驱动幂等」的载体：协调器每轮按 `(global_txn_id, branch_id)` 定位、按状态决定是否重复驱动；
清理时分支随主记录同批硬删（避免孤儿）。
"""

from __future__ import annotations

import pytest

from bms_core.transaction.base import BRANCH_ACTIVE, BRANCH_COMMITTED, BRANCH_PREPARED
from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository
from tests_support.service_cases import TxnDbCase

pytestmark = pytest.mark.kiwi_id(3494)


class TestGlobalTxnBranchRepository(TxnDbCase):
    """分支仓储的读面与删面。"""

    async def test_list_by_txn_keeps_insert_order(self) -> None:
        """按事务取分支按主键升序（与插入序一致），不含其它事务的分支。"""
        repo = GlobalTxnBranchRepository(self.session)
        txn_id = self.txn_id("list")
        first = await self.create_branch(global_txn_id=txn_id, branch_id="b1")
        second = await self.create_branch(global_txn_id=txn_id, branch_id="b2")
        await self.create_branch(global_txn_id=self.txn_id("other"), branch_id="b1")

        rows = await repo.list_by_txn(txn_id)

        assert [row.branch_id for row in rows] == ["b1", "b2"]
        assert rows[0].id == first.id
        assert rows[1].id == second.id

    async def test_get_branch_hit_and_miss(self) -> None:
        """按「事务 + 分支」取单行；分支标识不匹配回 None。"""
        repo = GlobalTxnBranchRepository(self.session)
        txn_id = self.txn_id("get")
        row = await self.create_branch(global_txn_id=txn_id, branch_id="b1", service="file")

        found = await repo.get_branch(txn_id, "b1")

        assert found is not None
        assert found.id == row.id
        assert found.service == "file"
        assert await repo.get_branch(txn_id, "b9") is None

    async def test_list_unsettled_only_active_and_prepared(self) -> None:
        """未确认分支只含 `active` / `prepared`（已提交 / 已回滚不再驱动）。"""
        repo = GlobalTxnBranchRepository(self.session)
        txn_id = self.txn_id("unsettled")
        active = await self.create_branch(global_txn_id=txn_id, branch_id="b1", state=BRANCH_ACTIVE)
        prepared = await self.create_branch(global_txn_id=txn_id, branch_id="b2", state=BRANCH_PREPARED)
        done = await self.create_branch(global_txn_id=txn_id, branch_id="b3", state=BRANCH_COMMITTED)

        rows = await repo.list_unsettled(limit=1000)
        ids = {row.id for row in rows}

        assert active.id in ids
        assert prepared.id in ids
        assert done.id not in ids

    async def test_delete_by_txn_removes_all_branches(self) -> None:
        """按事务物理删除其全部分支（清理与主记录同批）。"""
        repo = GlobalTxnBranchRepository(self.session)
        txn_id = self.txn_id("purge")
        await self.create_branch(global_txn_id=txn_id, branch_id="b1")
        await self.create_branch(global_txn_id=txn_id, branch_id="b2")
        keep = await self.create_branch(global_txn_id=self.txn_id("keep"), branch_id="b1")

        deleted = await repo.delete_by_txn(txn_id)

        assert deleted == 2
        assert list(await repo.list_by_txn(txn_id)) == []
        assert [row.id for row in await repo.list_by_txn(self.txn_id("keep"))] == [keep.id]

    async def test_flush_persists_state_change(self) -> None:
        """`flush` 推状态改动（协调器经仓储置分支状态后调用）。"""
        repo = GlobalTxnBranchRepository(self.session)
        txn_id = self.txn_id("flush")
        await self.create_branch(global_txn_id=txn_id, branch_id="b1")

        updated = await repo.update(
            (await repo.get_branch(txn_id, "b1")).id,  # pyright: ignore[reportOptionalMemberAccess]
            state=BRANCH_PREPARED,
        )
        await repo.flush()

        assert updated is not None
        reloaded = await repo.get_branch(txn_id, "b1")
        assert reloaded is not None
        assert reloaded.state == BRANCH_PREPARED
