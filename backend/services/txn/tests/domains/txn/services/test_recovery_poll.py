"""恢复器常驻任务：领导者选举、单轮编排与生命周期。

`PollTransactionRecovery` 每轮先抢/续 leader 锁，再在**一条新会话**上跑「对账 + 清理」。开批实测：
装配态空锁（`NullDistributedLock`）的语义是「恒定获取成功、不连 Redis」——即单副本下恒为 leader；
「非 leader 跳过」由脚本替身（令牌为 `None`）覆盖，锁服务故障由抛错覆盖。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.lock.base import DEFAULT_LOCK_TTL
from bms_core.transaction.base import TXN_COMMITTING
from bms_txn.domains.txn.repositories.ledger import GlobalTxnRepository
from bms_txn.domains.txn.services.recovery_poll import METRIC_LEADER_SWITCH, PollTransactionRecovery
from tests_support.service_cases import TxnDbCase
from tests_support.txn import RecordingBranchDriver, RecordingMetrics, ScriptedLock, opener

pytestmark = pytest.mark.kiwi_id(3506)


class TestRecoveryLeadership(TxnDbCase):
    """领导者选举与单轮编排。"""

    def _poller(
        self,
        driver: RecordingBranchDriver,
        lock: object,
        *,
        metrics: object = None,
        interval: float = 30.0,
    ) -> PollTransactionRecovery:
        """构造常驻恢复器（会话开启器连共享平台库、范围限定本用例）。

        Args:
            driver: 分支驱动。
            lock: 分布式锁（真实空实现或脚本替身）。
            metrics: 指标出口（None 不上报）。
            interval: 后台轮询间隔（秒）。

        Returns:
            PollTransactionRecovery: 恢复器实例。
        """
        return PollTransactionRecovery(
            sessions=opener,
            lock=lock,  # pyright: ignore[reportArgumentType]
            driver=driver,
            interval_seconds=interval,
            deadline_seconds=300.0,
            metrics=metrics,  # pyright: ignore[reportArgumentType]
            caller_services=self._scope(),
        )

    def _scope(self) -> ConcurrentStableList[str]:
        """本用例的恢复范围（发起方服务键）。

        Returns:
            ConcurrentStableList[str]: 范围清单。
        """
        return ConcurrentStableList([self.caller_service()])

    async def test_constructor_requires_scope_or_all_scopes(self) -> None:
        """未显式给范围也未开启 all_scopes：构造即报错（防静默全表）。"""
        with pytest.raises(ConfigError):
            PollTransactionRecovery(sessions=opener, lock=ScriptedLock(), driver=RecordingBranchDriver())

    async def test_constructor_rejects_scope_and_all_scopes(self) -> None:
        """范围与 all_scopes 互斥：同时给立即报错。"""
        with pytest.raises(ConfigError):
            PollTransactionRecovery(
                sessions=opener,
                lock=ScriptedLock(),
                driver=RecordingBranchDriver(),
                caller_services=self._scope(),
                all_scopes=True,
            )

    async def test_run_once_rejects_empty_scope_override(self) -> None:
        """单轮显式传空清单立即报错（不得退化为全表）。"""
        poller = self._poller(RecordingBranchDriver(), ScriptedLock())

        with pytest.raises(ConfigError):
            await poller.run_once(caller_services=ConcurrentStableList[str]())

    async def test_all_scopes_uses_run_all_cleanup(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """all_scopes 显式全表口径：清理走专用 `run_all`，对账范围显式为 None。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        class _Recovery:
            """恢复器替身：记录范围。"""

            async def run_once(self, *, now: object = None, caller_services: object = None) -> int:
                """记录本轮对账范围并返回 0。"""
                del now
                calls.add("recovery:none" if caller_services is None else "recovery:scoped")
                return 0

        class _Cleanup:
            """清理器替身：记录调用的口径入口。"""

            async def run_all(self, *, now: object = None) -> SimpleNamespace:
                """记录全表清理调用。"""
                del now
                calls.add("cleanup:all")
                return SimpleNamespace(total=0)

            async def run_once(self, **_: object) -> SimpleNamespace:
                """记录按范围清理调用。"""
                calls.add("cleanup:scoped")
                return SimpleNamespace(total=0)

        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(tokens=("lease-1",)),
            driver=RecordingBranchDriver(),
            all_scopes=True,
        )

        def _recovery(_session: object) -> _Recovery:
            """构造恢复器替身。"""
            return _Recovery()

        def _cleanup(_session: object) -> _Cleanup:
            """构造清理器替身。"""
            return _Cleanup()

        monkeypatch.setattr(poller, "_build_recovery", _recovery)
        monkeypatch.setattr(poller, "_build_cleanup", _cleanup)

        handled = await poller.run_once()

        assert handled == 0
        assert list(calls) == ["recovery:none", "cleanup:all"]

    async def test_null_lock_is_leader_on_single_replica(self) -> None:
        """装配态空锁恒取得成功 ⇒ 单副本恒为 leader（占位语义，不连 Redis）。"""
        from bms_core.lock.null import NullDistributedLock

        metrics = RecordingMetrics()
        poller = self._poller(RecordingBranchDriver(), NullDistributedLock(), metrics=metrics)

        handled = await poller.run_once(caller_services=self._scope())

        assert handled == 0
        assert METRIC_LEADER_SWITCH in metrics.counter_names()

    async def test_missing_token_skips_round(self) -> None:
        """未取到令牌（他人持锁）⇒ 非 leader，跳过本轮。"""
        driver = RecordingBranchDriver()
        poller = self._poller(driver, ScriptedLock(tokens=(None,)))
        row = await self.create_txn(suffix="skip", state=TXN_COMMITTING)
        await self.create_branch(global_txn_id=row.global_txn_id, branch_id="b1")

        handled = await poller.run_once(caller_services=self._scope())

        assert handled == 0
        assert driver.actions() == []

    async def test_leader_runs_recovery_and_cleanup(self) -> None:
        """取得领导权后跑一轮对账（并把事务驱动到终态）。"""
        driver = RecordingBranchDriver()
        lock = ScriptedLock(tokens=("lease-1",))
        poller = self._poller(driver, lock)
        row = await self.create_txn(suffix="leader", state=TXN_COMMITTING)
        txn_id = row.global_txn_id
        await self.create_branch(global_txn_id=txn_id, branch_id="b1")

        handled = await poller.run_once(caller_services=self._scope())

        assert handled == 1
        self.session.expire_all()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id)
        assert stored is not None
        assert stored.state == "committed"
        assert lock.acquires == ["bms:global:lock:txn:leader"]

    async def test_leader_switch_metric(self) -> None:
        """首次取得领导权上报 `bms_txn_leader_switch_total`。"""
        metrics = RecordingMetrics()
        poller = self._poller(RecordingBranchDriver(), ScriptedLock(tokens=("lease-1",)), metrics=metrics)

        await poller.run_once(caller_services=self._scope())

        assert METRIC_LEADER_SWITCH in metrics.counter_names()

    async def test_extend_keeps_leadership(self) -> None:
        """已持锁时续租成功 ⇒ 仍为 leader，不再重新抢锁。"""
        lock = ScriptedLock(tokens=("lease-1",), extend_result=True)
        poller = self._poller(RecordingBranchDriver(), lock)

        await poller.run_once(caller_services=self._scope())
        await poller.run_once(caller_services=self._scope())

        assert lock.extends == ["lease-1"]
        assert len(lock.acquires) == 1

    async def test_extend_failure_reacquires(self) -> None:
        """续租失败（已被他人取得）⇒ 清令牌并重新竞争。"""
        lock = ScriptedLock(tokens=("lease-1", "lease-2"), extend_result=False)
        poller = self._poller(RecordingBranchDriver(), lock)

        await poller.run_once(caller_services=self._scope())
        await poller.run_once(caller_services=self._scope())

        assert len(lock.acquires) == 2

    async def test_lock_unavailable_skips_round(self) -> None:
        """取锁抛错（Redis 故障）⇒ 跳过本轮并告警，不阻断服务。"""
        poller = self._poller(RecordingBranchDriver(), ScriptedLock(fail_actions=("acquire",)))

        handled = await poller.run_once(caller_services=self._scope())

        assert handled == 0

    async def test_extend_error_skips_round(self) -> None:
        """续租抛错 ⇒ 清令牌、本轮跳过（下一轮重新竞争）。"""
        lock = ScriptedLock(tokens=("lease-1",), fail_actions=("extend",))
        poller = self._poller(RecordingBranchDriver(), lock)

        await poller.run_once(caller_services=self._scope())
        handled = await poller.run_once(caller_services=self._scope())

        assert handled == 0

    async def test_scope_limits_round(self) -> None:
        """常驻任务按构造时给定的发起方范围收敛（不处置他人事务）。"""
        driver = RecordingBranchDriver()
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(tokens=("lease-1",)),
            driver=driver,
            caller_services=ConcurrentStableList([self.caller_service("other")]),
        )
        row = await self.create_txn(suffix="mine", state=TXN_COMMITTING)
        txn_id = row.global_txn_id
        await self.create_branch(global_txn_id=txn_id, branch_id="b1")

        await poller._round_guarded()  # pyright: ignore[reportPrivateUsage]

        assert driver.actions() == []
        self.session.expire_all()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id)
        assert stored is not None
        assert stored.state == TXN_COMMITTING


