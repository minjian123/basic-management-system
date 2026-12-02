"""归档执行记录端点（Kiwi 3258）：分页筛选、详情、预签名下载与销毁留痕。

口径（14_01）：
- 平台库只读会话取执行记录（`get_platform_read_db`）；分页筛选支持策略 / 表名 / 目标 / 状态 / 时间窗；
- 预签名下载只对已冷化且未处置的记录生成地址（否则 `93005`）；
- 销毁须二次确认（`93006`），成功后删对象、置处置标记并新增一条 `destroy` 留痕。

对象存储走装配态 provider（本地实现），预签名只做 key → 路径映射，不要求文件真实存在。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.models.platform.archive import SysArchiveLog
from tests_support.archive import seed_log, utc_now
from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3258)

_API = "/api/v1/archive/logs"


class TestArchiveLogApi(PlatformSessionCase):
    """执行记录读与销毁。"""

    async def test_list_filters_by_table_and_status(self) -> None:
        """表名 + 状态收敛到本用例记录（倒序）。"""
        table_name = self.slug("api-log")
        now = utc_now()
        await seed_log(self.session, table_name=table_name, status="success", started_at=now - timedelta(hours=2))
        await seed_log(self.session, table_name=table_name, status="failed", started_at=now - timedelta(hours=1))

        response = await self.http.get(
            _API,
            params={"page": 1, "size": 10, "table_name": table_name, "status": "failed"},
        )
        data = response.json()["data"]

        assert data["total"] == 1
        assert data["list"][0]["status"] == "failed"
        assert data["list"][0]["table_name"] == table_name

    async def test_list_filters_by_window(self) -> None:
        """开始时间窗筛选。"""
        table_name = self.slug("api-log-window")
        now = utc_now()
        await seed_log(self.session, table_name=table_name, started_at=now - timedelta(days=3))
        await seed_log(self.session, table_name=table_name, started_at=now - timedelta(minutes=5))

        response = await self.http.get(
            _API,
            params={
                "table_name": table_name,
                "started_from": (now - timedelta(hours=1)).isoformat(),
                "started_to": now.isoformat(),
            },
        )

        assert response.json()["data"]["total"] == 1

    async def test_detail_hit_and_missing(self) -> None:
        """详情命中回带文件 key；不存在 93005。"""
        row = await seed_log(
            self.session,
            table_name=self.slug("api-log-detail"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/d.ndjson.gz",
        )

        hit = await self.http.get(f"{_API}/{int(row.id)}")
        missing = await self.http.get(f"{_API}/9000000000000000091")

        assert hit.json()["data"]["file_key"] == row.file_key
        assert missing.json()["code"] == 93005

    async def test_download_returns_presigned(self) -> None:
        """已冷化记录可签下载地址；未冷化 93005。"""
        cold = await seed_log(
            self.session,
            table_name=self.slug("api-log-dl"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/dl.ndjson.gz",
        )
        uncold = await seed_log(self.session, table_name=self.slug("api-log-uncold"))

        signed = await self.http.get(f"{_API}/{int(cold.id)}/download")
        refused = await self.http.get(f"{_API}/{int(uncold.id)}/download")

        assert signed.json()["data"]["file_key"] == cold.file_key
        assert signed.json()["data"]["expires_in"] > 0
        assert refused.json()["code"] == 93005

    async def test_destroy_requires_confirmation(self) -> None:
        """未二次确认（93006）。"""
        row = await seed_log(
            self.session,
            table_name=self.slug("api-log-confirm"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/c.ndjson.gz",
        )

        response = await self.http.post(f"{_API}/{int(row.id)}/destroy", json={"confirm": False})

        assert response.json()["code"] == 93006

    async def test_destroy_writes_trace(self) -> None:
        """销毁成功：原记录置处置标记，回带 `target=destroy` 的留痕记录。"""
        row = await seed_log(
            self.session,
            table_name=self.slug("api-log-destroy"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/x.ndjson.gz",
        )

        response = await self.http.post(f"{_API}/{int(row.id)}/destroy", json={"confirm": True})
        data = response.json()["data"]
        await self.session.commit()
        original = await self.session.get(SysArchiveLog, int(row.id), populate_existing=True)

        assert data["target"] == "destroy"
        assert data["status"] == "success"
        assert original is not None
        assert original.disposed_at is not None
