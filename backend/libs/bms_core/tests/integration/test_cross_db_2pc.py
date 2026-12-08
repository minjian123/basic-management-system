"""跨库两阶段提交真库用例（三库方言档）：MySQL × PostgreSQL × 达梦 各自真库跑 XA 两阶段。

口径：
- 探针表由 `tests_support.xa_probe` 在 job 建好的空库里建（**用例不写 DDL**）；
- 分支走**真实** `XaTransactionParticipant` + 真同步引擎：验证 `PREPARE → COMMIT` 落库、
  `PREPARE → ROLLBACK` 不留痕、两库同笔全局事务全票提交；
- 达梦连接串由 `db/sync.py::twophase_url` 归一为 `dmxa`（两阶段经 `DBMS_XA`，与运行期同源）；
- **悬挂分支必清**：用例中途失败若留下已 `PREPARE` 未决的分支，会一直持有该库的元数据锁，
  把下一个 job 的 `DROP DATABASE` 卡死（实测 CI 卡住 20 分钟），故清理阶段统一回滚。
"""

from __future__ import annotations

import uuid

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing.case import FlowCase
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_PREPARED,
    BranchHandlerRegistry,
    BranchOp,
    build_branch_xid,
)
from bms_core.transaction.xa import XaTransactionParticipant
from tests_support import xa_probe

pytestmark = [pytest.mark.kiwi_id(3511), pytest.mark.integration]

PROBE_OP = "probe_write"
"""分支处理器键（`tests_support.xa_probe.write_probe_row`）。"""

FAIL_OP = "probe_write_then_fail"
"""失败分支处理器键（先写后抛，验证异常清理不留中间态）。"""

CROSS_DB_PAIRS = (("mysql", "postgres"), ("dm8", "postgres"))
"""跨库组合：MySQL × PG、达梦 × PG（同一笔全局事务内的两个真库分支）。"""


def _global_txn_id() -> str:
    """全局事务标识（随机、满足 XA 的 gtrid 长度上限）。"""
    return f"g{uuid.uuid4().hex[:24]}"


