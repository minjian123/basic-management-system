"""XA 参与方分支异常清理与悬挂对账状态机（Kiwi 3514）。

为什么钉住：分支执行失败时若只调 `Connection.rollback()`，MySQL 上未必真正发出 `XA END / XA ROLLBACK`；
带残留 XA 状态的连接回池后，后续 `XA RECOVER` 报 `1401 XAER_RMERR`，TM 的分支状态核验全线 503、
已 PREPARE 的分支无人回收（2026-12-08 mjbk 实测：种子连续失败并留下 9 条悬挂分支）。
本组用例在**真实 PostgreSQL 共享测试库**上钉死失败清理的固定顺序：

1. 会话先回滚（只释放 SAVEPOINT）；
2. 显式回滚两阶段事务；
3. 任一步失败 ⇒ 连接失效丢弃、**不回池**；
4. 释放连接后用新连接按 `XA RECOVER` 复核，仍有本分支则驱动回滚并有限次重试；
5. 清理失败**不掩盖原始异常**（由 TM 对账兜底），TM 回滚端点同样按「列举 → 驱动 → 复核」自愈。

故障注入只打**局部方法**（方言实例 / 事务类 / 会话类的方法），不替换引擎或会话层（《测试规范》P6 / G7）；
用例分支内不做任何业务写入，`PREPARE TRANSACTION` 不持行锁，清理阶段统一回滚本组自建的 `xid`。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import asyncio
import uuid
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.engine.base import Connection, TwoPhaseTransaction
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.sync import SyncSession
from bms_core.testing.case import UnitCase
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_COMMITTED,
    BRANCH_PREPARED,
    BRANCH_ROLLED_BACK,
    BranchHandlerRegistry,
    BranchOp,
    BranchStats,
)
from bms_core.transaction.xa import BRANCH_CLEANUP_ATTEMPTS, XaTransactionParticipant
from tests_support.shared_access import shared_platform_url, shared_sync_engine

pytestmark = pytest.mark.kiwi_id(3514)

OP = "probe.noop"
"""正常分支处理器键（空写：不落任何业务行，避免持锁）。"""

FAIL_OP = "probe.fail"
"""失败分支处理器键（直接抛异常）。"""


def _xid() -> str:
    """生成本组用例独占的分支标识（含随机段，避免与并发用例撞号）。"""
    return f"kiwi3514-{uuid.uuid4().hex[:20]}|b1"


async def _noop(session: Any, args: ConcurrentStableFrozenDict[str, object]) -> None:
    """正常处理器：不写任何业务行。"""
    del session, args


async def _fail(session: Any, args: ConcurrentStableFrozenDict[str, object]) -> None:
    """失败处理器：模拟种子处理器业务异常。"""
    del session, args
    raise RuntimeError("分支处理器故意失败")


class _RealEngineProvider:
    """同步引擎提供者（**真实引擎**，只做库键寻址；非引擎替身）。"""

    def __init__(self, engine: Engine) -> None:
        """初始化。"""
        self._engine = engine

    async def get_sync(self, db_key: str = "platform", *, read_only: bool = False) -> Engine:
        """取同步引擎（不区分库键：本组用例只用共享平台库）。"""
        del db_key, read_only
        return self._engine


def _ops(op: str, xid: str) -> ConcurrentStableList[BranchOp]:
    """构造单操作分支载荷。"""
    return ConcurrentStableList((BranchOp(op=op, args=ConcurrentStableFrozenDict({"xid": xid})),))


class TestBranchCleanupOnRealDb(UnitCase):
    """真实共享库上的分支清理状态机（每例独占随机 `xid`，清理阶段统一回滚）。"""

    async def setup_layer(self) -> None:
        """建真实同步引擎与参与方（拒绝路径不触库，其余路径直连共享平台库）。"""
        await super().setup_layer()
        self.engine = shared_sync_engine(shared_platform_url(), poolclass=NullPool)
        self.xids: ConcurrentStableSet[str] = ConcurrentStableSet()
        registry = BranchHandlerRegistry()
        registry.register(OP, _noop)
        registry.register(FAIL_OP, _fail)
        self.participant = XaTransactionParticipant(cast("Any", _RealEngineProvider(self.engine)), registry)

    async def cleanup_layer(self) -> None:
        """撤销本类打的方法补丁，再回滚本组自建但仍处于已准备态的分支（不留悬挂）。"""
        self.monkeypatch.undo()
        for xid in list(self.xids):
            try:
                connection = await asyncio.to_thread(self.engine.connect)
                try:
                    await asyncio.to_thread(self.engine.dialect.do_rollback_twophase, connection, xid, True, True)
                finally:
                    await asyncio.to_thread(connection.close)
            except Exception:  # 分支已被用例回滚 / 驱动补丁下已清：清理阶段吞掉
                continue
            self.xids.discard(xid)
        self.engine.dispose()
        await super().cleanup_layer()

    async def _execute(self, op: str, xid: str) -> str:
        """执行分支并登记 `xid`（失败上抛，由用例断言异常类型）。"""
        state = await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(op, xid))
        self.xids.add(xid)
        return state

    async def test_prepare_then_rollback_keeps_and_clears_branch(self) -> None:
        """正常路径：PREPARE 后进入悬挂清单，TM 驱动回滚后清单归零。"""
        xid = _xid()

        assert await self._execute(OP, xid) == BRANCH_PREPARED
        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_PREPARED

        assert await self.participant.rollback_branch(xid=xid, db_key="platform") == BRANCH_ROLLED_BACK
        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE

    async def test_commit_branch_and_recover_listing(self) -> None:
        """提交驱动与悬挂列举：已准备分支可列举，`commit_branch` 后不再悬挂。"""
        xid = _xid()
        await self._execute(OP, xid)

        assert xid in await self.participant.recover_branches(db_key="platform")
        assert await self.participant.commit_branch(xid=xid, db_key="platform") == BRANCH_COMMITTED
        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE
        self.xids.discard(xid)

    async def test_handler_failure_rolls_back_branch(self) -> None:
        """处理器抛异常：分支当场回滚，原异常原样上抛，不留悬挂分支。"""
        xid = _xid()

        with pytest.raises(RuntimeError, match="分支处理器故意失败"):
            await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(FAIL_OP, xid))

        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE

    async def test_begin_twophase_failure_still_closes(self) -> None:
        """开分支即失败：无会话 / 无两阶段事务，连接照常释放，悬挂清单不受影响。"""

        def _boom(connection: object, xid: str) -> None:
            """模拟 `XA BEGIN` 失败。"""
            del connection, xid
            raise RuntimeError("XA BEGIN 失败")

        self.monkeypatch.setattr(self.engine.dialect, "do_begin_twophase", _boom)
        xid = _xid()

        with pytest.raises(RuntimeError, match="XA BEGIN 失败"):
            await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(OP, xid))

        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE

    async def test_rollback_failure_invalidates_and_verifies(self) -> None:
        """两阶段回滚失败：连接失效不回池，改新连接复核（分支随断连由服务器回滚）。"""

        def _boom(self: object) -> None:
            """模拟同连接回滚失败。"""
            del self
            raise RuntimeError("XA ROLLBACK 失败")

        self.monkeypatch.setattr(TwoPhaseTransaction, "rollback", _boom)
        xid = _xid()

        with pytest.raises(RuntimeError, match="分支处理器故意失败"):
            await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(FAIL_OP, xid))

        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE

    async def test_cleanup_exhaustion_keeps_original_error(self) -> None:
        """复核本身失败：重试上限用尽后保留原始业务异常（交 TM 对账），不向上换成数据库错误。"""

        def _boom(connection: object) -> None:
            """模拟 `XA RECOVER` 报错（如 1401 XAER_RMERR）。"""
            del connection
            raise RuntimeError("XA RECOVER 失败")

        self.monkeypatch.setattr(self.engine.dialect, "do_recover_twophase", _boom)
        xid = _xid()

        with pytest.raises(RuntimeError, match="分支处理器故意失败"):
            await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(FAIL_OP, xid))

    async def test_close_failures_do_not_mask_original_error(self) -> None:
        """会话回滚 / 关闭、连接失效 / 关闭全部失败：原始业务异常仍原样上抛。"""

        async def _session_boom(self: object) -> None:
            """模拟会话回滚 / 关闭失败。"""
            del self
            raise RuntimeError("会话操作失败")

        def _conn_boom(self: object) -> None:
            """模拟连接失效 / 关闭失败。"""
            del self
            raise RuntimeError("连接操作失败")

        def _txn_boom(self: object) -> None:
            """模拟两阶段回滚失败。"""
            del self
            raise RuntimeError("XA ROLLBACK 失败")

        self.monkeypatch.setattr(SyncSession, "rollback", _session_boom)
        self.monkeypatch.setattr(SyncSession, "close", _session_boom)
        self.monkeypatch.setattr(Connection, "invalidate", _conn_boom)
        self.monkeypatch.setattr(Connection, "close", _conn_boom)
        self.monkeypatch.setattr(TwoPhaseTransaction, "rollback", _txn_boom)
        xid = _xid()

        with pytest.raises(RuntimeError, match="分支处理器故意失败"):
            await self.participant.execute_branch(xid=xid, db_key="platform", ops=_ops(FAIL_OP, xid))

    async def test_rollback_branch_retries_drive_failure(self) -> None:
        """TM 回滚端点驱动失败一次：按悬挂清单复核并重试，第二次成功后回 `rolled_back`。"""
        xid = _xid()
        await self._execute(OP, xid)
        original = self.engine.dialect.do_rollback_twophase
        remaining = ConcurrentStableList((1,))

        def _flaky(connection: Any, target: str, is_prepared: bool = True, recover: bool = False) -> None:
            """首次调用抛错，其后委托真实方言。"""
            if remaining:
                remaining.pop(0)
                raise RuntimeError("XA ROLLBACK 失败")
            original(connection, target, is_prepared, recover)

        self.monkeypatch.setattr(self.engine.dialect, "do_rollback_twophase", _flaky)

        assert await self.participant.rollback_branch(xid=xid, db_key="platform") == BRANCH_ROLLED_BACK
        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_ACTIVE

    async def test_rollback_branch_reraises_when_unclearable(self) -> None:
        """清理不掉：重试用尽后上抛（交 TM 恢复器），不谎报已回滚。"""
        xid = _xid()
        await self._execute(OP, xid)
        calls = ConcurrentStableList((0,))

        def _boom(connection: Any, target: str, is_prepared: bool = True, recover: bool = False) -> None:
            """模拟驱动始终失败。"""
            del connection, target, is_prepared, recover
            calls.add(1)
            raise RuntimeError("XA ROLLBACK 失败")

        self.monkeypatch.setattr(self.engine.dialect, "do_rollback_twophase", _boom)

        with pytest.raises(RuntimeError, match="XA ROLLBACK 失败"):
            await self.participant.rollback_branch(xid=xid, db_key="platform")

        assert len(calls) >= BRANCH_CLEANUP_ATTEMPTS
        assert await self.participant.branch_state(xid=xid, db_key="platform") == BRANCH_PREPARED

    async def test_active_branch_rollback_is_idempotent(self) -> None:
        """未 PREPARE 分支：回滚幂等成功（不驱动、不报错）。"""
        xid = _xid()

        assert await self.participant.rollback_branch(xid=xid, db_key="platform") == BRANCH_ROLLED_BACK

    async def test_branch_with_stats_probe_collects_on_branch_connection(self) -> None:
        """单 op 且登记统计探针：探针在**分支连接**前后各取一次快照并求差。

        探针是业务端口实现（`StatsProbe`），不是引擎 / 会话替身：`snapshot` 在分支连接上
        执行只读语句，证明采集发生在两阶段事务内（分支外看不到未提交写入）。
        """
        calls = ConcurrentStableList[str]()
        probe = _ReadOnlyProbe(calls)
        self.participant.register_stats_probe(OP, probe)
        xid = _xid()

        state, stats = await self.participant.execute_branch_with_stats(xid=xid, db_key="platform", ops=_ops(OP, xid))
        self.xids.add(xid)

        assert state == BRANCH_PREPARED
        assert stats.created == 0
        assert list(calls) == ["snapshot", "snapshot", "diff"]


class _ReadOnlyProbe:
    """统计探针（业务端口实现）：在分支连接上取只读快照，前后同值即零增量。"""

    def __init__(self, calls: ConcurrentStableList[str]) -> None:
        """初始化。

        Args:
            calls: 调用记录（断言采集发生在分支连接内）。
        """
        self._calls = calls

    def snapshot(self, connection: object) -> int:
        """在分支连接上取快照（只读，不写库）。"""
        self._calls.add("snapshot")
        scalar = connection.exec_driver_sql("SELECT 1").scalar_one()  # type: ignore[attr-defined]
        return int(scalar)

    def diff(self, before: object, after: object) -> BranchStats:
        """前后快照求差（本例前后同值 → 零增量）。"""
        self._calls.add("diff")
        return BranchStats(created=int(after) - int(before))  # type: ignore[arg-type]
