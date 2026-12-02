"""回收站查询服务（Kiwi 3288）：模块计数 / 分页 / 详情 / 清理批次。

查询口径三条：只列**可见表**（隐藏子表 95004）、只列**已软删**行、关键字按表规格的关键字列匹配。
共享库上计数一律用「包含性」断言（别人也有回收站数据），分页用主键集合限定。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import get_settings
from bms_core.core.exceptions import ParamError, RecycleRecordNotFoundError, RecycleTableNotSupportedError
from bms_core.models.platform.recycle import RECYCLE_LOG_STATUS_SUCCESS
from bms_platform.domains.recycle.services.query import RecycleQueryService
from tests_support.cases import PlatformTenantSessionCase
from tests_support.recycle import days_ago, mark_deleted, seed_recycle_log, utc_now

pytestmark = pytest.mark.kiwi_id(3288)


class TestRecycleQueryService(PlatformTenantSessionCase):
    """查询服务。"""

    def service(self) -> RecycleQueryService:
        """构造查询服务。"""
        return RecycleQueryService(self.session, get_settings().recycle_options)

    async def test_modules_contain_own_table(self) -> None:
        """模块分组按登记顺序，角色表在自己的模块里且计数包含自造行。"""
        role = await self.create_role(suffix="query-mod")
        await mark_deleted(self.session, role)

        modules = await self.service().modules()
        role_module = next((item for item in modules if item.module_key == "role"), None)

        assert role_module is not None
        assert "sys_role" in [table.table for table in role_module.tables]
        assert role_module.deleted_count >= 1
        assert all(item.deleted_count >= 0 for item in modules)

    async def test_page_by_keyword_and_window(self) -> None:
        """单表分页：关键字命中自造行，时间窗过滤越界行。"""
        hit_name = self.slug("query-role")
        hit = await self.create_role(suffix="query-kw", name=hit_name)
        await mark_deleted(self.session, hit)
        other = await self.create_role(suffix="query-other", name=self.slug("query-other"))
        await mark_deleted(self.session, other, at=days_ago(5))

        rows, total = await self.service().page(
            "sys_role",
            keyword=hit_name,
            deleted_from=None,
            deleted_to=None,
            page=1,
            size=50,
        )
        windowed, window_total = await self.service().page(
            "sys_role",
            keyword=None,
            deleted_from=utc_now(),
            deleted_to=utc_now(),
            page=1,
            size=50,
        )

        assert total >= 1
        assert int(hit.id) in [row.id for row in rows]
        assert int(other.id) not in [row.id for row in rows]
        assert window_total == 0
        assert list(windowed) == []

    async def test_page_rejects_hidden_table_and_reversed_window(self) -> None:
        """隐藏子表 95004；时间起止颠倒 10001。"""
        with pytest.raises(RecycleTableNotSupportedError):
            await self.service().page(
                "sys_icon_i18n", keyword=None, deleted_from=None, deleted_to=None, page=1, size=10
            )
        with pytest.raises(ParamError):
            await self.service().page(
                "sys_role",
                keyword=None,
                deleted_from=utc_now(),
                deleted_to=days_ago(1),
                page=1,
                size=10,
            )

    async def test_detail_hits_and_rejects_live_row(self) -> None:
        """详情返回展示列快照；未删除行按 95001。"""
        title = self.slug("query-detail-role")
        role = await self.create_role(suffix="query-detail", name=title)
        await mark_deleted(self.session, role)
        live = await self.create_role(suffix="query-live")

        detail = await self.service().detail("sys_role", int(str(role.id)))

        assert detail.table == "sys_role"
        assert detail.title == title
        assert detail.fields
        with pytest.raises(RecycleRecordNotFoundError):
            await self.service().detail("sys_role", int(str(live.id)))

    async def test_cleanups_filters_and_validation(self) -> None:
        """清理批次分页：表名 + 状态筛选；状态非法与起止颠倒都 10001。"""
        log = await seed_recycle_log(
            self.session, table_name="sys_role", status=RECYCLE_LOG_STATUS_SUCCESS, deleted_count=2
        )

        rows, total = await self.service().cleanups(
            table_name="sys_role",
            status=RECYCLE_LOG_STATUS_SUCCESS,
            started_from=None,
            started_to=None,
            page=1,
            size=50,
        )

        assert total >= 1
        assert int(log.id) in [int(row.id) for row in rows]
        assert all(row.status == RECYCLE_LOG_STATUS_SUCCESS for row in rows)

        unfiltered, unfiltered_total = await self.service().cleanups(
            table_name=None, status=None, started_from=None, started_to=None, page=1, size=10
        )
        windowed, windowed_total = await self.service().cleanups(
            table_name=None,
            status=None,
            started_from=days_ago(1),
            started_to=utc_now(),
            page=1,
            size=10,
        )

        assert unfiltered_total >= 1
        assert unfiltered and all(row.deleted_at is None for row in unfiltered)
        assert windowed_total >= 1
        assert windowed
        with pytest.raises(ParamError):
            await self.service().cleanups(
                table_name=None, status="ghost", started_from=None, started_to=None, page=1, size=10
            )
        with pytest.raises(ParamError):
            await self.service().cleanups(
                table_name=None,
                status=None,
                started_from=utc_now(),
                started_to=days_ago(1),
                page=1,
                size=10,
            )
