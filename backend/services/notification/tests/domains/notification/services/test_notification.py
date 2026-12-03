"""通知中心读面服务：当前用户维度、筛选解析、批量上限与越权拒绝。

读面固定以 `current_user_id` 为用户维度（不接受客户端传用户），因此「没有登录上下文」必须
直接拒绝而不是回全表；批量已读的上限与空清单判据也在这一层（70103），避免前端一次请求扫全表。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import (
    NotificationBatchInvalidError,
    NotificationDeleteForbiddenError,
    NotificationForbiddenError,
    NotificationNotFoundError,
    ParamError,
)
from bms_core.schemas.filters import BaseFilterQuery, FilterSpec
from bms_core.schemas.pagination import BasePageQuery
from bms_notification.domains.notification.services.notification import MARK_READ_LIMIT, NotificationService
from tests_support.notification import seed_notification
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3432)


class _ServiceCase(NotificationDbCase):
    """服务用例共用：当前用户上下文与契约构造。"""

    uid: int

    async def setup_layer(self) -> None:
        """开会话并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()

    @asynccontextmanager
    async def as_user(self) -> AsyncGenerator[None]:
        """把当前用户置为本用例用户（退出复位）。

        Yields:
            None: 上下文生效期。
        """
        token = set_current_user_id(self.uid)
        try:
            yield
        finally:
            reset_current_user_id(token)

    def service(self) -> NotificationService:
        """构造读面服务。

        Returns:
            NotificationService: 服务实例。
        """
        return NotificationService(self.session)

    def page(self) -> BasePageQuery:
        """默认分页契约。

        Returns:
            BasePageQuery: 第 1 页 / 每页 20。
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


class TestList(_ServiceCase):
    """列表读面与筛选解析。"""

    async def test_lists_only_current_user(self) -> None:
        """只回当前用户的行（他人行不进分页总数）。"""
        code = self.ns.code("list")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 我")
        await seed_notification(self.session, user_id=self.uid + 1, title=f"{code} 他")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list(self.filter_of(keyword=code), self.page())

        assert response.total == 1
        assert response.list[0].title.startswith(code)

    async def test_keyword_is_escaped(self) -> None:
        """关键字按字面匹配（`%` 不作通配）。"""
        code = self.ns.code("esc")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 50% 完成")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 500 完成")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list(self.filter_of(keyword="50%"), self.page())

        assert response.total == 1

    async def test_type_filter(self) -> None:
        """类型筛选走闭集校验后下推。"""
        code = self.ns.code("type")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} a", notification_type="alert")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} b")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list(
                self.filter_of(FilterSpec(field="type", operator="eq", value="alert")), self.page()
            )

        assert response.total == 1

    async def test_rejects_unknown_type(self) -> None:
        """未知类型按 10001（不静默当成「不筛选」）。"""
        async with self.as_user():
            with pytest.raises(ParamError) as exc:
                await self.service().list(
                    self.filter_of(FilterSpec(field="type", operator="eq", value="unknown")), self.page()
                )

        assert exc.value.code == 10001

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (True, 0),
            (False, 1),
            (1, 0),
            (0, 1),
            ("true", 0),
            ("1", 0),
            ("0", 1),
            ("False", 1),
        ],
        ids=["真", "假", "整一", "整零", "串真", "串一", "串零", "串假"],
    )
    async def test_read_state_accepts_four_forms(self, value: object, expected: int) -> None:
        """已读筛选接受 bool / 0/1 / 字符串三种写法（前端来源不一）。"""
        code = self.ns.code("read")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 未读")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list(
                self.filter_of(FilterSpec(field="is_read", operator="eq", value=value), keyword=code), self.page()
            )

        assert response.total == expected

    async def test_rejects_invalid_read_value(self) -> None:
        """非法已读值按 10001。"""
        async with self.as_user():
            with pytest.raises(ParamError) as exc:
                await self.service().list(
                    self.filter_of(FilterSpec(field="is_read", operator="eq", value="yes")), self.page()
                )

        assert exc.value.code == 10001

    async def test_rejects_unknown_field_and_operator(self) -> None:
        """不支持的字段 / 操作符一律 10001（防止拼错字段静默放行）。"""
        async with self.as_user():
            with pytest.raises(ParamError):
                await self.service().list(
                    self.filter_of(FilterSpec(field="title", operator="eq", value="x")), self.page()
                )
            with pytest.raises(ParamError):
                await self.service().list(
                    self.filter_of(FilterSpec(field="type", operator="like", value="alert")), self.page()
                )


class TestDetail(_ServiceCase):
    """详情（查看即已读 / 越权）。"""

    async def test_marks_read(self) -> None:
        """命中未读即置已读。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("d"))
        await self.session.commit()

        async with self.as_user():
            detail = await self.service().detail(int(row.id))
        await self.session.commit()
        await self.session.refresh(row)

        assert detail.is_read is True
        assert bool(row.is_read) is True

    async def test_skips_marking(self) -> None:
        """`mark_read=False` 不改状态。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("d2"))
        await self.session.commit()

        async with self.as_user():
            detail = await self.service().detail(int(row.id), mark_read=False)

        assert detail.is_read is False

    async def test_missing_and_forbidden(self) -> None:
        """不存在 70101；他人通知 70102。"""
        other = await seed_notification(self.session, user_id=self.uid + 4, title=self.ns.code("d3"))
        await self.session.commit()

        async with self.as_user():
            with pytest.raises(NotificationNotFoundError):
                await self.service().detail(int(other.id) + 100_000)
            with pytest.raises(NotificationForbiddenError) as exc:
                await self.service().detail(int(other.id))

        assert exc.value.code == 70102


class TestUnread(_ServiceCase):
    """未读数（两种入口）。"""

    async def test_current_user_and_explicit_user(self) -> None:
        """`unread_count` 取上下文；`unread_count_for` 按显式主键（服务间内部面）。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u"))
        await self.session.commit()

        async with self.as_user():
            mine = await self.service().unread_count()

        assert mine == 1
        assert await self.service().unread_count_for(self.uid) == 1
        assert await self.service().unread_count_for(self.uid + 1) == 0


