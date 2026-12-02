"""作业监控投影服务（Kiwi 3269）：四条生命周期事件的 upsert 与旧事件丢弃。

投影按 `job_id` 一作业一行，`last_event_at` 只前进不后退：乱序 / 重放事件返回 False 且不落库。
用例用真 `sys_job_monitor`（平台库），`job_id` 按命名空间派生，每次用例互不相撞。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.events.base import EventEnvelope
from bms_core.jobs.events import (
    JOB_COMPLETED_EVENT,
    JOB_EVENT_VERSION,
    JOB_PROGRESS_EVENT,
    JOB_STARTED_EVENT,
    JOB_SUBMITTED_EVENT,
)
from bms_platform.domains.job.repositories.job import JobMonitorRepository
from bms_platform.domains.job.services.monitor import JobMonitorService
from tests_support.cases import PlatformDbCase
from tests_support.job import utc_now

pytestmark = pytest.mark.kiwi_id(3269)

_JOB_TYPE = "platform.import.execute"


class TestApply(PlatformDbCase):
    """事件应用。"""

    def service(self) -> JobMonitorService:
        """构造投影服务。"""
        return JobMonitorService(JobMonitorRepository(self.session))

    def _event(self, event_type: str, *, job_id: int, at_offset: int = 0, **payload: object) -> EventEnvelope:
        """构造一条作业事件信封（`at_offset` 为相对当前时刻的秒数）。"""
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"job_id": str(job_id), "job_type": _JOB_TYPE, "service_key": "platform"}
        )
        for key, value in payload.items():
            body.set(key, value)
        return EventEnvelope(
            event_type=event_type,
            payload=body,
            aggregate_key=f"job:{job_id}",
            event_version=JOB_EVENT_VERSION,
            occurred_at=utc_now() + timedelta(seconds=at_offset),
        )

    async def test_rejects_payload_without_job_id(self) -> None:
        """缺作业标识（含空串）一律不写。"""
        event = EventEnvelope(
            event_type=JOB_SUBMITTED_EVENT,
            payload=ConcurrentStableDict({"job_id": "", "job_type": _JOB_TYPE, "service_key": "platform"}),
        )

        assert await self.service().apply(event) is False

    async def test_rejects_payload_without_type_or_service(self) -> None:
        """缺作业类型 / 服务键一律不写。"""
        job_id = self.user_id()

        no_type = await self.service().apply(
            self._event(JOB_SUBMITTED_EVENT, job_id=job_id, job_type="", service_key="platform")
        )
        no_service = await self.service().apply(
            self._event(JOB_SUBMITTED_EVENT, job_id=job_id, job_type=_JOB_TYPE, service_key="")
        )

        assert no_type is False
        assert no_service is False

    async def test_submitted_creates_projection(self) -> None:
        """提交事件新建投影行（状态取负载、写提交时刻）。"""
        job_id = self.user_id()

        written = await self.service().apply(
            self._event(JOB_SUBMITTED_EVENT, job_id=job_id, at_offset=-5, status="queued")
        )
        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert written is True
        assert row is not None
        assert row.status == "queued"
        assert row.submitted_at is not None
        assert int(row.attempts or 0) == 0

    async def test_started_updates_running_and_attempts(self) -> None:
        """开始事件把状态推进为 running 并记尝试次数。"""
        job_id = self.user_id()
        service = self.service()
        await service.apply(self._event(JOB_SUBMITTED_EVENT, job_id=job_id, at_offset=-10))

        written = await service.apply(self._event(JOB_STARTED_EVENT, job_id=job_id, at_offset=-5, attempt=2))
        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert written is True
        assert row is not None
        assert row.status == "running"
        assert int(row.attempts or 0) == 2
        assert row.started_at is not None

    async def test_progress_creates_or_updates(self) -> None:
        """进度事件：无既有行时补 running 状态；有既有行时不改状态。"""
        fresh_id = self.user_id()
        existing_id = self.user_id() + 1
        service = self.service()

        created = await service.apply(
            self._event(JOB_PROGRESS_EVENT, job_id=fresh_id, progress_done=3, progress_total=10)
        )
        fresh = await JobMonitorRepository(self.session).get_by_job_id(fresh_id)

        await service.apply(self._event(JOB_SUBMITTED_EVENT, job_id=existing_id, at_offset=-10))
        updated = await service.apply(
            self._event(JOB_PROGRESS_EVENT, job_id=existing_id, at_offset=-5, progress_done=4, progress_total=None)
        )
        existing = await JobMonitorRepository(self.session).get_by_job_id(existing_id)

        assert created is True
        assert fresh is not None
        assert fresh.status == "running"
        assert int(fresh.progress_done) == 3
        assert int(fresh.progress_total or 0) == 10
        assert updated is True
        assert existing is not None
        assert existing.status == "queued"
        assert int(existing.progress_done) == 4
        assert existing.progress_total is None

    async def test_completed_writes_terminal_fields(self) -> None:
        """终态事件写状态 / 完成时刻 / 尝试次数与错误摘要。"""
        job_id = self.user_id()
        service = self.service()
        await service.apply(self._event(JOB_SUBMITTED_EVENT, job_id=job_id, at_offset=-10))

        written = await service.apply(
            self._event(JOB_COMPLETED_EVENT, job_id=job_id, at_offset=0, status="failed", attempts=3, error="超时")
        )
        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert written is True
        assert row is not None
        assert row.status == "failed"
        assert row.finished_at is not None
        assert int(row.attempts or 0) == 3
        assert row.error == "超时"

    async def test_older_event_is_dropped(self) -> None:
        """`last_event_at` 不小于事件时刻时丢弃（乱序 / 重放保护）。"""
        job_id = self.user_id()
        service = self.service()
        await service.apply(
            self._event(JOB_COMPLETED_EVENT, job_id=job_id, at_offset=0, status="succeeded", attempts=1)
        )

        dropped = await service.apply(self._event(JOB_STARTED_EVENT, job_id=job_id, at_offset=-30, attempt=9))
        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert dropped is False
        assert row is not None
        assert row.status == "succeeded"
        assert int(row.attempts or 0) == 1

    async def test_unknown_event_type_is_ignored(self) -> None:
        """未订阅的事件类型不写投影。"""
        job_id = self.user_id()

        written = await self.service().apply(self._event("sys.job.unknown", job_id=job_id))
        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert written is False
        assert row is None
