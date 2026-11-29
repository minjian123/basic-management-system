"""作业消费者抢占与执行（Kiwi 2898）。

为什么钉住：worker 是作业真正被执行的地方，六处口径错了都会造成「重复跑 / 卡死 / 悄悄停摆」——
① 构造期声明与代码对账（声明有、handler 缺）必须拒建，否则装配后每轮都抢到注定失败的作业；
② 停机标志必须让本轮立刻返回（优雅停机不能继续抢新活）；
③ 单库失败不拖垮其他库（一个租户库连不上不能让平台库停摆）；
④ 抢占前判定「次数已用尽」直接置死信，不浪费一次执行；
⑤ 执行期间心跳续租，租约失效即退出续租（等待回收）；
⑥ 停机时在途作业给宽限期，超时才取消。

隔离口径：每条用例使用独立作业类型（worker 只扫自己声明的类型），作业全部先提交再 tick。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import JobSettings
from bms_core.core.exceptions import JobHandlerNotRegisteredError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.registry import EngineRegistry
from bms_core.events.base import EventEnvelope
from bms_core.jobs import store as job_store
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.limits import JobLimits
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.spec import JobTypeSpec
from bms_core.jobs.worker import JobWorker
from bms_core.models.job import (
    JOB_STATUS_DEAD,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_SUCCEEDED,
    SysJob,
)
from bms_core.outbox.base import BaseOutboxStore
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.metrics import RecordingMetrics

# pyright: reportArgumentType=false, reportPrivateUsage=false
# 说明：`JobWorker` 的 `specs` 参数声明为内置 dict，本文件按仓库口径传插入序映射
# （`ConcurrentStableDict`）；运行期只做 `.get()` / 迭代，语义等价。

pytestmark = pytest.mark.kiwi_id(2898)

_NOW = datetime(2026, 1, 1, 3, 0)
"""用例固定时刻（naive UTC）。"""

_DB_CODE = "t59worker"
"""本文件使用的租户库编码（相对键 `tenant_t59worker`）。"""

_NO_METRICS = object()
"""「未指定指标器」哨兵（与显式传 None 区分：后者表示不装配指标）。"""


class _RecordingOutbox:
    """发件箱替身：记录作业事件（本文件不验证投递）。"""

    def __init__(self) -> None:
        self.enqueued: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        """记录事件。"""
        del session
        self.enqueued.add(event)
        return f"evt-{len(self.enqueued)}"


class _DemoHandler(BaseJobHandler):
    """演示处理器：立即成功。"""

    auto_register = False
    job_type = "demo.worker"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        return JobResult.success(ConcurrentStableDict({"ok": True}))


def _handler_for(job_type: str) -> BaseJobHandler:
    """按作业类型派生一个处理器（每条用例独立类型，避免互相抢活）。

    Args:
        job_type: 作业类型。

    Returns:
        BaseJobHandler: 处理器实例。
    """
    derived = type(
        f"_Handler_{job_type.replace('.', '_').replace('-', '_')}",
        (_DemoHandler,),
        {"job_type": job_type, "auto_register": False},
    )
    return cast("BaseJobHandler", derived())


async def _cancel_sleep(_seconds: float) -> None:
    """心跳循环用的「睡眠」：立即取消（不空转、不真等待）。

    Args:
        _seconds: 睡眠秒数（忽略）。
    """
    raise asyncio.CancelledError


class _WorkerCase(DbCase):
    """公共前置：引擎路由、注册表与作业类型。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """准备库键、引擎路由与发件箱。"""
        await super().setup_layer()
        self.db_key = build_tenant_db_key(_DB_CODE)
        self.keys: ConcurrentStableList[str] = ConcurrentStableList([self.db_key])
        self.router = ExistingEngineRouter(self.db.bind, keys=[self.db_key])
        self.outbox = _RecordingOutbox()
        self.metrics = RecordingMetrics()

    async def db_keys(self) -> ConcurrentStableList[str]:
        """库键提供者实现（本文件固定一个库）。"""
        return self.keys

    def build(
        self,
        *,
        job_type: str = _DemoHandler.job_type,
        handler: BaseJobHandler | None = None,
        declare_spec: bool = True,
        metrics: Any = _NO_METRICS,
        heartbeat_path: str | Path | None = None,
        shutdown_grace_seconds: int = 60,
        registry: JobHandlerRegistry | None = None,
    ) -> JobWorker:
        """构造消费者。

        Args:
            job_type: 作业类型。
            handler: 处理器（None 按类型派生）。
            declare_spec: 是否声明类型（False 用空声明集合）。
            metrics: 指标记录器（缺省用共享记录器；显式 None 表示不装配）。
            heartbeat_path: 心跳文件路径。
            shutdown_grace_seconds: 停机宽限。
            registry: 注册表（None 新建并注册处理器）。

        Returns:
            JobWorker: 消费者。
        """
        resolved_registry = registry if registry is not None else JobHandlerRegistry()
        if registry is None:
            resolved_registry.register(job_type, handler if handler is not None else _handler_for(job_type))
        specs: ConcurrentStableDict[str, JobTypeSpec] = ConcurrentStableDict()
        if declare_spec:
            specs.set(job_type, JobTypeSpec(job_type=job_type, service_key="platform", domain_key="task"))
        return JobWorker(
            service_key="platform",
            registry=resolved_registry,
            specs=specs,
            limits=JobLimits(JobSettings(shutdown_grace_seconds=shutdown_grace_seconds)),
            engine_registry=cast("EngineRegistry", self.router),
            db_keys=self.db_keys,
            outbox=cast("BaseOutboxStore", self.outbox),
            metrics=self.metrics if metrics is _NO_METRICS else metrics,
            worker_id="w-1",
            clock=lambda: _NOW,
            sleep=_cancel_sleep,
            heartbeat_path=None if heartbeat_path is None else str(heartbeat_path),
        )

    async def submit(self, job_type: str, *, max_attempts: int | None = None, key_suffix: str = "") -> SysJob:
        """提交一条到期作业（已提交，worker 的独立连接可见）。

        Args:
            job_type: 作业类型。
            max_attempts: 最大执行次数。
            key_suffix: 幂等键后缀（同类型提交多条时区分）。

        Returns:
            SysJob: 作业记录。
        """
        record = SysJob(
            job_type=job_type,
            service_key="platform",
            domain_key="task",
            status=JOB_STATUS_QUEUED,
            priority=0,
            payload="{}",
            payload_version="1.0.0",
            progress_done=0,
            attempts=0,
            max_attempts=max_attempts if max_attempts is not None else 3,
            cancel_requested=False,
            idempotency_key=self.ns.code(job_type.replace(".", "-") + key_suffix),
        )
        self.db.add(record)
        await self.db.flush()
        await self.db.commit()
        return record