class TestMarkRead(_ServiceCase):
    """批量已读（空 / 超限 / 正常）。"""

    async def test_rejects_empty_and_over_limit(self) -> None:
        """空清单与超过上限都按 70103。"""
        async with self.as_user():
            with pytest.raises(NotificationBatchInvalidError) as empty:
                await self.service().mark_read(ConcurrentStableList())
            with pytest.raises(NotificationBatchInvalidError) as too_many:
                await self.service().mark_read(ConcurrentStableList([1] * (MARK_READ_LIMIT + 1)))

        assert empty.value.code == 70103
        assert too_many.value.code == 70103

    async def test_marks_and_returns_remaining(self) -> None:
        """回操作后未读总数（前端据此校准角标）。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("m"))
        await self.session.commit()

        async with self.as_user():
            remaining = await self.service().mark_read(ConcurrentStableList([int(row.id)]))

        assert remaining == 0

    async def test_mark_all_returns_zero(self) -> None:
        """全部已读恒回 0。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("ma"))
        await self.session.commit()

        async with self.as_user():
            assert await self.service().mark_all_read() == 0


class TestDelete(_ServiceCase):
    """删除（软删 / 越权 / 不存在）。"""

    async def test_soft_deletes_own_row(self) -> None:
        """软删自己的行并回 True。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("del"))
        await self.session.commit()

        async with self.as_user():
            assert await self.service().delete(int(row.id)) is True
        await self.session.commit()
        await self.session.refresh(row)

        assert row.deleted_at is not None

    async def test_rejects_other_user_and_missing(self) -> None:
        """他人 70106；不存在 70101。"""
        other = await seed_notification(self.session, user_id=self.uid + 6, title=self.ns.code("del2"))
        await self.session.commit()

        async with self.as_user():
            with pytest.raises(NotificationDeleteForbiddenError) as exc:
                await self.service().delete(int(other.id))
            with pytest.raises(NotificationNotFoundError):
                await self.service().delete(int(other.id) + 100_000)

        assert exc.value.code == 70106


class TestUserContext(_ServiceCase):
    """缺少登录用户上下文。"""

    async def test_requires_user_context(self) -> None:
        """无上下文按 10001（不得回全表）。"""
        with pytest.raises(ParamError) as exc:
            await self.service().list(self.filter_of(), self.page())

        assert exc.value.code == 10001
