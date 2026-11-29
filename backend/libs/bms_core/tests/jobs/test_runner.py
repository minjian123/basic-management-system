"""作业提交与同步内联执行（Kiwi 2897）。

为什么钉住：提交器与执行器是作业中心的两个动作端，五处口径错了都会造成「跑两次 / 丢一次」——
① 幂等命中必须返回既有作业且**不重复写提交事件**；
② 同步内联执行与异步共用同一状态机（同样的抢占、进度、终态与事件），不得另起一套；
③ 可重试失败按指数退避回队，不可重试失败直接落 failed，次数用尽落 dead；
④ handler 返回非法状态要转失败（不能把 `running` 当成功落库）；
⑤ 进度与终态事件必须与状态写入同一事务（分开写会出现状态变了事件没发）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import JobTypeNotRegisteredError
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.jobs import store as job_store
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.limits import JobLimits
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.runner import JobExecutor, JobRunner
from bms_core.jobs.spec import JobSnapshot, JobSubmission, JobTypeSpec
from bms_core.models.job import (
    JOB_STATUS_CANCELED,
    JOB_STATUS_DEAD,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    SysJob,
)
from bms_core.outbox.base import BaseOutboxStore
from bms_core.testing.case import DbCase

# pyright: reportDeprecated=false, reportPrivateUsage=false
# 说明：`asynccontextmanager` 弃用同上；心跳循环 `_heartbeat_loop` 是执行器内部的续租实现，
# 公开入口只能间接覆盖，驱动私有协程是用例的必要手段。

pytestmark = pytest.mark.kiwi_id(2897)

_NOW = datetime(2026, 1, 1, 3, 0)
"""用例固定时刻（naive UTC）。"""


class _RecordingOutbox:
    """发件箱替身：只记录入队事件（本文件只验证「有没有写」，不验证落库）。"""

    def __init__(self, *, fail_times: int = 0) -> None:
        """初始化。

        Args:
            fail_times: 前若干次入队抛错（验证「进度写事件失败不反噬执行」）。
        """
        self.fail_times = fail_times
        self.enqueued: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        """记录事件（或按配置抛错）。"""
        del session
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("发件箱不可用")
        self.enqueued.add(event)
        return f"evt-{len(self.enqueued)}"


class _SuccessHandler(BaseJobHandler):
    """成功处理器：可选地上报进度 / 检查取消。"""

    auto_register = False
    job_type = "demo.success"

    def __init__(self, *, report: bool = False, block_forever: bool = False) -> None:
        """初始化。

        Args:
            report: 是否上报两次进度（第二次应被节流）。
            block_forever: 是否阻塞到超时（验证超时收敛）。
        """
        self.report = report
        self.block_forever = block_forever
        self.cancelled_seen = False

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        if self.block_forever:
            await asyncio.Event().wait()
        if self.report:
            await ctx.report_progress(1, 10)
            await ctx.report_progress(2, 10)
        self.cancelled_seen = await ctx.should_cancel()
        return JobResult.success(ConcurrentStableDict({"rows": 2}), message="完成")


class _FailingHandler(BaseJobHandler):
    """失败处理器：可重试或不可重试，可带输出摘要。"""

    auto_register = False
    job_type = "demo.failing"

    def __init__(
        self,
        *,
        retryable: bool = True,
        raise_error: bool = False,
        output: ConcurrentStableDict[str, object] | None = None,
    ) -> None:
        """初始化。

        Args:
            retryable: 失败是否可重试。
            raise_error: 是否直接抛异常（验证异常转可重试失败）。
            output: 附加输出摘要（验证失败结果也落 result 列）。
        """
        self.retryable = retryable
        self.raise_error = raise_error
        self.output = output

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        if self.raise_error:
            raise RuntimeError("处理失败")
        return JobResult.failed("业务失败", retryable=self.retryable, output=self.output)


class _IllegalHandler(BaseJobHandler):
    """非法状态处理器：返回 running（不属于三终态）。"""

    auto_register = False
    job_type = "demo.illegal"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        return JobResult(status=JOB_STATUS_RUNNING)


class _CancelHandler(BaseJobHandler):
    """取消处理器：批次边界发现取消后返回 canceled。"""

    auto_register = False
    job_type = "demo.cancel"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        return JobResult.canceled("用户取消")


class _RunnerCase(DbCase):
    """公共前置：注册表、声明与提交器。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """准备注册表与默认提交器。"""
        await super().setup_layer()
        self.outbox = _RecordingOutbox()
        self.registry = JobHandlerRegistry()
        self.registry.register(_SuccessHandler.job_type, _SuccessHandler())
        self.registry.register(_FailingHandler.job_type, _FailingHandler())
        self.registry.register(_IllegalHandler.job_type, _IllegalHandler())
        self.registry.register(_CancelHandler.job_type, _CancelHandler())
        self.specs: ConcurrentStableDict[str, JobTypeSpec] = ConcurrentStableDict()
        for job_type in (
            _SuccessHandler.job_type,
            _FailingHandler.job_type,
            _IllegalHandler.job_type,
            _CancelHandler.job_type,
        ):
            self.specs.set(job_type, JobTypeSpec(job_type=job_type, service_key="platform", domain_key="task"))

    def build(
        self,
        *,
        outbox: Any = None,
        limits: JobLimits | None = None,
        specs: ConcurrentStableDict[str, JobTypeSpec] | None = None,
        registry: JobHandlerRegistry | None = None,
    ) -> JobRunner:
        """构造提交器。

        Args:
            outbox: 发件箱（None 用记录替身）。
            limits: 生效参数。
            specs: 类型声明（None 用默认集合）。
            registry: 处理器注册表（None 用默认集合）。

        Returns:
            JobRunner: 提交器。
        """
        return JobRunner(
            registry=self.registry if registry is None else registry,
            specs=self.specs if specs is None else specs,
            limits=limits if limits is not None else JobLimits(),
            outbox=cast("BaseOutboxStore", self.outbox if outbox is None else outbox),
            clock=lambda: _NOW,
        )

    def _registry_with(self, *handlers: BaseJobHandler) -> JobHandlerRegistry:
        """构造只含给定处理器的注册表（替换默认实现用）。

        Args:
            *handlers: 处理器实例。

        Returns:
            JobHandlerRegistry: 注册表。
        """
        registry = JobHandlerRegistry()
        for handler in handlers:
            registry.register(handler.job_type, handler)
        return registry

    async def submit(self, job_type: str, *, max_attempts: int | None = None) -> SysJob:
        """提交一条作业（走提交器，与真实路径一致）。

        Args:
            job_type: 作业类型。
            max_attempts: 最大执行次数。

        Returns:
            SysJob: 作业记录。
        """
        return await self.build().submit(
            self.db,
            JobSubmission(job_type=job_type, payload=ConcurrentStableDict({"k": 1}), max_attempts=max_attempts),
        )


