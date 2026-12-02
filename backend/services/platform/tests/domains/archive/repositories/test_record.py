"""归档数据行仓储（Kiwi 3250）：幂等预判、批量写入、按源取、分页、满期扫描与按主键删除。

`sys_archive_record` 在**归档库** `bms_archive`（独立物理库、不服务化），唯一约束
`(source_table, source_id)`。故本文件继承归档库基类：`self.session` 是归档库会话，
`self.platform_session` 是平台库副会话；源表名 / 源主键 / 租户键一律按命名空间派生。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.archive.repositories.record import ArchiveRecordRepository
from tests_support.archive import seed_record, utc_now
from tests_support.cases import PlatformArchiveDbCase

pytestmark = pytest.mark.kiwi_id(3250)


class _RecordCase(PlatformArchiveDbCase):
    """仓储用例公共构造（归档库会话）。"""

    def repo(self) -> ArchiveRecordRepository:
        """真库仓储（归档库会话）。"""
        return ArchiveRecordRepository(self.session)


class TestRecordIdempotency(_RecordCase):
    """幂等预判与批量写入。"""

    async def test_existing_source_ids_empty_list(self) -> None:
        """空清单直接返回空集合（不发查询）。"""
        result = await self.repo().existing_source_ids(self.slug("empty"), ConcurrentStableList())

        assert not result

    async def test_existing_source_ids_returns_archived(self) -> None:
        """只回带已归档的源主键。"""
        table_name = self.slug("exist")
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="1",
            policy_id=1,
            batch_id=1,
        )

        found = await self.repo().existing_source_ids(table_name, ConcurrentStableList(["1", "2"]))

        assert list(found) == ["1"]

    async def test_insert_many_empty_and_rows(self) -> None:
        """空清单返回 0；非空批量写入后可按源取回。"""
        table_name = self.slug("insert")
        empty = await self.repo().insert_many(ConcurrentStableList())

        first = await seed_record(self.session, source_table=table_name, source_id="10", policy_id=1, batch_id=1)
        second = await seed_record(self.session, source_table=table_name, source_id="11", policy_id=1, batch_id=1)
        hit = await self.repo().get_by_source(table_name, "10")

        assert empty == 0
        assert hit is not None
        assert int(hit.id) == int(first.id)
        assert int(second.id) != int(first.id)

    async def test_get_by_source_miss(self) -> None:
        """未归档的源主键返回 None。"""
        assert await self.repo().get_by_source(self.slug("absent"), "999") is None


class TestRecordPage(_RecordCase):
    """分页筛选与排序。"""

    async def test_page_filters_cover_all_conditions(self) -> None:
        """源表 + 源主键 + 月份 + 租户 + 归档时间窗五类筛选同时生效。"""
        table_name = self.slug("page")
        tenant = self.user_id()
        now = utc_now()
        target = await seed_record(
            self.session,
            source_table=table_name,
            source_id="21",
            tenant_id=tenant,
            source_month="202612",
            policy_id=1,
            batch_id=1,
            archived_at=now - timedelta(minutes=1),
        )
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="22",
            tenant_id=tenant + 1,
            source_month="202611",
            policy_id=1,
            batch_id=1,
            archived_at=now - timedelta(days=10),
        )

        rows, total = await self.repo().page(
            page=1,
            size=10,
            source_table=table_name,
            source_id="21",
            source_month="202612",
            tenant_id=tenant,
            stored_from=now - timedelta(hours=1),
            stored_to=now,
        )

        assert total == 1
        assert int(rows[0].id) == int(target.id)

    async def test_page_without_source_table_filter(self) -> None:
        """不给源表筛选时只按租户收敛（覆盖「源表条件为空」分支）。"""
        table_name = self.slug("page-tenant")
        tenant = self.user_id()
        row = await seed_record(
            self.session,
            source_table=table_name,
            source_id="23",
            tenant_id=tenant,
            policy_id=1,
            batch_id=1,
        )

        rows, total = await self.repo().page(page=1, size=10, tenant_id=tenant)

        assert total == 1
        assert int(rows[0].id) == int(row.id)

    async def test_page_orders_by_archived_at_desc(self) -> None:
        """同一源表两条记录按归档时刻倒序。"""
        table_name = self.slug("order")
        now = utc_now()
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="31",
            policy_id=1,
            batch_id=1,
            archived_at=now - timedelta(hours=2),
        )
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="32",
            policy_id=1,
            batch_id=1,
            archived_at=now - timedelta(hours=1),
        )

        rows, total = await self.repo().page(page=1, size=10, source_table=table_name)

        assert total == 2
        assert [row.source_id for row in rows] == ["32", "31"]


class TestRecordExpiredAndDelete(_RecordCase):
    """满期扫描与按主键删除。"""

    async def test_expired_returns_due_rows_in_order(self) -> None:
        """满保留期的归档行按（租户, 归档时刻, 主键）升序返回，且受 limit 限制。

        策略主键按命名空间派生：`expired` 只按策略筛选，用固定字面量会把上一轮的残留行一起选出来。
        """
        table_name = self.slug("expired")
        policy_id = self.user_id()
        now = utc_now()
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="41",
            tenant_id=1,
            policy_id=policy_id,
            batch_id=1,
            archived_at=now - timedelta(days=200),
        )
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="42",
            tenant_id=2,
            policy_id=policy_id,
            batch_id=1,
            archived_at=now - timedelta(days=190),
        )

        rows = await self.repo().expired(policy_id=policy_id, before=now - timedelta(days=180), limit=1)
        all_rows = await self.repo().expired(policy_id=policy_id, before=now - timedelta(days=180), limit=10)

        assert len(list(rows)) == 1
        assert [row.source_id for row in all_rows] == ["41", "42"]

    async def test_delete_ids_empty_and_rows(self) -> None:
        """空清单返回 0；非空删除自己造的行后按源取不到。"""
        table_name = self.slug("delete")
        empty = await self.repo().delete_ids(ConcurrentStableList())
        row = await seed_record(self.session, source_table=table_name, source_id="51", policy_id=1, batch_id=1)

        deleted = await self.repo().delete_ids(ConcurrentStableList([int(row.id)]))
        await self.session.commit()
        gone = await self.repo().get_by_source(table_name, "51")

        assert empty == 0
        assert deleted == 1
        assert gone is None
