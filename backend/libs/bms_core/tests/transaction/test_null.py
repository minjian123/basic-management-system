"""占位事务实现（Kiwi 2832）：不启用强一致，协议动作明确拒绝。

为什么钉住：缺省 `provider=null` 时，调用方要靠 `enabled=False` **回退既有基线路径**（本地事务 + 幂等 +
一致性屏障），所以它必须为假；而参与端点收到驱动请求时**必须明确拒绝**（`10013` / 503），不能
「假装提交成功」——那会造成一侧已改、另一侧未改且无人知道，正是强一致专项要消灭的状态。
唯一例外是恢复器：未启用就**不跑对账**（单轮 0），它不是被外部请求驱动的协议动作。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import TransactionUnavailableError
from bms_core.testing.case import UnitCase
from bms_core.transaction.base import BranchOp, BranchSpec
from bms_core.transaction.null import (
    UNAVAILABLE_MESSAGE,
    NullTransactionManager,
    NullTransactionParticipant,
    NullTransactionRecovery,
)

pytestmark = pytest.mark.kiwi_id(2832)


class TestNullManager(UnitCase):
    """占位管理器：不启用且四动作拒绝。"""

    async def test_disabled_and_rejects_all_actions(self) -> None:
        """`enabled` 为假；开启 / 提交 / 回滚 / 查询一律 `10013`。"""
        manager = NullTransactionManager()
        branches = ConcurrentStableList((BranchSpec(branch_id="b1", service="platform", db_key="platform"),))

        assert manager.enabled is False
        with pytest.raises(TransactionUnavailableError) as begin_exc:
            await manager.begin(caller_service="platform", branches=branches)
        with pytest.raises(TransactionUnavailableError):
            await manager.commit("1")
        with pytest.raises(TransactionUnavailableError):
            await manager.rollback("1")
        with pytest.raises(TransactionUnavailableError):
            await manager.status("1")

        self.assert_error(begin_exc.value, code=10013, message=UNAVAILABLE_MESSAGE)
        assert begin_exc.value.http_status == 503


class TestNullParticipant(UnitCase):
    """占位参与方：协议动作拒绝，悬挂列举恒空。"""

    async def test_disabled_and_rejects_protocol_actions(self) -> None:
        """`enabled` 为假；执行 / 提交 / 回滚 / 查状态一律 `10013`。"""
        participant = NullTransactionParticipant()
        ops = ConcurrentStableList((BranchOp(op="test.op", args=ConcurrentStableFrozenDict[str, object]()),))

        assert participant.enabled is False
        with pytest.raises(TransactionUnavailableError):
            await participant.execute_branch(xid="1|b1", db_key="platform", ops=ops)
        with pytest.raises(TransactionUnavailableError):
            await participant.commit_branch(xid="1|b1", db_key="platform")
        with pytest.raises(TransactionUnavailableError):
            await participant.rollback_branch(xid="1|b1", db_key="platform")
        with pytest.raises(TransactionUnavailableError) as state_exc:
            await participant.branch_state(xid="1|b1", db_key="platform")

        self.assert_error(state_exc.value, code=10013)

    async def test_recover_branches_is_empty(self) -> None:
        """未启用两阶段 ⇒ 本库不存在悬挂分支（列举为空，不报错）。"""
        participant = NullTransactionParticipant()

        assert list(await participant.recover_branches(db_key="platform")) == []


class TestNullRecovery(UnitCase):
    """占位恢复器：不启用即不扫描。"""

    async def test_disabled_and_single_round_is_zero(self) -> None:
        """`enabled` 为假；单轮处置 0 项（不抛错）。"""
        recovery = NullTransactionRecovery()

        assert recovery.enabled is False
        assert await recovery.run_once() == 0