class TestSpecOf(_RunnerCase):
    """类型声明：未声明即拒。"""

    def test_missing_spec_is_rejected(self) -> None:
        """本服务未声明的类型报 71002。"""
        with pytest.raises(JobTypeNotRegisteredError) as exc:
            self.build().spec_of("not.declared")

        self.assert_error(exc.value, code=71002, message="未在本服务声明")

    def test_declared_spec_is_returned(self) -> None:
        """已声明类型返回声明对象。"""
        spec = self.build().spec_of(_SuccessHandler.job_type)

        assert spec.service_key == "platform"


class TestSubmit(_RunnerCase):
    """提交：写记录 + 提交事件，幂等命中不重复写事件。"""

    async def test_submit_writes_job_and_event(self) -> None:
        """新建作业落 queued 并写一条提交事件。"""
        record = await self.submit(_SuccessHandler.job_type)

        assert record.status == JOB_STATUS_QUEUED
        assert len(self.outbox.enqueued) == 1
        assert self.outbox.enqueued[0].event_type == "sys.job.submitted"

    async def test_idempotent_submit_skips_event(self) -> None:
        """幂等命中返回既有作业且不写第二条事件。"""
        submission = JobSubmission(
            job_type=_SuccessHandler.job_type,
            idempotency_key=self.ns.code("idem"),
        )
        runner = self.build()

        first = await runner.submit(self.db, submission)
        second = await runner.submit(self.db, submission)

        assert int(first.id) == int(second.id)
        assert len(self.outbox.enqueued) == 1

    async def test_max_attempts_falls_back_to_spec(self) -> None:
        """未给最大次数时取类型声明。"""
        record = await self.submit(_SuccessHandler.job_type)

        assert record.max_attempts == 3


class TestCancelRetry(_RunnerCase):
    """取消与重试：转发状态机。"""

    async def test_cancel_returns_state(self) -> None:
        """队列中作业取消返回 canceled。"""
        record = await self.submit(_SuccessHandler.job_type)

        assert await self.build().cancel(self.db, int(record.id), reason="用户取消") == "canceled"

    async def test_retry_returns_state(self) -> None:
        """不可重试状态返回 terminal。"""
        record = await self.submit(_SuccessHandler.job_type)

        assert await self.build().retry(self.db, int(record.id)) == "terminal"


