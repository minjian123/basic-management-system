"""全局事务主记录仓储：状态扫描面与物理删除。

仓储只做数据访问，业务判定归协调器；本文件逐个锁定恢复器 / 清理器依赖的四类扫描条件，
以及「按主键物理删除」的硬删语义。所有断言限定本用例命名空间造的行。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.base import (
    TXN_ACTIVE,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_HEURISTIC_COMMIT,
    TXN_PREPARING,
    TXN_ROLLED_BACK,
)
from bms_txn.domains.txn.models.ledger import GlobalTxn
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRepository
from tests_support.service_cases import TxnDbCase
from tests_support.txn import earlier, later

pytestmark = pytest.mark.kiwi_id(3493)


class TestGlobalTxnRepository(TxnDbCase):
    """主记录仓储的读面与删面。"""

    async def test_get_by_global_txn_id(self) -> None:
        """按全局事务标识取行；不存在的标识回 None。"""
        repo = GlobalTxnRepository(self.session)
        row = await self.create_txn(suffix="hit")

        found = await repo.get_by_global_txn_id(row.global_txn_id)

        assert found is not None
        assert found.id == row.id
        assert await repo.get_by_global_txn_id(self.txn_id("absent")) is None

    async def test_list_unsettled_excludes_terminal(self) -> None:
        """非终态扫描只取在途事务（终态四类一律排除）。"""
        repo = GlobalTxnRepository(self.session)
        active = await self.create_txn(suffix="u-active", state=TXN_ACTIVE)
        preparing = await self.create_txn(suffix="u-prep", state=TXN_PREPARING)
        committed = await self.create_txn(suffix="u-done", state=TXN_COMMITTED)
        heuristic = await self.create_txn(suffix="u-heur", state=TXN_HEURISTIC_COMMIT)

        rows = await repo.list_unsettled(limit=500, caller_services=ConcurrentStableList([self.caller_service()]))
        ids = ConcurrentStableList(row.global_txn_id for row in rows)

        assert active.global_txn_id in ids
        assert preparing.global_txn_id in ids
        assert committed.global_txn_id not in ids
        assert heuristic.global_txn_id not in ids

    async def test_list_unsettled_respects_caller_scope(self) -> None:
        """发起方范围过滤生效：别的范围看不到本用例的行。"""
        repo = GlobalTxnRepository(self.session)
        await self.create_txn(suffix="scope")

        scoped = await repo.list_unsettled(
            limit=500, caller_services=ConcurrentStableList([self.caller_service("other")])
        )

        assert all(row.caller_service == self.caller_service("other") for row in scoped)

    async def test_list_unsettled_respects_limit(self) -> None:
        """单轮上限生效（恢复器按批扫描，不能一次拉全表）。"""
        repo = GlobalTxnRepository(self.session)
        await self.create_txn(suffix="lim1")

        rows = await repo.list_unsettled(limit=1, caller_services=ConcurrentStableList([self.caller_service()]))

        assert len(rows) == 1

    async def test_list_terminal_before_only_expired_terminal(self) -> None:
        """终态且超期才进清理面：在途事务永不出现在这里（守决定点不变量）。"""
        repo = GlobalTxnRepository(self.session)
        old_done = await self.create_txn(suffix="c-old", state=TXN_ROLLED_BACK, age_days=90)
        fresh_done = await self.create_txn(suffix="c-fresh", state=TXN_COMMITTED, age_days=0)
        old_active = await self.create_txn(suffix="c-active", state=TXN_ACTIVE, age_days=90)

        rows = await repo.list_terminal_before(
            cutoff=earlier(days=30), limit=500, caller_services=ConcurrentStableList([self.caller_service()])
        )
        ids = ConcurrentStableList(row.global_txn_id for row in rows)

        assert old_done.global_txn_id in ids
        assert fresh_done.global_txn_id not in ids
        assert old_active.global_txn_id not in ids

    async def test_list_terminal_before_without_scope(self) -> None:
        """不传发起方范围时按全表口径扫描（运维手工清理路径），自己的超期行仍被取到。"""
        repo = GlobalTxnRepository(self.session)
        row = await self.create_txn(suffix="c-all", state=TXN_COMMITTED, age_days=90)

        rows = await repo.list_terminal_before(cutoff=earlier(days=30), limit=500)

        assert row.global_txn_id in ConcurrentStableList(item.global_txn_id for item in rows)

    async def test_delete_by_ids_hard_deletes(self) -> None:
        """按主键物理删除（不走软删）：删后按标识取不到该行。"""
        repo = GlobalTxnRepository(self.session)
        row = await self.create_txn(suffix="del")

        deleted = await repo.delete_by_ids(ConcurrentStableList([row.id]))

        assert deleted == 1
        assert await repo.get_by_global_txn_id(row.global_txn_id) is None

    async def test_delete_by_ids_empty_list_noop(self) -> None:
        """空主键清单不执行语句（返回 0，避免全表条件缺失）。"""
        repo = GlobalTxnRepository(self.session)

        assert await repo.delete_by_ids(ConcurrentStableList[int]()) == 0

    async def test_list_heuristic_only_heuristic_states(self) -> None:
        """启发式终态清单只含三类异常终态。"""
        repo = GlobalTxnRepository(self.session)
        heuristic = await self.create_txn(suffix="h-hit", state=TXN_HEURISTIC_COMMIT)
        normal = await self.create_txn(suffix="h-miss", state=TXN_COMMITTED)

        rows = await repo.list_heuristic(limit=1000)
        ids = ConcurrentStableList(row.global_txn_id for row in rows)

        assert heuristic.global_txn_id in ids
        assert normal.global_txn_id not in ids

    async def test_list_expired_active_only_overdue(self) -> None:
        """到期未提交的 `active` 才进面：未到期与已过决定点的事务都不算。"""
        repo = GlobalTxnRepository(self.session)
        overdue = await self.create_txn(suffix="e-hit", state=TXN_ACTIVE, deadline_at=earlier(seconds=120))
        pending = await self.create_txn(suffix="e-miss", state=TXN_ACTIVE, deadline_at=later())
        committing = await self.create_txn(suffix="e-commit", state=TXN_COMMITTING, deadline_at=earlier(seconds=120))

        rows = await repo.list_expired_active(now=earlier(seconds=60), limit=1000)
        ids = ConcurrentStableList(row.global_txn_id for row in rows)

        assert overdue.global_txn_id in ids
        assert pending.global_txn_id not in ids
        assert committing.global_txn_id not in ids

    async def test_flush_pushes_pending_row(self) -> None:
        """`flush` 把会话里未落库的行推给数据库（协调器在同一事务内改属性后调用它）。"""
        repo = GlobalTxnRepository(self.session)
        row = GlobalTxn(
            global_txn_id=self.txn_id("flush"),
            caller_service=self.caller_service(),
            state=TXN_ACTIVE,
            deadline_at=later(),
            decided_at=None,
        )
        self.session.add(row)

        await repo.flush()

        reloaded = await repo.get_by_global_txn_id(self.txn_id("flush"))
        assert reloaded is not None
        assert reloaded.id == row.id
        assert reloaded.state == TXN_ACTIVE
