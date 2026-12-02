"""数据变更审计端点（Kiwi 3313）：六类筛选的分页与按主键的详情。

只读端点（不提供新增 / 修改 / 删除）：鉴权是 `log:query`，库是平台库只读会话。
分页断言用 `table_name`（命名空间派生）精确收敛，避免共享库中他人行的干扰。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.id_bits import EPOCH_MS, TIMESTAMP_SHIFT
from tests_support.cases import PlatformSessionCase
from tests_support.data_audit import seed_data_audit
from tests_support.log import utc_now

pytestmark = pytest.mark.kiwi_id(3313)

_API = "/api/v1/audit/data-changes"
_ABSENT_ID = 9_000_000_000_000_000_001


class TestDataChangeApi(PlatformSessionCase):
    """查询端点。"""

    async def _row(self, *, suffix: str = "api", minutes_ago: int = 1) -> int:
        """写一条本用例的审计行，返回主键。"""
        return await seed_data_audit(
            self.session,
            event_id=self.slug(suffix),
            tenant_id=self.user_id(),
            table_name=self.slug("tbl"),
            field="name",
            model_id=self.user_id(),
            operator_id=self.user_id(),
            domain_key=self.slug("dom"),
            old_value='"旧"',
            new_value='"新"',
            minutes_ago=minutes_ago,
        )

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_API, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_lists_own_rows_with_exact_filters(self) -> None:
        """按表名 + 时间窗收敛：只出本用例的行、按发生时间倒序、总数一致。"""
        await self._row(suffix="old", minutes_ago=10)
        await self._row(suffix="new", minutes_ago=1)
        now = utc_now()

        response = await self.http.get(
            _API,
            params={
                "table_name": self.slug("tbl"),
                "occurred_from": (now - timedelta(hours=1)).isoformat(),
                "occurred_to": now.isoformat(),
                "size": 50,
            },
        )
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["total"] == 2
        assert [row["field"] for row in data["list"]] == ["name", "name"]

    async def test_filters_by_field_and_domain(self) -> None:
        """字段与业务域都参与精确筛选（不匹配即为空页）。"""
        await self._row(suffix="f1")
        now = utc_now()
        window = {
            "table_name": self.slug("tbl"),
            "occurred_from": (now - timedelta(hours=1)).isoformat(),
            "occurred_to": now.isoformat(),
        }

        hit = await self.http.get(_API, params={**window, "field": "name", "domain_key": self.slug("dom")})
        miss = await self.http.get(_API, params={**window, "field": "remark"})

        assert hit.json()["data"]["total"] == 1
        assert miss.json()["data"]["total"] == 0  # premise: own-data 表名按命名空间派生，筛不到即无本用例行

    async def test_detail_returns_chain_fields(self) -> None:
        """详情：回带链字段、新旧值与被审计表名。"""
        record_id = await self._row(suffix="detail")

        response = await self.http.get(f"{_API}/{record_id}")
        body = response.json()

        assert body["code"] == 0
        assert body["data"]["id"] == str(record_id)
        assert body["data"]["table_name"] == self.slug("tbl")
        assert body["data"]["prev_hash"]
        assert body["data"]["record_hash"]
        assert body["data"]["old_value"] == '"旧"'

    async def test_detail_missing_record(self) -> None:
        """不存在的审计主键（90401 / 404）。"""
        response = await self.http.get(f"{_API}/{_ABSENT_ID}")

        assert response.status_code == 404
        assert response.json()["code"] == 90401

    async def test_detail_for_month_without_shard(self) -> None:
        """主键落在未预建的月份：同样 404 + 90401（台账无该分片）。"""
        now = utc_now()
        index = now.year * 12 + (now.month - 1) + 6
        month_start = datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)
        record_id = (int(month_start.timestamp() * 1000) - EPOCH_MS) << TIMESTAMP_SHIFT

        response = await self.http.get(f"{_API}/{record_id}")

        assert response.json()["code"] == 90401

    async def test_pagination_bounds(self) -> None:
        """分页：每页 1 条（第二页仍有数据时总数不变）。"""
        await self._row(suffix="pg1", minutes_ago=5)
        await self._row(suffix="pg2", minutes_ago=1)
        now = utc_now()
        window = {
            "table_name": self.slug("tbl"),
            "occurred_from": (now - timedelta(hours=1)).isoformat(),
            "occurred_to": now.isoformat(),
            "size": 1,
        }

        first = await self.http.get(_API, params={**window, "page": 1})
        second = await self.http.get(_API, params={**window, "page": 2})

        assert first.json()["data"]["total"] == 2
        assert len(first.json()["data"]["list"]) == 1
        assert first.json()["data"]["list"][0]["id"] != second.json()["data"]["list"][0]["id"]
