"""任务调度器取锁抢派与超时回收（Kiwi 2884）。

为什么钉住：beat 是整个定时调度的唯一派发口，五处口径错了都会在双实例部署时暴露——
① **先取锁**：取不到就整轮跳过（否则两个 beat 各派一遍）；
② **条件 UPDATE 抢占**：`rowcount = 1` 才算抢到，抢不到不落记录（双 beat 不重复的唯一保障）；
③ **先落 running 记录再入队**：反序会让执行完的消息找不到记录；
④ **单租户失败不拖垮其他租户**：一个库连不上不能让其他租户停摆；
⑤ **锁必须释放**：tick 内不续租，靠 `finally` 释放，漏了整轮调度永久停摆。

测试口径：`tick` 的产品语义是「扫描本库全部到期任务」，共享测试库里还有初始化种子任务，
因此**派发结果不能按固定条数断言**——精确的派发路径用 `_claim_one` 指定本条任务验证，
`tick` 侧只断言「取锁 / 汇总 / 单租户隔离 / 锁释放」这些与库内容无关的性质。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import TaskSchedulerSettings
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.registry import EngineRegistry
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.limits import JobLimits
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobTypeSpec
from bms_core.lock.memory import MemoryDistributedLock
from bms_core.models.job import JOB_STATUS_QUEUED, SysJob
from bms_core.models.platform.task import TASK_STATUS_DISABLED, TASK_STATUS_ENABLED, SysTask, SysTaskLog
from bms_core.tasks.scheduler import (
    BEAT_LOCK_RESOURCE,
    TASK_RUN_JOB_TYPE,
    TaskScheduler,
    TenantDbRef,
    _utc_now_naive,
)
from bms_core.tasks.store import TaskClaim
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.metrics import RecordingMetrics

# pyright: reportPrivateUsage=false
# 说明：`_claim_one` / `_tick_tenant` / `_utc_now_naive` 是调度器内部的单条派发与单租户一轮实现，
# 整轮 tick 会扫全库、无法断言精确条数，直接驱动私有入口才能钉住派发语义。

pytestmark = pytest.mark.kiwi_id(2884)

_MOMENT = datetime(2026, 1, 1, 3, 0)
"""调度器固定时钟（naive UTC）。"""

_DUE = datetime(2026, 1, 1, 0, 0)
"""本文件任务的到期时间（早于固定时钟，抢占条件成立）。

注意：这些任务**留在用例会话的未提交事务里**，`tick` / `_tick_tenant` 用例在另一条连接上扫描，
因此看不到它们——派发路径可以按精确条数断言，不受同批其他用例或种子任务影响。
"""

_FUTURE_DUE = datetime(2100, 1, 1, 0, 0)
"""未来到期时间（验证「条件抢占未命中」分支）。"""

_DB_CODE = "t59sched"
"""本文件使用的租户库编码（相对键 `tenant_t59sched`）。"""

_NO_METRICS = object()
"""「未指定指标器」哨兵（与显式传 None 区分：后者表示不装配指标）。"""


class _TaskRunHandler(BaseJobHandler):
    """任务执行作业处理器（只用于让 `sys.task.run` 有代码侧登记）。"""

    auto_register = False
    job_type = TASK_RUN_JOB_TYPE

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体（本文件只验证派发，不真正执行）。

        Args:
            ctx: 执行上下文。

        Returns:
            JobResult: 成功结果。
        """
        del ctx
        return JobResult.success()


