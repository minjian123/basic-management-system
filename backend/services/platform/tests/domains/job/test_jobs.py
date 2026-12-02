"""作业监控消费组声明（Kiwi 3262）：四条事件、强有序、独立实例与真写投影。

消费组声明的三个要素错了都不会在本服务用例里暴露，只会在事件实际投递时表现为「投影不动」：
组名（装载时补前缀）、事件类型（订阅主题）、`ordered`（同作业事件乱序）。故按声明逐条锁定，
并用真消费者把一条事件写进 `sys_job_monitor`（引擎由产品代码懒建，用例只负责清理缓存）。
"""

# pyright: reportPrivateUsage=false
# 理由：`_monitor_registry` 是模块级懒建缓存，用例必须直调它验证「同一实例」与「复位后重建」。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.events.base import EventEnvelope
from bms_core.jobs.events import (
    JOB_COMPLETED_EVENT,
    JOB_PROGRESS_EVENT,
    JOB_STARTED_EVENT,
    JOB_SUBMITTED_EVENT,
)
from bms_platform.domains.job.jobs import (
    JOB_MONITOR_GROUP,
    JobMonitorConsumer,
    _monitor_registry,
    event_consumer_records,
    reset_monitor_registry,
)
from bms_platform.domains.job.repositories.job import JobMonitorRepository
from tests_support.cases import PlatformDbCase
from tests_support.job import utc_now

pytestmark = pytest.mark.kiwi_id(3262)

_EVENTS = (JOB_SUBMITTED_EVENT, JOB_STARTED_EVENT, JOB_PROGRESS_EVENT, JOB_COMPLETED_EVENT)


class TestConsumerRecords(PlatformDbCase):
    """消费组声明。"""

    async def test_declares_four_ordered_events(self) -> None:
        """四条生命周期事件各一条声明，组名一致且强有序。"""
        records = event_consumer_records()

        assert JOB_MONITOR_GROUP == "job-monitor"
        assert [record.event_type for record in records] == list(_EVENTS)
        assert all(record.consumer == JOB_MONITOR_GROUP for record in records)
        assert all(record.ordered is True for record in records)
        assert all(record.event_type in record.description for record in records)

    async def test_factory_returns_independent_instances(self) -> None:
        """处理器工厂每次返回独立实例（消费者按次构造，不共享状态）。"""
        record = event_consumer_records()[0]

        first = record.handler_factory()
        second = record.handler_factory()

        assert isinstance(first, JobMonitorConsumer)
        assert first is not second
        assert first.event_type == second.event_type == JOB_SUBMITTED_EVENT

    async def test_registry_cache_resets(self) -> None:
        """懒建注册表同一实例；复位后重建。"""
        reset_monitor_registry()
        first = _monitor_registry()
        again = _monitor_registry()

        reset_monitor_registry()
        rebuilt = _monitor_registry()

        assert first is again
        assert rebuilt is not first
        reset_monitor_registry()


class TestConsume(PlatformDbCase):
    """真消费者写入投影。"""

    async def test_consume_upserts_projection(self) -> None:
        """一条开始事件真写 `sys_job_monitor`（产品代码自建引擎与会话）。"""
        job_id = self.user_id()
        consumer = JobMonitorConsumer(JOB_STARTED_EVENT)
        envelope = EventEnvelope(
            event_type=JOB_STARTED_EVENT,
            payload=ConcurrentStableDict[str, object](
                {
                    "job_id": str(job_id),
                    "job_type": "platform.import.execute",
                    "service_key": "platform",
                    "attempt": 1,
                }
            ),
            aggregate_key=f"job:{job_id}",
            occurred_at=utc_now(),
        )

        try:
            await consumer.consume(envelope)
        finally:
            reset_monitor_registry()

        row = await JobMonitorRepository(self.session).get_by_job_id(job_id)

        assert row is not None
        assert row.status == "running"
        assert row.job_type == "platform.import.execute"
        assert int(row.attempts) == 1
