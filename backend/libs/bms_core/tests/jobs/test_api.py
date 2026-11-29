"""作业内部路由端点（Kiwi 2900）。

为什么钉住：`/api/v1/jobs/internal` 是服务间提交 / 取消 / 重试的唯一入口，四条端点各有专属错误码
（`71001` 不存在、`71002` 类型未声明、`71003` 不可取消、`71004` 不可重试）；错误码串了，调用方会把
「不可取消」当「不存在」处理，运维侧就永远查不到真实原因。另外每条端点都必须显式开工作单元
（`uow.begin()`）——漏了会出现「记录写了但没提交」。

测试方式：直接调用端点函数并显式传入真工作单元（`DbUnitOfWork` + 共享库会话），不改依赖覆盖、
不写应用状态；路由构造（前缀 / 鉴权依赖）另测。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    JobNotCancelableError,
    JobNotFoundError,
    JobNotRetryableError,
    JobTypeNotRegisteredError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.events.base import EventEnvelope
from bms_core.jobs import store as job_store
from bms_core.jobs.api import build_job_internal_router
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.limits import JobLimits
from bms_core.jobs.registry import JobHandlerRegistry
from bms_core.jobs.runner import JobRunner
from bms_core.jobs.spec import JobSubmission, JobTypeSpec
from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_QUEUED
from bms_core.outbox.base import BaseOutboxStore
from bms_core.schemas.job import JobCancelRequest, JobSubmitRequest
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2900)

_NOW = datetime(2026, 1, 1, 3, 0)
"""用例固定时刻（naive UTC）。"""

_JOB_TYPE = "demo.api"
"""本文件使用的作业类型。"""


class _RecordingOutbox:
    """发件箱替身：只记录入队事件（端点用例不验证投递）。"""

    def __init__(self) -> None:
        self.enqueued: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        """记录事件。"""
        del session
        self.enqueued.add(event)
        return f"evt-{len(self.enqueued)}"


class _DemoHandler(BaseJobHandler):
    """演示处理器（只用于让类型有代码侧登记）。"""

    auto_register = False
    job_type = _JOB_TYPE

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体（端点用例不执行）。"""
        del ctx
        return JobResult.success()


