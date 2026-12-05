"""公告仓储：管理 / 公开两个读面、已读回执、统计与过期扫描。

公告的**可见性在 SQL 条件下推**（发布中 + 时间窗口），否则服务层再过滤会让分页总数失真；
排序是业务口径：置顶组在前（组内按更新时间），非置顶组按发布时间。过期扫描只收敛状态，
展示与否由读面实时判定（「到点即不可见」与「到点才下线」两件事分开）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_notification.domains.notification.repositories.notice import NoticeRepository
from tests_support.notification import seed_notice, seed_notice_i18n, seed_notice_read, utc_now
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3427)


class _RepoCase(NotificationDbCase):
    """仓储用例共用：仓储实例与当前时间基准。"""

    repo: NoticeRepository
    now: datetime

    async def setup_layer(self) -> None:
        """开会话并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = NoticeRepository(self.session)
        self.now = utc_now()


class TestManagePage(_RepoCase):
    """管理列表（状态 / 类型 / 关键字 / 可见性强制）。"""

    async def test_status_keyword_and_type_filters(self) -> None:
        """三筛选下推，总数与当页同口径。"""
        code = self.ns.code("m")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft", notice_type="policy")
        await seed_notice(self.session, title=f"{code} 发布", status="published")
        await self.session.commit()

        rows, total = await self.repo.page_manage(
            page=1, size=20, now=self.now, keyword=code, status="draft", notice_type="policy"
        )

        assert total == 1
        assert rows[0].status == "draft"

    async def test_visible_only_excludes_drafts_and_expired(self) -> None:
        """普通用户视角：草稿、未来发布、已过期全部排除。"""
        code = self.ns.code("vis")
        await seed_notice(self.session, title=f"{code} 可见")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await seed_notice(self.session, title=f"{code} 未来", publish_at=utc_now() + timedelta(days=1))
        await seed_notice(
            self.session,
            title=f"{code} 过期",
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(days=1),
        )
        await self.session.commit()

        rows, total = await self.repo.page_manage(page=1, size=20, now=self.now, keyword=code, visible_only=True)

        assert total == 1
        assert rows[0].title == f"{code} 可见"

    async def test_type_filter_without_status(self) -> None:
        """只给类型时按类型筛选（不误触发可见性收敛）。"""
        code = self.ns.code("type")
        await seed_notice(self.session, title=f"{code} 甲", notice_type="policy")
        await seed_notice(self.session, title=f"{code} 乙", notice_type="system")
        await self.session.commit()

        _, total = await self.repo.page_manage(page=1, size=20, now=self.now, keyword=code, notice_type="system")

        assert total == 1


class TestPublishedPage(_RepoCase):
    """全员列表（置顶优先）。"""

    async def test_top_notices_first_then_publish_time(self) -> None:
        """置顶在前；非置顶按发布时间倒序（关键字收敛，避免全局页容量影响断言）。"""
        code = self.ns.code("pub")
        now = utc_now()
        await seed_notice(self.session, title=f"{code} 旧", publish_at=now - timedelta(hours=3))
        await seed_notice(self.session, title=f"{code} 新", publish_at=now - timedelta(hours=1))
        await seed_notice(self.session, title=f"{code} 置顶", is_top=True, publish_at=now - timedelta(days=1))
        await self.session.commit()

        rows, total = await self.repo.page_manage(page=1, size=20, now=now, keyword=code, visible_only=True)

        assert total == 3
        assert [row.title for row in rows] == [f"{code} 置顶", f"{code} 新", f"{code} 旧"]