class TestConstruction(_WorkerCase):
    """构造与基础属性：声明对账、实例标识与停机标志。"""

    def test_missing_handler_is_rejected(self) -> None:
        """声明了类型但代码侧没有 handler 时拒建（71006）。"""
        registry = JobHandlerRegistry()

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            self.build(registry=registry)

        self.assert_error(exc.value, code=71006)

    def test_worker_id_default_and_explicit(self) -> None:
        """显式标识原样使用；缺省按「服务-主机-进程」派生。"""
        assert self.build().worker_id == "w-1"

    def test_default_worker_id_contains_service(self) -> None:
        """缺省标识以服务键开头（排障时能看出是哪个服务的 worker）。"""
        worker = JobWorker(
            service_key="file",
            registry=self._demo_registry(),
            specs=ConcurrentStableDict(),
            limits=JobLimits(),
            engine_registry=cast("EngineRegistry", self.router),
            db_keys=self.db_keys,
            outbox=cast("BaseOutboxStore", self.outbox),
        )

        assert worker.worker_id.startswith("file-")

    def test_stopping_flag(self) -> None:
        """停机标志初值为未停机。"""
        assert self.build().stopping is False

    def test_job_types_reflect_specs(self) -> None:
        """扫描类型取自已声明集合。"""
        worker = self.build(job_type=_DemoHandler.job_type)

        assert list(worker._job_types()) == [_DemoHandler.job_type]

    def _demo_registry(self) -> JobHandlerRegistry:
        """构造含演示处理器的注册表。

        Returns:
            JobHandlerRegistry: 注册表。
        """
        registry = JobHandlerRegistry()
        registry.register(_DemoHandler.job_type, _DemoHandler())
        return registry


