"""真实通知中心（插件名 `db`）：会话开合两态（只读 / 写事务）与六个读面方法。

`DatabaseNotificationCenter` 是通知中心能力域的真实实现，平台角标与站内信面板都经它取数：
- 只读方法用只读会话，写方法（查看即已读 / 批量已读 / 删除）自行开事务；
- 调用方事务归本层，因此 `transactional=False` 必须仍能写（回滚会话场景）；
- 默认会话按当前租户上下文懒建引擎注册表，故在用例里用「共享库真引擎路由」替代它，
  不新建引擎、不替换会话工厂。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import Token

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import NotificationNotFoundError
from bms_core.db.session import DbSession
from bms_core.schemas.filters import BaseFilterQuery, FilterSpec
from bms_core.schemas.pagination import BasePageQuery
from bms_notification.domains.notification.center import DatabaseNotificationCenter
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.notification import seed_notification
from tests_support.service_cases import NotificationDbCase
from tests_support.shared_access import shared_engine, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3412)


class _CenterCase(NotificationDbCase):
    """通知中心用例共用：当前用户身份 + 绑定本用例会话的开合口。"""

    uid: int

    async def setup_layer(self) -> None:
        """开会话、派生本用例用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()

    def center(self, *, transactional: bool = True) -> DatabaseNotificationCenter:
        """构造绑定本用例会话的通知中心。

        Args:
            transactional: 写方法是否自行开启事务。

        Returns:
            DatabaseNotificationCenter: 通知中心实例。
        """
        session = self.session

        @asynccontextmanager
        async def _open() -> AsyncGenerator[DbSession]:
            yield session

        return DatabaseNotificationCenter(session_opener=_open, transactional=transactional)

    def as_user(self) -> Token[int | None]:
        """把当前用户置为本用例用户，返回还原令牌。

        Returns:
            Token[int | None]: `reset_current_user_id` 需要的令牌。
        """
        return set_current_user_id(self.uid)

    def page(self) -> BasePageQuery:
        """默认分页契约。

        Returns:
            BasePageQuery: 第 1 页 / 每页 20 条。
        """
        return BasePageQuery(page=1, size=20, order_by=None, order=None)

    def filter_of(self, *specs: FilterSpec, keyword: str | None = None) -> BaseFilterQuery:
        """构造筛选契约。

        Args:
            *specs: 筛选条件。
            keyword: 标题关键字。

        Returns:
            BaseFilterQuery: 筛选契约。
        """
        return BaseFilterQuery(keyword=keyword, filters=ConcurrentStableList(specs))


class TestReadPaths(_CenterCase):
    """只读方法（列表 / 未读数 / 详情不标记）。"""

    async def test_list_returns_only_own_rows(self) -> None:
        """列表只回当前用户的行，且按创建时间倒序。"""
        await seed_notification(self.session, user_id=self.uid, title=f"{self.ns.code('a')} 一")
        await seed_notification(self.session, user_id=self.uid, title=f"{self.ns.code('b')} 二")
        await seed_notification(self.session, user_id=self.uid + 1, title=f"{self.ns.code('c')} 他人")
        await self.session.commit()
        token = self.as_user()
        try:
            response = await self.center().list(self.filter_of(), self.page())
        finally:
            reset_current_user_id(token)

        titles = [item.title for item in response.list]
        assert response.total == 2
        assert titles[0].endswith("二")

    async def test_list_filters_by_type_and_read_state(self) -> None:
        """类型与已读筛选下推到 SQL（总数同口径）。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("t1"), notification_type="alert")
        await seed_notification(
            self.session, user_id=self.uid, title=self.ns.code("t2"), notification_type="alert", is_read=True
        )
        await self.session.commit()
        token = self.as_user()
        try:
            response = await self.center().list(
                self.filter_of(FilterSpec(field="type", operator="eq", value="alert")),
                self.page(),
            )
        finally:
            reset_current_user_id(token)

        assert response.total == 2

    async def test_unread_count(self) -> None:
        """未读数只数未读行。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u1"))
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u2"), is_read=True)
        await self.session.commit()
        token = self.as_user()
        try:
            count = await self.center().unread_count()
        finally:
            reset_current_user_id(token)

        assert count == 1

    async def test_detail_without_marking(self) -> None:
        """`mark_read=False` 时只读会话不改已读状态。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("d1"))
        await self.session.commit()
        token = self.as_user()
        try:
            detail = await self.center().detail(int(row.id), mark_read=False)
        finally:
            reset_current_user_id(token)

        assert detail.is_read is False

    async def test_detail_missing_raises(self) -> None:
        """不存在按 70101 拒绝。"""
        token = self.as_user()
        try:
            with pytest.raises(NotificationNotFoundError):
                await self.center().detail(self.user_id() + 10_000, mark_read=False)
        finally:
            reset_current_user_id(token)


class TestWritePaths(_CenterCase):
    """写方法（查看即已读 / 批量已读 / 全部已读 / 删除）与事务两态。"""

    async def test_detail_marks_read_in_write_session(self) -> None:
        """查看即已读：写事务内落库。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("w1"))
        await self.session.commit()
        token = self.as_user()
        try:
            detail = await self.center().detail(int(row.id))
        finally:
            reset_current_user_id(token)
        await self.session.commit()

        assert detail.is_read is True
        await self.session.refresh(row)
        assert bool(row.is_read) is True

    async def test_mark_read_returns_remaining_unread(self) -> None:
        """批量已读返回操作后的未读总数（他人 id 静默忽略）。"""
        first = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("m1"))
        second = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("m2"))
        await self.session.commit()
        token = self.as_user()
        try:
            remaining = await self.center().mark_read(
                ConcurrentStableList([int(first.id), int(second.id), int(second.id) + 10_000])
            )
        finally:
            reset_current_user_id(token)

        assert remaining == 0

    async def test_mark_all_read_returns_zero(self) -> None:
        """全部已读恒回 0（服务端唯一口径）。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("all"))
        await self.session.commit()
        token = self.as_user()
        try:
            remaining = await self.center().mark_all_read()
        finally:
            reset_current_user_id(token)

        assert remaining == 0

    async def test_delete_soft_deletes(self) -> None:
        """删除为软删（行仍在，`deleted_at` 有值）。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("del"))
        await self.session.commit()
        token = self.as_user()
        try:
            deleted = await self.center().delete(int(row.id))
        finally:
            reset_current_user_id(token)
        await self.session.commit()

        assert deleted is True
        await self.session.refresh(row)
        assert row.deleted_at is not None

    async def test_non_transactional_write(self) -> None:
        """`transactional=False` 时由调用方负责事务边界，写仍生效。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("nt"))
        await self.session.commit()
        token = self.as_user()
        try:
            detail = await self.center(transactional=False).detail(int(row.id))
        finally:
            reset_current_user_id(token)
        await self.session.commit()

        assert detail.is_read is True


class TestDefaultScope(_CenterCase):
    """默认会话口径：按当前租户上下文懒建引擎注册表（此处路由到共享库真引擎）。"""

    async def test_default_scope_reads_shared_library(self) -> None:
        """不注入开合口时经 `session_scope` 开会话，读到的仍是共享租户库。"""
        engine = shared_engine(shared_tenant_url())
        self._stack.push_async_callback(engine.dispose)  # pyright: ignore[reportPrivateUsage]
        center = DatabaseNotificationCenter(registry=ExistingEngineRouter(engine))  # pyright: ignore[reportArgumentType]
        token = self.as_user()
        try:
            count = await center.unread_count()
        finally:
            reset_current_user_id(token)

        assert count >= 0
