"""通知中心缺省实现（Kiwi 2923）。

为什么钉住：缺省实现必须**恒空且无副作用**——它在本阶段被装配到所有未接入通知公告的产品上。
一旦「列表回旧数据」「删除返 True」「未读返非零」，前端角标与删除反馈会给出假成功，
把「通知链路未接入」伪装成「没有新通知」。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.notification.null import NullNotificationCenter
from bms_core.schemas.filters import BaseFilterQuery
from bms_core.schemas.pagination import BasePageQuery
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2923)


class TestNullNotificationCenter(UnitCase):
    """占位通知中心：空集 / None / 零 / False，不回写任何状态。"""

    async def test_list_returns_empty_page_with_echoed_paging(self) -> None:
        """列表恒空，但页码与条数按请求回显（前端分页器不跳页）。"""
        center = NullNotificationCenter()

        page = await center.list(BaseFilterQuery(keyword="任意"), BasePageQuery(page=2, size=5))

        assert page.total == 0
        assert (page.page, page.size) == (2, 5)
        assert not page.list

    async def test_detail_always_misses(self) -> None:
        """详情恒 None（查看即已读也无从触发）。"""
        center = NullNotificationCenter()

        assert await center.detail(1) is None
        assert await center.detail(1, mark_read=False) is None

    async def test_counts_and_marks_return_zero(self) -> None:
        """未读计数、批量已读、全部已读恒 0（角标不涨）。"""
        center = NullNotificationCenter()

        assert await center.unread_count() == 0
        assert await center.mark_read(ConcurrentStableList([1, 2, 3])) == 0
        assert await center.mark_all_read() == 0

    async def test_delete_never_reports_success(self) -> None:
        """删除恒 False（没有既有通知可删，不得给成功反馈）。"""
        center = NullNotificationCenter()

        assert await center.delete(1) is False
