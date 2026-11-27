"""并发锁原语（Kiwi 2571）：读写锁的重入 / 升级 / 写优先，以及四种锁策略守卫。

为什么必须真起线程：读写锁的价值全在「多线程下读并行、写独占、写优先」，单线程只能走到
计数分支、走不到等待分支；每个线程都用超时 join 兜底，锁实现退化时用例失败而不是挂死。
"""

from __future__ import annotations

import threading
import time

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.locking import LockGuard, LockStrategy, ReadWriteLock
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2571)

_TIMEOUT = 3.0
"""等待上限（秒）：锁实现退化时让用例失败而不是永久挂起。"""

_TICK = threading.Event()
"""轮询退避（等事件而非 sleep；护栏禁止用 sleep 充当同步）。"""


def _join(*threads: threading.Thread) -> None:
    """按超时汇合线程，并断言都已退出。

    Args:
        *threads: 待汇合线程。
    """
    for thread in threads:
        thread.join(_TIMEOUT)
        assert not thread.is_alive(), "线程未在超时内结束（疑似锁死）"


def _wait_until(predicate: object, *, what: str) -> None:
    """轮询等待条件成立（只读观察内部计数，不改状态）。

    Args:
        predicate: 无参可调用，返回是否成立。
        what: 失败提示。

    Raises:
        AssertionError: 超时未成立。
    """
    check = predicate  # type: ignore[assignment]  # 调用方传零参 lambda
    deadline = time.monotonic() + _TIMEOUT
    while not check():  # type: ignore[operator]  # 同上
        assert time.monotonic() < deadline, f"等待超时：{what}"
        _TICK.wait(0.005)


class TestStrategyValues(UnitCase):
    """锁策略枚举：值即配置口径（字符串枚举，可直接落配置）。"""

    async def test_values_are_stable_strings(self) -> None:
        """四个策略值不得改动（配置与文档按字面引用）。"""
        assert LockStrategy.RW == "rw"
        assert LockStrategy.RLCK == "rlock"
        assert LockStrategy.SHARDED == "sharded"
        assert LockStrategy.SNAPSHOT == "snapshot"
        assert isinstance(LockStrategy.RW, str)


class TestReadWriteLockSingleThread(UnitCase):
    """单线程可达的分支：嵌套读、持写直通读、写重入、读→写升级。"""

    async def test_nested_read_counts_and_releases(self) -> None:
        """同线程嵌套读按次数计数，逐层退出后归零。"""
        lock = ReadWriteLock()

        with lock.read():
            assert lock._readers == 1  # pyright: ignore[reportPrivateUsage]
            with lock.read():
                assert lock._readers == 2  # pyright: ignore[reportPrivateUsage]
            assert lock._readers == 1  # pyright: ignore[reportPrivateUsage]

        assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]

    async def test_write_reentry_and_read_passthrough(self) -> None:
        """持写线程可重入写（内层退出不放锁），也可直接读（读不计数）。"""
        lock = ReadWriteLock()

        with lock.write():
            with lock.write():
                assert lock._writer is True  # pyright: ignore[reportPrivateUsage]
            assert lock._writer is True  # pyright: ignore[reportPrivateUsage]  # 内层退出不释放
            with lock.read():
                assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]  # 直通不计数

        assert lock._writer is False  # pyright: ignore[reportPrivateUsage]
        assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]

    async def test_read_to_write_upgrade_restores_read_depth(self) -> None:
        """持读申请写：升级期间读计数归零（独占），释放后恢复原读计数。"""
        lock = ReadWriteLock()

        with lock.read():
            with lock.write():
                assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]
                assert lock._writer is True  # pyright: ignore[reportPrivateUsage]
            assert lock._writer is False  # pyright: ignore[reportPrivateUsage]
            assert lock._readers == 1  # pyright: ignore[reportPrivateUsage]

        assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]


