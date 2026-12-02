"""回收站超期清理作业（Kiwi 3284）：汇总透传与失败可重试。

作业体只是把服务层的汇总翻译成 `JobResult`：全部表成功 → `succeeded`；任一张表失败 →
`failed(retryable=True)`（清理幂等，下一轮可继续），并把汇总原样写进 output 供平台看板取数。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import get_settings
from bms_core.jobs.base import JobResult
from bms_core.models.platform.role import SysRole
from bms_core.recycle.engine import RecycleEngine
from bms_platform.domains.recycle.jobs import RecyclePurgeJob
from tests_support.cases import PlatformTenantSessionCase
from tests_support.job import job_context
from tests_support.recycle import days_ago, mark_deleted

pytestmark = pytest.mark.kiwi_id(3284)

_JOB_TYPE = "platform.recycle.purge"


class TestRecyclePurgeJob(PlatformTenantSessionCase):
    """清理作业。"""

    def ctx(self, *, job_id: int = 1) -> object:
        """构造作业上下文（会话即租户库）。"""
        return job_context(self.session, job_id=job_id, job_type=_JOB_TYPE, db_key="tenant_demo")

    async def test_success_returns_summary(self) -> None:
        """全部表成功：回 `succeeded` 与三字段汇总，超期行被清理。"""
        expired = await self.create_role(suffix="job-old")
        await mark_deleted(self.session, expired, at=days_ago(40))

        result = await RecyclePurgeJob().run(self.ctx())  # type: ignore[arg-type]
        gone = await self.session.get(SysRole, int(str(expired.id)), populate_existing=True)

        assert isinstance(result, JobResult)
        assert result.status == "succeeded"
        assert result.output is not None
        assert {"tables", "deleted", "failed"} <= set(result.output)
        # 清理是全局扫描：并行档里别的清理作业可能抢先处置同一行，故只断言「不在了」这一状态性质
        assert gone is None

    async def test_table_failure_returns_retryable_failed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """任一张表失败：回 `failed` 且可重试（清理幂等）。"""
        original = RecycleEngine.purge_table

        async def always_fail(
            engine: RecycleEngine,
            table_name: str,
            *,
            cutoff: object = None,
            batch_size: int | None = None,
            max_rows: int | None = None,
        ) -> object:
            del engine, table_name, cutoff, batch_size, max_rows
            raise RuntimeError("注入的全表失败")

        monkeypatch.setattr(RecycleEngine, "purge_table", always_fail)

        result = await RecyclePurgeJob().run(self.ctx(job_id=2))  # type: ignore[arg-type]

        assert original is not None
        assert result.status == "failed"
        assert result.retryable is True
        assert result.output is not None
        assert int(str(result.output["failed"])) >= 1
        assert get_settings().recycle_options.retention_days == 30
