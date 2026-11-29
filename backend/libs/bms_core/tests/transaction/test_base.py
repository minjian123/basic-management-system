"""跨服务事务契约与分支注册表（Kiwi 2831）：xid 约束 / 状态值域 / 处理器登记 / 提供者。

为什么钉住：`xid` 是全局事务在各库上的唯一标识，三库按**最严**约束（MySQL 要求 ≤ 64 字节）统一，
超长必须在**生成时**就拒——等到 XA_START 才被库拒绝，分支状态已经进入「执行中」，只能靠人工对账收尾。
分支处理器注册表拒重复登记，是为了防「后登记者静默顶掉前一个」——那会让同一 `op` 在不同服务里
执行不同业务。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ParamError
from bms_core.testing.case import UnitCase
from bms_core.transaction import base as transaction_base
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_PREPARED,
    BRANCH_STATES,
    MAX_BRANCH_ID_LENGTH,
    MAX_XA_XID_BYTES,
    TM_SERVICE_NAME,
    TRANSACTION_MANAGER_KEY,
    TRANSACTION_PARTICIPANT_KEY,
    TRANSACTION_RECOVERY_KEY,
    TXN_ACTIVE,
    TXN_COMMITTED,
    TXN_STATES,
    TXN_TERMINAL_STATES,
    XA_XID_SEPARATOR,
    BaseTransactionManager,
    BaseTransactionParticipant,
    BaseTransactionRecovery,
    BranchHandlerRegistry,
    BranchOp,
    BranchRef,
    BranchSpec,
    BranchStats,
    GlobalTransaction,
    build_branch_xid,
    get_transaction_manager,
    get_transaction_participant,
    get_transaction_recovery,
)

pytestmark = pytest.mark.kiwi_id(2831)

_NOOP_ARGS: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict()
"""空业务载荷。"""


class _RecordingParticipant(BaseTransactionParticipant):
    """参与方替身：回固定分支状态（只验基类缺省方法，不触引擎）。"""

    auto_register = False
    plugin_name = "recording"

    @property
    def enabled(self) -> bool:
        """恒定具备两阶段能力。

        Returns:
            bool: True。
        """
        return True

    async def execute_branch(self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]) -> str:
        """回 `prepared`（记录调用）。"""
        del xid, db_key, ops
        return BRANCH_PREPARED

    async def commit_branch(self, *, xid: str, db_key: str) -> str:
        """回 `committed`。"""
        del xid, db_key
        return "committed"

    async def rollback_branch(self, *, xid: str, db_key: str) -> str:
        """回 `rolled_back`。"""
        del xid, db_key
        return "rolled_back"

    async def branch_state(self, *, xid: str, db_key: str) -> str:
        """回 `prepared`。"""
        del xid, db_key
        return BRANCH_PREPARED

    async def recover_branches(self, *, db_key: str) -> ConcurrentStableList[str]:
        """回空清单。"""
        del db_key
        return ConcurrentStableList()


class TestBranchXid(UnitCase):
    """分支 `xid` 生成与三库最严约束。"""

    async def test_joins_gtrid_and_bqual(self) -> None:
        """`xid = gtrid|bqual`，分隔符与上限常量就位。"""
        assert build_branch_xid("1001", "b1") == "1001|b1"
        assert XA_XID_SEPARATOR == "|"
        assert (MAX_BRANCH_ID_LENGTH, MAX_XA_XID_BYTES) == (16, 64)

    async def test_rejects_overlong_branch_id(self) -> None:
        """分支标识超长即参数错误（`10001`）。"""
        with pytest.raises(ParamError) as exc:
            build_branch_xid("1001", "b" * (MAX_BRANCH_ID_LENGTH + 1))

        self.assert_error(exc.value, code=10001, message="分支标识过长")

    async def test_rejects_overlong_xid_bytes(self) -> None:
        """整体超 64 字节即拒（MySQL 最严约束，不等库来报）。"""
        with pytest.raises(ParamError) as exc:
            build_branch_xid("g" * 60, "b" * MAX_BRANCH_ID_LENGTH)

        self.assert_error(exc.value, code=10001, message="超过 XA 上限")


class TestStatesAndValues(UnitCase):
    """状态值域与值对象缺省。"""

    async def test_state_sets(self) -> None:
        """九个全局状态、五个终态、五个分支状态就位。"""
        assert len(TXN_STATES) == 9
        assert list(TXN_TERMINAL_STATES) == [
            TXN_COMMITTED,
            "rolled_back",
            "heuristic_commit",
            "heuristic_rollback",
            "heuristic_mixed",
        ]
        assert list(BRANCH_STATES) == [BRANCH_ACTIVE, BRANCH_PREPARED, "committed", "rolled_back", "rejected"]

    async def test_terminal_flag(self) -> None:
        """终态与非终态的判定。"""
        assert GlobalTransaction(global_txn_id="1", caller_service="platform", state=TXN_COMMITTED).is_terminal is True
        assert GlobalTransaction(global_txn_id="1", caller_service="platform", state=TXN_ACTIVE).is_terminal is False

    async def test_value_object_defaults(self) -> None:
        """分支声明 / 引用 / 操作 / 统计的缺省字段。"""
        spec = BranchSpec(branch_id="b1", service="platform", db_key="platform")
        ref = BranchRef(branch_id="b1", service="platform", db_key="platform", xid="1|b1")
        op = BranchOp(op="test.op", args=_NOOP_ARGS)
        stats = BranchStats()

        assert (spec.branch_id, spec.service, spec.db_key) == ("b1", "platform", "platform")
        assert (ref.state, ref.retry_count, ref.xid) == ("", 0, "1|b1")
        assert (op.op, dict(op.args)) == ("test.op", {})
        assert (stats.created, stats.updated, stats.skipped) == (0, 0, 0)

    async def test_constants(self) -> None:
        """能力域键与 TM 服务键就位。"""
        assert TM_SERVICE_NAME == "txn"
        assert (TRANSACTION_MANAGER_KEY, TRANSACTION_PARTICIPANT_KEY, TRANSACTION_RECOVERY_KEY) == (
            "transaction_manager",
            "transaction_participant",
            "transaction_recovery",
        )


class TestHandlerRegistry(UnitCase):
    """分支处理器注册表：登记 / 取用 / 重复即拒。"""

    async def test_register_resolve_and_list(self) -> None:
        """登记后可按操作名取到，清单按插入序返回；未登记返回空。"""

        async def _handler(session: object, args: ConcurrentStableDict[str, object]) -> None:
            del session, args

        registry = BranchHandlerRegistry()

        registry.register("user.create", _handler)
        registry.register("user.grant", _handler)

        assert registry.resolve("user.create") is _handler
        assert registry.resolve("absent") is None
        assert list(registry.ops()) == ["user.create", "user.grant"]

    async def test_duplicate_registration_is_rejected(self) -> None:
        """同操作名重复登记即拒（防隐式覆盖业务）。"""

        async def _handler(session: object, args: ConcurrentStableDict[str, object]) -> None:
            del session, args

        registry = BranchHandlerRegistry()
        registry.register("user.create", _handler)

        with pytest.raises(ValueError, match="已登记"):
            registry.register("user.create", _handler)


class TestParticipantDefaults(UnitCase):
    """参与方缺省方法：不采集统计时等价于零统计。"""

    async def test_stats_fallback_returns_zero_stats(self) -> None:
        """未覆写 `execute_branch_with_stats` 时回分支状态 + 零统计（既有实现零改动）。"""
        participant = _RecordingParticipant()

        state, stats = await participant.execute_branch_with_stats(
            xid="1|b1", db_key="platform", ops=ConcurrentStableList()
        )

        assert state == BRANCH_PREPARED
        assert (stats.created, stats.updated, stats.skipped) == (0, 0, 0)
        assert participant.enabled is True


class TestProviders(UnitCase):
    """三个依赖注入提供者。"""

    async def test_resolves_all_three_ports(self) -> None:
        """管理器 / 参与方取 `[transaction_manager].provider`，恢复器取 `transaction_recovery`。"""
        calls: ConcurrentStableList[tuple[str, str, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, str(provider), expected_version))
            return plugin_key

        self.monkeypatch.setattr(transaction_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        manager = get_transaction_manager(cast("Any", request))
        participant = get_transaction_participant(cast("Any", request))
        recovery = get_transaction_recovery(cast("Any", request))

        assert (manager, participant, recovery) == (
            TRANSACTION_MANAGER_KEY,
            TRANSACTION_PARTICIPANT_KEY,
            TRANSACTION_RECOVERY_KEY,
        )
        assert list(calls) == [
            (TRANSACTION_MANAGER_KEY, settings.transaction_manager.provider, BaseTransactionManager.contract_version),
            (
                TRANSACTION_PARTICIPANT_KEY,
                settings.transaction_manager.provider,
                BaseTransactionParticipant.contract_version,
            ),
            (
                TRANSACTION_RECOVERY_KEY,
                settings.transaction_manager.transaction_recovery,
                BaseTransactionRecovery.contract_version,
            ),
        ]