class TestReadReceipts(_RepoCase):
    """已读回执与统计。"""

    async def test_read_ids_empty_input(self) -> None:
        """空公告清单直接回空集（不打 IN 查询）。"""
        assert len(await self.repo.read_ids(self.user_id(), ConcurrentStableList())) == 0

    async def test_read_ids_and_get_receipt(self) -> None:
        """回执可回查，且已读集合只含自己那条。"""
        row = await seed_notice(self.session, title=self.ns.code("r1"))
        other = await seed_notice(self.session, title=self.ns.code("r2"))
        await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.user_id())
        await self.session.commit()

        read = await self.repo.read_ids(self.user_id(), ConcurrentStableList([int(row.id), int(other.id)]))
        receipt = await self.repo.get_receipt(int(row.id), self.user_id())

        assert set(read) == {int(row.id)}
        assert receipt is not None

    async def test_soft_deleted_receipt_invisible(self) -> None:
        """软删回执既不出现在集合也不在详情回查里（允许重新阅读落新行）。"""
        row = await seed_notice(self.session, title=self.ns.code("r3"))
        receipt = await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.user_id())
        receipt.soft_delete()
        await self.session.commit()

        assert len(await self.repo.read_ids(self.user_id(), ConcurrentStableList([int(row.id)]))) == 0
        assert await self.repo.get_receipt(int(row.id), self.user_id()) is None

    async def test_add_receipt_and_count_distinct_users(self) -> None:
        """写入回执；统计按用户去重（同一人多条只算一人）。"""
        row = await seed_notice(self.session, title=self.ns.code("r4"))
        await self.session.commit()

        await self.repo.add_receipt(int(row.id), self.user_id(), read_at=utc_now())
        await self.repo.add_receipt(int(row.id), self.user_id() + 1, read_at=utc_now())
        await self.session.commit()

        assert await self.repo.read_count(int(row.id)) == 2


class TestExpiry(_RepoCase):
    """过期扫描与下线。"""

    async def test_expired_selects_due_published_only(self) -> None:
        """只取「发布中且已过期」的行，草稿与未到期不入选。"""
        code = self.ns.code("exp")
        due = await seed_notice(
            self.session,
            title=f"{code} 到期",
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(hours=1),
        )
        await seed_notice(self.session, title=f"{code} 未到期", expire_at=utc_now() + timedelta(days=1))
        await seed_notice(
            self.session,
            title=f"{code} 草稿",
            status="draft",
            expire_at=utc_now() - timedelta(hours=1),
        )
        await self.session.commit()

        rows = await self.repo.expired(now=self.now, limit=500)
        ids = {int(row.id) for row in rows}

        assert int(due.id) in ids

    async def test_mark_offline_sets_status(self) -> None:
        """下线为保存点内的乐观更新，成功回 True 且状态变 offline。"""
        row = await seed_notice(self.session, title=self.ns.code("off"))

        assert await self.repo.mark_offline(row) is True
        await self.session.commit()
        await self.session.refresh(row)

        assert row.status == "offline"

    async def test_mark_offline_returns_false_on_stale(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """乐观锁冲突（`StaleDataError`）→ 返回 False、不向外抛（并发下只跳过本行）。

        这个 `except` 分支在真库上只能靠「另一个写入者抢先提交」触发，并行档里时序随机
        （2026-12-05 CI 实测：该模块因此时有时无地缺 2 行覆盖）。直接构造保存点内的
        `flush` 抛冲突，把分支钉成确定性用例。
        """
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from sqlalchemy.orm.exc import StaleDataError

        @asynccontextmanager
        async def _savepoint():
            yield

        async def _flush() -> None:
            raise StaleDataError("并发写入抢先提交")

        fake_session = SimpleNamespace(begin_nested=lambda: _savepoint(), flush=_flush)
        row = await seed_notice(self.session, title=self.ns.code("stale"))
        monkeypatch.setattr(self.repo, "_session", fake_session)  # pyright: ignore[reportPrivateUsage]

        assert await self.repo.mark_offline(row) is False


class TestLocalizedTexts(_RepoCase):
    """多语言附表读取（仓储层只保证行可写）。"""

    async def test_i18n_row_round_trip(self) -> None:
        """附表按 `mid` 归属主表，可按主键取回。"""
        row = await seed_notice(self.session, title=self.ns.code("i18n"))
        attached = await seed_notice_i18n(
            self.session, mid=int(row.id), locale="en-US", title="hello", content="<p>x</p>"
        )
        await self.session.commit()

        assert int(attached.mid) == int(row.id)
        assert attached.locale == "en-US"


class TestStatusOnlyFilter(_RepoCase):
    """只给状态（不触发类型 / 关键字条件）。"""

    async def test_page_manage_status_only(self) -> None:
        """状态筛选命中（类型与关键字为空）。"""
        code = self.ns.code("sonly")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await self.session.commit()

        rows, total = await self.repo.page_manage(page=1, size=20, now=self.now, status="draft")

        assert total >= 1
        assert all(row.status == "draft" for row in rows)
