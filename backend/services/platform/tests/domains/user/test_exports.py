"""用户导出定义（Kiwi 3114）：列集与脱敏声明 / 计数与分批取数映射。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.transfer.export_definition import ExportQuery, format_export_time
from bms_platform.domains.user.exports import USERS_EXPORT_COLUMNS, UsersExportDefinition
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3114)


class TestUsersExportDefinition(PlatformTenantDbCase):
    """导出定义：列口径 + 与列表同源取数。"""

    async def test_columns_and_masked_fields(self) -> None:
        """列集固定列序；手机号与邮箱登记为脱敏列。"""
        definition = UsersExportDefinition()

        assert [spec.key for spec in USERS_EXPORT_COLUMNS] == [
            "username",
            "name",
            "phone",
            "email",
            "status",
            "last_login_at",
        ]
        assert [spec.title for spec in USERS_EXPORT_COLUMNS][:2] == ["登录账号", "姓名"]
        assert definition.biz == "users"
        assert definition.title == "用户"
        assert dict(definition.masked_fields) == {"phone": "phone", "email": "email"}
        assert definition.columns is USERS_EXPORT_COLUMNS

    async def test_count_and_fetch_by_selected_ids(self) -> None:
        """选中集合限定取数：条数与行集都只含本用例用户。"""
        user = await self.create_user(suffix="export", status="disabled", email="e@example.com")
        definition = UsersExportDefinition()
        query = ExportQuery(ids=ConcurrentStableFrozenList((int(user.id),)))

        total = await definition.count(self.session, query)
        rows = await definition.fetch(self.session, query, offset=0, limit=10)

        assert total == 1
        assert len(rows) == 1
        row = rows[0]
        assert row["username"] == user.username
        assert row["status"] == "停用"
        assert row["email"] == "e@example.com"
        assert row["phone"] == ""
        assert row["last_login_at"] == ""

    async def test_fetch_maps_last_login_time(self) -> None:
        """最近登录时间按 UTC 文本输出（空值输出空串）。"""
        user = await self.create_user(suffix="export-time")
        user.last_login_at = datetime(2026, 11, 30, 8, 9, 10)
        await self.db.flush()
        definition = UsersExportDefinition()
        query = ExportQuery(ids=ConcurrentStableFrozenList((int(user.id),)))

        rows = await definition.fetch(self.session, query, offset=0, limit=10)

        assert rows[0]["last_login_at"] == "2026-11-30 08:09:10"
        assert format_export_time(None) == ""

    async def test_keyword_filter_keeps_list_semantics(self) -> None:
        """关键字按账号模糊匹配，与列表接口同口径。"""
        user = await self.create_user(suffix="export-kw")
        definition = UsersExportDefinition()
        query = ExportQuery(keyword=user.username)

        assert await definition.count(self.session, query) == 1
        rows = await definition.fetch(self.session, query, offset=0, limit=10)
        assert [row["username"] for row in rows] == [user.username]

    async def test_empty_selection_exports_by_filter(self) -> None:
        """空选中集合＝按筛选全量（此处以状态 + 账号关键字收敛到本用例行）。"""
        user = await self.create_user(suffix="export-empty", status="disabled")
        definition = UsersExportDefinition()
        query = ExportQuery(keyword=user.username, status="disabled", ids=ConcurrentStableFrozenList())

        rows = await definition.fetch(self.session, query, offset=0, limit=200)

        assert user.username in {row["username"] for row in rows}
