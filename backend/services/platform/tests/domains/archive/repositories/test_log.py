"""归档执行记录仓储（Kiwi 3249）：分页筛选、新增取主键、终态回写、超时回收与待清理处置。

`sys_archive_log` 在**平台库**，唯一约束 `(batch_key, deleted_at)`——`batch_key` 由造数助手带 uuid
后缀，天然不撞；其余筛选（策略 / 表名 / 目标 / 状态 / 时间窗）全部按命名空间派生值收敛。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_platform.domains.archive.repositories.log import ArchiveLogRepository
from tests_support.archive import seed_log, utc_now
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3249)


class _LogRepoCase(PlatformDbCase):
    """仓储用例公共构造。"""

    def repo(self) -> ArchiveLogRepository:
        """真库仓储。"""
        return ArchiveLogRepository(self.session)


class TestLogLookupAndAdd(_LogRepoCase):
    """按主键取与新增。"""

    async def test_add_returns_primary_key(self) -> None:
        """新增即 flush 取到主键；软删后取不到。"""
        table_name = self.slug("log-add")

        row = await seed_log(self.session, table_name=table_name, archived_count=1)
        hit = await self.repo().get(int(row.id))
        row.soft_delete()
        await self.session.commit()
        miss = await self.repo().get(int(row.id))

        assert hit is not None
        assert int(hit.id) == int(row.id)
        assert miss is None

    async def test_get_missing(self) -> None:
        """未命中返回 None。"""
        assert await self.repo().get(9_000_000_000_000_000_002) is None


class TestLogPage(_LogRepoCase):
    """分页筛选与排序。"""

    async def test_page_filters_by_table_and_status(self) -> None:
        """表名 + 状态筛选收敛到一行，按开始时间倒序。"""
        table_name = self.slug("log-page")
        now = utc_now()
        await seed_log(self.session, table_name=table_name, status="success", started_at=now - timedelta(hours=2))
        await seed_log(self.session, table_name=table_name, status="failed", started_at=now - timedelta(hours=1))

        rows, total = await self.repo().page(page=1, size=10, table_name=table_name, status="failed")

        assert total == 1
        assert rows[0].table_name == table_name
        assert rows[0].status == "failed"

    async def test_page_filters_by_policy_target_and_window(self) -> None:
        """策略主键 + 目标 + 开始时间窗三类筛选。"""
        table_name = self.slug("log-page-more")
        now = utc_now()
        policy_id = 9_000_000_000_000_000_010
        await seed_log(
            self.session,
            table_name=table_name,
            policy_id=policy_id,
            target="minio",
            started_at=now - timedelta(minutes=5),
        )
        await seed_log(
            self.session,
            table_name=table_name,
            policy_id=policy_id,
            target="archive_db",
            started_at=now - timedelta(days=1),
        )

        rows, total = await self.repo().page(
            page=1,
            size=10,
            policy_id=policy_id,
            table_name=table_name,
            target="minio",
            started_from=now - timedelta(hours=1),
            started_to=now,
        )

        assert total == 1
        assert rows[0].target == "minio"

    async def test_page_orders_newest_first(self) -> None:
        """同一策略的两条记录按开始时间倒序。"""
        table_name = self.slug("log-order")
        now = utc_now()
        await seed_log(self.session, table_name=table_name, started_at=now - timedelta(hours=3))
        await seed_log(self.session, table_name=table_name, started_at=now - timedelta(hours=1))

        rows, _total = await self.repo().page(page=1, size=10, table_name=table_name)

        assert [row.started_at for row in rows] == sorted((row.started_at for row in rows), reverse=True)


class TestLogFinish(_LogRepoCase):
    """终态回写与执行中判定。"""

    async def test_finish_writes_all_terminal_fields(self) -> None:
        """终态回写：状态 / 结束时间 / 耗时 / 条数 / 错误 / 明细 / 文件 key / 保留到期。"""
        row = await seed_log(self.session, table_name=self.slug("log-finish"), status="running")
        now = utc_now()
        repo = self.repo()

        await repo.finish(
            int(row.id),
            status="failed",
            finished_at=now,
            cost_time=12,
            archived_count=7,
            error_msg="失败摘要",
            detail='{"k": 1}',
            file_key="archive/x.ndjson.gz",
            retention_until=now + timedelta(days=180),
        )
        await self.session.commit()
        stored = await repo.get(int(row.id))

        assert stored is not None
        assert stored.status == "failed"
        assert stored.cost_time == 12
        assert stored.archived_count == 7
        assert stored.error_msg == "失败摘要"
        assert stored.detail == '{"k": 1}'
        assert stored.file_key == "archive/x.ndjson.gz"
        assert stored.retention_until is not None

    async def test_finish_keeps_file_fields_when_absent(self) -> None:
        """未给文件 key / 保留期时不覆盖原值（平台级批次无冷化文件）。"""
        row = await seed_log(self.session, table_name=self.slug("log-finish-keep"), status="running")
        repo = self.repo()

        await repo.finish(int(row.id), status="success", finished_at=utc_now(), cost_time=1, archived_count=0)
        await self.session.commit()
        stored = await repo.get(int(row.id))

        assert stored is not None
        assert stored.file_key is None
        assert stored.retention_until is None

    async def test_finish_missing_row_is_noop(self) -> None:
        """记录不存在时静默返回（回收路径可能已被他人处理）。"""
        await self.repo().finish(
            9_000_000_000_000_000_003,
            status="success",
            finished_at=utc_now(),
            cost_time=0,
            archived_count=0,
        )

    async def test_running_flag(self) -> None:
        """`running` 判定只看未删的 `running` 行。"""
        policy_id = 9_000_000_000_000_000_011
        row = await seed_log(self.session, table_name=self.slug("log-running"), policy_id=policy_id, status="running")

        assert await self.repo().running(policy_id) is True
        row.status = "success"
        await self.session.commit()
        assert await self.repo().running(policy_id) is False


class TestLogReclaimAndCleanup(_LogRepoCase):
    """超时回收与待清理处置。"""

    async def test_reclaim_stale_marks_failed(self) -> None:
        """超时 `running` 行回收为失败（写错误摘要与结束时间），新的不动。"""
        now = utc_now()
        stale = await seed_log(
            self.session, table_name=self.slug("log-stale"), status="running", started_at=now - timedelta(hours=5)
        )
        fresh = await seed_log(
            self.session, table_name=self.slug("log-fresh"), status="running", started_at=now - timedelta(minutes=1)
        )

        reclaimed = await self.repo().reclaim_stale(now - timedelta(hours=1))
        await self.session.commit()
        stale_row = await self.repo().get(int(stale.id))
        fresh_row = await self.repo().get(int(fresh.id))

        assert reclaimed >= 1
        assert stale_row is not None
        assert stale_row.status == "failed"
        assert stale_row.error_msg is not None
        assert stale_row.finished_at is not None
        assert fresh_row is not None
        assert fresh_row.status == "running"

    async def test_pending_cleanup_and_mark_disposed(self) -> None:
        """待清理只取到期且未处置的冷化记录；处置后幂等不再命中。"""
        now = utc_now()
        due = await seed_log(
            self.session,
            table_name=self.slug("log-clean"),
            target="minio",
            status="success",
            file_key="archive/clean.ndjson.gz",
            retention_until=now - timedelta(days=1),
        )
        not_due = await seed_log(
            self.session,
            table_name=self.slug("log-clean-later"),
            target="minio",
            status="success",
            file_key="archive/later.ndjson.gz",
            retention_until=now + timedelta(days=10),
        )
        repo = self.repo()

        pending = await repo.pending_cleanup(now, limit=200)
        ids = [int(row.id) for row in pending]
        await repo.mark_disposed(int(due.id), dispose_type="cleanup", now=now)
        await self.session.commit()
        again = await self.repo().pending_cleanup(now, limit=200)
        again_ids = [int(row.id) for row in again]
        disposed = await self.repo().get(int(due.id))

        assert int(due.id) in ids
        assert int(not_due.id) not in ids
        assert int(due.id) not in again_ids
        assert disposed is not None
        assert disposed.disposed_at is not None
        assert disposed.dispose_type == "cleanup"

    async def test_mark_disposed_missing_or_already_disposed(self) -> None:
        """不存在 / 已处置时不抛错、不覆盖原处置时刻。"""
        now = utc_now()
        row = await seed_log(
            self.session,
            table_name=self.slug("log-disposed"),
            target="minio",
            file_key="archive/disposed.ndjson.gz",
            disposed_at=now - timedelta(days=1),
            dispose_type="destroy",
        )
        repo = self.repo()

        await repo.mark_disposed(9_000_000_000_000_000_004, dispose_type="cleanup", now=now)
        await repo.mark_disposed(int(row.id), dispose_type="cleanup", now=now)
        await self.session.commit()
        stored = await repo.get(int(row.id))

        assert stored is not None
        assert stored.dispose_type == "destroy"