class TestRunInline(_RunnerCase):
    """同步内联：与异步共用状态机。"""

    async def test_success_writes_terminal_state(self) -> None:
        """成功执行落 succeeded 并写完成事件。"""
        record, result = await self.build().run_inline(
            self.db,
            JobSubmission(job_type=_SuccessHandler.job_type),
            db_key="tenant_t59",
        )
        await self.db.refresh(record)

        assert result.status == JOB_STATUS_SUCCEEDED
        assert record.status == JOB_STATUS_SUCCEEDED
        assert record.attempts == 1
        assert record.result is not None and "rows" in record.result
        assert [item.event_type for item in self.outbox.enqueued] == [
            "sys.job.submitted",
            "sys.job.completed",
        ]

    async def test_terminal_job_is_idempotent_hit(self) -> None:
        """已是终态的作业再内联执行直接返回幂等命中（不重跑）。"""
        submission = JobSubmission(job_type=_SuccessHandler.job_type, idempotency_key=self.ns.code("idem-terminal"))
        record = await self.build().submit(self.db, submission)
        await self.build().cancel(self.db, int(record.id))

        again, result = await self.build().run_inline(self.db, submission, db_key="tenant_t59")
        await self.db.refresh(record)

        assert result.status == JOB_STATUS_SUCCEEDED
        assert "幂等命中" in result.message
        assert again.status == JOB_STATUS_CANCELED
        assert record.status == JOB_STATUS_CANCELED

    async def test_claim_by_other_worker_fails(self) -> None:
        """条件抢占未命中时内联执行失败并标记可重试。

        构造方式：把作业的 `next_run_at` 推到未来（退避中），条件 UPDATE 的谓词不成立，
        于是内联路径走到抢占失败分支。
        """
        submission = JobSubmission(job_type=_SuccessHandler.job_type, idempotency_key=self.ns.code("idem-claimed"))
        record = await self.build().submit(self.db, submission)
        record.next_run_at = _NOW + timedelta(hours=1)
        await self.db.flush()

        _, result = await self.build().run_inline(self.db, submission, db_key="tenant_t59")

        assert result.status == JOB_STATUS_FAILED
        assert "抢占" in result.message

    async def test_retryable_failure_is_requeued(self) -> None:
        """可重试失败回队并写退避时刻。"""
        record, result = await self.build().run_inline(
            self.db,
            JobSubmission(job_type=_FailingHandler.job_type),
            db_key="tenant_t59",
        )
        await self.db.refresh(record)

        assert result.status == JOB_STATUS_FAILED
        assert record.status == JOB_STATUS_QUEUED
        assert record.next_run_at is not None and record.next_run_at > _NOW

    async def test_non_retryable_failure_is_terminal(self) -> None:
        """不可重试失败直接落 failed（不回队）。"""
        registry = self._registry_with(_FailingHandler(retryable=False))

        record, result = await self.build(registry=registry).run_inline(
            self.db,
            JobSubmission(job_type=_FailingHandler.job_type),
            db_key="tenant_t59",
        )
        await self.db.refresh(record)

        assert result.retryable is False
        assert record.status == JOB_STATUS_FAILED

    async def test_exception_is_converted_to_failure(self) -> None:
        """处理器抛异常时按失败收敛（不把异常抛给调用方）。"""
        registry = self._registry_with(_FailingHandler(retryable=False, raise_error=True))

        _, result = await self.build(registry=registry).run_inline(
            self.db, JobSubmission(job_type=_FailingHandler.job_type), db_key="tenant_t59"
        )

        assert result.status == JOB_STATUS_FAILED
        assert "RuntimeError" in result.message

    async def test_illegal_status_is_failure(self) -> None:
        """返回非三终态时转失败（不可重试）。"""
        _, result = await self.build().run_inline(
            self.db, JobSubmission(job_type=_IllegalHandler.job_type), db_key="tenant_t59"
        )

        assert result.status == JOB_STATUS_FAILED
        assert result.retryable is False

    async def test_canceled_result_is_terminal(self) -> None:
        """取消结果落 canceled 并写完成事件。"""
        record, result = await self.build().run_inline(
            self.db, JobSubmission(job_type=_CancelHandler.job_type), db_key="tenant_t59"
        )
        await self.db.refresh(record)

        assert result.status == JOB_STATUS_CANCELED
        assert record.status == JOB_STATUS_CANCELED

    async def test_attempts_exhausted_becomes_dead(self) -> None:
        """可重试失败但次数已用尽时落 dead。"""
        record, _ = await self.build().run_inline(
            self.db,
            JobSubmission(job_type=_FailingHandler.job_type, max_attempts=1),
            db_key="tenant_t59",
        )
        await self.db.refresh(record)

        assert record.status == JOB_STATUS_DEAD

    async def test_progress_is_reported_once(self) -> None:
        """节流：两次进度上报只落一次（第二次在间隔内被跳过）。"""
        registry = self._registry_with(_SuccessHandler(report=True))

        record, _ = await self.build(registry=registry).run_inline(
            self.db, JobSubmission(job_type=_SuccessHandler.job_type), db_key="tenant_t59"
        )
        await self.db.refresh(record)

        assert record.progress_done == 1
        assert [item.event_type for item in self.outbox.enqueued].count("sys.job.progress") == 1


