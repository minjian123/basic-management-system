"""站内信仓储：按用户分页 / 未读计数 / 批量已读与软删除过滤。

站内信是**个人维度**：所有读面都必须先按 `user_id` 收敛，批量已读只能改自己的行
（他人 id 静默忽略，不能报错，否则前端一次多选就把整批拖成失败）。软删除由基座 `_select()` 统一施加。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_notification.domains.notification.repositories.notification import NotificationRepository
from tests_support.notification import seed_notification
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3426)


class _RepoCase(NotificationDbCase):
    """仓储用例共用：仓储实例与命名空间派生的用户主键。"""

    uid: int
    repo: NotificationRepository

    async def setup_layer(self) -> None:
        """开会话、构造仓储并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = NotificationRepository(self.session)
        self.uid = self.user_id()


class TestPageForUser(_RepoCase):
    """按用户筛选分页。"""

    async def test_filters_by_user_and_orders_desc(self) -> None:
        """只回本用户的行，按创建时间 / 主键倒序。"""
        code = self.ns.code("p")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 一")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 二")
        await seed_notification(self.session, user_id=self.uid + 1, title=f"{code} 他人")
        await self.session.commit()

        rows, total = await self.repo.page_for_user(self.uid, page=1, size=20, keyword=code)

        assert total == 2
        assert rows[0].title.endswith("二")

    async def test_keyword_is_escaped(self) -> None:
        """关键字按字面匹配（`%` / `_` 不当通配符）。"""
        code = self.ns.code("esc")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 100% 完成")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 1005 完成")
        await self.session.commit()

        rows, total = await self.repo.page_for_user(self.uid, page=1, size=20, keyword="100%")

        assert total == 1
        assert "100%" in rows[0].title

    async def test_filters_type_and_read_state(self) -> None:
        """类型与已读状态下推（两者可叠加）。"""
        code = self.ns.code("f")
        await seed_notification(
            self.session, user_id=self.uid, title=f"{code} a", notification_type="alert", is_read=True
        )
        await seed_notification(self.session, user_id=self.uid, title=f"{code} b", notification_type="alert")
        await self.session.commit()

        unread, total = await self.repo.page_for_user(
            self.uid, page=1, size=20, keyword=code, notification_type="alert", is_read=False
        )

        assert total == 1
        assert unread[0].title.endswith("b")

    async def test_paging(self) -> None:
        """页码与每页条数生效（第 2 页拿到第 2 条）。"""
        code = self.ns.code("page")
        for index in range(3):
            await seed_notification(self.session, user_id=self.uid, title=f"{code} {index}")
        await self.session.commit()

        rows, total = await self.repo.page_for_user(self.uid, page=2, size=1, keyword=code)

        assert total == 3
        assert len(rows) == 1
        assert rows[0].title.endswith("1")

    async def test_soft_deleted_rows_excluded(self) -> None:
        """软删行既不计入总数也不出现在当页。"""
        code = self.ns.code("gone")
        row = await seed_notification(self.session, user_id=self.uid, title=f"{code} 删")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 留")
        row.soft_delete()
        await self.session.commit()

        rows, total = await self.repo.page_for_user(self.uid, page=1, size=20, keyword=code)

        assert total == 1
        assert rows[0].title.endswith("留")


class TestReadOperations(_RepoCase):
    """单条读取 / 未读计数 / 批量已读。"""

    async def test_get_any_ignores_user_dimension(self) -> None:
        """`get_any` 不限定用户（服务层据此判越权）。"""
        row = await seed_notification(self.session, user_id=self.uid + 5, title=self.ns.code("any"))
        await self.session.commit()

        found = await self.repo.get_any(int(row.id))

        assert found is not None
        assert int(found.user_id) == self.uid + 5
        assert await self.repo.get_any(int(row.id) + 10_000) is None

    async def test_unread_count_skips_read_and_deleted(self) -> None:
        """未读数只数未读且未软删的行。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u1"))
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u2"), is_read=True)
        gone = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u3"))
        gone.soft_delete()
        await self.session.commit()

        assert await self.repo.unread_count(self.uid) == 1

    async def test_mark_read_empty_list_is_noop(self) -> None:
        """空清单直接返回（不打无谓的 UPDATE）。"""
        await self.repo.mark_read(self.uid, ConcurrentStableList())

        assert await self.repo.unread_count(self.uid) == 0

    async def test_mark_read_only_touches_own_unread(self) -> None:
        """批量已读只改本人未读行：他人行与已读行都不动。"""
        mine = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("m1"))
        others = await seed_notification(self.session, user_id=self.uid + 2, title=self.ns.code("m2"))
        await self.session.commit()

        await self.repo.mark_read(self.uid, ConcurrentStableList([int(mine.id), int(others.id)]))
        await self.session.commit()
        await self.session.refresh(mine)
        await self.session.refresh(others)

        assert bool(mine.is_read) is True
        assert bool(others.is_read) is False

    async def test_mark_all_read_only_own_rows(self) -> None:
        """全部已读只收敛本用户（不碰他人）。"""
        mine = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("a1"))
        others = await seed_notification(self.session, user_id=self.uid + 3, title=self.ns.code("a2"))
        await self.session.commit()

        await self.repo.mark_all_read(self.uid)
        await self.session.commit()
        await self.session.refresh(mine)
        await self.session.refresh(others)

        assert await self.repo.unread_count(self.uid) == 0
        assert bool(others.is_read) is False