class TestRecoveryLifecycle(TxnDbCase):
    """启动、后台循环与收尾。"""

    def _scope(self) -> ConcurrentStableList[str]:
        """本用例的恢复范围（发起方服务键）。

        Returns:
            ConcurrentStableList[str]: 范围清单。
        """
        return ConcurrentStableList([self.caller_service()])

    async def test_setup_runs_once_and_starts_task(self) -> None:
        """`setup` 先跑一轮再起周期循环；重复调用不重建任务。"""
        driver = RecordingBranchDriver()
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(tokens=("lease-1",)),
            driver=driver,
            interval_seconds=3600.0,
            caller_services=self._scope(),
        )
        row = await self.create_txn(suffix="setup", state=TXN_COMMITTING)
        txn_id = row.global_txn_id
        await self.create_branch(global_txn_id=txn_id, branch_id="b1")

        await poller.setup()
        task = poller._task  # pyright: ignore[reportPrivateUsage]
        await poller.setup()

        assert task is not None
        assert poller._task is task  # pyright: ignore[reportPrivateUsage]
        self.session.expire_all()
        stored = await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id)
        assert stored is not None
        assert stored.state == "committed"
        await poller.aclose()

    async def test_aclose_releases_leader_lock(self) -> None:
        """收尾取消任务并释放 leader 锁（幂等，重复调用不抛错）。"""
        lock = ScriptedLock(tokens=("lease-1",))
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=lock,
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )

        await poller.setup()
        await poller.aclose()
        await poller.aclose()

        assert lock.releases == ["lease-1"]

    async def test_aclose_without_leadership_is_noop(self) -> None:
        """从未取得领导权时收尾不释放锁（无令牌可释放）。"""
        lock = ScriptedLock(tokens=(None,))
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=lock,
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )

        await poller.aclose()

        assert lock.releases == []

    async def test_release_error_does_not_block_shutdown(self) -> None:
        """释放锁失败不影响退出（TTL 自行过期）。"""
        lock = ScriptedLock(tokens=("lease-1",), fail_actions=("release",))
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=lock,
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )

        await poller.setup()
        await poller.aclose()

        assert lock.releases == ["lease-1"]

    async def test_round_guard_swallows_error(self) -> None:
        """单轮异常被吸收（下一轮重试），循环不终止。

        直接用替身让 `run_once` 抛错：原实现靠「锁服务故障」间接触发，而该分支是否走到取决于
        锁实现的内部判定（2026-12-05 CI 实测：`except Exception` 那两行时有时无地缺覆盖）。
        """
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(),
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )
        original = poller.run_once

        async def _boom(**_: object) -> int:
            """模拟单轮执行失败。

            Args:
                **_: 透传参数（忽略）。

            Raises:
                RuntimeError: 恒定抛出（被 `_round_guarded` 吸收）。
            """
            raise RuntimeError("单轮失败")

        poller.run_once = _boom  # pyright: ignore[reportAttributeAccessIssue, reportMethodAssignment]
        try:
            await poller._round_guarded()  # pyright: ignore[reportPrivateUsage]
        finally:
            poller.run_once = original  # pyright: ignore[reportAttributeAccessIssue, reportMethodAssignment]

    async def test_round_guard_reraises_cancel(self) -> None:
        """取消异常照常抛出（不被兜底吞掉）。"""
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(),
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )

        original = poller.run_once

        async def _cancelled(**_: object) -> int:
            """模拟运行期被取消。

            Args:
                **_: 透传参数（忽略）。

            Raises:
                asyncio.CancelledError: 恒定抛出。
            """
            raise asyncio.CancelledError

        poller.run_once = _cancelled  # pyright: ignore[reportAttributeAccessIssue, reportMethodAssignment]
        try:
            with pytest.raises(asyncio.CancelledError):
                await poller._round_guarded()  # pyright: ignore[reportPrivateUsage]
        finally:
            poller.run_once = original  # pyright: ignore[reportAttributeAccessIssue, reportMethodAssignment]

    async def test_background_loop_runs_rounds(self) -> None:
        """后台循环按间隔跑轮次（续租发生即证明循环体执行过；用事件等待而非固定睡眠）。"""
        lock = _SignallingLock()
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=lock,
            driver=RecordingBranchDriver(),
            interval_seconds=0.01,
            caller_services=self._scope(),
        )

        await poller.setup()
        await asyncio.wait_for(lock.extended.wait(), timeout=5.0)
        await poller.aclose()

        assert len(lock.extends) >= 1

    async def test_enabled_is_always_true(self) -> None:
        """TM 服务本职：恢复器恒启用（其他服务由 `null` 提供者承担「不启用」）。"""
        poller = PollTransactionRecovery(
            sessions=opener,
            lock=ScriptedLock(),
            driver=RecordingBranchDriver(),
            caller_services=self._scope(),
        )

        assert poller.enabled is True


class _SignallingLock(ScriptedLock):
    """续租时置位事件的脚本锁：用于等「后台循环确实跑过一轮」（不用固定睡眠）。"""

    plugin_name = "test-signalling"
    """替身标识（须与既有插件名区分，否则装配期「重名」拒启）。"""

    def __init__(self) -> None:
        """初始化（取锁一次成功 + 建事件）。"""
        super().__init__(tokens=("lease-1",))
        self.extended = asyncio.Event()

    async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
        """续租并置位事件。

        Args:
            key: 锁 key。
            token: 锁令牌。
            ttl: 新 TTL。

        Returns:
            bool: 续租结果。
        """
        result = await super().extend(key, token, ttl=ttl)
        self.extended.set()
        return result
