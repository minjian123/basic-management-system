"""不可驱动分支的启发式终结：人工判定 + 账本终态 + 处置台账。

口径（本任务详设 §4.2 / §4.3）：

- **只判 `active`**（从未 PREPARE）分支；`prepared` 分支一律整笔拒绝（须先真实回滚），
  `committed` 分支同样拒绝，`rejected` / `rolled_back` 分支跳过；
- **只认现场探测**：HTTP 404 / 连接失败 = 端点不存在；超时 / 5xx / 鉴权失败 = 不判；
- **分支级判定 + 事务级终结**：判定分支置 `rolled_back`，全局置 `heuristic_rollback`；
  未判定分支保持 `active`，台账逐条记「未判定」，供人工继续查；
- **只写账本与处置台账**：不改业务数据内容、不改表结构；所有写入同一事务提交。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_COMMITTED,
    BRANCH_PREPARED,
    BRANCH_ROLLED_BACK,
    TXN_HEURISTIC_ROLLBACK,
    TXN_ROLLING_BACK,
    TXN_TERMINAL_STATES,
)
from bms_txn.domains.txn.models.ledger import GlobalTxn, GlobalTxnBranch
from bms_txn.domains.txn.repositories.ledger import (
    GlobalTxnBranchRepository,
    GlobalTxnRecoveryRepository,
    GlobalTxnRepository,
)
from bms_txn.domains.txn.services.probe import BranchEndpointProbe, EndpointVerdict

__all__ = [
    "ACTION_HEURISTIC_ROLLBACK",
    "ACTOR_OPERATOR",
    "DEFAULT_RESOLVE_LIMIT",
    "BranchDecision",
    "HeuristicRollbackResolver",
    "ResolutionBatch",
    "ResolutionPlan",
]

ACTOR_OPERATOR = "operator"
"""台账处置方：人工（`ops/txn_recovery.py resolve-rollback`）。"""

ACTION_HEURISTIC_ROLLBACK = "heuristic_rollback"
"""处置动作：人工判定不可驱动分支并置启发式回滚终态。"""

DEFAULT_RESOLVE_LIMIT = 200
"""批量扫描单轮上限（缺省）。"""


@dataclass(frozen=True)
class BranchDecision(BaseValueObject):
    """单分支判定结果（值对象）。"""

    branch_id: str
    """分支标识。"""

    service: str
    """参与方服务键。"""

    db_key: str
    """不透明库键。"""

    state: str
    """账本里的分支状态。"""

    verdict: str
    """探测结论（`missing` / `present` / `unknown`；非 active 分支为原状态）。"""

    detail: str
    """判据明细。"""

    judged: bool
    """是否判定为「端点不存在」（只有它为真才置 `rolled_back`）。"""


@dataclass(frozen=True)
class ResolutionPlan(BaseValueObject):
    """单笔事务的判定计划（预览与落库共用）。"""

    global_txn_id: str
    """全局事务标识。"""

    caller_service: str | None
    """发起方服务键。"""

    state: str | None
    """事务当前状态（不存在为空）。"""

    decisions: ConcurrentStableFrozenList[BranchDecision]
    """逐分支判定。"""

    blocked_reason: str | None
    """拒绝原因（为空表示可执行）。"""

    judged_count: int
    """判定为端点不存在的 active 分支数。"""

    unresolved_count: int
    """未判定的 active 分支数（5xx / 超时 / 鉴权失败）。"""

    dry_run: bool = False
    """是否仅预览（未写库）。"""

    applied: bool = False
    """是否已落库。"""

    @property
    def applicable(self) -> bool:
        """是否具备落库条件（无拒绝原因且至少判定 1 个分支）。"""
        return self.blocked_reason is None and self.judged_count > 0


@dataclass(frozen=True)
class ResolutionBatch(BaseValueObject):
    """批量判定结果（`--all-stale`）。"""

    plans: ConcurrentStableFrozenList[ResolutionPlan]
    """逐笔结果。"""

    @property
    def resolved(self) -> int:
        """已终结（或预览下可终结）的事务数。"""
        return sum(1 for plan in self.plans if plan.applicable)

    @property
    def skipped(self) -> int:
        """跳过的事务数。"""
        return sum(1 for plan in self.plans if not plan.applicable)

    @property
    def judged_branches(self) -> int:
        """判定分支数合计。"""
        return sum(plan.judged_count for plan in self.plans)

    @property
    def unresolved_branches(self) -> int:
        """未判定分支数合计。"""
        return sum(plan.unresolved_count for plan in self.plans)


class HeuristicRollbackResolver(BaseFrameworkObject):
    """不可驱动分支的启发式终结器（判定 / 预览 / 落库）。"""

    def __init__(
        self,
        txns: GlobalTxnRepository,
        branches: GlobalTxnBranchRepository,
        recoveries: GlobalTxnRecoveryRepository,
        uow: UnitOfWork,
        probe: BranchEndpointProbe,
    ) -> None:
        """初始化。

        Args:
            txns: 全局事务主记录仓储。
            branches: 分支仓储。
            recoveries: 处置台账仓储。
            uow: 工作单元（**平台库**写会话）。
            probe: 参与端点探测端口（用例注入替身）。
        """
        self._txns = txns
        self._branches = branches
        self._recoveries = recoveries
        self._uow = uow
        self._probe = probe

    async def plan(self, global_txn_id: str) -> ResolutionPlan:
        """读账本并探测各 active 分支（**只读，不写库**）。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            ResolutionPlan: 判定计划（`applicable` 为真才可落库）。
        """
        async with self._uow.begin():
            txn = await self._txns.get_by_global_txn_id(global_txn_id)
            rows = (
                await self._branches.list_by_txn(global_txn_id)
                if txn is not None
                else ConcurrentStableList[GlobalTxnBranch]()
            )
        return await self._plan_from(global_txn_id, txn, rows)

    async def apply(
        self,
        plan: ResolutionPlan,
        *,
        handler: str,
        now: datetime | None = None,
    ) -> ResolutionPlan:
        """按计划落库（分支 / 全局状态 + 处置台账，同一事务）。

        Args:
            plan: 判定计划（`applicable` 必须为真）。
            handler: 操作者标识（写台账 `handler`）。
            now: 处置时刻（UTC naive；缺省取系统时钟）。

        Returns:
            ResolutionPlan: 标记 `applied` 的计划。

        Raises:
            ConcurrentConflictError: 事务或分支状态在探测后被改动（不写半套）。
        """
        if not plan.applicable:
            return plan
        moment = now if now is not None else _now()
        async with self._uow.begin():
            txn = await self._txns.get_by_global_txn_id(plan.global_txn_id)
            if txn is None:
                raise ConcurrentConflictError(f"全局事务不存在：{plan.global_txn_id}")
            if txn.state != TXN_ROLLING_BACK:
                raise ConcurrentConflictError(f"全局事务状态已变化：{plan.global_txn_id}（{txn.state}），请重新预览")
            rows = await self._branches.list_by_txn(plan.global_txn_id)
            by_id: ConcurrentStableDict[str, GlobalTxnBranch] = ConcurrentStableDict()
            for row in rows:
                by_id.set(row.branch_id, row)
            judged = ConcurrentStableList[BranchDecision]()
            for decision in plan.decisions:
                if not decision.judged:
                    continue
                row = by_id.get(decision.branch_id)
                if row is None or row.state != BRANCH_ACTIVE:
                    actual = row.state if row is not None else "缺失"
                    raise ConcurrentConflictError(f"分支状态已变化：{decision.branch_id}（{actual}），请重新预览")
                row.state = BRANCH_ROLLED_BACK
                judged.add(decision)
            txn.state = TXN_HEURISTIC_ROLLBACK
            await self._txns.flush()
            await self._branches.flush()
            hung_seconds = max(0, int((moment - txn.created_at).total_seconds()))
            for decision in judged:
                await self._recoveries.create(
                    global_txn_id=plan.global_txn_id,
                    caller_service=txn.caller_service,
                    branch_id=decision.branch_id,
                    detected_at=moment,
                    hung_seconds=hung_seconds,
                    action=ACTION_HEURISTIC_ROLLBACK,
                    actor=ACTOR_OPERATOR,
                    handler=handler,
                    conclusion=_branch_conclusion(decision.detail),
                )
            await self._recoveries.create(
                global_txn_id=plan.global_txn_id,
                caller_service=txn.caller_service,
                branch_id=None,
                detected_at=moment,
                hung_seconds=hung_seconds,
                action=ACTION_HEURISTIC_ROLLBACK,
                actor=ACTOR_OPERATOR,
                handler=handler,
                conclusion=_txn_conclusion(plan),
            )
        return replace(plan, applied=True)

    async def resolve(
        self,
        global_txn_id: str,
        *,
        handler: str,
        dry_run: bool,
        now: datetime | None = None,
    ) -> ResolutionPlan:
        """单笔判定（预览或落库）。

        Args:
            global_txn_id: 全局事务标识。
            handler: 操作者标识。
            dry_run: 只预览、不写库。
            now: 处置时刻（UTC naive；缺省取系统时钟）。

        Returns:
            ResolutionPlan: 判定结果。
        """
        plan = replace(await self.plan(global_txn_id), dry_run=dry_run)
        if dry_run or not plan.applicable:
            return plan
        return await self.apply(plan, handler=handler, now=now)

    async def resolve_stale(
        self,
        *,
        handler: str,
        dry_run: bool,
        limit: int = DEFAULT_RESOLVE_LIMIT,
        caller_services: ConcurrentStableList[str] | None = None,
        now: datetime | None = None,
    ) -> ResolutionBatch:
        """批量判定 `rolling_back` 事务（预览或落库）。

        Args:
            handler: 操作者标识。
            dry_run: 只预览、不写库。
            limit: 单轮上限。
            caller_services: 只处置这些发起方服务键的事务（`None` = 全表口径；用例隔离用）。
            now: 处置时刻（UTC naive；缺省取系统时钟）。

        Returns:
            ResolutionBatch: 逐笔结果与汇总。
        """
        moment = now if now is not None else _now()
        async with self._uow.begin():
            rows = await self._txns.list_by_state(TXN_ROLLING_BACK, limit=limit, caller_services=caller_services)
        plans: ConcurrentStableList[ResolutionPlan] = ConcurrentStableList()
        for row in rows:
            plan = replace(await self.plan(row.global_txn_id), dry_run=dry_run)
            if not dry_run and plan.applicable:
                plan = await self.apply(plan, handler=handler, now=moment)
            plans.add(plan)
        return ResolutionBatch(plans=ConcurrentStableFrozenList(plans))

    async def _plan_from(
        self,
        global_txn_id: str,
        txn: GlobalTxn | None,
        rows: ConcurrentStableList[GlobalTxnBranch],
    ) -> ResolutionPlan:
        """按事务与分支行构造判定计划（探测在此处发生）。

        Args:
            global_txn_id: 请求判定的全局事务标识（事务不存在时用于回显）。
            txn: 事务行（None 表示不存在）。
            rows: 分支行清单。

        Returns:
            ResolutionPlan: 判定计划。
        """
        if txn is None:
            return _blocked(global_txn_id, None, "全局事务不存在")
        if txn.state in TXN_TERMINAL_STATES:
            return _blocked(global_txn_id, txn, f"事务已是终态（{txn.state}），无需判定")
        if txn.state != TXN_ROLLING_BACK:
            return _blocked(global_txn_id, txn, f"仅 rolling_back 事务可判定（当前 {txn.state}）")
        for row in rows:
            if row.state == BRANCH_PREPARED:
                return _blocked(global_txn_id, txn, f"存在已 PREPARE 分支 {row.branch_id}，须先驱动真实回滚")
        for row in rows:
            if row.state == BRANCH_COMMITTED:
                return _blocked(global_txn_id, txn, f"存在已提交分支 {row.branch_id}，不能判回滚")
        decisions: ConcurrentStableList[BranchDecision] = ConcurrentStableList()
        judged_count = 0
        unresolved_count = 0
        for row in rows:
            if row.state != BRANCH_ACTIVE:
                decisions.add(
                    BranchDecision(
                        branch_id=row.branch_id,
                        service=row.service,
                        db_key=row.db_key,
                        state=row.state,
                        verdict=row.state,
                        detail="非 active 分支，跳过",
                        judged=False,
                    )
                )
                continue
            result = await self._probe.probe(service=row.service, db_key=row.db_key, xid=row.xid)
            judged = result.verdict is EndpointVerdict.MISSING
            if judged:
                judged_count += 1
            else:
                unresolved_count += 1
            decisions.add(
                BranchDecision(
                    branch_id=row.branch_id,
                    service=row.service,
                    db_key=row.db_key,
                    state=row.state,
                    verdict=result.verdict.value,
                    detail=result.detail,
                    judged=judged,
                )
            )
        reason = None if judged_count else "没有可判定分支（active 分支均未探到端点不存在）"
        return ResolutionPlan(
            global_txn_id=txn.global_txn_id,
            caller_service=txn.caller_service,
            state=txn.state,
            decisions=ConcurrentStableFrozenList(decisions),
            blocked_reason=reason,
            judged_count=judged_count,
            unresolved_count=unresolved_count,
        )


def _blocked(global_txn_id: str, txn: GlobalTxn | None, reason: str) -> ResolutionPlan:
    """构造拒绝计划（不探测、不写库）。

    Args:
        global_txn_id: 请求判定的全局事务标识。
        txn: 事务行（None 表示不存在）。
        reason: 拒绝原因。

    Returns:
        ResolutionPlan: 拒绝计划。
    """
    return ResolutionPlan(
        global_txn_id=global_txn_id,
        caller_service=txn.caller_service if txn is not None else None,
        state=txn.state if txn is not None else None,
        decisions=ConcurrentStableFrozenList[BranchDecision](),
        blocked_reason=reason,
        judged_count=0,
        unresolved_count=0,
    )


def _branch_conclusion(detail: str) -> str:
    """分支级台账结论（截断 255）。

    职责分工：探测层只报**原始判据**（`HTTP 404` / `连接失败：…`），「端点不存在」这个结论措辞
    只在本次拼接一次——两层各自表述会产出 `端点不存在（端点不存在（HTTP 404））` 的双层文案
    （已落库的历史台账保持原样，不回写）。

    Args:
        detail: 探测判据（纯判据，不含「端点不存在」前缀）。

    Returns:
        str: 台账结论。
    """
    return f"端点不存在（{detail}）；分支 active→rolled_back"[:255]


def _txn_conclusion(plan: ResolutionPlan) -> str:
    """整事务级台账结论（汇总判定 / 未判定，截断 255）。

    Args:
        plan: 判定计划。

    Returns:
        str: 台账结论。
    """
    unresolved: ConcurrentStableList[str] = ConcurrentStableList()
    for decision in plan.decisions:
        if decision.state == BRANCH_ACTIVE and not decision.judged:
            unresolved.add(f"{decision.service}/{decision.branch_id}:{decision.detail}")
    suffix = f"；未判定 {len(unresolved)} 个（{'；'.join(unresolved)}）" if unresolved else "；无未判定分支"
    return (
        f"启发式终结：判定 {plan.judged_count} 个 active 分支端点不存在{suffix}；全局 rolling_back→heuristic_rollback"
    )[:255]


def _now() -> datetime:
    """当前 UTC 时间（naive，与账本 `DATETIME` 列口径一致）。

    Returns:
        datetime: UTC 时间（无时区）。
    """
    return datetime.now(UTC).replace(tzinfo=None)