class TestExecutor(_RunnerCase):
    """执行器单独验证：超时收敛与进度降级。"""

    def _executor(self, *, outbox: Any, sleep: Any = None) -> JobExecutor:
        """构造执行器（会话提供者给本用例的真库会话）。

        Args:
            outbox: 发件箱。
            sleep: 心跳循环的睡眠函数（None 用默认）。

        Returns:
            JobExecutor: 执行器。
        """

        @asynccontextmanager
        async def _provider() -> AsyncIterator[DbSession]:
            yield self.db

        return JobExecutor(
            limits=JobLimits(),
            session_provider=_provider,
            worker_id="w-1",
            outbox=cast("BaseOutboxStore", outbox),
            heartbeat_enabled=False,
            transactional_writes=False,
            clock=lambda: _NOW,
            sleep=sleep,
        )

    async def _running_snapshot(self, handler: BaseJobHandler) -> JobSnapshot:
        """造一条运行中的作业快照（真库行）。

        Args:
            handler: 处理器（取类型）。

        Returns:
            JobSnapshot: 运行中快照。
        """
        record = await self.submit(handler.job_type)
        await job_store.claim_job(
            self.db,
            job_id=int(record.id),
            worker_id="w-1",
            lease_until=_NOW + timedelta(hours=1),
            now=_NOW,
        )
        await self.db.refresh(record)
        return job_store.snapshot_of(record)

    async def test_timeout_becomes_retryable_failure(self) -> None:
        """执行超时转可重试失败（消息带超时说明）。"""
        handler = _SuccessHandler(block_forever=True)
        snapshot = await self._running_snapshot(handler)

        result = await self._executor(outbox=_RecordingOutbox()).execute(
            handler, snapshot, timeout_seconds=1, backoff_seconds=30
        )

        assert result.status == JOB_STATUS_FAILED
        assert "执行超时" in result.message

    async def test_progress_failure_does_not_break_execution(self) -> None:
        """进度写入失败只记告警，不影响执行结果。"""
        handler = _SuccessHandler(report=True)
        snapshot = await self._running_snapshot(handler)

        result = await self._executor(outbox=_RecordingOutbox(fail_times=1)).execute(
            handler, snapshot, timeout_seconds=0, backoff_seconds=30
        )

        assert result.status == JOB_STATUS_SUCCEEDED

    async def test_progress_on_missing_job_is_ignored(self) -> None:
        """进度上报时作业已不存在：进度更新返回 False 后静默跳过（不报错）。"""
        handler = _SuccessHandler(report=True)
        snapshot = replace(await self._running_snapshot(handler), id=999_999_999)

        result = await self._executor(outbox=_RecordingOutbox()).execute(
            handler, snapshot, timeout_seconds=0, backoff_seconds=30
        )

        assert result.status == JOB_STATUS_SUCCEEDED

    async def test_heartbeat_disabled_returns_immediately(self) -> None:
        """关闭心跳时不续租（直接返回）。"""
        handler = _SuccessHandler()
        snapshot = await self._running_snapshot(handler)

        assert await self._executor(outbox=_RecordingOutbox())._heartbeat_loop(snapshot, False) is None

    async def test_heartbeat_renews_until_cancelled(self) -> None:
        """心跳循环按间隔续租，取消时透传。"""
        handler = _SuccessHandler()
        snapshot = await self._running_snapshot(handler)
        calls = ConcurrentStableList[int]()

        async def _sleep(_seconds: float) -> None:
            calls.add(len(calls))
            if len(calls) >= 2:
                raise asyncio.CancelledError

        executor = self._executor(outbox=_RecordingOutbox(), sleep=_sleep)

        with pytest.raises(asyncio.CancelledError):
            await executor._heartbeat_loop(snapshot, True)

        assert len(calls) == 2

    async def test_heartbeat_stops_when_lease_lost(self) -> None:
        """续租失败（作业已不在运行）时退出循环，不继续刷新。"""
        handler = _SuccessHandler()
        snapshot = replace(await self._running_snapshot(handler), id=999_999_999)
        calls = ConcurrentStableList[int]()

        async def _sleep(_seconds: float) -> None:
            calls.add(len(calls))

        executor = self._executor(outbox=_RecordingOutbox(), sleep=_sleep)

        await executor._heartbeat_loop(snapshot, True)

        assert len(calls) == 1

    async def test_heartbeat_failure_is_swallowed(self) -> None:
        """续租过程异常只记告警（不打断作业执行）。"""
        handler = _SuccessHandler()
        snapshot = await self._running_snapshot(handler)

        async def _sleep(_seconds: float) -> None:
            raise RuntimeError("计时器异常")

        executor = self._executor(outbox=_RecordingOutbox(), sleep=_sleep)

        assert await executor._heartbeat_loop(snapshot, True) is None