class _ApiCase(DbCase):
    """公共前置：真工作单元 + 真提交器 + 端点函数。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """准备注册表、提交器、工作单元与路由。"""
        await super().setup_layer()
        self.outbox = _RecordingOutbox()
        self.registry = JobHandlerRegistry()
        self.registry.register(_JOB_TYPE, _DemoHandler())
        self.specs: ConcurrentStableDict[str, JobTypeSpec] = ConcurrentStableDict(
            {_JOB_TYPE: JobTypeSpec(job_type=_JOB_TYPE, service_key="platform", domain_key="task")}
        )
        self.uow = DbUnitOfWork(self.db)
        self.router = build_job_internal_router(runner_factory=self._runner)

    def _runner(self) -> JobRunner:
        """构造提交器（每次返回独立实例，与装配口径一致）。"""
        return JobRunner(
            registry=self.registry,
            specs=self.specs,
            limits=JobLimits(),
            outbox=cast("BaseOutboxStore", self.outbox),
            clock=lambda: _NOW,
        )

    def endpoint(self, name: str) -> Any:
        """按函数名取端点可调用对象。

        Args:
            name: 端点函数名。

        Returns:
            Any: 端点函数。
        """
        for route in self.router.routes:
            if isinstance(route, APIRoute) and route.name == name:
                return route.endpoint
        raise AssertionError(f"端点不存在：{name}")

    async def submit(self, *, suffix: str = "api", key: str | None = None) -> int:
        """提交一条作业（走端点）。

        Args:
            suffix: 幂等键后缀（None 表示不带幂等键）。
            key: 幂等键。

        Returns:
            int: 作业标识。
        """
        request = JobSubmitRequest(
            job_type=_JOB_TYPE,
            payload={"k": 1},
            idempotency_key=key if key is not None else self.ns.code(suffix),
        )
        response = await self.endpoint("submit_job")(self.uow, request)
        payload = cast("dict[str, object]", response.data)

        return int(str(payload["job_id"]))


class TestRouterShape(_ApiCase):
    """路由构造：前缀、标签、鉴权依赖与端点数量。"""

    def test_router_metadata(self) -> None:
        """内部路由挂在 `/jobs/internal` 且带 job 标签。"""
        assert self.router.prefix == "/jobs/internal"
        assert "job" in self.router.tags
        assert self.router.key == "job_internal"

    def test_router_has_four_endpoints(self) -> None:
        """四条端点：提交 / 详情 / 取消 / 重试。"""
        names = [route.name for route in self.router.routes if isinstance(route, APIRoute)]

        assert names == ["submit_job", "get_job", "cancel_job", "retry_job"]

    def test_every_route_requires_auth(self) -> None:
        """每条端点都挂鉴权依赖（服务间调用同样要身份）。"""
        for route in self.router.routes:
            if isinstance(route, APIRoute):
                assert route.dependencies


class TestSubmitEndpoint(_ApiCase):
    """提交端点：成功建作业、类型未声明拒绝。"""

    async def test_submit_creates_job(self) -> None:
        """提交返回作业标识且库里落了 queued 作业。"""
        job_id = await self.submit()

        record = await job_store.get_job(self.db, job_id)

        assert record is not None
        assert record.status == JOB_STATUS_QUEUED
        assert record.job_type == _JOB_TYPE

    async def test_submit_unknown_type_is_rejected(self) -> None:
        """未声明类型报 71002。"""
        request = JobSubmitRequest(job_type="not.declared", payload={})

        with pytest.raises(JobTypeNotRegisteredError) as exc:
            await self.endpoint("submit_job")(self.uow, request)

        self.assert_error(exc.value, code=71002)

    async def test_submit_is_idempotent_by_key(self) -> None:
        """同一幂等键提交两次返回同一作业标识。"""
        key = self.ns.code("same")

        first = await self.submit(key=key)
        second = await self.submit(key=key)

        assert first == second


class TestGetEndpoint(_ApiCase):
    """详情端点：命中返回本地详情、缺失报 71001。"""

    async def test_get_returns_detail(self) -> None:
        """详情带作业标识 / 类型 / 状态与进度。"""
        job_id = await self.submit()

        response = await self.endpoint("get_job")(self.uow, job_id)
        item = response.data

        assert int(item.job_id) == job_id
        assert item.job_type == _JOB_TYPE
        assert item.status == JOB_STATUS_QUEUED
        assert item.progress_done == 0

    async def test_get_missing_is_rejected(self) -> None:
        """不存在报 71001。"""
        with pytest.raises(JobNotFoundError) as exc:
            await self.endpoint("get_job")(self.uow, 1)

        self.assert_error(exc.value, code=71001)


class TestCancelEndpoint(_ApiCase):
    """取消端点：队列中取消、缺失 71001、终态 71003。"""

    async def test_cancel_queued_job(self) -> None:
        """队列中作业取消返回 canceled。"""
        job_id = await self.submit()

        response = await self.endpoint("cancel_job")(self.uow, job_id, JobCancelRequest(reason="用户取消"))

        assert response.data.status == "canceled"

    async def test_cancel_without_request(self) -> None:
        """不传请求体时按无原因取消（请求体可选）。"""
        job_id = await self.submit()

        response = await self.endpoint("cancel_job")(self.uow, job_id, None)

        assert response.data.status == "canceled"

    async def test_cancel_missing_is_rejected(self) -> None:
        """不存在报 71001。"""
        with pytest.raises(JobNotFoundError) as exc:
            await self.endpoint("cancel_job")(self.uow, 1, None)

        self.assert_error(exc.value, code=71001)

    async def test_cancel_terminal_is_rejected(self) -> None:
        """终态报 71003。"""
        job_id = await self.submit()
        await job_store.claim_job(
            self.db,
            job_id=job_id,
            worker_id="w-1",
            lease_until=_NOW.replace(hour=5),
            now=_NOW,
        )
        await job_store.finish_job(self.db, job_id=job_id, status=JOB_STATUS_FAILED, finished_at=_NOW)
        await self.db.commit()

        with pytest.raises(JobNotCancelableError) as exc:
            await self.endpoint("cancel_job")(self.uow, job_id, None)

        self.assert_error(exc.value, code=71003)


class TestRetryEndpoint(_ApiCase):
    """重试端点：失败作业可重试、缺失 71001、状态不符 71004。"""

    async def test_retry_failed_job(self) -> None:
        """失败作业重试返回 retried。"""
        job_id = await self._failed_job()

        response = await self.endpoint("retry_job")(self.uow, job_id)

        assert response.data.status == "retried"

    async def test_retry_missing_is_rejected(self) -> None:
        """不存在报 71001。"""
        with pytest.raises(JobNotFoundError) as exc:
            await self.endpoint("retry_job")(self.uow, 1)

        self.assert_error(exc.value, code=71001)

    async def test_retry_non_terminal_is_rejected(self) -> None:
        """待执行作业不可重试，报 71004。"""
        job_id = await self.submit(suffix="retry-queued")

        with pytest.raises(JobNotRetryableError) as exc:
            await self.endpoint("retry_job")(self.uow, job_id)

        self.assert_error(exc.value, code=71004)

    async def _failed_job(self) -> int:
        """造一条 failed 作业。

        Returns:
            int: 作业标识。
        """
        job_id = await self.submit(suffix="retry-failed")
        await job_store.claim_job(
            self.db,
            job_id=job_id,
            worker_id="w-1",
            lease_until=_NOW.replace(hour=5),
            now=_NOW,
        )
        await job_store.finish_job(self.db, job_id=job_id, status=JOB_STATUS_FAILED, finished_at=_NOW)
        await self.db.commit()
        return job_id


class TestRunnerFactory(_ApiCase):
    """提交器工厂：每次调用独立实例（互不共享状态）。"""

    def test_factory_returns_new_runner(self) -> None:
        """两次调用返回不同实例。"""
        first = self._runner()
        second = self._runner()

        assert first is not second

    async def test_submission_uses_declared_payload_version(self) -> None:
        """端点未给负载版本时按声明缺省版本落库。"""
        job_id = await self.submit(suffix="version")

        record = await job_store.get_job(self.db, job_id)

        assert record is not None
        assert record.payload_version == "1.0.0"

    async def test_runner_submit_accepts_submission(self) -> None:
        """提交器可直接接提交规格（端点即用此口径）。"""
        record = await self._runner().submit(
            self.db, JobSubmission(job_type=_JOB_TYPE, payload=ConcurrentStableDict({"k": 2}))
        )

        assert record.status == JOB_STATUS_QUEUED