class _CrossDbCases(FlowCase):
    """三库真库 XA 两阶段公共用例（三档子类只换选中的方言档）。"""

    async def setup_layer(self) -> None:
        """按已配置的方言档建好探针表（一个都没配即跳过：txn-2pc 档由 CI 注入三库）。"""
        await super().setup_layer()
        urls: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for dialect in xa_probe.DIALECT_ENV:
            url = xa_probe.dialect_url(dialect)
            if not url:
                continue
            xa_probe.ensure_probe_table(url)
            urls.set(dialect, url)
        if not urls:
            pytest.skip("未配置任何真库连接串（BMS_TEST_MYSQL_URL / BMS_TEST_PG_URL / BMS_TEST_DM_URL）")
        self.urls = urls
        self.prepared: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        self.provider = xa_probe.ProbeEngineProvider(urls)
        handlers = BranchHandlerRegistry()
        handlers.register(PROBE_OP, xa_probe.write_probe_row)
        handlers.register(FAIL_OP, xa_probe.write_probe_row_then_fail)
        self.participant = XaTransactionParticipant(self.provider, handlers)

    async def cleanup_layer(self) -> None:
        """回滚仍处于已准备态的分支（防悬挂锁）并释放同步引擎，随后执行基类清理。"""
        for xid, dialect in list(self.prepared.items()):
            try:
                await self.participant.rollback_branch(xid=xid, db_key=dialect)
            except Exception:  # 清理阶段吞掉：悬挂分支可能已被库侧清理 / 库已删
                continue
            self.prepared.pop(xid, None)
        self.provider.dispose()
        await super().cleanup_layer()

    def _ops(self, *, xid: str, note: str) -> ConcurrentStableList[BranchOp]:
        """构造单个写操作的分支载荷。"""
        return ConcurrentStableList(
            [BranchOp(op=PROBE_OP, args=ConcurrentStableFrozenDict({"xid": xid, "note": note}))]
        )

    async def _prepare(self, dialect: str, *, xid: str) -> str:
        """在指定方言库上执行分支并断言已准备（登记到清理清单）。"""
        state = await self.participant.execute_branch(xid=xid, db_key=dialect, ops=self._ops(xid=xid, note=dialect))
        assert state == BRANCH_PREPARED
        self.prepared.set(xid, dialect)
        return state

    async def _commit(self, dialect: str, *, xid: str) -> None:
        """提交已准备分支（从清理清单移除）。"""
        await self.participant.commit_branch(xid=xid, db_key=dialect)
        self.prepared.pop(xid, None)

    async def _rollback(self, dialect: str, *, xid: str) -> None:
        """回滚已准备分支（从清理清单移除）。"""
        await self.participant.rollback_branch(xid=xid, db_key=dialect)
        self.prepared.pop(xid, None)

    async def test_branch_prepare_then_commit_persists(self) -> None:
        """三库各自：PREPARE 后未提交不可见，COMMIT 后落库一行。"""
        for dialect in self.urls:
            url = self.urls[dialect]
            xid = build_branch_xid(_global_txn_id(), "b1")

            await self._prepare(dialect, xid=xid)
            assert await xa_probe.probe_row_count(url, xid=xid) == 0

            await self._commit(dialect, xid=xid)
            assert await xa_probe.probe_row_count(url, xid=xid) == 1

    async def test_branch_prepare_then_rollback_discards(self) -> None:
        """三库各自：PREPARE 后 ROLLBACK（决定点前否决）不留痕。"""
        for dialect in self.urls:
            url = self.urls[dialect]
            xid = build_branch_xid(_global_txn_id(), "b1")

            await self._prepare(dialect, xid=xid)
            await self._rollback(dialect, xid=xid)

            assert await xa_probe.probe_row_count(url, xid=xid) == 0

    async def test_handler_failure_leaves_no_dangling_branch(self) -> None:
        """处理器抛异常：分支当场终止（悬挂清单查不到本分支），业务行不可见。"""
        for dialect, url in self.urls.items():
            xid = build_branch_xid(_global_txn_id(), "b1")
            ops = ConcurrentStableList(
                (BranchOp(op=FAIL_OP, args=ConcurrentStableFrozenDict({"xid": xid, "note": dialect})),)
            )

            with pytest.raises(RuntimeError, match="分支处理器故意失败"):
                await self.participant.execute_branch(xid=xid, db_key=dialect, ops=ops)

            assert await self.participant.branch_state(xid=xid, db_key=dialect) == BRANCH_ACTIVE
            assert await xa_probe.probe_row_count(url, xid=xid) == 0

    async def test_two_databases_all_vote_commit(self) -> None:
        """跨库两分支全部 PREPARE 后再统一提交：两库都落库。"""
        exercised = 0
        for first, second in CROSS_DB_PAIRS:
            if first not in self.urls or second not in self.urls:
                continue
            exercised += 1
            global_txn_id = _global_txn_id()
            xids: ConcurrentStableDict[str, str] = ConcurrentStableDict()
            for index, dialect in enumerate((first, second)):
                xid = build_branch_xid(global_txn_id, f"b{index + 1}")
                xids.set(dialect, xid)
                await self._prepare(dialect, xid=xid)
            for dialect, xid in xids.items():
                await self._commit(dialect, xid=xid)
            for dialect, xid in xids.items():
                assert await xa_probe.probe_row_count(self.urls[dialect], xid=xid) == 1
        if not exercised:
            pytest.skip(f"跨库组合需两档齐备：当前只配了 {sorted(self.urls)}")

    async def test_veto_rolls_back_prepared_peer(self) -> None:
        """一个分支否决（此处以回滚代替）⇒ 另一分支即使已 PREPARE 也整体回滚，两库都不留痕。"""
        available = list(self.urls)
        if len(available) < 2:
            pytest.skip(f"跨库否决需两档齐备：当前只配了 {available}")
        first, second = available[0], available[1]
        global_txn_id = _global_txn_id()
        prepared = build_branch_xid(global_txn_id, "b1")
        vetoed = build_branch_xid(global_txn_id, "b2")

        await self._prepare(first, xid=prepared)
        try:
            await self._prepare(second, xid=vetoed)
        finally:
            await self._rollback(second, xid=vetoed)
            await self._rollback(first, xid=prepared)

        assert await xa_probe.probe_row_count(self.urls[first], xid=prepared) == 0
        assert await xa_probe.probe_row_count(self.urls[second], xid=vetoed) == 0


class TestCrossDbTwoPhaseCommit(_CrossDbCases):
    """跨库两阶段真库档（`txn-2pc` job：三库连接串齐备时全跑）。"""
