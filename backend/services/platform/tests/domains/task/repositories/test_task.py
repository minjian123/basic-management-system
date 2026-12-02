"""任务两仓储（Kiwi 3307）：筛选分页、软删过滤与乐观锁更新。

`sys_task` 的唯一约束含 `deleted_at`，PostgreSQL 下 `NULL` 互不相等不去重——所以隔离靠
「任务代码 / 名称按命名空间派生」，不靠约束兜底；分页断言用 `name` 关键字把范围收敛到本用例。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.models.platform.task import TASK_RUN_SUCCESS, TASK_STATUS_DISABLED
from bms_platform.domains.task.repositories.task import TaskLogRepository, TaskRepository
from tests_support.cases import PlatformTenantDbCase
from tests_support.task import seed_task, seed_task_log, utc_now

pytestmark = pytest.mark.kiwi_id(3307)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


class _RepositoryCase(PlatformTenantDbCase):
    """两仓储用例的公共构造。"""

    def tasks(self) -> TaskRepository:
        """任务定义仓储。"""
        return TaskRepository(self.session)

    def logs(self) -> TaskLogRepository:
        """执行记录仓储。"""
        return TaskLogRepository(self.session)

    async def own_task(self, *, suffix: str = "t", status: str = "enabled", cron: str | None = None):
        """造一个本用例的任务定义。"""
        return await seed_task(
            self.session,
            code=self.slug(suffix),
            name=f"{self.slug('name')}-{suffix}",
            status=status,
            cron=cron,
        )


class TestTaskRepository(_RepositoryCase):
    """任务定义仓储。"""

    async def test_get_by_code_and_name_ignore_soft_deleted(self) -> None:
        """按代码 / 名称探测：软删后不可见。"""
        alive = await self.own_task(suffix="alive")
        gone = await self.own_task(suffix="gone")

        assert await self.tasks().get_by_code(str(alive.code)) is not None
        assert await self.tasks().get_by_name(str(alive.name)) is not None

        await self.tasks().soft_delete(int(gone.id))
        assert await self.tasks().get_by_code(str(gone.code)) is None
        assert await self.tasks().get_by_name(str(gone.name)) is None

    async def test_page_filtered_by_name_keyword(self) -> None:
        """名称关键字筛选：只出本用例的两行，按主键倒序、总数同步收敛。"""
        first = await self.own_task(suffix="kw")
        second = await seed_task(
            self.session,
            code=self.slug("kw2"),
            name=f"{self.slug('name')}-kw-extra",
        )

        rows, total = await self.tasks().page_filtered(page=1, size=50, name=f"{self.slug('name')}-kw")

        assert total == 2
        assert [int(row.id) for row in rows] == [int(second.id), int(first.id)]

    async def test_page_filtered_without_filters(self) -> None:
        """两个筛选都不传：按页返回（只断言分页窗口与总量下界）。"""
        await self.own_task(suffix="nofilter")

        rows, total = await self.tasks().page_filtered(page=1, size=2)

        assert total >= 1
        assert len(rows) <= 2

    async def test_page_filtered_by_status_and_empty_filters(self) -> None:
        """状态精确筛选；都不传时按页返回（只做包含性断言）。"""
        enabled = await self.own_task(suffix="st-on")
        disabled = await self.own_task(suffix="st-off", status=TASK_STATUS_DISABLED)

        disabled_rows, disabled_total = await self.tasks().page_filtered(
            page=1, size=50, name=f"{self.slug('name')}-st-off", status=TASK_STATUS_DISABLED
        )
        enabled_rows, enabled_total = await self.tasks().page_filtered(
            page=1, size=50, name=f"{self.slug('name')}-st-on", status="enabled"
        )

        assert disabled_total == 1
        assert [int(row.id) for row in disabled_rows] == [int(disabled.id)]
        assert enabled_total == 1
        assert [int(row.id) for row in enabled_rows] == [int(enabled.id)]

    async def test_update_checked_success_and_version_bump(self) -> None:
        """带乐观锁的更新：命中即版本 +1 并写入新值。"""
        task = await self.own_task(suffix="upd")
        task_id = int(task.id)

        assert await self.tasks().update_checked(task_id, expected_version=1, now=_NOW, remark="改过") is True
        reloaded = await self.tasks().get(task_id)

        assert reloaded is not None
        assert reloaded.version == 2
        assert reloaded.remark == "改过"

    async def test_update_checked_rejects_stale_version_and_missing(self) -> None:
        """版本不匹配 / 记录不存在 / 已软删，三种都返回 False。"""
        task = await self.own_task(suffix="stale")
        task_id = int(task.id)

        assert await self.tasks().update_checked(task_id, expected_version=99, now=_NOW, remark="x") is False
        assert (
            await self.tasks().update_checked(9_000_000_000_000_000_001, expected_version=1, now=_NOW, remark="x")
            is False
        )

        await self.tasks().soft_delete(task_id)
        assert await self.tasks().update_checked(task_id, expected_version=1, now=_NOW, remark="x") is False


class TestTaskLogRepository(_RepositoryCase):
    """执行记录仓储。"""

    async def test_page_by_task_orders_by_started_at_desc(self) -> None:
        """按任务取记录：开始时间倒序、主键兜底，总数只算本任务。"""
        task = await self.own_task(suffix="log")
        task_id = int(task.id)
        old = await seed_task_log(
            self.session,
            task_id=task_id,
            status=TASK_RUN_SUCCESS,
            started_at=utc_now() - timedelta(minutes=10),
        )
        new = await seed_task_log(
            self.session,
            task_id=task_id,
            status=TASK_RUN_SUCCESS,
            started_at=utc_now() - timedelta(minutes=1),
        )

        rows, total = await self.logs().page_by_task(task_id=task_id, page=1, size=10)

        assert total == 2
        assert [int(row.id) for row in rows] == [int(new.id), int(old.id)]

    async def test_page_by_task_isolated_between_tasks(self) -> None:
        """不同任务的记录互不可见。"""
        first = await self.own_task(suffix="iso1")
        second = await self.own_task(suffix="iso2")
        await seed_task_log(self.session, task_id=int(first.id), started_at=utc_now())

        rows, total = await self.logs().page_by_task(task_id=int(second.id), page=1, size=10)

        assert total == 0
        assert list(rows) == []

    async def test_page_by_task_paginates(self) -> None:
        """分页：第二页只剩一条（每页 1 条、共 2 条）。"""
        task = await self.own_task(suffix="page")
        task_id = int(task.id)
        await seed_task_log(self.session, task_id=task_id, started_at=utc_now() - timedelta(minutes=2))
        await seed_task_log(self.session, task_id=task_id, started_at=utc_now() - timedelta(minutes=1))

        second_page, total = await self.logs().page_by_task(task_id=task_id, page=2, size=1)

        assert total == 2
        assert len(second_page) == 1

    async def test_logs_of_all_statuses_are_visible(self) -> None:
        """执行记录不区分状态（终态与运行中都列示）。"""
        task = await self.own_task(suffix="status")
        task_id = int(task.id)
        await seed_task_log(self.session, task_id=task_id, status="running", started_at=utc_now())

        rows, total = await self.logs().page_by_task(task_id=task_id, page=1, size=10)

        assert total == 1
        assert rows[0].status == "running"


class TestSoftDeleteFiltering(_RepositoryCase):
    """软删后的清单过滤（列表口径）。"""

    async def test_soft_deleted_task_not_in_page(self) -> None:
        """软删的任务不出现在筛选结果里。"""
        task = await self.own_task(suffix="hidden")
        await self.tasks().soft_delete(int(task.id))

        rows, total = await self.tasks().page_filtered(page=1, size=50, name=f"{self.slug('name')}-hidden")

        assert total == 0
        assert list(rows) == []
