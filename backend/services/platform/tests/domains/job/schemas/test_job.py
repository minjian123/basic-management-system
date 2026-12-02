"""作业中心接口契约（Kiwi 3266）：目录条目与投影条目的字段口径。

两条口径必须锁住：
- `SnowflakeIdStr`：入参接受字符串、模型内是 int、序列化回字符串（前端 38 位精度问题）；
- 分页响应：`list` 是插入序并发集合、`total / page / size` 原样回显。
"""

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.job import SysJobMonitor, SysJobType
from bms_platform.domains.job.schemas.job import (
    JobMonitorItem,
    JobMonitorPage,
    JobTypeItem,
    JobTypePage,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3266)


def _job_type_row() -> SysJobType:
    """构造一条未落库的目录行（模型实例即可，契约按属性取值）。"""
    return SysJobType(
        job_type="platform.demo",
        service_key="platform",
        domain_key="job",
        handler="bms_platform.domains.job.jobs:JobMonitorConsumer",
        description="演示",
        timeout_seconds=60,
        max_attempts=2,
        backoff_seconds=5,
        concurrency=3,
        payload_version="1.0.0",
        status="enabled",
        source="platform",
        content_hash="0" * 64,
    )


class TestJobTypeItem(PlatformUnitCase):
    """作业类型目录条目。"""

    async def test_reads_from_model_attributes(self) -> None:
        """从 ORM 行按属性取值，十一个字段一一对应。"""
        item = JobTypeItem.model_validate(_job_type_row())

        assert item.job_type == "platform.demo"
        assert item.service_key == "platform"
        assert item.domain_key == "job"
        assert item.timeout_seconds == 60
        assert item.max_attempts == 2
        assert item.concurrency == 3
        assert item.source == "platform"

    async def test_requires_job_type(self) -> None:
        """缺作业类型即拒收。"""
        row = _job_type_row()
        row.job_type = None  # type: ignore[assignment]

        with pytest.raises(ValidationError):
            JobTypeItem.model_validate(row)


class TestJobTypePage(PlatformUnitCase):
    """作业类型分页响应。"""

    async def test_keeps_list_and_page_fields(self) -> None:
        """列表保序、total / page / size 原样回显。"""
        page = JobTypePage(
            list=ConcurrentStableList((JobTypeItem.model_validate(_job_type_row()),)),
            total=7,
            page=2,
            size=20,
        )

        assert len(page.list) == 1
        assert page.total == 7
        assert page.page == 2
        assert page.size == 20


class TestJobMonitorItem(PlatformUnitCase):
    """作业监控投影条目。"""

    def _row(self, **overrides: object) -> SysJobMonitor:
        """构造一条未落库的投影行。"""
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "job_id": 9_000_000_000_000_000_001,
                "service_key": "platform",
                "job_type": "platform.import.execute",
                "tenant_id": 9_000_000_000_000_000_002,
                "status": "running",
                "progress_done": 5,
                "progress_total": 10,
                "attempts": 1,
                "error": None,
                "submitted_at": None,
                "started_at": None,
                "finished_at": None,
                "last_event_at": datetime(2026, 1, 1, tzinfo=None),
            }
        )
        base.update(overrides)
        return SysJobMonitor(**base)

    async def test_snowflake_id_in_as_string_out_as_int(self) -> None:
        """雪花主键字符串进、模型内整型。"""
        item = JobMonitorItem.model_validate(
            {
                "job_id": "9000000000000000001",
                "service_key": "platform",
                "job_type": "platform.import.execute",
                "status": "running",
                "progress_done": 0,
                "attempts": 0,
                "last_event_at": datetime(2026, 1, 1, tzinfo=None),
            }
        )

        assert item.job_id == 9_000_000_000_000_000_001
        assert isinstance(item.job_id, int)
        assert item.tenant_id is None
        assert item.progress_total is None
        assert item.status == "running"

    async def test_reads_from_model_attributes(self) -> None:
        """从投影行取全部字段（含可空的总量与错误摘要）。"""
        item = JobMonitorItem.model_validate(self._row())

        assert item.tenant_id == 9_000_000_000_000_000_002
        assert item.progress_done == 5
        assert item.progress_total == 10
        assert item.attempts == 1
        assert item.error is None

    async def test_rejects_non_numeric_job_id(self) -> None:
        """作业标识非数字即拒收。"""
        with pytest.raises(ValidationError):
            JobMonitorItem.model_validate({"job_id": "abc", "service_key": "platform"})


class TestJobMonitorPage(PlatformUnitCase):
    """作业监控分页响应。"""

    async def test_keeps_list_and_page_fields(self) -> None:
        """列表保序、total / page / size 原样回显。"""
        page = JobMonitorPage(list=ConcurrentStableList(), total=0, page=1, size=10)

        assert list(page.list) == []
        assert page.total == 0
        assert page.size == 10
