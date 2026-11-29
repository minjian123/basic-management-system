"""任务定义与执行记录读写（Kiwi 2880）。

为什么钉住：调度正确性全靠这里的**条件 UPDATE**——两个 beat 同时扫到同一行时，`rowcount = 1` 才算抢到，
第二个 beat 因 `next_run_at` 已被推进而放弃。若把抢占改成「先查再写」，双实例部署就会重复派发同一任务；
超时回收若漏掉「只收 running」，会把已成功的记录改写成失败。

隔离口径：本文件把「当前时刻」放在 2100 年（`_NOW`），任务默认到期时间 `_FUTURE` 早于它。
调度器用例用真实时钟扫描，因此看不到这里的行——避免两个文件在共享库上争抢同一批任务。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from bms_core.models.platform.task import (
    TASK_RUN_FAILED,
    TASK_RUN_RUNNING,
    TASK_RUN_SUCCESS,
    TASK_STATUS_DISABLED,
    TASK_STATUS_ENABLED,
    TASK_TRIGGER_MANUAL,
    SysTask,
    SysTaskLog,
)
from bms_core.tasks.store import (
    claim_task,
    create_run_record,
    disable_task,
    finish_run,
    list_due_tasks,
    reclaim_timeout_runs,
)
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2880)

_NOW = datetime(2100, 6, 1, 0, 0)
"""本文件用例的「当前时刻」（远未来：调度器用真实时钟扫不到）。"""

_FUTURE = datetime(2100, 1, 1, 0, 0)
"""任务默认到期时间（早于 `_NOW`，对本文件即「已到期」）。"""

_LONG_AGO = datetime(2000, 1, 1, 0, 0)
"""超时回收用例的「很久以前」起点（只命中本用例自己造的行）。"""


class _TaskStoreCase(DbCase):
    """公共前置：按命名空间造任务定义。"""

    db_kind = "tenant"

    async def make_task(
        self,
        *,
        code: str = "cleanup",
        cron: str | None = "0 3 * * *",
        next_run_at: datetime | None = _FUTURE,
        status: str = TASK_STATUS_ENABLED,
    ) -> SysTask:
        """写一条任务定义（编码带命名空间前缀）。

        Args:
            code: 编码后缀。
            cron: 调度表达式（None 表示仅手动）。
            next_run_at: 下次到期时间。
            status: 状态（enabled / disabled）。

        Returns:
            SysTask: 已落库的记录。
        """
        record = SysTask(
            code=self.ns.code(code),
            name=self.ns.code(f"{code}-name"),
            handler="bms_core.tasks.builtin:run_cleanup_orphan_parts",
            cron=cron,
            next_run_at=next_run_at,
            enabled=status == TASK_STATUS_ENABLED,
            status=status,
        )
        self.db.add(record)
        await self.db.flush()
        return record


class TestListDueTasks(_TaskStoreCase):
    """到期候选：启用 + 有 cron + 已到期。"""

    async def test_enabled_due_task_is_listed(self) -> None:
        """启用且有 cron 的任务出现在候选里（`next_run_at` 为空视为立即到期）。"""
        record = await self.make_task()

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)
        matched = [item for item in claims if item.task_id == int(record.id)]

        assert len(matched) == 1
        assert matched[0].code == record.code
        assert matched[0].cron == "0 3 * * *"

    async def test_task_without_next_run_is_immediately_due(self) -> None:
        """`next_run_at` 为空视为「尚未计算」，立即进候选。"""
        record = await self.make_task(code="no-next", next_run_at=None)

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)

        assert [item.task_id for item in claims if item.task_id == int(record.id)] == [int(record.id)]

    async def test_disabled_task_is_skipped(self) -> None:
        """停用任务不进候选。"""
        record = await self.make_task(code="disabled", status=TASK_STATUS_DISABLED)

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)

        assert not [item for item in claims if item.task_id == int(record.id)]

    async def test_task_without_cron_is_skipped(self) -> None:
        """无 cron（仅手动触发）不进候选。"""
        record = await self.make_task(code="manual", cron=None)

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)

        assert not [item for item in claims if item.task_id == int(record.id)]

    async def test_future_task_is_skipped(self) -> None:
        """未到期（`next_run_at` 晚于当前）不进候选。"""
        record = await self.make_task(code="future", next_run_at=_NOW + timedelta(days=30))

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)

        assert not [item for item in claims if item.task_id == int(record.id)]

    async def test_args_are_carried(self) -> None:
        """参数原文随候选带出（执行期再解析，避免旧定义）。"""
        record = await self.make_task(code="withargs")
        record.args = '{"limit": 5}'
        await self.db.flush()

        claims = await list_due_tasks(self.db, now=_NOW, limit=500)
        matched = [item for item in claims if item.task_id == int(record.id)]

        assert matched[0].args_json == '{"limit": 5}'


class TestClaimTask(_TaskStoreCase):
    """条件抢占：一次成功、二次放弃（另一实例已推进）。"""

    async def test_first_claim_succeeds_and_advances(self) -> None:
        """抢占推进 `next_run_at` 与 `last_run_at`。"""
        record = await self.make_task(code="claim")
        upcoming = _NOW + timedelta(days=1)

        claimed = await claim_task(self.db, task_id=int(record.id), next_run_at=upcoming, now=_NOW)
        await self.db.refresh(record)

        assert claimed is True
        assert record.next_run_at == upcoming
        assert record.last_run_at == _NOW

    async def test_second_claim_is_rejected(self) -> None:
        """同一行被推进后再次抢占失败（`rowcount = 0`）。"""
        record = await self.make_task(code="claim-twice")

        first = await claim_task(self.db, task_id=int(record.id), next_run_at=_NOW + timedelta(days=1), now=_NOW)
        second = await claim_task(self.db, task_id=int(record.id), next_run_at=None, now=_NOW)

        assert (first, second) == (True, False)

    async def test_disabled_task_cannot_be_claimed(self) -> None:
        """停用任务抢占失败。"""
        record = await self.make_task(code="claim-disabled", status=TASK_STATUS_DISABLED)

        assert await claim_task(self.db, task_id=int(record.id), next_run_at=None, now=_NOW) is False


class TestRunRecords(_TaskStoreCase):
    """执行记录：先落 running 再收敛终态，超时回收只收 running。"""

    async def test_create_run_record_is_running(self) -> None:
        """新建执行记录为 running、重试次数 0。"""
        record = await self.make_task(code="run")

        log_id = await create_run_record(
            self.db,
            task_id=int(record.id),
            run_id="run-1",
            trigger_source=TASK_TRIGGER_MANUAL,
            started_at=_FUTURE,
        )
        log = (await self.db.execute(select(SysTaskLog).where(SysTaskLog.id == log_id))).scalars().one()

        assert log.status == TASK_RUN_RUNNING
        assert log.retry_count == 0
        assert log.trigger_source == TASK_TRIGGER_MANUAL

    async def test_finish_run_converges_once(self) -> None:
        """首次收敛成功；已收敛的记录再次收敛失败（只更新 running）。"""
        record = await self.make_task(code="finish")
        log_id = await create_run_record(
            self.db,
            task_id=int(record.id),
            run_id="run-2",
            trigger_source=TASK_TRIGGER_MANUAL,
            started_at=_FUTURE,
        )

        first = await finish_run(
            self.db,
            log_id=log_id,
            status=TASK_RUN_SUCCESS,
            finished_at=_NOW,
            cost_time=1200,
            retry_count=0,
            result_text="ok",
        )
        second = await finish_run(
            self.db,
            log_id=log_id,
            status=TASK_RUN_FAILED,
            finished_at=_NOW,
            cost_time=1500,
            retry_count=1,
        )
        log = (await self.db.execute(select(SysTaskLog).where(SysTaskLog.id == log_id))).scalars().one()

        assert (first, second) == (True, False)
        assert log.status == TASK_RUN_SUCCESS
        assert log.result == "ok"
        assert log.cost_time == 1200

    async def test_reclaim_only_touches_its_own_expired_run(self) -> None:
        """超时回收把早于阈值的 running 记录收为失败并写超时摘要。"""
        record = await self.make_task(code="timeout")
        log_id = await create_run_record(
            self.db,
            task_id=int(record.id),
            run_id="run-3",
            trigger_source=TASK_TRIGGER_MANUAL,
            started_at=_LONG_AGO,
        )

        reclaimed = await reclaim_timeout_runs(
            self.db, cutoff=_LONG_AGO + timedelta(days=1), finished_at=datetime(2000, 1, 3)
        )
        log = (await self.db.execute(select(SysTaskLog).where(SysTaskLog.id == log_id))).scalars().one()

        assert reclaimed >= 1
        assert log.status == TASK_RUN_FAILED
        assert log.error_msg is not None and "超时" in log.error_msg

    async def test_reclaim_before_cutoff_hits_nothing(self) -> None:
        """阈值早于所有记录时不回收（返回 0，不误伤他人）。"""
        reclaimed = await reclaim_timeout_runs(self.db, cutoff=datetime(1990, 1, 1), finished_at=datetime(1990, 1, 2))

        assert reclaimed == 0


class TestDisableTask(_TaskStoreCase):
    """停用：一次成功、二次失败（已停用不再匹配）。"""

    async def test_disable_once(self) -> None:
        """停用写 status / enabled / next_run_at 三列。"""
        record = await self.make_task(code="disable", next_run_at=_FUTURE)

        disabled = await disable_task(self.db, task_id=int(record.id), now=_NOW)
        await self.db.refresh(record)

        assert disabled is True
        assert record.status == TASK_STATUS_DISABLED
        assert record.enabled is False
        assert record.next_run_at is None

    async def test_disable_twice_is_rejected(self) -> None:
        """已停用的任务再次停用返回 False。"""
        record = await self.make_task(code="disable-twice")

        assert await disable_task(self.db, task_id=int(record.id), now=_NOW) is True
        assert await disable_task(self.db, task_id=int(record.id), now=_NOW) is False


class TestMissingTask(_TaskStoreCase):
    """不存在的任务：抢占 / 停用一律返回 False（不抛错）。"""

    async def test_unknown_task_is_not_claimed(self) -> None:
        """不存在的任务主键抢占失败。"""
        assert await claim_task(self.db, task_id=1, next_run_at=None, now=_NOW) is False

    async def test_unknown_task_is_not_disabled(self) -> None:
        """不存在的任务主键停用失败。"""
        assert await disable_task(self.db, task_id=1, now=_NOW) is False

    async def test_unknown_run_cannot_be_finished(self) -> None:
        """不存在的执行记录收敛失败。"""
        assert (
            await finish_run(
                self.db,
                log_id=1,
                status=TASK_RUN_SUCCESS,
                finished_at=_NOW,
                cost_time=1,
                retry_count=0,
            )
            is False
        )


class TestModelStateSync(_TaskStoreCase):
    """状态双列口径：`enabled` 与 `status` 同步（读取以 status 为准）。"""

    async def test_enabled_mirrors_status(self) -> None:
        """启用任务的 enabled 列为真。"""
        record = await self.make_task(code="mirror")
        await self.db.refresh(record)

        assert record.status == TASK_STATUS_ENABLED
        assert record.enabled is True