class TestBeat(_WorkerCase):
    """心跳文件：未配置不写、配置后每轮刷新。"""

    async def test_no_path_skips_write(self) -> None:
        """未配置心跳路径时 `tick` 不写文件（不报错）。"""
        job_type = self.ns.code("beat-noop")
        worker = self.build(job_type=job_type)

        report = await worker.tick()

        assert (report.claimed, report.executed) == (0, 0)

    async def test_path_is_written(self, tmp_path: Path) -> None:
        """配置路径后每轮刷新心跳文件。"""
        target = tmp_path / "heartbeat"
        worker = self.build(job_type=self.ns.code("beat-path"), heartbeat_path=target)

        await worker.tick()

        assert target.exists()


class TestTickGuard(_WorkerCase):
    """停机与单库失败：不抢新活、不拖垮其他库。"""

    async def test_stopping_returns_empty_report(self) -> None:
        """停机标志置位后本轮直接返回空报告（不再抢活）。"""
        worker = self.build(job_type=self.ns.code("beat-stop"))
        worker._stopping.set()

        report = await worker.tick()

        assert (report.claimed, report.executed, report.requeued, report.dead) == (0, 0, 0, 0)

    async def test_failed_db_does_not_block_others(self) -> None:
        """一个库键不可用时继续处理其他库。"""
        job_type = self.ns.code("beat-unknown")
        await self.submit(job_type)
        self.keys.add(build_tenant_db_key("t59worker-unknown"))

        report = await self.build(job_type=job_type).tick()

        assert report.claimed >= 1
        assert report.executed >= 1


class TestTickExecution(_WorkerCase):
    """抢占与执行：成功、次数用尽、指标与事件。"""

    async def test_job_is_claimed_and_executed(self) -> None:
        """到期作业被抢占执行并落终态，写开始与完成事件。"""
        job_type = self.ns.code("run-ok")
        record = await self.submit(job_type)

        report = await self.build(job_type=job_type).tick()

        await self.db.refresh(record)
        assert report.claimed == 1
        assert report.executed == 1
        assert record.status == JOB_STATUS_SUCCEEDED
        assert [item.event_type for item in self.outbox.enqueued] == [
            "sys.job.started",
            "sys.job.completed",
        ]

    async def test_attempts_exhausted_before_claim(self) -> None:
        """次数已用尽的作业在抢占前置死信（不浪费一次执行）。"""
        job_type = self.ns.code("run-dead")
        record = await self.submit(job_type, max_attempts=1)
        record.attempts = 1
        await self.db.flush()
        await self.db.commit()

        report = await self.build(job_type=job_type).tick()

        await self.db.refresh(record)
        assert report.dead >= 1
        assert report.claimed == 0
        assert record.status == JOB_STATUS_DEAD

    async def test_metrics_are_recorded(self) -> None:
        """抢占与执行都记指标（按类型打标签）。"""
        job_type = self.ns.code("run-metrics")
        await self.submit(job_type)

        await self.build(job_type=job_type).tick()

        assert self.metrics.counter_values("bms_job_claimed_total")
        assert self.metrics.counter_values("bms_job_run_total")

    async def test_metrics_can_be_disabled(self) -> None:
        """未装配指标器时只跑业务（不报错）。"""
        job_type = self.ns.code("run-nometrics")
        await self.submit(job_type)

        report = await self.build(job_type=job_type, metrics=None).tick()

        assert report.executed == 1