class _ContextHandler(BaseJobHandler):
    """使用上下文能力的处理器：开会话、写行级错误、检查取消。"""

    auto_register = False
    job_type = "demo.context"

    def __init__(self) -> None:
        self.session_opened = False
        self.cancel_requested = True

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        async with ctx.session() as session:
            self.session_opened = session is not None
        await ctx.add_error("行非法", row_no=2, column_key="amount")
        self.cancel_requested = await ctx.should_cancel()
        return JobResult.success()


class _RaiseCancelHandler(BaseJobHandler):
    """抛取消异常的处理器：验证取消必须透传。"""

    auto_register = False
    job_type = "demo.raise-cancel"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体。"""
        del ctx
        raise asyncio.CancelledError


class TestContextCapabilities(_RunnerCase):
    """上下文能力：会话、行级错误、取消检查与取消透传。"""

    def _specs_with(self, *handler_types: str) -> ConcurrentStableDict[str, JobTypeSpec]:
        """复制默认声明并补入给定类型。

        Args:
            *handler_types: 需要补入的类型。

        Returns:
            ConcurrentStableDict[str, JobTypeSpec]: 声明集合。
        """
        specs: ConcurrentStableDict[str, JobTypeSpec] = ConcurrentStableDict(self.specs)
        for job_type in handler_types:
            if job_type not in specs:
                specs.set(job_type, JobTypeSpec(job_type=job_type, service_key="platform", domain_key="task"))
        return specs

    async def test_handler_uses_session_errors_and_cancel(self) -> None:
        """执行体可开会话、写行级错误并读取取消状态。"""
        handler = _ContextHandler()
        registry = self._registry_with(handler)

        record, result = await self.build(registry=registry, specs=self._specs_with(handler.job_type)).run_inline(
            self.db, JobSubmission(job_type=handler.job_type), db_key="tenant_t59"
        )

        assert result.status == JOB_STATUS_SUCCEEDED
        assert handler.session_opened is True
        assert handler.cancel_requested is False
        errors = await job_store.list_job_errors(self.db, job_id=int(record.id))
        assert len(errors) == 1
        assert errors[0].row_no == 2
        assert errors[0].column_key == "amount"

    async def test_cancellation_propagates(self) -> None:
        """执行体抛取消异常时原样透传（不转成业务失败）。"""
        handler = _RaiseCancelHandler()
        registry = self._registry_with(handler)

        with pytest.raises(asyncio.CancelledError):
            await self.build(registry=registry, specs=self._specs_with(handler.job_type)).run_inline(
                self.db, JobSubmission(job_type=handler.job_type), db_key="tenant_t59"
            )

    async def test_failed_result_with_output_is_persisted(self) -> None:
        """不可重试失败带输出摘要时落 result 列（便于排障）。"""
        handler = _FailingHandler(retryable=False, output=ConcurrentStableDict({"row": 2}))
        registry = self._registry_with(handler)

        record, _ = await self.build(registry=registry, specs=self._specs_with(handler.job_type)).run_inline(
            self.db, JobSubmission(job_type=handler.job_type), db_key="tenant_t59"
        )
        await self.db.refresh(record)

        assert record.status == JOB_STATUS_FAILED
        assert record.result is not None and "row" in record.result
