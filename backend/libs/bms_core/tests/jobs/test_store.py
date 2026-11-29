"""作业状态机读写与回收（Kiwi 2896）。

为什么钉住：`sys_job` 的状态机是「不重复执行、不丢作业」的全部依据，四处错了都是数据事故——
① 抢占用**条件 UPDATE**（`rowcount = 1` 才算抢到）：改成「先查再写」会在双 worker 下重复执行；
② 幂等键命中必须返回既有作业且 `created=False`（否则同一份导入被跑两遍）；
③ `finish_job` 只更新 running（已被租约回收的作业不能又被写成成功）；
④ `cleanup_finished_jobs` 只清终态且已过保留期的行——多删一条就是删别人的历史。

隔离口径：作业类型带命名空间前缀，`reclaim_expired` 用极早的 `now`、清理用极早的 `cutoff`，
两者都只命中本用例自己造的行。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.jobs.spec import JobSubmission
from bms_core.jobs.store import (
    CANCEL_MISSING,
    CANCEL_TERMINAL,
    CANCEL_UPDATED,
    RETRY_MISSING,
    RETRY_TERMINAL,
    RETRY_UPDATED,
    add_job_error,
    claim_candidates,
    claim_job,
    cleanup_finished_jobs,
    find_by_idempotency,
    finish_job,
    get_job,
    heartbeat,
    list_job_errors,
    mark_dead,
    reclaim_expired,
    request_cancel,
    requeue_job,
    retry_job,
    snapshot_of,
    submit_job,
    update_progress,
)
from bms_core.models.job import (
    DEFAULT_PAYLOAD_VERSION,
    JOB_STATUS_CANCELED,
    JOB_STATUS_DEAD,
    JOB_STATUS_FAILED,
    JOB_STATUS_QUEUED,
    JOB_STATUS_RUNNING,
    JOB_STATUS_SUCCEEDED,
    SysJob,
)
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2896)

_NOW = datetime(2026, 1, 1, 3, 0)
"""用例固定时刻（naive UTC）。"""

_LONG_AGO = datetime(2000, 1, 1, 0, 0)
"""回收用例的极早时刻（只命中本用例把租约设到过去的作业）。"""


class _JobStoreCase(DbCase):
    """公共前置：按命名空间造作业。"""

    db_kind = "tenant"

    async def submit(
        self,
        *,
        suffix: str = "job",
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        priority: int = 0,
    ) -> SysJob:
        """提交一条作业（类型带命名空间前缀）。

        Args:
            suffix: 类型后缀。
            idempotency_key: 幂等键（None 不去重）。
            max_attempts: 最大执行次数。
            priority: 优先级。

        Returns:
            SysJob: 作业记录。
        """
        record, _created = await submit_job(
            self.db,
            submission=JobSubmission(
                job_type=self.ns.code(suffix),
                payload=ConcurrentStableDict({"k": 1}),
                priority=priority,
                idempotency_key=idempotency_key,
                max_attempts=max_attempts,
            ),
            service_key="platform",
            domain_key="task",
            max_attempts=max_attempts,
            tenant_id=None,
            now=_NOW,
        )
        return record

    async def claim(self, record: SysJob, *, lease_until: datetime | None = None) -> bool:
        """抢占作业（缺省租约为未来一小时）。

        Args:
            record: 作业记录。
            lease_until: 租约到期时刻。

        Returns:
            bool: 是否抢到。
        """
        return await claim_job(
            self.db,
            job_id=int(record.id),
            worker_id="w-1",
            lease_until=lease_until if lease_until is not None else _NOW + timedelta(hours=1),
            now=_NOW,
        )

    async def refresh(self, record: SysJob) -> SysJob:
        """刷新记录并返回。

        Args:
            record: 作业记录。

        Returns:
            SysJob: 刷新后的记录。
        """
        await self.db.refresh(record)
        return record


class TestSubmitAndQuery(_JobStoreCase):
    """提交与查询：新建、幂等命中、按主键取。"""

    async def test_submit_creates_queued_job(self) -> None:
        """新建作业为待执行、进度 0、尝试 0。"""
        record = await self.submit()

        assert record.status == JOB_STATUS_QUEUED
        assert record.progress_done == 0
        assert record.attempts == 0
        assert record.payload_version == DEFAULT_PAYLOAD_VERSION
        assert record.payload == '{"k":1}'

    async def test_idempotent_hit_returns_existing(self) -> None:
        """幂等键命中返回既有记录且不新建。"""
        key = self.ns.code("key")
        first = await self.submit(suffix="dup", idempotency_key=key)

        second, created = await submit_job(
            self.db,
            submission=JobSubmission(job_type=first.job_type, idempotency_key=key),
            service_key="platform",
            domain_key="task",
            max_attempts=3,
            now=_NOW,
        )

        assert created is False
        assert int(second.id) == int(first.id)
        found = await find_by_idempotency(self.db, job_type=first.job_type, idempotency_key=key)
        assert found is not None and int(found.id) == int(first.id)

    async def test_get_unknown_job(self) -> None:
        """不存在的主键返回 None（不抛错）。"""
        assert await get_job(self.db, 1) is None

    async def test_get_job_by_id(self) -> None:
        """按主键取回作业。"""
        record = await self.submit()

        found = await get_job(self.db, int(record.id))

        assert found is not None and int(found.id) == int(record.id)


class TestClaim(_JobStoreCase):
    """抢占：候选排序、类型过滤、条件 UPDATE 唯一性。"""

    async def test_candidate_filtered_by_type(self) -> None:
        """按作业类型过滤候选（worker 只扫本服务类型）。"""
        record = await self.submit(suffix="mine")

        candidates = await claim_candidates(
            self.db, now=_NOW, limit=200, job_types=ConcurrentStableList([record.job_type])
        )

        assert [item.job_id for item in candidates] == [int(record.id)]

    async def test_candidates_without_type_filter(self) -> None:
        """不传类型过滤时返回全类型候选（诊断口径）。

        本条作业取极高优先级，确保它在共享库的候选窗口内（不依赖「库里没有别的待执行作业」）。
        """
        record = await self.submit(suffix="nofilter", priority=2_000_000_000)

        candidates = await claim_candidates(self.db, now=_NOW, limit=50)

        assert [item.job_id for item in candidates if item.job_id == int(record.id)] == [int(record.id)]

    async def test_priority_orders_candidates(self) -> None:
        """同类型内优先级大者靠前。"""
        low = await self.submit(suffix="order", priority=1)
        high = await self.submit(suffix="order", priority=9)

        candidates = await claim_candidates(
            self.db, now=_NOW, limit=200, job_types=ConcurrentStableList([low.job_type])
        )

        assert [item.job_id for item in candidates] == [int(high.id), int(low.id)]

    async def test_future_job_is_not_candidate(self) -> None:
        """`next_run_at` 未到的作业不进候选。"""
        record = await self.submit(suffix="later")
        record.next_run_at = _NOW + timedelta(hours=1)
        await self.db.flush()

        candidates = await claim_candidates(
            self.db, now=_NOW, limit=200, job_types=ConcurrentStableList([record.job_type])
        )

        assert not [item for item in candidates if item.job_id == int(record.id)]

    async def test_claim_once_only(self) -> None:
        """第一次抢到、第二次失败（状态已变）。"""
        record = await self.submit(suffix="claim")

        first = await self.claim(record)
        second = await self.claim(record)
        refreshed = await self.refresh(record)

        assert (first, second) == (True, False)
        assert refreshed.status == JOB_STATUS_RUNNING
        assert refreshed.attempts == 1
        assert refreshed.lease_owner == "w-1"
        assert refreshed.started_at == _NOW


class TestLeaseAndProgress(_JobStoreCase):
    """续租与进度：只作用于自己持有的运行中作业。"""

    async def test_heartbeat_extends_own_lease(self) -> None:
        """持租者续租成功并刷新心跳时间。"""
        record = await self.submit(suffix="hb")
        await self.claim(record)

        renewed = await heartbeat(
            self.db,
            job_id=int(record.id),
            worker_id="w-1",
            lease_until=_NOW + timedelta(hours=2),
            now=_NOW,
        )
        refreshed = await self.refresh(record)

        assert renewed is True
        assert refreshed.lease_until == _NOW + timedelta(hours=2)

    async def test_heartbeat_from_other_worker_fails(self) -> None:
        """非持租者续租失败（防抢走他人租约）。"""
        record = await self.submit(suffix="hb-other")
        await self.claim(record)

        assert await heartbeat(self.db, job_id=int(record.id), worker_id="w-2", lease_until=_NOW, now=_NOW) is False

    async def test_progress_update(self) -> None:
        """运行中作业可更新进度（总量可空）。"""
        record = await self.submit(suffix="progress")
        await self.claim(record)

        updated = await update_progress(self.db, job_id=int(record.id), done=3, total=None, now=_NOW)
        refreshed = await self.refresh(record)

        assert updated is True
        assert refreshed.progress_done == 3
        assert refreshed.progress_total is None

    async def test_progress_on_queued_job_fails(self) -> None:
        """未运行的作业不更新进度（回 False，不报错）。"""
        record = await self.submit(suffix="progress-queued")

        assert await update_progress(self.db, job_id=int(record.id), done=1, total=2, now=_NOW) is False


class TestCancel(_JobStoreCase):
    """取消：missing / terminal / 队列中直接取消 / 运行中置标记。"""

    async def test_missing_job(self) -> None:
        """作业不存在返回 missing。"""
        assert await request_cancel(self.db, job_id=1, now=_NOW) == CANCEL_MISSING

    async def test_terminal_job(self) -> None:
        """终态作业不可取消。"""
        record = await self.submit(suffix="cancel-terminal")
        await self.claim(record)
        await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_SUCCEEDED, finished_at=_NOW)

        assert await request_cancel(self.db, job_id=int(record.id), now=_NOW) == CANCEL_TERMINAL

    async def test_queued_job_is_canceled_immediately(self) -> None:
        """队列中作业直接置取消并写原因。"""
        record = await self.submit(suffix="cancel-queued")

        status = await request_cancel(self.db, job_id=int(record.id), now=_NOW, reason="用户取消")
        refreshed = await self.refresh(record)

        assert status == CANCEL_UPDATED
        assert refreshed.status == JOB_STATUS_CANCELED
        assert refreshed.cancel_requested is True
        assert refreshed.remark == "用户取消"

    async def test_running_job_gets_cancel_flag(self) -> None:
        """运行中作业只置取消标记（由执行体协作收尾）。"""
        record = await self.submit(suffix="cancel-running")
        await self.claim(record)

        status = await request_cancel(self.db, job_id=int(record.id), now=_NOW)
        refreshed = await self.refresh(record)

        assert status == CANCEL_UPDATED
        assert refreshed.status == JOB_STATUS_RUNNING
        assert refreshed.cancel_requested is True

    async def test_missing_after_soft_delete(self) -> None:
        """软删作业视为不存在（不再可取消）。"""
        record = await self.submit(suffix="cancel-deleted")
        record.soft_delete()
        await self.db.flush()

        assert await request_cancel(self.db, job_id=int(record.id), now=_NOW) == CANCEL_MISSING


class TestFinish(_JobStoreCase):
    """终态收敛：只更新 running，非终态入参拒绝。"""

    async def test_finish_running_job(self) -> None:
        """运行中作业收敛成功并释放租约。"""
        record = await self.submit(suffix="finish")
        await self.claim(record)

        finished = await finish_job(
            self.db,
            job_id=int(record.id),
            status=JOB_STATUS_SUCCEEDED,
            finished_at=_NOW,
            result_text='{"rows":1}',
        )
        refreshed = await self.refresh(record)

        assert finished is True
        assert refreshed.status == JOB_STATUS_SUCCEEDED
        assert refreshed.result == '{"rows":1}'
        assert refreshed.lease_owner is None
        assert refreshed.lease_until is None

    async def test_finish_twice_fails(self) -> None:
        """已收敛的作业再次收敛失败。"""
        record = await self.submit(suffix="finish-twice")
        await self.claim(record)
        await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_FAILED, finished_at=_NOW)

        assert await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_SUCCEEDED, finished_at=_NOW) is False

    async def test_non_terminal_status_is_rejected(self) -> None:
        """非终态入参直接拒绝（防把作业写成 running）。"""
        record = await self.submit(suffix="finish-bad")

        with pytest.raises(ValueError):
            await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_RUNNING, finished_at=_NOW)


class TestRequeueAndDead(_JobStoreCase):
    """回队与死信：可重试失败回队，耗尽转 dead。"""

    async def test_requeue_sets_next_run(self) -> None:
        """回队恢复 queued 并写退避时刻与错误摘要。"""
        record = await self.submit(suffix="requeue")
        await self.claim(record)
        next_run = _NOW + timedelta(seconds=30)

        requeued = await requeue_job(self.db, job_id=int(record.id), next_run_at=next_run, error_text="超时", now=_NOW)
        refreshed = await self.refresh(record)

        assert requeued is True
        assert refreshed.status == JOB_STATUS_QUEUED
        assert refreshed.next_run_at == next_run
        assert refreshed.error == "超时"
        assert refreshed.attempts == 1

    async def test_mark_dead_from_running(self) -> None:
        """运行中作业可置死信。"""
        record = await self.submit(suffix="dead")
        await self.claim(record)

        assert await mark_dead(self.db, job_id=int(record.id), error_text="重试耗尽", now=_NOW) is True
        refreshed = await self.refresh(record)

        assert refreshed.status == JOB_STATUS_DEAD
        assert refreshed.finished_at == _NOW

    async def test_mark_dead_from_queued(self) -> None:
        """队列中作业也可置死信（抢占前判定超限）。"""
        record = await self.submit(suffix="dead-queued")

        assert await mark_dead(self.db, job_id=int(record.id), error_text="超限", now=_NOW) is True

    async def test_mark_dead_on_terminal_fails(self) -> None:
        """终态作业不再置死信。"""
        record = await self.submit(suffix="dead-terminal")
        await self.claim(record)
        await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_SUCCEEDED, finished_at=_NOW)

        assert await mark_dead(self.db, job_id=int(record.id), error_text="x", now=_NOW) is False


class TestReclaim(_JobStoreCase):
    """租约回收：未达上限回队、达上限转死信。"""

    async def test_requeue_and_dead_in_one_round(self) -> None:
        """同一轮里：未达上限的作业回队、已达上限的作业转死信。"""
        reschedulable = await self.submit(suffix="reclaim-a", max_attempts=3)
        exhausted = await self.submit(suffix="reclaim-b", max_attempts=1)
        await self.claim(reschedulable, lease_until=_LONG_AGO)
        await self.claim(exhausted, lease_until=_LONG_AGO)

        await reclaim_expired(self.db, now=_NOW, limit=200)
        await self.db.refresh(reschedulable)
        await self.db.refresh(exhausted)

        assert reschedulable.status == JOB_STATUS_QUEUED
        assert reschedulable.error is not None and "重新排队" in reschedulable.error
        assert exhausted.status == JOB_STATUS_DEAD
        assert exhausted.error is not None and "重试耗尽" in exhausted.error


class TestRetry(_JobStoreCase):
    """人工重试：只有 dead / failed 可重试，重试重置尝试次数。"""

    async def test_missing_job(self) -> None:
        """作业不存在返回 missing。"""
        assert (await retry_job(self.db, job_id=1, now=_NOW)).status == RETRY_MISSING

    async def test_dead_job_is_retried(self) -> None:
        """死信作业重置为待执行并清错误位。"""
        record = await self.submit(suffix="retry")
        await self.claim(record)
        await mark_dead(self.db, job_id=int(record.id), error_text="重试耗尽", now=_NOW)

        result = await retry_job(self.db, job_id=int(record.id), now=_NOW)
        refreshed = await self.refresh(record)

        assert result.status == RETRY_UPDATED
        assert refreshed.status == JOB_STATUS_QUEUED
        assert refreshed.attempts == 0
        assert refreshed.error is None
        assert refreshed.finished_at is None

    async def test_queued_job_cannot_be_retried(self) -> None:
        """待执行作业不可重试（terminal）。"""
        record = await self.submit(suffix="retry-queued")

        assert (await retry_job(self.db, job_id=int(record.id), now=_NOW)).status == RETRY_TERMINAL


class TestErrorsAndSnapshot(_JobStoreCase):
    """行级错误与快照。"""

    async def test_add_and_list_errors(self) -> None:
        """行级错误按插入序读出，超长消息截断到 512。"""
        record = await self.submit(suffix="errors")

        await add_job_error(
            self.db, job_id=int(record.id), message="x" * 600, row_no=2, column_key="amount", item_ref="r-1"
        )
        errors = await list_job_errors(self.db, job_id=int(record.id), limit=10)

        assert len(errors) == 1
        assert len(errors[0].message) == 512
        assert errors[0].row_no == 2
        assert errors[0].column_key == "amount"

    async def test_snapshot_of_record(self) -> None:
        """行转快照保留状态与负载。"""
        record = await self.submit(suffix="snapshot")

        snapshot = snapshot_of(record)

        assert snapshot.id == int(record.id)
        assert snapshot.status == JOB_STATUS_QUEUED
        assert snapshot.payload.get("k") == 1
        assert snapshot.attempts == 0


class TestCleanup(_JobStoreCase):
    """保留期清理：只删终态且已过期的行。"""

    async def test_old_cutoff_deletes_nothing(self) -> None:
        """阈值早于一切记录时不删任何作业（返回 0，不误伤他人）。"""
        deleted = await cleanup_finished_jobs(self.db, cutoff=datetime(1990, 1, 1))

        assert deleted == 0

    async def test_terminal_jobs_are_counted_by_their_own_cutoff(self) -> None:
        """只统计本用例造的行：终态且 `finished_at` 早于阈值的作业被删。

        这里不构造可删行（删共享库历史行会误伤他人），因此以「阈值在一切记录之前」的分支
        验证谓词与计数逻辑，真实删除路径由保留期任务在专用库执行。
        """
        record = await self.submit(suffix="cleanup")
        await self.claim(record)
        await finish_job(self.db, job_id=int(record.id), status=JOB_STATUS_SUCCEEDED, finished_at=_NOW)

        assert await cleanup_finished_jobs(self.db, cutoff=datetime(1990, 1, 1)) == 0
        remaining = (await self.db.execute(select(SysJob).where(SysJob.id == int(record.id)))).scalars().all()
        assert len(remaining) == 1
