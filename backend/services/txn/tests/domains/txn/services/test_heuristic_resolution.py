"""不可驱动分支的启发式终结：分支级判定、事务级终结、安全拒绝与并发冲突。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_COMMITTED,
    BRANCH_PREPARED,
    BRANCH_REJECTED,
    BRANCH_ROLLED_BACK,
    TXN_ACTIVE,
    TXN_COMMITTED,
    TXN_COMMITTING,
    TXN_HEURISTIC_ROLLBACK,
    TXN_PREPARING,
    TXN_ROLLING_BACK,
)
from bms_txn.domains.txn.models.ledger import GlobalTxnRecovery
from bms_txn.domains.txn.repositories.ledger import (
    GlobalTxnBranchRepository,
    GlobalTxnRecoveryRepository,
    GlobalTxnRepository,
)
from bms_txn.domains.txn.services.heuristic import (
    ACTION_HEURISTIC_ROLLBACK,
    ACTOR_OPERATOR,
    ResolutionPlan,
)
from bms_txn.domains.txn.services.probe import BranchEndpointProbe, EndpointVerdict, ProbeResult
from tests_support.service_cases import TxnDbCase
from tests_support.txn import earlier

pytestmark = pytest.mark.kiwi_id(3523)


class ScriptedProbe(BranchEndpointProbe):
    """按 `xid` 回放探测结果并记录调用（不触网）。"""

    plugin_name = "test-scripted"

    def __init__(
        self,
        results: ConcurrentStableDict[str, ProbeResult] | None = None,
        *,
        default: ProbeResult | None = None,
    ) -> None:
        """初始化。

        Args:
            results: `xid` → 探测结果。
            default: 未命中时的缺省结果（缺省「端点存在」）。
        """
        self.results = results or ConcurrentStableDict[str, ProbeResult]()
        self.default = default or ProbeResult(EndpointVerdict.PRESENT, "端点存在（HTTP 200）", 200)
        self.calls = ConcurrentStableList[ConcurrentStableDict[str, str]]()

    async def probe(self, *, service: str, db_key: str, xid: str) -> ProbeResult:
        """记录并回放探测结果。"""
        self.calls.add(ConcurrentStableDict({"service": service, "db_key": db_key, "xid": xid}))
        return self.results.get(xid, self.default)


class TestHeuristicRollbackResolver(TxnDbCase):
    """判定、落库、预览、安全拒绝与批量范围。"""

    async def test_missing_branch_resolved_and_unjudged_kept(self) -> None:
        """404 分支置 rolled_back；5xx 分支保持 active；全局 heuristic_rollback；台账两粒度。"""
        txn = await self.create_txn(suffix="mixed", state=TXN_ROLLING_BACK)
        msg = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg", db_key="platform_platform")
        mdm = await self.create_branch(global_txn_id=txn.global_txn_id, service="mdm", db_key="platform_platform")
        await self.create_branch(global_txn_id=txn.global_txn_id, service="platform", state=BRANCH_ROLLED_BACK)
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))

        plan = await self.heuristic(probe).resolve(txn.global_txn_id, handler="张三", dry_run=False)

        assert plan.applied
        assert plan.judged_count == 1
        assert plan.unresolved_count == 1
        assert await self._txn_state(txn.global_txn_id) == TXN_HEURISTIC_ROLLBACK
        assert await self._branch_state(txn.global_txn_id, msg.branch_id) == BRANCH_ROLLED_BACK
        assert await self._branch_state(txn.global_txn_id, mdm.branch_id) == BRANCH_ACTIVE
        rows = await self._recoveries(txn.global_txn_id)
        assert len(rows) == 2
        branch_row = next(row for row in rows if row.branch_id is not None)
        assert branch_row.branch_id == msg.branch_id
        assert branch_row.action == ACTION_HEURISTIC_ROLLBACK
        assert branch_row.actor == ACTOR_OPERATOR
        assert branch_row.handler == "张三"
        assert "HTTP 404" in str(branch_row.conclusion)
        txn_row = next(row for row in rows if row.branch_id is None)
        assert "未判定 1 个" in str(txn_row.conclusion)
        assert "heuristic_rollback" in str(txn_row.conclusion)
        assert int(txn_row.hung_seconds or 0) >= 0

    async def test_no_unresolved_branch_conclusion(self) -> None:
        """全部 active 分支都被判定时，整事务结论写「无未判定分支」。"""
        txn = await self.create_txn(suffix="all-missing", state=TXN_ROLLING_BACK)
        msg = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))

        plan = await self.heuristic(probe).resolve(txn.global_txn_id, handler="lisi", dry_run=False)

        assert plan.unresolved_count == 0
        txn_row = next(row for row in await self._recoveries(txn.global_txn_id) if row.branch_id is None)
        assert "无未判定分支" in str(txn_row.conclusion)

    async def test_dry_run_does_not_write(self) -> None:
        """预览只探测，账本与台账均不变。"""
        txn = await self.create_txn(suffix="preview", state=TXN_ROLLING_BACK)
        msg = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))

        plan = await self.heuristic(probe).resolve(txn.global_txn_id, handler="wangwu", dry_run=True)

        assert plan.dry_run
        assert not plan.applied
        assert plan.applicable
        assert await self._txn_state(txn.global_txn_id) == TXN_ROLLING_BACK
        assert await self._branch_state(txn.global_txn_id, msg.branch_id) == BRANCH_ACTIVE
        assert await self._recoveries(txn.global_txn_id) == []

    async def test_missing_txn_is_rejected(self) -> None:
        """事务不存在：拒绝且回显请求标识。"""
        plan = await self.heuristic(ScriptedProbe()).resolve(self.txn_id("gone"), handler="op", dry_run=False)

        assert not plan.applicable
        assert plan.global_txn_id == self.txn_id("gone")
        assert plan.blocked_reason == "全局事务不存在"

    async def test_terminal_txn_is_rejected(self) -> None:
        """终态事务不再判定。"""
        txn = await self.create_txn(suffix="terminal", state=TXN_COMMITTED)

        plan = await self.heuristic(ScriptedProbe()).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "终态" in str(plan.blocked_reason)

    @pytest.mark.parametrize("state", ConcurrentStableList([TXN_ACTIVE, TXN_PREPARING, TXN_COMMITTING]))
    async def test_non_rolling_state_is_rejected(self, state: str) -> None:
        """仅 rolling_back 可判定（active / preparing / committing 一律拒绝）。"""
        txn = await self.create_txn(suffix=f"state-{state}", state=state)

        plan = await self.heuristic(ScriptedProbe()).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "仅 rolling_back" in str(plan.blocked_reason)

    async def test_prepared_branch_rejects_whole_txn(self) -> None:
        """存在 prepared 分支：整笔拒绝，必须先驱动真实回滚。"""
        txn = await self.create_txn(suffix="prepared", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=txn.global_txn_id, state=BRANCH_PREPARED)

        plan = await self.heuristic(ScriptedProbe()).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "PREPARE" in str(plan.blocked_reason)
        assert await self._txn_state(txn.global_txn_id) == TXN_ROLLING_BACK
        assert await self._recoveries(txn.global_txn_id) == []

    async def test_committed_branch_rejects_whole_txn(self) -> None:
        """存在 committed 分支：不能判回滚。"""
        txn = await self.create_txn(suffix="committed-branch", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=txn.global_txn_id, state=BRANCH_COMMITTED)

        plan = await self.heuristic(ScriptedProbe()).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "已提交分支" in str(plan.blocked_reason)

    async def test_no_judged_branch_is_skipped(self) -> None:
        """active 分支探测结果均为端点存在：没有可判定分支，不写库。"""
        txn = await self.create_txn(suffix="present", state=TXN_ROLLING_BACK)
        await self.create_branch(global_txn_id=txn.global_txn_id, service="mdm")

        plan = await self.heuristic(ScriptedProbe()).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "没有可判定分支" in str(plan.blocked_reason)
        assert await self._txn_state(txn.global_txn_id) == TXN_ROLLING_BACK

    async def test_rejected_branch_is_skipped(self) -> None:
        """rejected 分支不阻塞，按非活动分支跳过。"""
        txn = await self.create_txn(suffix="rejected", state=TXN_ROLLING_BACK)
        rejected = await self.create_branch(global_txn_id=txn.global_txn_id, state=BRANCH_REJECTED)
        msg = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))

        plan = await self.heuristic(probe).resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert plan.applied
        assert await self._branch_state(txn.global_txn_id, rejected.branch_id) == BRANCH_REJECTED
        skipped = next(item for item in plan.decisions if item.branch_id == rejected.branch_id)
        assert skipped.judged is False
        assert skipped.detail == "非 active 分支，跳过"

    async def test_repeat_resolve_is_idempotent(self) -> None:
        """已终结事务重复执行：拒绝且不新增台账。"""
        txn = await self.create_txn(suffix="repeat", state=TXN_ROLLING_BACK)
        msg = await self.create_branch(global_txn_id=txn.global_txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))
        resolver = self.heuristic(probe)
        await resolver.resolve(txn.global_txn_id, handler="op", dry_run=False)

        plan = await resolver.resolve(txn.global_txn_id, handler="op", dry_run=False)

        assert not plan.applicable
        assert "终态" in str(plan.blocked_reason)
        assert len(await self._recoveries(txn.global_txn_id)) == 2

    async def test_all_stale_scans_only_rolling_back(self) -> None:
        """批量只处理 rolling_back；active / committed 不进入扫描面。"""
        rolling = await self.create_txn(suffix="batch-rolling", state=TXN_ROLLING_BACK)
        rolling_branch = await self.create_branch(global_txn_id=rolling.global_txn_id, service="msg")
        active = await self.create_txn(suffix="batch-active", state=TXN_ACTIVE)
        await self.create_branch(global_txn_id=active.global_txn_id, service="msg")
        committed = await self.create_txn(suffix="batch-committed", state=TXN_COMMITTED)
        await self.create_branch(global_txn_id=committed.global_txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({rolling_branch.xid: _missing()}))

        batch = await self.heuristic(probe).resolve_stale(handler="op", dry_run=False, caller_services=self.scope())

        assert len(batch.plans) == 1
        assert batch.resolved == 1
        assert batch.skipped == 0
        assert batch.judged_branches == 1
        assert batch.unresolved_branches == 0
        assert await self._txn_state(rolling.global_txn_id) == TXN_HEURISTIC_ROLLBACK
        assert await self._txn_state(active.global_txn_id) == TXN_ACTIVE
        assert await self._txn_state(committed.global_txn_id) == TXN_COMMITTED

    async def test_all_stale_dry_run_and_limit(self) -> None:
        """`--all-stale --dry-run` 预览；`--limit` 限制单轮笔数。"""
        first = await self.create_txn(suffix="limit-1", state=TXN_ROLLING_BACK)
        first_id = first.global_txn_id
        first_branch = await self.create_branch(global_txn_id=first_id, service="msg")
        second = await self.create_txn(suffix="limit-2", state=TXN_ROLLING_BACK)
        second_id = second.global_txn_id
        second_branch = await self.create_branch(global_txn_id=second_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({first_branch.xid: _missing(), second_branch.xid: _missing()}))

        preview = await self.heuristic(probe).resolve_stale(handler="op", dry_run=True, caller_services=self.scope())
        limited = await self.heuristic(probe).resolve_stale(
            handler="op", dry_run=False, limit=1, caller_services=self.scope()
        )

        assert preview.resolved == 2
        assert all(not plan.applied for plan in preview.plans)
        assert len(limited.plans) == 1
        states = ConcurrentStableList([await self._txn_state(first_id), await self._txn_state(second_id)])
        assert TXN_HEURISTIC_ROLLBACK in states
        assert TXN_ROLLING_BACK in states

    async def test_all_stale_counts_skipped(self) -> None:
        """批量里没有可判定分支的事务计入「跳过」且不写库。"""
        txn = await self.create_txn(suffix="skip", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        await self.create_branch(global_txn_id=txn_id, service="mdm")

        batch = await self.heuristic(ScriptedProbe()).resolve_stale(
            handler="op", dry_run=False, caller_services=self.scope()
        )

        assert batch.resolved == 0
        assert batch.skipped == 1
        assert batch.unresolved_branches == 1
        assert await self._txn_state(txn_id) == TXN_ROLLING_BACK
        assert await self._recoveries(txn_id) == []

    async def test_conflict_when_branch_state_changed(self) -> None:
        """探测后分支状态被改动：写回抛冲突、无半套写入。"""
        txn = await self.create_txn(suffix="conflict-branch", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        msg = await self.create_branch(global_txn_id=txn_id, service="msg")
        probe = ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()}))
        resolver = self.heuristic(probe)
        plan = await resolver.plan(txn_id)
        assert plan.applicable

        msg.state = BRANCH_ROLLED_BACK
        await self.session.commit()
        with pytest.raises(ConcurrentConflictError):
            await resolver.apply(plan, handler="op")

        assert await self._txn_state(txn_id) == TXN_ROLLING_BACK
        assert await self._recoveries(txn_id) == []

    async def test_conflict_when_branch_row_missing(self) -> None:
        """探测后分支行被删除：写回抛冲突。"""
        txn = await self.create_txn(suffix="conflict-missing", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        msg = await self.create_branch(global_txn_id=txn_id, service="msg")
        resolver = self.heuristic(ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()})))
        plan = await resolver.plan(txn_id)

        await GlobalTxnBranchRepository(self.session).delete_by_txn(txn_id)
        await self.session.commit()
        with pytest.raises(ConcurrentConflictError):
            await resolver.apply(plan, handler="op")

        assert await self._txn_state(txn_id) == TXN_ROLLING_BACK
        assert await self._recoveries(txn_id) == []

    async def test_conflict_when_txn_state_changed(self) -> None:
        """探测后事务状态被改动：写回抛冲突。"""
        txn = await self.create_txn(suffix="conflict-state", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        msg = await self.create_branch(global_txn_id=txn_id, service="msg")
        resolver = self.heuristic(ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()})))
        plan = await resolver.plan(txn_id)

        txn.state = TXN_COMMITTED
        await self.session.commit()
        with pytest.raises(ConcurrentConflictError):
            await resolver.apply(plan, handler="op")

    async def test_conflict_when_txn_missing(self) -> None:
        """探测后事务被删除：写回抛冲突。"""
        txn = await self.create_txn(suffix="conflict-txn", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        msg = await self.create_branch(global_txn_id=txn_id, service="msg")
        resolver = self.heuristic(ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()})))
        plan: ResolutionPlan = await resolver.plan(txn_id)

        row = await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id)
        assert row is not None
        await self.session.delete(row)
        await self.session.commit()
        with pytest.raises(ConcurrentConflictError):
            await resolver.apply(plan, handler="op")

    async def test_apply_non_applicable_plan_is_noop(self) -> None:
        """拒绝状态的计划直接落库也不写任何东西（命令层不会走到，但接口须自守）。"""
        txn = await self.create_txn(suffix="noop", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        await self.create_branch(global_txn_id=txn_id, service="mdm")
        resolver = self.heuristic(ScriptedProbe())
        plan = await resolver.plan(txn_id)
        assert not plan.applicable

        result = await resolver.apply(plan, handler="op")

        assert not result.applied
        assert await self._txn_state(txn_id) == TXN_ROLLING_BACK
        assert await self._recoveries(txn_id) == []

    async def test_explicit_now_is_written_to_ledger(self) -> None:
        """显式处置时刻写台账（detected_at / hung_seconds 口径）。"""
        txn = await self.create_txn(suffix="explicit-now", state=TXN_ROLLING_BACK)
        txn_id = txn.global_txn_id
        msg = await self.create_branch(global_txn_id=txn_id, service="msg")
        resolver = self.heuristic(ScriptedProbe(ConcurrentStableDict({msg.xid: _missing()})))
        moment = earlier(seconds=60)

        plan = await resolver.resolve(txn_id, handler="op", dry_run=False, now=moment)
        batch = await resolver.resolve_stale(handler="op", dry_run=True, caller_services=self.scope(), now=moment)

        assert plan.applied
        assert batch.resolved == 0
        for row in await self._recoveries(txn_id):
            assert row.detected_at == moment
            assert int(row.hung_seconds or 0) >= 0

    async def test_list_by_state_without_scope(self) -> None:
        """仓储不传发起方范围时按全表口径取（生产批量路径）。"""
        txn = await self.create_txn(suffix="all-scope", state=TXN_ROLLING_BACK)

        rows = await GlobalTxnRepository(self.session).list_by_state(TXN_ROLLING_BACK)
        ids = ConcurrentStableList(row.global_txn_id for row in rows)

        assert txn.global_txn_id in ids

    async def _txn_state(self, global_txn_id: str) -> str | None:
        """读事务状态（刷新，避免过期实例在异步会话外触发懒加载）。"""
        row = await GlobalTxnRepository(self.session).get_by_global_txn_id(global_txn_id)
        if row is None:
            return None
        await self.session.refresh(row)
        return row.state

    async def _branch_state(self, global_txn_id: str, branch_id: str) -> str | None:
        """读分支状态（刷新口径同 `_txn_state`）。"""
        row = await GlobalTxnBranchRepository(self.session).get_branch(global_txn_id, branch_id)
        if row is None:
            return None
        await self.session.refresh(row)
        return row.state

    async def _recoveries(self, global_txn_id: str) -> ConcurrentStableList[GlobalTxnRecovery]:
        """读本用例事务的处置台账行（只读自己的行）。"""
        rows = await GlobalTxnRecoveryRepository(self.session).list_recent(limit=500)
        return ConcurrentStableList(row for row in rows if row.global_txn_id == global_txn_id)


def _missing() -> ProbeResult:
    """端点不存在的探测结果（判据口径与 `probe._classify` 一致：只报 `HTTP 404`）。"""
    return ProbeResult(EndpointVerdict.MISSING, "HTTP 404", 404)