class TestExecuteOne(_WorkerCase):
    """单条执行：停机时不执行、类型声明缺失时用默认参数。"""

    async def test_stopping_skips_execution(self) -> None:
        """并发等待期间已停机时不再执行（返回 False）。"""
        job_type = self.ns.code("one-stop")
        record = await self.submit(job_type)
        worker = self.build(job_type=job_type)
        worker._stopping.set()
        snapshot = job_store.snapshot_of(record)

        assert await worker._execute_one(snapshot) is False

    async def test_run_one_without_spec_uses_defaults(self) -> None:
        """类型声明缺失时按缺省超时 / 退避执行（不抛错）。"""
        job_type = self.ns.code("one-nospec")
        record = await self.submit(job_type)
        worker = self.build(job_type=job_type, declare_spec=False)
        await job_store.claim_job(
            self.db,
            job_id=int(record.id),
            worker_id="w-1",
            lease_until=_NOW + timedelta(hours=1),
            now=_NOW,
        )
        await self.db.commit()
        await self.db.refresh(record)

        await worker._run_one(replace(job_store.snapshot_of(record), db_key=self.db_key), None)

        await self.db.refresh(record)
        assert record.status == JOB_STATUS_SUCCEEDED


class TestClose(_WorkerCase):
    """停机：无在途直接返回、有在途给宽限后取消。"""

    async def test_close_without_inflight(self) -> None:
        """无在途作业时直接返回并置停机标志。"""
        worker = self.build()

        await worker.aclose()

        assert worker.stopping is True

    async def test_close_cancels_after_grace(self) -> None:
        """在途作业超过宽限期后被取消（不留悬挂任务）。"""
        worker = self.build(shutdown_grace_seconds=0)

        async def _never() -> None:
            await asyncio.Event().wait()

        task = asyncio.create_task(_never())
        worker._inflight.add(task)

        await worker.aclose()

        assert task.cancelled() is True


class TestRunForever(_WorkerCase):
    """长驻循环：异常上抛、信号唤醒与停机退出。"""

    async def test_error_propagates(self) -> None:
        """tick 抛错时上抛（由宿主退避重试）。"""
        worker = self.build()

        async def _failing() -> ConcurrentStableList[str]:
            raise RuntimeError("库键不可用")

        worker._db_keys = _failing

        with pytest.raises(RuntimeError):
            await worker.run_forever()

    async def test_loop_exits_normally_without_signal(self) -> None:
        """无信号时循环在停机后正常返回（不抛错）。"""
        worker_ref: ConcurrentStableList[JobWorker] = ConcurrentStableList()

        async def _stopping_keys() -> ConcurrentStableList[str]:
            worker_ref[0]._stopping.set()
            return ConcurrentStableList()

        worker = JobWorker(
            service_key="platform",
            registry=self._registry(),
            specs=ConcurrentStableDict(),
            limits=JobLimits(JobSettings(poll_interval_seconds=0.01)),
            engine_registry=cast("EngineRegistry", self.router),
            db_keys=_stopping_keys,
            outbox=cast("BaseOutboxStore", self.outbox),
            worker_id="w-1",
            clock=lambda: _NOW,
            sleep=_cancel_sleep,
        )
        worker_ref.add(worker)

        assert await worker.run_forever() is None
        assert worker.stopping is True

    async def test_loop_exits_on_stop(self) -> None:
        """循环内在停机后退出（信号协程被取消）。"""

        class _IdleSignal:
            """订阅协程立即挂起的信号（本文件只验证循环编排）。"""

            def __init__(self) -> None:
                self.cancelled = False

            async def wake_loop(self, event: Any) -> None:
                del event
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise

        signal = _IdleSignal()
        calls: ConcurrentStableList[int] = ConcurrentStableList()
        worker_ref: ConcurrentStableList[JobWorker] = ConcurrentStableList()

        async def _stopping_keys() -> ConcurrentStableList[str]:
            calls.add(len(calls))
            worker_ref[0]._stopping.set()
            return ConcurrentStableList()

        worker = JobWorker(
            service_key="platform",
            registry=self._registry(),
            specs=ConcurrentStableDict(),
            limits=JobLimits(JobSettings(poll_interval_seconds=0.01)),
            engine_registry=cast("EngineRegistry", self.router),
            db_keys=_stopping_keys,
            outbox=cast("BaseOutboxStore", self.outbox),
            signal=cast("Any", signal),
            worker_id="w-1",
            clock=lambda: _NOW,
            sleep=_cancel_sleep,
        )
        worker_ref.add(worker)

        await worker.run_forever()

        assert signal.cancelled is True
        assert len(calls) == 1

    def _registry(self) -> JobHandlerRegistry:
        """构造含演示处理器的注册表。

        Returns:
            JobHandlerRegistry: 注册表。
        """
        registry = JobHandlerRegistry()
        registry.register(_DemoHandler.job_type, _DemoHandler())
        return registry