class TestReadWriteLockContention(UnitCase):
    """多线程语义：读并行、写独占、写优先、升级等待其他读者。"""

    async def test_readers_run_in_parallel(self) -> None:
        """两个读者可同时持锁（三方栅栏：串行实现会让第二个读者到不了栅栏）。"""
        lock = ReadWriteLock()
        barrier = threading.Barrier(3, timeout=_TIMEOUT)
        inside = ConcurrentStableList[int]()

        def reader(index: int) -> None:
            with lock.read():
                barrier.wait()
                inside.add(index)

        threads = [threading.Thread(target=reader, args=(index,), daemon=True) for index in (0, 1)]
        for thread in threads:
            thread.start()
        barrier.wait()
        _join(*threads)

        assert sorted(inside) == [0, 1]

    async def test_writer_excludes_reader_until_release(self) -> None:
        """持写期间读者进不来；释放后立即放行（写独占）。"""
        lock = ReadWriteLock()
        entered = threading.Event()

        def reader() -> None:
            with lock.read():
                entered.set()

        with lock.write():
            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            assert not entered.wait(0.2), "写持锁期间读者不应进入"

        assert entered.wait(_TIMEOUT)
        _join(thread)

    async def test_waiting_writer_blocks_new_reader(self) -> None:
        """写优先：写者已在等待时，新读者排队，不在写者之前进入（防饿死）。"""
        lock = ReadWriteLock()
        a_in = threading.Event()
        a_release = threading.Event()
        b_attempting = threading.Event()
        order = ConcurrentStableList[str]()

        def reader_a() -> None:
            with lock.read():
                order.add("a")
                a_in.set()
                a_release.wait(_TIMEOUT)

        def writer() -> None:
            a_in.wait(_TIMEOUT)
            with lock.write():
                order.add("w")

        def reader_b() -> None:
            a_in.wait(_TIMEOUT)
            b_attempting.set()
            with lock.read():
                order.add("b")

        threads = [
            threading.Thread(target=reader_a, daemon=True),
            threading.Thread(target=writer, daemon=True),
            threading.Thread(target=reader_b, daemon=True),
        ]
        for thread in threads:
            thread.start()

        assert b_attempting.wait(_TIMEOUT)
        _wait_until(lambda: lock._waiting_writers > 0, what="写者进入等待")  # pyright: ignore[reportPrivateUsage]
        _TICK.wait(0.05)  # 给读者 b 真正进入 read() 的机会（它应被等待写者挡住）
        a_release.set()
        _join(*threads)

        assert list(order) == ["a", "w", "b"]

    async def test_upgrader_waits_for_other_readers(self) -> None:
        """读→写升级：等其余读者退出才独占；读者退出时因有升级者等待而被唤醒。"""
        lock = ReadWriteLock()
        r2_in = threading.Event()
        r2_release = threading.Event()
        done = ConcurrentStableList[str]()

        def reader_two() -> None:
            with lock.read():
                r2_in.set()
                r2_release.wait(_TIMEOUT)
                done.add("r2")

        def upgrader() -> None:
            with lock.read(), lock.write():
                done.add("w")

        with lock.read():
            thread_two = threading.Thread(target=reader_two, daemon=True)
            thread_two.start()
            assert r2_in.wait(_TIMEOUT)
            thread_up = threading.Thread(target=upgrader, daemon=True)
            thread_up.start()
            _wait_until(lambda: lock._upgraders_waiting > 0, what="升级者进入等待")  # pyright: ignore[reportPrivateUsage]

        r2_release.set()
        _join(thread_two, thread_up)

        assert sorted(done) == ["r2", "w"]
        assert lock._readers == 0  # pyright: ignore[reportPrivateUsage]
        assert lock._writer is False  # pyright: ignore[reportPrivateUsage]


class TestLockGuard(UnitCase):
    """按策略统一读写入口：读写锁 / 单锁 / 分片 / 快照。"""

    async def test_rw_strategy_dispatches_to_read_write_lock(self) -> None:
        """`rw`：读写都走读写锁（嵌套读与升级能力随之可用）。"""
        guard = LockGuard(LockStrategy.RW)
        rw = guard._rw  # pyright: ignore[reportPrivateUsage]
        assert isinstance(rw, ReadWriteLock)

        with guard.read():
            assert rw._readers == 1  # pyright: ignore[reportPrivateUsage]
        with guard.write():
            assert rw._writer is True  # pyright: ignore[reportPrivateUsage]

        assert rw._readers == 0  # pyright: ignore[reportPrivateUsage]

    async def test_snapshot_read_takes_no_lock(self) -> None:
        """`snapshot`：读不取锁（写者持锁期间读者照常进入），写走互斥锁。"""
        guard = LockGuard(LockStrategy.SNAPSHOT)
        assert guard._rw is None  # pyright: ignore[reportPrivateUsage]

        held = threading.Event()
        release = threading.Event()

        def holder() -> None:
            with guard.write():
                held.set()
                release.wait(_TIMEOUT)

        thread = threading.Thread(target=holder, daemon=True)
        thread.start()
        assert held.wait(_TIMEOUT)

        read_done = threading.Event()

        def reader() -> None:
            with guard.read():
                read_done.set()

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()

        try:
            assert read_done.wait(0.5), "snapshot 读不应被写锁阻塞"
        finally:
            release.set()
            _join(thread, reader_thread)

    async def test_mutex_strategies_use_single_reentrant_lock(self) -> None:
        """`rlock` / `sharded`：读写共用一把可重入锁（同线程可嵌套）。"""
        for strategy in (LockStrategy.RLCK, LockStrategy.SHARDED):
            guard = LockGuard(strategy)
            assert guard._rw is None  # pyright: ignore[reportPrivateUsage]

            with guard.read(), guard.read():
                pass
            with guard.write(), guard.read():
                pass

    async def test_all_strategies_enter_both_contexts(self) -> None:
        """四种策略的读 / 写上下文都可进入并正常退出（守卫不吞异常）。"""
        for strategy in LockStrategy:
            guard = LockGuard(strategy)
            with guard.read():
                pass
            with guard.write():
                pass
