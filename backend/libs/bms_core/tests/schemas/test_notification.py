"""通知中心路由契约（Kiwi 2705）：批量已读请求与未读计数响应。

为什么钉住：批量已读的 `ids` 是「通知主键列表」，前端按勾选提交；若契约把空列表当合法输入放过去，
实现侧要么空事务要么全量更新（后者是数据事故）。未读计数上不能为负，否则角标显示 `-1`，
用户无法判断是真没通知还是拉取失败。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.notification import NotificationReadRequest, UnreadCountResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2705)


class TestReadRequest(UnitCase):
    """批量已读请求。"""

    async def test_ids_default_empty(self) -> None:
        """未指定时为空集合（实现侧据长度短路，不做全量更新）。"""
        request = NotificationReadRequest()

        assert isinstance(request.ids, ConcurrentStableList)
        assert len(request.ids) == 0

    async def test_ids_are_integers(self) -> None:
        """通知主键为整数（字符串主键会让批量更新走错索引）。"""
        request = NotificationReadRequest(ids=[1, 2])

        assert list(request.ids) == [1, 2]
        with pytest.raises(ValidationError):
            NotificationReadRequest(ids=["x"])


class TestUnreadCount(UnitCase):
    """未读计数响应。"""

    async def test_default_count_is_zero(self) -> None:
        """缺省 0（角标无未读）。"""
        assert UnreadCountResponse().count == 0

    async def test_count_rejects_negative(self) -> None:
        """负数即拒绝（负角标无法展示，且说明统计口径已经出错）。"""
        with pytest.raises(ValidationError):
            UnreadCountResponse(count=-1)