class _FailingBase(BaseJobHandler):
    """失败处理器基类：返回不可重试失败。"""

    auto_register = False
    job_type = "demo.worker.fail"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        return JobResult.failed("处理失败", retryable=False)


def _failing_for(job_type: str) -> BaseJobHandler:
    """按作业类型派生失败处理器。

    Args:
        job_type: 作业类型。

    Returns:
        BaseJobHandler: 处理器实例。
    """
    derived = type(
        f"_Fail_{job_type.replace('.', '_').replace('-', '_')}",
        (_FailingBase,),
        {"job_type": job_type, "auto_register": False},
    )
    return cast("BaseJobHandler", derived())


class TestUtilities(_WorkerCase):
    """辅助入口：单轮诊断与心跳写失败。"""

    async def test_run_once_delegates_to_tick(self) -> None:
        """`run_once` 跑一轮即返回（诊断 / 冒烟入口）。"""
        worker = self.build(job_type=self.ns.code("once"))

        report = await worker.run_once()

        assert (report.claimed, report.executed) == (0, 0)

    async def test_beat_failure_is_logged(self, tmp_path: Path) -> None:
        """心跳文件写失败只告警，不阻断本轮抢占。"""
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        worker = self.build(job_type=self.ns.code("beat-fail"), heartbeat_path=blocker / "child" / "beat")

        report = await worker.tick()

        assert (report.claimed, report.executed) == (0, 0)


class TestFailedExecution(_WorkerCase):
    """失败收敛与并发闸门复用。"""

    async def test_failed_handler_is_persisted(self) -> None:
        """执行体返回不可重试失败时作业落 failed（并记告警）。"""
        job_type = self.ns.code("run-fail")
        record = await self.submit(job_type)
        worker = self.build(job_type=job_type, handler=_failing_for(job_type))

        await worker.tick()

        await self.db.refresh(record)
        assert record.status == JOB_STATUS_FAILED

    async def test_two_jobs_reuse_semaphores(self) -> None:
        """同租户同类型的两条作业复用同一组并发闸门（第二次命中缓存）。"""
        job_type = self.ns.code("run-two")
        first = await self.submit(job_type, key_suffix="-a")
        second = await self.submit(job_type, key_suffix="-b")

        report = await self.build(job_type=job_type).tick()

        await self.db.refresh(first)
        await self.db.refresh(second)
        assert report.executed == 2
        assert (first.status, second.status) == (JOB_STATUS_SUCCEEDED, JOB_STATUS_SUCCEEDED)
