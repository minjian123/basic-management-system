"""作业生命周期事件构造与发件箱（Kiwi 2892）。

为什么钉住：作业的四类事件是「作业被谁提起、跑了几次、什么时候终态」的唯一外部可见通道。
三条口径错了都会让下游错判：① `aggregate_key` 必须是 `job:{job_id}`——同一作业的事件靠它保序，
写成别的形态会让「提交」与「完成」乱序；② 进度事件在总量未知时**不得**写入 `progress_total`
（写 0 会让前端把不确定进度画成 0%）；③ 事件必须与作业状态更新**同事务**落发件箱，分开写会
出现「状态变了但事件没发」或反之。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.jobs.events import (
    JOB_COMPLETED_EVENT,
    JOB_EVENT_VERSION,
    JOB_PROGRESS_EVENT,
    JOB_STARTED_EVENT,
    JOB_SUBMITTED_EVENT,
    completed_envelope,
    enqueue_job_event,
    progress_envelope,
    started_envelope,
    submitted_envelope,
)
from bms_core.outbox.base import BaseOutboxStore
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(2892)


class _RecordingOutbox:
    """发件箱替身：只记录入队事件（`enqueue_job_event` 只用到 `enqueue`）。"""

    def __init__(self) -> None:
        self.enqueued: ConcurrentStableList[tuple[object, EventEnvelope]] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        """记录事件并返回固定事件 ID。"""
        self.enqueued.add((session, event))
        return "evt-1"


class TestSubmitted(UnitCase):
    """提交事件：聚合键、版本与负载字段。"""

    def test_shape(self) -> None:
        """提交事件带作业标识 / 类型 / 提供方与提交后状态。"""
        envelope = submitted_envelope(job_id=7, job_type="demo", service_key="platform", status="queued")

        assert envelope.event_type == JOB_SUBMITTED_EVENT
        assert envelope.aggregate_key == "job:7"
        assert envelope.event_version == JOB_EVENT_VERSION
        assert envelope.payload.get("job_id") == "7"
        assert envelope.payload.get("job_type") == "demo"
        assert envelope.payload.get("service_key") == "platform"
        assert envelope.payload.get("status") == "queued"


class TestStarted(UnitCase):
    """开始事件：带执行次数（第几次尝试）。"""

    def test_shape(self) -> None:
        """开始事件带尝试序号。"""
        envelope = started_envelope(job_id=8, job_type="demo", service_key="file", attempt=2)

        assert envelope.event_type == JOB_STARTED_EVENT
        assert envelope.aggregate_key == "job:8"
        assert envelope.payload.get("attempt") == 2


class TestProgress(UnitCase):
    """进度事件：总量未知时不写总量。"""

    def test_total_is_written_when_known(self) -> None:
        """总量已知时写入进度与总量。"""
        envelope = progress_envelope(job_id=9, job_type="demo", service_key="platform", done=3, total=10)

        assert envelope.event_type == JOB_PROGRESS_EVENT
        assert envelope.payload.get("progress_done") == 3
        assert envelope.payload.get("progress_total") == 10

    def test_total_is_absent_when_unknown(self) -> None:
        """总量未知时负载里不得出现 `progress_total`（避免被画成 0%）。"""
        envelope = progress_envelope(job_id=9, job_type="demo", service_key="platform", done=3, total=None)

        assert envelope.payload.get("progress_done") == 3
        assert "progress_total" not in envelope.payload


class TestCompleted(UnitCase):
    """完成事件：终态、尝试次数与可选错误摘要。"""

    def test_shape_without_error(self) -> None:
        """成功终态不带错误位。"""
        envelope = completed_envelope(
            job_id=10, job_type="demo", service_key="platform", status="succeeded", attempts=1
        )

        assert envelope.event_type == JOB_COMPLETED_EVENT
        assert envelope.payload.get("status") == "succeeded"
        assert envelope.payload.get("attempts") == 1
        assert "error" not in envelope.payload

    def test_shape_with_error(self) -> None:
        """失败终态带错误摘要。"""
        envelope = completed_envelope(
            job_id=10, job_type="demo", service_key="platform", status="failed", attempts=3, error="下游不可用"
        )

        assert envelope.payload.get("error") == "下游不可用"


class TestEnqueue(UnitCase):
    """入队：显式存储注入原样转发。"""

    async def test_enqueue_uses_injected_store(self) -> None:
        """注入存储时事件原样交给它，并返回其事件 ID。"""
        store = _RecordingOutbox()
        envelope = submitted_envelope(job_id=1, job_type="demo", service_key="platform", status="queued")
        session = cast("DbSession", object())

        event_id = await enqueue_job_event(session, envelope, outbox=cast("BaseOutboxStore", store))

        assert event_id == "evt-1"
        assert store.enqueued[0][1] is envelope


class TestEnqueueDefaultStore(DbCase):
    """缺省存储：SQL 发件箱（与作业状态更新同事务）。"""

    db_kind = "tenant"

    async def test_default_store_writes_outbox(self) -> None:
        """未指定存储时写入 SQL 发件箱并返回事件 ID。"""
        envelope = submitted_envelope(job_id=4321, job_type="demo", service_key="platform", status="queued")

        event_id = await enqueue_job_event(self.db, envelope)

        assert event_id
        assert isinstance(event_id, str)

    async def test_payload_is_stable_mapping(self) -> None:
        """事件负载为插入序映射（下游按稳定键序消费）。"""
        envelope: EventEnvelope = started_envelope(job_id=1, job_type="demo", service_key="platform", attempt=1)

        assert isinstance(envelope.payload, ConcurrentStableDict)
        assert list(envelope.payload.keys())[:2] == ["job_id", "job_type"]
