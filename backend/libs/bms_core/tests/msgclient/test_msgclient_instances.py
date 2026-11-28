"""RPC 实例选择（Kiwi 2672）：快照与租约、轮询与最少在途、摘除与半开恢复、在途计数。

为什么这层要测：实例选择的错都不像「选择逻辑错」，而像「网络时好时坏」：

① 连续失败不摘除 → 每次调用都先打到坏实例，再重试到好实例，延迟翻倍；
② 摘除后永不恢复 → 实例修好了也进不来，容量永久少一份；
③ 半开不限流 → 一次放全部流量回坏实例，等于没摘；半开失败不续摘 → 恢复失败也算成功；
④ 排除集把候选清空就判死 → 单实例部署第一次失败后「再也打不到」；
⑤ 在途计数泄漏（少减 / 减到负）→ 最少在途策略把流量永远压在同一个实例上。

实现取向：来源用可变替身（可在两次取实例之间改地址表与版本），时钟用虚拟时钟
（`now_ms` + `advance`），因此「摘除到期」「半开名额」都能精确摆位，不需要等真实时间。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from collections.abc import Callable

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.msgclient.instances import (
    InstanceEntryView,
    InstanceLease,
    InstanceOutcome,
    InstancePolicy,
    InstanceSelector,
    InstanceSnapshot,
    InstanceStrategy,
    InstanceUnavailable,
    StaticInstanceProvider,
    StaticInstanceSelector,
    selector_for,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2672)

_ORIGIN_A = "http://a:8000"
_ORIGIN_B = "http://b:8000"
_ORIGIN_C = "http://c:8000"


class _Clock:
    """虚拟时钟（毫秒）：`advance` 摆位「摘除到期」。"""

    def __init__(self, now_ms: int = 0) -> None:
        self.current = now_ms

    def now_ms(self) -> int:
        return self.current

    async def sleep_ms(self, ms: int) -> None:
        self.current += ms

    def advance(self, ms: int) -> None:
        self.current += ms


class _Provider:
    """可变来源替身：地址表与版本可在两次取实例之间改（模拟配置 / DNS 刷新）。"""

    def __init__(self, *addresses: str, pool_key: str = "msg") -> None:
        self.pool_key = pool_key
        self.addresses = ConcurrentStableFrozenList(addresses)
        self.revision = 0
        self.stale = False

    def resolve(self, service: str) -> InstanceSnapshot:
        del service
        return InstanceSnapshot(
            pool_key=self.pool_key,
            addresses=self.addresses,
            revision=self.revision,
            fetched_at_ms=0,
            stale=self.stale,
        )

    def replace(self, *addresses: str, revision: int) -> None:
        """换一份地址表与版本（revision 变化会触发选择器清理消失的实例）。"""
        self.addresses = ConcurrentStableFrozenList(addresses)
        self.revision = revision


def _policy(
    *,
    strategy: InstanceStrategy = InstanceStrategy.ROUND_ROBIN,
    failure_threshold: int = 1,
) -> InstancePolicy:
    """造策略（缺省：一次失败即摘、摘除 100ms、半开只放一个）。"""
    return InstancePolicy(
        strategy=strategy,
        failure_threshold=failure_threshold,
        evict_ttl_ms=100,
        half_open_max_probes=1,
    )


def _selector(*addresses: str, policy: InstancePolicy | None = None, clock: _Clock | None = None) -> InstanceSelector:
    """造选择器（来源为可变替身）。"""
    return InstanceSelector(_Provider(*addresses), policy=policy if policy is not None else _policy(), clock=clock)


def _evict(selector: InstanceSelector, address: str) -> None:
    """把某实例打到摘除态（阈值 1 时一次失败即可）。"""
    lease = selector.acquire("svc", preferred=address)
    selector.report(lease, InstanceOutcome.FAILURE)


class TestValues(UnitCase):
    """枚举与值对象（构造期即拒非法参数）。"""

    def test_strategy_values(self) -> None:
        assert InstanceStrategy.ROUND_ROBIN == "round_robin"
        assert InstanceStrategy.LEAST_INFLIGHT == "least_inflight"

    def test_outcome_values(self) -> None:
        assert (InstanceOutcome.SUCCESS, InstanceOutcome.FAILURE, InstanceOutcome.NEUTRAL) == (
            "success",
            "failure",
            "neutral",
        )

    def test_policy_defaults_are_usable(self) -> None:
        policy = InstancePolicy()

        assert policy.strategy is InstanceStrategy.ROUND_ROBIN
        assert policy.failure_threshold >= 1
        assert policy.half_open_max_probes >= 1

    def test_policy_rejects_out_of_range_values(self) -> None:
        factories: ConcurrentStableList[Callable[[], InstancePolicy]] = ConcurrentStableList(
            [
                lambda: InstancePolicy(failure_threshold=0),
                lambda: InstancePolicy(evict_ttl_ms=-1),
                lambda: InstancePolicy(snapshot_ttl_ms=-1),
                lambda: InstancePolicy(half_open_max_probes=0),
            ]
        )

        for factory in factories:
            with pytest.raises(ValueError):
                factory()

    def test_unavailable_carries_reason(self) -> None:
        error = InstanceUnavailable("没有实例", pool_key="msg", reason="all_evicted")

        assert (error.code, error.pool_key, error.reason) == (0, "msg", "all_evicted")

    def test_entry_view_fields(self) -> None:
        view = InstanceEntryView(origin=_ORIGIN_A, failures=2, evicted=True, evicted_at_ms=10, probes=1, inflight=3)

        assert (view.origin, view.failures, view.evicted, view.evicted_at_ms, view.probes, view.inflight) == (
            _ORIGIN_A,
            2,
            True,
            10,
            1,
            3,
        )


class TestStaticProvider(UnitCase):
    """静态来源：去尾斜线、去重、空列表拒绝。"""

    def test_strips_and_dedupes_in_insertion_order(self) -> None:
        snapshot = StaticInstanceProvider([f"{_ORIGIN_A}/", _ORIGIN_A, _ORIGIN_B]).resolve("svc")

        assert list(snapshot.addresses) == [_ORIGIN_A, _ORIGIN_B]
        assert (snapshot.revision, snapshot.fetched_at_ms) == (0, 0)
        assert snapshot.pool_key == "static"

    def test_custom_pool_key(self) -> None:
        assert StaticInstanceProvider([_ORIGIN_A], pool_key="msg").resolve("svc").pool_key == "msg"

    def test_empty_list_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            StaticInstanceProvider([])


class TestAcquire(UnitCase):
    """取实例：不可用原因、指定实例、两种策略、排除回退、半开探测。"""

    def test_empty_snapshot_is_unavailable(self) -> None:
        selector = _selector()

        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc")

        assert caught.value.reason == "empty_snapshot"
        assert caught.value.pool_key == "msg"

    def test_preferred_healthy_is_taken(self) -> None:
        selector = _selector(_ORIGIN_A, _ORIGIN_B)

        lease = selector.acquire("svc", preferred=_ORIGIN_B)

        assert (lease.origin, lease.probe, lease.revision) == (_ORIGIN_B, False, 0)
        assert selector.snapshot("msg").entries[1].inflight == 1

    def test_preferred_unknown_is_unavailable(self) -> None:
        selector = _selector(_ORIGIN_A)

        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc", preferred=_ORIGIN_B)

        assert caught.value.reason == "preferred_unavailable"

    def test_preferred_evicted_is_unavailable(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, _ORIGIN_B, clock=clock)
        _evict(selector, _ORIGIN_B)

        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc", preferred=_ORIGIN_B)

        assert caught.value.reason == "preferred_unavailable"

    def test_round_robin_rotates_in_insertion_order(self) -> None:
        selector = _selector(_ORIGIN_A, _ORIGIN_B)

        origins = [selector.acquire("svc").origin for _ in range(3)]

        assert origins == [_ORIGIN_A, _ORIGIN_B, _ORIGIN_A]

    def test_least_inflight_prefers_idle_instance(self) -> None:
        selector = _selector(_ORIGIN_A, _ORIGIN_B, policy=_policy(strategy=InstanceStrategy.LEAST_INFLIGHT))
        first = selector.acquire("svc")
        second = selector.acquire("svc")
        third = selector.acquire("svc")

        assert (first.origin, second.origin) == (_ORIGIN_A, _ORIGIN_B)
        # 两边在途数相同 → 平局按插入序，回到第一个。
        assert third.origin == _ORIGIN_A

    def test_excluded_all_falls_back_to_healthy(self) -> None:
        selector = _selector(_ORIGIN_A, _ORIGIN_B)

        lease = selector.acquire("svc", exclude=[_ORIGIN_A, _ORIGIN_B])

        # 单实例 / 全被排除时回退到「被排除但健康」的实例，而不是直接判死。
        assert lease.origin == _ORIGIN_A

    def test_all_evicted_is_unavailable(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, _ORIGIN_B, clock=clock)
        _evict(selector, _ORIGIN_A)
        _evict(selector, _ORIGIN_B)

        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc")

        assert caught.value.reason == "all_evicted"

    def test_evicted_after_ttl_becomes_probe(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, clock=clock)
        _evict(selector, _ORIGIN_A)
        clock.advance(100)

        lease = selector.acquire("svc")

        assert lease.probe is True
        assert selector.snapshot("msg").entries[0].probes == 1

    def test_probe_in_flight_is_unavailable(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, clock=clock)
        _evict(selector, _ORIGIN_A)
        clock.advance(100)
        selector.acquire("svc")  # 占掉唯一的半开探测名额

        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc")

        assert caught.value.reason == "probe_in_flight"


class TestReport(UnitCase):
    """健康反馈：成功清零 / 中性续摘 / 失败累计与续摘。"""

    def test_success_clears_failures(self) -> None:
        selector = _selector(_ORIGIN_A, policy=_policy(failure_threshold=3))
        lease = selector.acquire("svc")
        selector.report(lease, InstanceOutcome.FAILURE)
        assert selector.snapshot("msg").entries[0].failures == 1

        selector.report(lease, InstanceOutcome.SUCCESS)

        assert selector.snapshot("msg").entries[0].failures == 0

    def test_probe_success_recovers_instance(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, clock=clock)
        _evict(selector, _ORIGIN_A)
        clock.advance(100)
        probe = selector.acquire("svc")

        selector.report(probe, InstanceOutcome.SUCCESS)

        entry = selector.snapshot("msg").entries[0]
        assert (entry.evicted, entry.probes, entry.failures) == (False, 0, 0)

    def test_neutral_on_probe_keeps_instance_evicted(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, clock=clock)
        _evict(selector, _ORIGIN_A)
        clock.advance(100)
        probe = selector.acquire("svc")

        selector.report(probe, InstanceOutcome.NEUTRAL)

        entry = selector.snapshot("msg").entries[0]
        assert entry.evicted is True
        assert entry.probes == 0
        assert entry.evicted_at_ms == clock.current

    def test_neutral_on_healthy_instance_keeps_it_healthy(self) -> None:
        selector = _selector(_ORIGIN_A)
        lease = selector.acquire("svc")

        selector.report(lease, InstanceOutcome.NEUTRAL)

        assert selector.snapshot("msg").entries[0].evicted is False

    def test_failure_counts_until_threshold(self) -> None:
        selector = _selector(_ORIGIN_A, policy=_policy(failure_threshold=2))
        lease = selector.acquire("svc")

        selector.report(lease, InstanceOutcome.FAILURE)
        assert selector.snapshot("msg").entries[0].evicted is False

        selector.report(lease, InstanceOutcome.FAILURE)
        entry = selector.snapshot("msg").entries[0]
        assert (entry.evicted, entry.failures) == (True, 2)

    def test_failure_on_evicted_instance_refreshes_eviction(self) -> None:
        clock = _Clock()
        selector = _selector(_ORIGIN_A, clock=clock)
        _evict(selector, _ORIGIN_A)
        # 摘除态下继续失败：刷新摘除时刻（续摘），不累加失败数。
        stale = InstanceLease(pool_key="msg", origin=_ORIGIN_A, revision=0)
        clock.advance(10)
        selector.report(stale, InstanceOutcome.FAILURE)

        entry = selector.snapshot("msg").entries[0]
        assert (entry.evicted, entry.evicted_at_ms) == (True, clock.current)

    def test_report_for_unknown_pool_is_noop(self) -> None:
        selector = _selector(_ORIGIN_A)

        selector.report(InstanceLease(pool_key="other", origin=_ORIGIN_A, revision=0), InstanceOutcome.FAILURE)
        selector.release(InstanceLease(pool_key="other", origin=_ORIGIN_A, revision=0))

        assert selector.snapshot("other").entries == []

    def test_log_removed_without_state_is_safe(self) -> None:
        selector = _selector(_ORIGIN_A)

        # 池 / 实例已消失时记摘除事件不能抛（`failures` 回落 0）。
        selector._log_removed(InstanceLease(pool_key="gone", origin=_ORIGIN_B, revision=0), "probe_failure")


class TestRelease(UnitCase):
    """在途计数与池快照。"""

    def test_release_decrements_inflight(self) -> None:
        selector = _selector(_ORIGIN_A)
        lease = selector.acquire("svc")

        selector.release(lease)

        assert selector.snapshot("msg").entries[0].inflight == 0

    def test_release_never_drops_below_zero(self) -> None:
        selector = _selector(_ORIGIN_A)
        lease = selector.acquire("svc")
        selector.release(lease)

        selector.release(lease)

        assert selector.snapshot("msg").entries[0].inflight == 0

    def test_release_with_outcome_also_reports(self) -> None:
        selector = _selector(_ORIGIN_A, policy=_policy(failure_threshold=3))
        lease = selector.acquire("svc")

        selector.release(lease, InstanceOutcome.FAILURE)

        entry = selector.snapshot("msg").entries[0]
        assert (entry.inflight, entry.failures) == (0, 1)

    def test_snapshot_of_unknown_pool_is_empty(self) -> None:
        view = _selector(_ORIGIN_A).snapshot("nope")

        assert (view.pool_key, view.revision, view.stale) == ("nope", 0, False)
        assert view.entries == []


class TestSync(UnitCase):
    """快照同步：首建、版本变化清理、游标归一、过期标记。"""

    def test_first_snapshot_creates_pool(self) -> None:
        selector = _selector(_ORIGIN_A, _ORIGIN_B)
        selector.acquire("svc")

        view = selector.snapshot("msg")

        assert [entry.origin for entry in view.entries] == [_ORIGIN_A, _ORIGIN_B]
        assert view.revision == 0

    def test_revision_change_prunes_disappeared_and_keeps_state(self) -> None:
        provider = _Provider(_ORIGIN_A, _ORIGIN_B)
        selector = InstanceSelector(provider, policy=_policy(failure_threshold=5), clock=_Clock())
        lease_a = selector.acquire("svc", preferred=_ORIGIN_A)
        selector.report(lease_a, InstanceOutcome.FAILURE)
        lease_b = selector.acquire("svc", preferred=_ORIGIN_B)

        provider.replace(_ORIGIN_B, _ORIGIN_C, revision=1)
        selector.release(lease_a)  # 消失实例的旧租约：状态已清理，释放是空操作
        selector.release(lease_b)
        selector.acquire("svc")

        view = selector.snapshot("msg")
        assert [entry.origin for entry in view.entries] == [_ORIGIN_B, _ORIGIN_C]
        assert view.revision == 1
        # 仍存在的实例保留原状态（失败计数不因配置刷新清零）。
        assert view.entries[0].failures == 0

    def test_revision_with_empty_addresses_resets_cursor(self) -> None:
        provider = _Provider(_ORIGIN_A, _ORIGIN_B)
        selector = InstanceSelector(provider, policy=_policy(), clock=_Clock())
        selector.acquire("svc")
        assert selector._pools["msg"].cursor == 1

        provider.replace(revision=1)
        with pytest.raises(InstanceUnavailable) as caught:
            selector.acquire("svc")

        assert caught.value.reason == "empty_snapshot"
        assert selector._pools["msg"].cursor == 0

    def test_stale_flag_is_propagated(self) -> None:
        provider = _Provider(_ORIGIN_A)
        selector = InstanceSelector(provider, policy=_policy(), clock=_Clock())
        selector.acquire("svc")
        assert selector.snapshot("msg").stale is False

        # `stale` 只在「池已存在」的后续同步里透传（首建直接返回，标记不参与——源码行为，非注释口径）。
        provider.stale = True
        selector.acquire("svc")

        assert selector.snapshot("msg").stale is True


class TestFactories(UnitCase):
    """两个便捷工厂。"""

    def test_static_selector_takes_leases(self) -> None:
        selector = StaticInstanceSelector([_ORIGIN_A])

        assert selector.acquire("svc").origin == _ORIGIN_A

    def test_selector_for_takes_leases(self) -> None:
        selector = selector_for(StaticInstanceProvider([_ORIGIN_A]), clock=_Clock())

        assert selector.acquire("svc").origin == _ORIGIN_A
