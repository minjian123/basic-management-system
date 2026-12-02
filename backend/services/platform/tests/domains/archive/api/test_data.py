"""归档数据端点（Kiwi 3259）：只读分页查询与单条销毁。

口径（14_01）：
- 查询**只读归档库**（`get_archive_read_db`）：源表 / 源主键 / 源月份 / 租户 / 归档时间窗五类筛选；
  审计管理员（持 `log:query`）可跨租户，普通用户由本租户上下文强制收敛；
- 单条销毁走归档库写会话 + 平台库工作单元：删归档行 → 平台库留痕（`93006` 未确认 / `93005` 未命中）。

用例基类同时给「归档库会话 + 平台库副会话 + 装配态应用」——端点两库都要用。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_platform.domains.archive.repositories.record import ArchiveRecordRepository
from tests_support.archive import seed_record, utc_now
from tests_support.cases import PlatformArchiveSessionCase

pytestmark = pytest.mark.kiwi_id(3259)

_API = "/api/v1/archive/data"


class TestArchiveDataApi(PlatformArchiveSessionCase):
    """归档数据查询与销毁。"""

    async def test_query_by_source_returns_payload(self) -> None:
        """按源表 + 源主键查询：回带解码后的载荷，主键为字符串。"""
        table_name = self.slug("api-data")
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="111",
            policy_id=1,
            batch_id=1,
            payload=ConcurrentStableDict({"name": "旧值"}),
        )

        response = await self.http.get(
            _API,
            params={"page": 1, "size": 10, "source_table": table_name, "source_id": "111"},
        )
        data = response.json()["data"]

        assert data["total"] == 1
        assert data["list"][0]["source_id"] == "111"
        assert data["list"][0]["payload"] == {"name": "旧值"}
        assert data["list"][0]["id"] == str(int(data["list"][0]["id"]))

    async def test_query_filters_by_tenant_and_window(self) -> None:
        """租户 + 归档时间窗筛选（审计管理员可指定租户）。"""
        table_name = self.slug("api-data-window")
        tenant = self.user_id()
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="121",
            tenant_id=tenant,
            policy_id=1,
            batch_id=1,
        )
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="122",
            tenant_id=tenant + 1,
            policy_id=1,
            batch_id=1,
        )

        response = await self.http.get(
            _API,
            params={
                "source_table": table_name,
                "tenant_id": tenant,
                "page": 1,
                "size": 10,
            },
        )
        data = response.json()["data"]

        assert data["total"] == 1
        assert data["list"][0]["source_id"] == "121"
        assert data["list"][0]["tenant_id"] == str(tenant)

    async def test_query_rejects_inverted_window(self) -> None:
        """起始晚于结束（10001）。"""
        now = utc_now()

        response = await self.http.get(
            _API,
            params={"stored_from": now.isoformat(), "stored_to": (now.replace(year=now.year - 1)).isoformat()},
        )

        assert response.json()["code"] == 10001

    async def test_query_rejects_wide_window(self) -> None:
        """跨度超 `query_max_days`（93008）。"""
        now = utc_now()

        response = await self.http.get(
            _API,
            params={
                "stored_from": (now.replace(year=now.year - 2)).isoformat(),
                "stored_to": now.isoformat(),
            },
        )

        assert response.json()["code"] == 93008

    async def test_destroy_requires_confirmation(self) -> None:
        """未二次确认（93006）。"""
        response = await self.http.post(
            f"{_API}/destroy",
            json={"source_table": self.slug("api-data-confirm"), "source_id": "1", "confirm": False},
        )

        assert response.json()["code"] == 93006

    async def test_destroy_missing_row(self) -> None:
        """归档行不存在（93005）。"""
        response = await self.http.post(
            f"{_API}/destroy",
            json={"source_table": self.slug("api-data-absent"), "source_id": "1", "confirm": True},
        )

        assert response.json()["code"] == 93005

    async def test_destroy_deletes_row_and_writes_trace(self) -> None:
        """销毁成功：归档行消失，回带 `target=destroy` 留痕。"""
        table_name = self.slug("api-data-destroy")
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="131",
            policy_id=5,
            batch_id=6,
            payload=ConcurrentStableDict({"name": "待销毁"}),
        )

        response = await self.http.post(
            f"{_API}/destroy",
            json={"source_table": table_name, "source_id": "131", "confirm": True},
        )
        data = response.json()["data"]
        gone = await ArchiveRecordRepository(self.session).get_by_source(table_name, "131")

        assert data["target"] == "destroy"
        assert data["table_name"] == table_name
        assert gone is None
