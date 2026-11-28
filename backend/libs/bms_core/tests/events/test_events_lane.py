"""键级串行执行器（Kiwi 2659）：道号、同键串行、异常回传、动态建道与空闲回收。

为什么这层要测：这是「同一聚合按拉取顺序处理」的唯一保证，broker 不提供 FIFO：
① 同键落到不同道 → 同聚合两条事件并发处理，后写的覆盖先写的（审计链 hash 直接断）；
② 任务异常把 worker 打死 → 该道从此不再消费，消息堆在队列里无人处理（静默停摆）；
③ 关闭时直接取消而不排水 → 在途任务被腰斩，副作用半途而废；
④ 动态道不回收 / 无上限 → 活跃链键一多就长出一堆常驻协程（内存与调度开销失控）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import EventConsumeError
from bms_core.events import lane as lane_module
from bms_core.events.lane import KeyedLaneExecutor, lane_index
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2659)


async def _job(order: ConcurrentStableList[str], name: str) -> str:
    """记录开始 / 结束并返回名字。"""
    order.add(f"{name}-start")
    order.add(f"{name}-end")
    return name


def _keys_on_different_lanes(lanes: int) -> tuple[str, str]:
    """取两个落在不同道上的键（避免哈希碰撞让并发断言失真）。"""
    first = "key-0"
    for index in range(1, 200):
        candidate = f"key-{index}"
        if lane_index(candidate, lanes) != lane_index(first, lanes):
            return first, candidate
    raise AssertionError("找不到不同道的键")


class _Clock:
    """可控时钟（周期回收按注入时刻判定）。"""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


class TestLaneIndex(UnitCase):
    """道号派生：稳定、有界、非法道数即拒。"""

    def test_is_stable(self) -> None:
        assert lane_index("tenant-1", 8) == lane_index("tenant-1", 8)

    def test_within_range(self) -> None:
        for index in range(50):
            assert 0 <= lane_index(f"k{index}", 4) < 4

    def test_same_lane_across_lane_counts_is_not_assumed(self) -> None:
        assert lane_index("k", 1) == 0

    def test_invalid_lanes(self) -> None:
        with pytest.raises(EventConsumeError) as caught:
            lane_index("k", 0)

        assert "道数非法" in str(caught.value)


class TestFixedLanes(UnitCase):
    """固定道：同键串行、跨键并发、异常回传、排水关闭。"""

    async def test_submit_returns_value(self) -> None:
        executor = KeyedLaneExecutor(1)
        try:
            assert await executor.submit("k", lambda: _job(ConcurrentStableList(), "a")) == "a"
        finally:
            await executor.aclose()

    async def test_same_key_runs_serially(self) -> None:
        order: ConcurrentStableList[str] = ConcurrentStableList()
        executor = KeyedLaneExecutor(1)
        try:
            await asyncio.gather(
                executor.submit("k", lambda: _job(order, "a")),
                executor.submit("k", lambda: _job(order, "b")),
            )
        finally:
            await executor.aclose()

        assert order.to_list() == ["a-start", "a-end", "b-start", "b-end"]

    async def test_different_keys_run_concurrently(self) -> None:
        order: ConcurrentStableList[str] = ConcurrentStableList()
        a_started = asyncio.Event()
        b_started = asyncio.Event()
        executor = KeyedLaneExecutor(2)
        first, second = _keys_on_different_lanes(2)

        async def _wait_both(name: str, mine: asyncio.Event, other: asyncio.Event) -> str:
            order.add(f"{name}-start")
            mine.set()
            await asyncio.wait_for(other.wait(), timeout=1)
            order.add(f"{name}-end")
            return name

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    executor.submit(first, lambda: _wait_both("a", a_started, b_started)),
                    executor.submit(second, lambda: _wait_both("b", b_started, a_started)),
                ),
                timeout=2,
            )
        finally:
            await executor.aclose()

        assert sorted(order.to_list()[:2]) == ["a-start", "b-start"]

    async def test_exception_is_returned_to_submitter(self) -> None:
        executor = KeyedLaneExecutor(1)
        try:

            async def _boom() -> str:
                raise ValueError("任务失败")

            with pytest.raises(ValueError) as caught:
                await executor.submit("k", _boom)

            assert "任务失败" in str(caught.value)
            assert await executor.submit("k", lambda: _job(ConcurrentStableList(), "after")) == "after"
        finally:
            await executor.aclose()

    async def test_join_waits_for_all(self) -> None:
        order: ConcurrentStableList[str] = ConcurrentStableList()
        executor = KeyedLaneExecutor(2)
        try:
            await asyncio.gather(
                executor.submit("k1", lambda: _job(order, "a")),
                executor.submit("k2", lambda: _job(order, "b")),
            )
            await executor.join()
        finally:
            await executor.aclose()

        assert len(order) == 4

    async def test_aclose_drains_before_cancel(self) -> None:
        order: ConcurrentStableList[str] = ConcurrentStableList()
        started = asyncio.Event()
        release = asyncio.Event()
        executor = KeyedLaneExecutor(1)

        async def _blocking_job() -> str:
            order.add("a-start")
            started.set()
            await release.wait()
            order.add("a-end")
            return "a"

        async def _release_when_started() -> None:
            await started.wait()
            release.set()

        task = asyncio.create_task(executor.submit("k", _blocking_job))
        await asyncio.wait_for(started.wait(), timeout=1)
        releaser = asyncio.create_task(_release_when_started())

        await asyncio.wait_for(executor.aclose(), timeout=1)
        await asyncio.wait_for(releaser, timeout=1)

        assert await asyncio.wait_for(task, timeout=1) == "a"
        assert order.to_list() == ["a-start", "a-end"]

    async def test_aclose_is_idempotent(self) -> None:
        executor = KeyedLaneExecutor(1)

        await executor.aclose()
        await executor.aclose()

        assert executor._closed is True

    async def test_submit_after_close_is_rejected(self) -> None:
        executor = KeyedLaneExecutor(1)
        await executor.aclose()

        with pytest.raises(EventConsumeError) as caught:
            await executor.submit("k", lambda: _job(ConcurrentStableList(), "a"))

        assert "已关闭" in str(caught.value)


class TestConstructorValidation(UnitCase):
    """构造参数校验。"""

    def test_lanes_must_be_positive(self) -> None:
        with pytest.raises(EventConsumeError):
            KeyedLaneExecutor(0)

    def test_limit_must_be_positive(self) -> None:
        with pytest.raises(EventConsumeError):
            KeyedLaneExecutor(1, limit=0)

    def test_idle_seconds_must_be_positive(self) -> None:
        with pytest.raises(EventConsumeError):
            KeyedLaneExecutor(1, idle_seconds=0)


class TestDynamicLanes(UnitCase):
    """动态道：按链键建道、上限合并、空闲回收、键映射保留。"""

    async def test_lane_per_key(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            await executor.submit("a", lambda: _job(order, "a"))
            await executor.submit("b", lambda: _job(order, "b"))

            assert executor.lanes == 2
            assert executor._key_lane.to_list() == [("a", "a"), ("b", "b")]
        finally:
            await executor.aclose()

    async def test_limit_merges_new_keys(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, limit=2)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            for key in ("a", "b", "c"):
                await executor.submit(key, lambda key=key: _job(order, key))

            assert executor.lanes <= 2
            assert len(executor._key_lane) == 3
            assert executor._key_lane.get("c") in ("a", "b")
        finally:
            await executor.aclose()

    async def test_reap_idle_is_noop_for_fixed_lanes(self) -> None:
        executor = KeyedLaneExecutor(1)
        try:
            assert await executor.reap_idle(now=10_000.0) == 0
        finally:
            await executor.aclose()

    async def test_reap_idle_removes_expired_lane(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, idle_seconds=10.0)
        try:
            await executor.submit("a", lambda: _job(ConcurrentStableList(), "a"))
            executor._dynamic_active.set("a", 0.0)

            assert await executor.reap_idle(now=100.0) == 1
            assert "a" not in executor._dynamic_queues
            assert executor._key_lane.get("a") == "a"
        finally:
            await executor.aclose()

    async def test_reap_idle_skips_busy_lane(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, idle_seconds=10.0)
        try:
            await executor.submit("a", lambda: _job(ConcurrentStableList(), "a"))
            executor._dynamic_active.set("a", 0.0)
            executor._dynamic_busy.set("a", True)

            assert await executor.reap_idle(now=100.0) == 0
            assert "a" in executor._dynamic_queues
        finally:
            await executor.aclose()

    async def test_reap_idle_skips_non_empty_queue(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, idle_seconds=10.0)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            await executor.submit("a", lambda: _job(order, "first"))
            queue = executor._dynamic_queues.get("a")
            assert queue is not None
            loop = asyncio.get_running_loop()
            future: asyncio.Future[object] = loop.create_future()
            queue.put_nowait((future, lambda: _job(order, "pending")))
            executor._dynamic_active.set("a", 0.0)

            assert await executor.reap_idle(now=100.0) == 0
        finally:
            await executor.aclose()

    async def test_periodic_reap_runs_after_half_idle_window(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock = _Clock()
        monkeypatch.setattr(lane_module, "time", SimpleNamespace(monotonic=clock.monotonic))
        executor = KeyedLaneExecutor(1, dynamic=True, idle_seconds=10.0)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            await executor.submit("a", lambda: _job(order, "a"))
            clock.now = 100.0
            await executor.submit("b", lambda: _job(order, "b"))

            assert executor._last_reap == 100.0
            assert "a" not in executor._dynamic_queues
        finally:
            await executor.aclose()

    async def test_lane_property_tracks_active_lanes(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True)
        try:
            assert executor.lanes == 0
            await executor.submit("a", lambda: _job(ConcurrentStableList(), "a"))
            assert executor.lanes == 1
        finally:
            await executor.aclose()

    async def test_closed_dynamic_executor_rejects_submit(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True)
        await executor.aclose()

        with pytest.raises(EventConsumeError):
            await executor.submit("a", lambda: _job(ConcurrentStableList(), "a"))

    async def test_dynamic_join_and_close(self) -> None:
        order: ConcurrentStableList[str] = ConcurrentStableList()
        executor = KeyedLaneExecutor(1, dynamic=True)
        await asyncio.gather(
            executor.submit("a", lambda: _job(order, "a")),
            executor.submit("b", lambda: _job(order, "b")),
        )
        await executor.join()
        await executor.aclose()

        assert len(order) == 4
        assert executor._dynamic_queues.to_list() == []

    async def test_fixed_executor_exposes_lane_count(self) -> None:
        executor = KeyedLaneExecutor(3)
        try:
            assert executor.lanes == 3
            assert len(executor._queues) == 3
            assert executor._workers.to_list() == []
        finally:
            await executor.aclose()


class TestDynamicEdgeCases(UnitCase):
    """动态道边界：映射复用（道被回收后重建）、缺队列时回收。"""

    async def test_reuses_mapping_after_reap(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, limit=1, idle_seconds=10.0)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            await executor.submit("a", lambda: _job(order, "a"))
            executor._dynamic_active.set("a", 0.0)
            assert await executor.reap_idle(now=100.0) == 1
            await executor.submit("b", lambda: _job(order, "b"))
            executor._dynamic_active.set("b", 0.0)

            await executor.submit("a", lambda: _job(order, "a2"))

            assert executor._key_lane.get("a") == "b"
            assert executor.lanes == 1
        finally:
            await executor.aclose()

    async def test_reap_skips_missing_queue(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True, idle_seconds=10.0)
        try:
            executor._dynamic_active.set("ghost", 0.0)

            assert await executor.reap_idle(now=100.0) == 1
            assert "ghost" not in executor._dynamic_queues
            assert "ghost" not in executor._dynamic_active
        finally:
            await executor.aclose()

    async def test_same_key_reuses_existing_lane(self) -> None:
        executor = KeyedLaneExecutor(1, dynamic=True)
        try:
            order: ConcurrentStableList[str] = ConcurrentStableList()
            await executor.submit("a", lambda: _job(order, "a"))
            await executor.submit("a", lambda: _job(order, "a2"))

            assert executor.lanes == 1
            assert executor._key_lane.get("a") == "a"
        finally:
            await executor.aclose()
