"""归档策略与查询路由占位实现（Kiwi 3060）。

为什么钉住：未接入真实归档时占位必须「恒不归档、恒在线库」——占位误报命中会让归档任务空转，
误路由会让查询打到还没建的归档库。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.archive.null import NullArchivePolicy, NullArchiveQueryRouter
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3060)


class TestNullArchivePolicy(UnitCase):
    """占位归档策略：恒定不归档。"""

    async def test_matches_is_always_false(self) -> None:
        """任意记录（含注入时刻）：都不达归档条件。"""
        policy = NullArchivePolicy()
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict({"id": 1, "created_at": "2000-01-01"})

        assert await policy.matches(record) is False
        assert await policy.matches(record, now=datetime(2030, 1, 1, tzinfo=UTC)) is False

    async def test_archive_returns_empty_result(self) -> None:
        """归档搬迁：命中与归档条数均为 0（不搬数据）。"""
        policy = NullArchivePolicy()

        result = await policy.archive(ConcurrentStableList((ConcurrentStableDict({"id": 1}),)))

        assert result.matched == 0
        assert result.archived == 0
        assert result.detail is None


class TestNullArchiveQueryRouter(UnitCase):
    """占位查询路由：恒定在线库。"""

    @pytest.mark.parametrize("table", ("sys_audit_record", "biz_order", "sys_error_log"))
    def test_resolve_is_always_online(self, table: str) -> None:
        """任意表：都路由到在线库。"""
        assert NullArchiveQueryRouter().resolve(table=table) == "online"