class _SchedulerCase(DbCase):
    """公共前置：真库会话 + 按库键路由的引擎入口 + 真作业提交器。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """准备引擎路由、作业提交器与调度参数。"""
        await super().setup_layer()
        self.db_key = build_tenant_db_key(_DB_CODE)
        self.router = ExistingEngineRouter(self.db.bind, keys=[self.db_key])
        self.moment = _MOMENT
        self.metrics = RecordingMetrics()
        self.lock = MemoryDistributedLock()
        self.registry = JobHandlerRegistry()
        self.registry.register(TASK_RUN_JOB_TYPE, _TaskRunHandler())

    def build_scheduler(
        self,
        *,
        tenant_keys: Any = None,
        runner: JobRunner | None = None,
        lock: MemoryDistributedLock | None = None,
        metrics: Any = _NO_METRICS,
        poll_interval_seconds: float = 30.0,
        clock: Any = None,
    ) -> TaskScheduler:
        """构造调度器（缺省指向本文件的租户库与固定时钟）。

        Args:
            tenant_keys: 租户库键提供者（None 返回单个本文件租户库）。
            runner: 作业提交器（None 用真提交器）。
            lock: 分布式锁（None 用进程内锁）。
            metrics: 指标记录器。
            poll_interval_seconds: 轮询间隔。
            clock: 时钟（None 用固定时刻）。

        Returns:
            TaskScheduler: 调度器实例。
        """
        ref = TenantDbRef(db_key=self.db_key)

        async def _refs() -> ConcurrentStableList[TenantDbRef]:
            return ConcurrentStableList([ref])

        settings = TaskSchedulerSettings(
            poll_interval_seconds=poll_interval_seconds,
            run_timeout_seconds=1_000_000_000,
        )
        return TaskScheduler(
            settings=settings,
            registry=cast("EngineRegistry", self.router),
            runner=runner if runner is not None else self.build_runner(),
            lock=lock if lock is not None else self.lock,
            tenant_keys=_refs if tenant_keys is None else tenant_keys,
            metrics=self.metrics if metrics is _NO_METRICS else metrics,
            clock=clock if clock is not None else (lambda: self.moment),
        )

    def build_runner(self, *, declare: bool = True) -> JobRunner:
        """构造真作业提交器（`declare=False` 时不声明类型，用于提交失败分支）。

        Args:
            declare: 是否声明 `sys.task.run` 类型。

        Returns:
            JobRunner: 提交器实例。
        """
        specs: ConcurrentStableDict[str, JobTypeSpec] = ConcurrentStableDict()
        if declare:
            specs.set(
                TASK_RUN_JOB_TYPE,
                JobTypeSpec(job_type=TASK_RUN_JOB_TYPE, service_key="platform", domain_key="task"),
            )
        return JobRunner(registry=self.registry, specs=specs, limits=JobLimits(), clock=lambda: self.moment)

    async def make_task(self, *, code: str = "beat", cron: str = "0 3 * * *") -> SysTask:
        """造一条到期任务（只留在本会话事务内，供 `_claim_one` 精确指定处理）。

        Args:
            code: 编码后缀。
            cron: 调度表达式。

        Returns:
            SysTask: 已 flush 的记录（未提交）。
        """
        record = SysTask(
            code=self.ns.code(code),
            name=self.ns.code(f"{code}-name"),
            handler="bms_core.tasks.builtin:run_cleanup_orphan_parts",
            cron=cron,
            next_run_at=_DUE,
            enabled=True,
            status=TASK_STATUS_ENABLED,
        )
        self.db.add(record)
        await self.db.flush()
        return record

    def claim_of(self, record: SysTask) -> TaskClaim:
        """把任务行转成抢占候选。

        Args:
            record: 任务记录。

        Returns:
            TaskClaim: 候选。
        """
        return TaskClaim(
            task_id=int(record.id),
            code=record.code,
            handler=record.handler,
            cron=record.cron or "",
            args_json=record.args,
        )


class TestTickGuard(_SchedulerCase):
    """取锁与空租户：跳过与正常返回。"""

    async def test_lock_busy_skips_round(self) -> None:
        """锁被占用时整轮跳过（`lock_held=False`、不扫任何租户）。"""
        scheduler = self.build_scheduler()
        token = await self.lock.acquire(scheduler.lock_key, ttl=60)

        report = await scheduler.tick()

        assert report.lock_held is False
        assert not report.tenants
        assert token is not None
        await self.lock.release(scheduler.lock_key, token)

    async def test_lock_is_released_after_round(self) -> None:
        """一轮结束后锁已释放（可被下一轮取到）。"""

        async def _empty() -> ConcurrentStableList[TenantDbRef]:
            return ConcurrentStableList()

        scheduler = self.build_scheduler(tenant_keys=_empty)
        report = await scheduler.tick()
        token = await self.lock.acquire(scheduler.lock_key, ttl=60)

        assert report.lock_held is True
        assert token is not None
        await self.lock.release(scheduler.lock_key, token)

    async def test_lock_key_is_beat_resource(self) -> None:
        """锁 key 经统一构造器派生（`bms:global:lock:beat`）。"""
        scheduler = self.build_scheduler()

        assert BEAT_LOCK_RESOURCE == "beat"
        assert scheduler.lock_key == "bms:global:lock:beat"

    async def test_aclose_is_noop(self) -> None:
        """释放资源是空操作（本类不持有长连接）。"""
        assert await self.build_scheduler().aclose() is None


class TestClaimOne(_SchedulerCase):
    """单条派发：抢占 → 落 running 记录 → 提交作业。"""

    async def test_submits_job_for_due_task(self) -> None:
        """抢到候选后落执行记录并提交 `sys.task.run` 作业。"""
        record = await self.make_task()
        scheduler = self.build_scheduler()

        outcome = await scheduler._claim_one(self.db, TenantDbRef(db_key=self.db_key), self.claim_of(record), _MOMENT)

        await self.db.refresh(record)
        assert outcome == "submitted"
        assert record.last_run_at == _MOMENT
        logs = (await self.db.execute(select(SysTaskLog).where(SysTaskLog.task_id == int(record.id)))).scalars().all()
        assert [log.status for log in logs] == ["running"]
        jobs = (
            (
                await self.db.execute(
                    select(SysJob).where(
                        SysJob.job_type == TASK_RUN_JOB_TYPE,
                        SysJob.idempotency_key.like(f"task:{int(record.id)}:%"),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(jobs) == 1
        assert jobs[0].status == JOB_STATUS_QUEUED

    async def test_invalid_cron_disables_task(self) -> None:
        """cron 无法计算时自动停用（不每轮重试、不派发）。"""
        record = await self.make_task(code="bad-cron", cron="0 0 30 2 *")
        scheduler = self.build_scheduler()

        outcome = await scheduler._claim_one(self.db, TenantDbRef(db_key=self.db_key), self.claim_of(record), _MOMENT)

        await self.db.refresh(record)
        assert outcome == "skipped"
        assert record.status == TASK_STATUS_DISABLED
        assert record.next_run_at is None

    async def test_submit_failure_keeps_run_record_running(self) -> None:
        """作业提交失败时返回 claimed（执行记录留 running，由超时回收兜底）。"""
        record = await self.make_task(code="submit-fail")
        scheduler = self.build_scheduler(runner=self.build_runner(declare=False))

        outcome = await scheduler._claim_one(self.db, TenantDbRef(db_key=self.db_key), self.claim_of(record), _MOMENT)

        logs = (await self.db.execute(select(SysTaskLog).where(SysTaskLog.task_id == int(record.id)))).scalars().all()
        assert outcome == "claimed"
        assert [log.status for log in logs] == ["running"]

    async def test_claim_miss_is_skipped(self) -> None:
        """条件抢占未命中（下次到期已被推进）时返回 skipped。"""
        record = await self.make_task(code="claim-miss")
        record.next_run_at = _MOMENT + timedelta(days=1)
        await self.db.flush()
        scheduler = self.build_scheduler()

        outcome = await scheduler._claim_one(self.db, TenantDbRef(db_key=self.db_key), self.claim_of(record), _MOMENT)

        assert outcome == "skipped"


class TestTenantTick(_SchedulerCase):
    """单租户一轮：扫描汇总、指标与失败兜底。"""

    async def test_tick_tenant_returns_result(self) -> None:
        """单租户一轮返回该库键的结果并记派发指标。"""
        scheduler = self.build_scheduler()

        result = await scheduler._tick_tenant(TenantDbRef(db_key=self.db_key), asyncio.Semaphore(1))

        assert result.db_key == self.db_key
        assert result.claimed >= result.dispatched
        assert self.metrics.counter_values("bms_task_dispatch_total")

    async def test_tick_tenant_without_metrics(self) -> None:
        """未装配指标器时只跑业务（不报错、不记录计数）。"""
        scheduler = self.build_scheduler(metrics=None)

        result = await scheduler._tick_tenant(TenantDbRef(db_key=self.db_key), asyncio.Semaphore(1))

        assert result.db_key == self.db_key
        assert not self.metrics.counter_values("bms_task_dispatch_total")

    async def test_tick_tenant_failure_is_contained(self) -> None:
        """库键不可用时该租户返回空结果（不抛错、不影响本轮其他租户）。"""
        scheduler = self.build_scheduler()

        result = await scheduler._tick_tenant(
            TenantDbRef(db_key=build_tenant_db_key("t59sched-unknown")), asyncio.Semaphore(1)
        )

        assert result.db_key == build_tenant_db_key("t59sched-unknown")
        assert (result.dispatched, result.claimed, result.reclaimed, result.failed) == (0, 0, 0, 0)


class TestTickIsolation(_SchedulerCase):
    """多租户一轮：结构汇总与单租户失败隔离。"""

    async def test_failed_tenant_does_not_block_others(self) -> None:
        """一个库键不可用时其余租户照常处理（结果按入参顺序返回）。"""
        good = TenantDbRef(db_key=self.db_key)
        unknown = TenantDbRef(db_key=build_tenant_db_key("t59unknown"))

        async def _refs() -> ConcurrentStableList[TenantDbRef]:
            return ConcurrentStableList([unknown, good])

        report = await self.build_scheduler(tenant_keys=_refs).tick()

        assert report.lock_held is True
        assert [item.db_key for item in report.tenants] == [unknown.db_key, good.db_key]
        assert report.tenants[0].dispatched == 0

    async def test_report_sums_across_tenants(self) -> None:
        """汇总属性按租户累加（诊断口径）。"""

        async def _refs() -> ConcurrentStableList[TenantDbRef]:
            return ConcurrentStableList([TenantDbRef(db_key=self.db_key)])

        report = await self.build_scheduler(tenant_keys=_refs).tick()

        assert report.dispatched == sum(item.dispatched for item in report.tenants)
        assert report.reclaimed == sum(item.reclaimed for item in report.tenants)


class TestRunForever(_SchedulerCase):
    """长驻循环：无信号时的周期轮询与异常上抛。"""

    async def test_error_propagates_without_signal(self) -> None:
        """tick 抛错直接上抛（由宿主退避重试），不静默吞掉。"""
        calls = ConcurrentStableList[int]()

        async def _failing() -> ConcurrentStableList[TenantDbRef]:
            calls.add(len(calls))
            raise RuntimeError("租户清单不可用")

        scheduler = self.build_scheduler(tenant_keys=_failing)

        with pytest.raises(RuntimeError):
            await scheduler.run_forever()

        assert len(calls) == 1

    async def test_loop_polls_then_raises(self) -> None:
        """有信号时先跑一轮、等待间隔到点再跑一轮，异常时上抛并取消订阅协程。"""

        class _IdleSignal:
            """订阅协程挂起直到被取消的信号（只验证循环编排）。"""

            def __init__(self) -> None:
                self.cancelled = False

            async def wake_loop(self, event: Any) -> None:
                del event
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise

        calls = ConcurrentStableList[int]()

        async def _refs() -> ConcurrentStableList[TenantDbRef]:
            calls.add(len(calls))
            if len(calls) >= 2:
                raise RuntimeError("第二轮失败")
            return ConcurrentStableList()

        signal = _IdleSignal()
        scheduler = TaskScheduler(
            settings=TaskSchedulerSettings(poll_interval_seconds=0.01, run_timeout_seconds=1_000_000_000),
            registry=cast("EngineRegistry", self.router),
            runner=self.build_runner(),
            lock=self.lock,
            tenant_keys=_refs,
            signal=cast("Any", signal),
            clock=lambda: self.moment,
        )

        with pytest.raises(RuntimeError):
            await scheduler.run_forever()

        assert len(calls) == 2
        assert signal.cancelled is True


class TestDefaultClock(DbCase):
    """缺省时钟：naive UTC（与表列同形）。"""

    db_kind = ""

    def test_default_clock_is_naive_utc(self) -> None:
        """缺省时钟返回不带时区的 UTC 时刻。"""
        moment = _utc_now_naive()
        expected = datetime.now(UTC).replace(tzinfo=None)

        assert moment.tzinfo is None
        assert abs(expected - moment) < timedelta(minutes=1)
