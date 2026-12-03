"""文件域仓储（Kiwi 3378）：元数据筛选分页、会话定位、秒传候选、孤儿扫描与分片读写。

两张表在共享租户库、全 worker 共用：造数一律走 `tests_support.file` 按命名空间派生文件名与
对象 key，查询与断言只认这些行（`ids` / `name` 精确收敛），不做整表条数口径。
每条用例的内容按自己的命名空间派生，`sha256` 因此只属本用例——同内容计数类断言才可精确取值。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_file.domains.file.models.file import (
    FILE_STATUS_COMPLETED,
    FILE_STATUS_UPLOADING,
    SysFile,
)
from bms_file.domains.file.repositories.file import FilePartRepository, FileRepository
from tests_support.file import content_sha256, expired_at, seed_file, seed_part, utc_now
from tests_support.service_cases import FileDbCase

pytestmark = pytest.mark.kiwi_id(3378)


class TestFileRepository(FileDbCase):
    """`sys_file` 读侧。"""

    async def _row(
        self,
        *,
        suffix: str,
        status: str = FILE_STATUS_COMPLETED,
        payload: bytes | None = None,
        object_key: str | None = None,
        **extra: Any,
    ) -> SysFile:
        """按命名空间造一条文件行（内容默认按后缀派生，保证 sha256 只属本用例）。"""
        content = payload if payload is not None else self.slug(suffix).encode()
        return await seed_file(
            self.session,
            name=self.slug(suffix),
            object_key=object_key if object_key is not None else f"global/files/test/{self.slug(suffix)}",
            size=len(content),
            sha256=content_sha256(content),
            status=status,
            uploader_id=self.user_id(),
            **extra,
        )

    async def test_get_by_upload_id(self) -> None:
        """按会话标识取行；软删后不可见。"""
        upload_id = self.slug("upload")
        row = await self._row(suffix="session", status=FILE_STATUS_UPLOADING, upload_id=upload_id)
        repository = FileRepository(self.session)

        found = await repository.get_by_upload_id(upload_id)

        assert found is not None
        assert found.id == row.id

        row.soft_delete()
        await self.session.commit()

        assert await repository.get_by_upload_id(upload_id) is None

    async def test_page_filters_by_name_and_ids(self) -> None:
        """名称关键字与主键集合两种收敛方式命中本用例的行。"""
        first = await self._row(suffix="pagea")
        second = await self._row(suffix="pageb")
        repository = FileRepository(self.session)

        by_name, name_total = await repository.page_filtered(page=1, size=10, name=self.slug("page"))
        by_ids, ids_total = await repository.page_filtered(page=1, size=10, ids=ConcurrentStableList((first.id,)))

        assert name_total >= 2
        assert {first.id, second.id} <= {row.id for row in by_name}
        assert ids_total == 1
        assert [row.id for row in by_ids] == [first.id]

    async def test_page_filters_by_mime_uploader_status(self) -> None:
        """内容类型前缀 / 上传人 / 状态三类筛选叠加命中。"""
        mine = await self._row(suffix="mime", mime_type="text/plain")
        await self._row(suffix="mime-png", mime_type="image/png")
        repository = FileRepository(self.session)

        rows, total = await repository.page_filtered(
            page=1,
            size=10,
            name=self.slug("mime"),
            mime_type="text/",
            uploader_id=self.user_id(),
            status=FILE_STATUS_COMPLETED,
        )

        assert total >= 1
        assert {mine.id} <= {row.id for row in rows}
        assert all(row.mime_type.startswith("text/") for row in rows)

    async def test_page_created_range(self) -> None:
        """创建时间区间（含两端）能框住刚造的行；晚于上限的窗口取不到。"""
        row = await self._row(suffix="range")
        repository = FileRepository(self.session)
        now = utc_now()

        inside, _ = await repository.page_filtered(
            page=1,
            size=10,
            name=self.slug("range"),
            created_from=now - timedelta(minutes=5),
            created_to=now + timedelta(minutes=5),
        )
        outside, _ = await repository.page_filtered(
            page=1,
            size=10,
            name=self.slug("range"),
            created_from=now + timedelta(minutes=5),
        )

        assert [item.id for item in inside] == [row.id]
        assert list(outside) == []

    async def test_page_orders_and_pages(self) -> None:
        """按创建时间倒序（同刻按主键倒序）；分页切片与整页一致。"""
        await self._row(suffix="ord1")
        await self._row(suffix="ord2")
        repository = FileRepository(self.session)

        full, total = await repository.page_filtered(page=1, size=10, name=self.slug("ord"))
        first_page, _ = await repository.page_filtered(page=1, size=1, name=self.slug("ord"))
        second_page, _ = await repository.page_filtered(page=2, size=1, name=self.slug("ord"))

        assert total >= 2
        assert len(full) >= 2
        assert full[0].created_at >= full[1].created_at
        assert [full[0].id] == [first_page[0].id]
        assert [full[1].id] == [second_page[0].id]

    async def test_find_completed_by_content(self) -> None:
        """秒传候选只认成功终态（上传中的同内容行不算）。"""
        shared = self.slug("dedup-body").encode()
        completed = await self._row(suffix="dedup-ok", payload=shared)
        uploading = await self._row(suffix="dedup-up", status=FILE_STATUS_UPLOADING, payload=shared)
        repository = FileRepository(self.session)

        hit = await repository.find_completed_by_content(sha256=completed.sha256, size=completed.size)
        miss = await repository.find_completed_by_content(sha256=uploading.sha256, size=uploading.size)

        assert hit is not None
        assert hit.id == completed.id
        assert miss is None or miss.id != uploading.id

    async def test_count_live_by_content(self) -> None:
        """同内容存活行计数：造两条同内容行即 2，软删其中一条后减 1。"""
        shared = self.slug("live-body").encode()
        first = await self._row(suffix="live1", payload=shared)
        await self._row(suffix="live2", payload=shared)
        repository = FileRepository(self.session)

        assert await repository.count_live_by_content(sha256=first.sha256, size=first.size) == 2

        first.soft_delete()
        await self.session.commit()

        assert await repository.count_live_by_content(sha256=first.sha256, size=first.size) == 1

    async def test_list_expired_uploading(self) -> None:
        """孤儿候选：只取「上传中 + 已过期」的行；租户前缀可进一步收敛。"""
        tenant = "demo"
        expired = await self._row(
            suffix="orphan",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("orphan-up"),
            total_parts=2,
            object_key=f"{tenant}/files/test/{self.slug('orphan')}",
            expires_at=expired_at(seconds=600),
        )
        await self._row(
            suffix="orphan-fresh",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("fresh-up"),
            expires_at=utc_now() + timedelta(hours=1),
        )
        await self._row(suffix="orphan-done", status=FILE_STATUS_COMPLETED)
        repository = FileRepository(self.session)

        rows = await repository.list_expired_uploading(now=utc_now(), limit=200, tenant=tenant)

        assert expired.id in {row.id for row in rows}
        assert all(row.status == FILE_STATUS_UPLOADING for row in rows)
        assert all(row.object_key.startswith(f"{tenant}/") for row in rows)

    async def test_list_expired_uploading_without_tenant(self) -> None:
        """不限定租户时按过期时间升序返回（最久未完成的排最前）。"""
        now = utc_now()
        await self._row(
            suffix="orphan-all",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("orphan-all-up"),
            expires_at=now - timedelta(minutes=5),
        )

        rows = await FileRepository(self.session).list_expired_uploading(now=now, limit=200)

        assert rows
        assert rows[0].expires_at is not None
        assert rows[0].expires_at <= now


class TestFilePartRepository(FileDbCase):
    """`sys_file_part` 读写（只做硬删）。"""

    async def _file(self, *, suffix: str = "part") -> SysFile:
        """造一条上传中的文件行。"""
        return await seed_file(
            self.session,
            name=self.slug(suffix),
            object_key=f"global/files/test/{self.slug(suffix)}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug(f"{suffix}-up"),
            total_parts=3,
            part_size=1024,
        )

    async def test_upsert_and_list(self) -> None:
        """同一分片重传即覆盖（不新增行），清单按序号升序。"""
        row = await self._file()
        repository = FilePartRepository(self.session)

        await repository.upsert_part(file_id=row.id, part_no=2, size=10, sha256="a" * 64, etag="e2")
        await repository.upsert_part(file_id=row.id, part_no=1, size=20, sha256="b" * 64, etag="e1")
        await repository.upsert_part(file_id=row.id, part_no=2, size=11, sha256="c" * 64, etag="e2-new")

        parts = await repository.list_by_file(row.id)

        assert [part.part_no for part in parts] == [1, 2]
        assert parts[1].size == 11
        assert parts[1].etag == "e2-new"
        assert await repository.count_by_file(row.id) == 2

    async def test_get_part_and_delete(self) -> None:
        """按序号取单条；整份删除返回行数（物理删，不留软删痕迹）。"""
        row = await self._file(suffix="del")
        repository = FilePartRepository(self.session)
        await seed_part(self.session, file_id=row.id, part_no=1)
        await seed_part(self.session, file_id=row.id, part_no=2)

        found = await repository.get_part(file_id=row.id, part_no=2)
        deleted = await repository.delete_by_file(row.id)

        assert found is not None
        assert found.part_no == 2
        assert deleted == 2
        assert list(await repository.list_by_file(row.id)) == []
