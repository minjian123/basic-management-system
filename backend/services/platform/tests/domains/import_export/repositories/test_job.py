"""导入作业读侧仓储（Kiwi 3276）：作业 / 错误明细 / 过期扫描。

仓储全在**租户库**（`sys_job` / `sys_job_error`），只做读；用例只造自己的行：
作业的 `idempotency_key` 与错误明细的主键都按命名空间派生。
"""

from __future__ import annotations

import pytest

from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_SUCCEEDED, SysJob
from bms_platform.domains.import_export.repositories.job import ImportJobRepository
from tests_support.cases import PlatformTenantDbCase
from tests_support.import_export import seed_job, seed_job_error
from tests_support.recycle import days_ago

pytestmark = pytest.mark.kiwi_id(3276)


class TestImportJobRepository(PlatformTenantDbCase):
    """作业读侧。"""

    def repo(self) -> ImportJobRepository:
        """构造仓储。"""
        return ImportJobRepository(self.session)

    async def test_get_job_hits_and_misses(self) -> None:
        """按主键取作业：命中与未命中。"""
        row = await seed_job(self.session, idempotency_key=self.ns.code("job"), job_type=self.slug("rtype"))

        hit = await self.repo().get_job(int(row.id))

        assert hit is not None
        assert hit.job_type == row.job_type
        assert await self.repo().get_job(int(row.id) + 10_000) is None

    async def test_lists_errors_in_row_order(self) -> None:
        """错误明细按行号升序返回；`limit / offset` 生效。"""
        job = await seed_job(self.session, idempotency_key=self.ns.code("job-err"), job_type=self.slug("rtype-err"))
        await seed_job_error(self.session, job_id=int(job.id), row_no=5, message="第五行")
        await seed_job_error(self.session, job_id=int(job.id), row_no=3, message="第三行")

        limited = await self.repo().list_errors(int(job.id), limit=1)
        shifted = await self.repo().list_errors(int(job.id), limit=1, offset=1)
        everything = await self.repo().list_all_errors(int(job.id))
        count = await self.repo().count_errors(int(job.id))

        assert [item.row_no for item in limited] == [3]
        assert [item.row_no for item in shifted] == [5]
        assert [item.row_no for item in everything] == [3, 5]
        assert count == 2

    async def test_lists_only_succeeded_before_cutoff(self) -> None:
        """过期扫描只取「成功终态 + 完成时间早于阈值」的作业，按完成时间升序。"""
        job_type = self.slug("rtype-expired")
        old = await seed_job(
            self.session,
            idempotency_key=self.ns.code("job-old"),
            job_type=job_type,
            status=JOB_STATUS_SUCCEEDED,
            finished_at=days_ago(90),
        )
        fresh = await seed_job(
            self.session,
            idempotency_key=self.ns.code("job-fresh"),
            job_type=job_type,
            status=JOB_STATUS_SUCCEEDED,
            finished_at=days_ago(1),
        )
        failed = await seed_job(
            self.session,
            idempotency_key=self.ns.code("job-failed"),
            job_type=job_type,
            status=JOB_STATUS_FAILED,
            finished_at=days_ago(90),
        )

        rows = await self.repo().list_succeeded_before(job_type, days_ago(30), limit=50)
        ids = [int(row.id) for row in rows]

        assert ids == [int(old.id)]
        assert int(fresh.id) not in ids
        assert int(failed.id) not in ids

    async def test_expired_batch_paging(self) -> None:
        """分批推进：`limit=1` 时两次取到不同作业。"""
        job_type = self.slug("rtype-page")
        first = await seed_job(
            self.session,
            idempotency_key=self.ns.code("job-p1"),
            job_type=job_type,
            status=JOB_STATUS_SUCCEEDED,
            finished_at=days_ago(90),
        )
        second = await seed_job(
            self.session,
            idempotency_key=self.ns.code("job-p2"),
            job_type=job_type,
            status=JOB_STATUS_SUCCEEDED,
            finished_at=days_ago(80),
        )

        page_one = await self.repo().list_succeeded_before(job_type, days_ago(30), limit=1, offset=0)
        page_two = await self.repo().list_succeeded_before(job_type, days_ago(30), limit=1, offset=1)

        assert [int(row.id) for row in page_one] == [int(first.id)]
        assert [int(row.id) for row in page_two] == [int(second.id)]
        assert isinstance(page_one[0], SysJob)
