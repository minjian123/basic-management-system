"""归档查询服务（Kiwi 3253）：执行记录分页、归档数据时间窗与租户收敛、预签名下载与载荷解码。

口径（14_01）：
- **时间窗**：未给归档时间范围时回看 `[archive].query_default_days`；起始晚于结束即参数非法；
  跨度超 `query_max_days` 按 `93008` 拒绝；
- **租户收敛**：审计管理员（`log:query`）可跨租户；普通用户强制本租户，缺租户上下文直接拒绝；
- **下载**：只对已冷化且未处置的记录签预签名地址，其余一律 `93005`。

对象存储用**真实实现**（`LocalObjectStorage`）但根目录落在本用例临时目录——预签名语义保持真实，
又不往仓库 `var/storage` 写文件。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import get_settings
from bms_core.core.context import reset_current_tenant_id, set_current_tenant_id
from bms_core.core.exceptions import ArchiveDataNotFoundError, ArchiveQueryRangeExceededError, ParamError
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.archive.schemas.archive import ArchiveDataQuery
from bms_platform.domains.archive.services.query import ArchiveQueryService
from tests_support.archive import seed_log, seed_record, utc_now
from tests_support.cases import PlatformArchiveDbCase

pytestmark = pytest.mark.kiwi_id(3253)


class _QueryCase(PlatformArchiveDbCase):
    """服务用例公共构造（归档库 + 平台库双会话 + 真实本地存储）。"""

    def service(self, *, clock: datetime | None = None) -> ArchiveQueryService:
        """构造查询服务（存储根目录落本用例临时目录）。"""
        return ArchiveQueryService(
            self.platform_session,
            self.session,
            settings=get_settings(),
            storage=LocalObjectStorage(root=self.workdir),
            clock=clock,
        )


class TestLogQueries(_QueryCase):
    """执行记录分页与详情。"""

    async def test_list_logs_filters(self) -> None:
        """按表名 + 状态收敛到本用例记录。"""
        table_name = self.slug("q-log")
        await seed_log(self.platform_session, table_name=table_name, status="success")
        await seed_log(self.platform_session, table_name=table_name, status="failed")

        rows, total = await self.service().list_logs(page=1, size=10, table_name=table_name, status="failed")

        assert total == 1
        assert rows[0].table_name == table_name
        assert rows[0].status == "failed"

    async def test_get_log_hit_and_missing(self) -> None:
        """详情命中；不存在（93005）。"""
        table_name = self.slug("q-log-get")
        row = await seed_log(self.platform_session, table_name=table_name)

        hit = await self.service().get_log(int(row.id))
        with pytest.raises(ArchiveDataNotFoundError):
            await self.service().get_log(9_000_000_000_000_000_040)

        assert int(hit.id) == int(row.id)


class TestDataQueries(_QueryCase):
    """归档数据查询（时间窗与租户收敛）。"""

    async def test_query_data_by_source_filters(self) -> None:
        """源表 + 源主键收敛到本用例归档行，载荷可解码。"""
        table_name = self.slug("q-data")
        record = await seed_record(
            self.session,
            source_table=table_name,
            source_id="71",
            policy_id=1,
            batch_id=1,
            payload=ConcurrentStableDict({"name": "旧值"}),
        )
        clock = utc_now()

        rows, total = await self.service(clock=clock).query_data(
            ArchiveDataQuery(source_table=table_name, source_id="71"),
            page=1,
            size=10,
            allow_cross_tenant=True,
        )

        assert total == 1
        assert int(rows[0].id) == int(record.id)
        assert dict(self.service().decode(rows[0])) == {"name": "旧值"}

    async def test_query_data_default_window(self) -> None:
        """未给时间窗时按默认回看天数收敛（刚写入的行在窗口内）。"""
        table_name = self.slug("q-data-default")
        await seed_record(self.session, source_table=table_name, source_id="72", policy_id=1, batch_id=1)

        rows, total = await self.service(clock=utc_now()).query_data(
            ArchiveDataQuery(source_table=table_name),
            page=1,
            size=10,
            allow_cross_tenant=True,
        )

        assert total == 1
        assert rows[0].source_id == "72"

    async def test_query_data_rejects_inverted_window(self) -> None:
        """起始晚于结束（10001）。"""
        now = utc_now()

        with pytest.raises(ParamError):
            await self.service(clock=now).query_data(
                ArchiveDataQuery(stored_from=now, stored_to=now - timedelta(days=1)),
                page=1,
                size=10,
                allow_cross_tenant=True,
            )

    async def test_query_data_rejects_wide_window(self) -> None:
        """跨度超 `query_max_days`（93008）。"""
        now = utc_now()
        max_days = get_settings().archive_options.query_max_days

        with pytest.raises(ArchiveQueryRangeExceededError):
            await self.service(clock=now).query_data(
                ArchiveDataQuery(stored_from=now - timedelta(days=max_days + 1), stored_to=now),
                page=1,
                size=10,
                allow_cross_tenant=True,
            )

    async def test_query_data_forces_own_tenant(self) -> None:
        """普通用户强制本租户：看不到别的租户的行。"""
        table_name = self.slug("q-data-tenant")
        tenant = self.user_id()
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="81",
            tenant_id=tenant,
            policy_id=1,
            batch_id=1,
        )
        await seed_record(
            self.session,
            source_table=table_name,
            source_id="82",
            tenant_id=tenant + 1,
            policy_id=1,
            batch_id=1,
        )
        token = set_current_tenant_id(str(tenant))
        try:
            rows, total = await self.service(clock=utc_now()).query_data(
                ArchiveDataQuery(source_table=table_name, tenant_id=tenant + 1),
                page=1,
                size=10,
                allow_cross_tenant=False,
            )
        finally:
            reset_current_tenant_id(token)

        assert total == 1
        assert rows[0].source_id == "81"

    async def test_query_data_requires_tenant_context(self) -> None:
        """普通用户缺租户上下文（10001）。"""
        with pytest.raises(ParamError):
            await self.service(clock=utc_now()).query_data(
                ArchiveDataQuery(source_table=self.slug("q-data-nocontext")),
                page=1,
                size=10,
                allow_cross_tenant=False,
            )


class TestDownload(_QueryCase):
    """预签名下载。"""

    async def test_download_signs_cold_file(self) -> None:
        """已冷化且未处置：回带预签名地址与对象 key。"""
        table_name = self.slug("q-dl")
        row = await seed_log(
            self.platform_session,
            table_name=table_name,
            target="minio",
            file_key=f"archive/{self.ns.prefix}/data.ndjson.gz",
        )

        presigned = await self.service().download(int(row.id))

        assert presigned.file_key == row.file_key
        assert presigned.expires_in > 0
        assert presigned.url.startswith("file://")

    async def test_download_rejects_uncold_or_disposed(self) -> None:
        """未冷化 / 已处置 / 记录不存在一律 93005。"""
        uncold = await seed_log(self.platform_session, table_name=self.slug("q-dl-uncold"))
        disposed = await seed_log(
            self.platform_session,
            table_name=self.slug("q-dl-disposed"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/disposed.ndjson.gz",
            disposed_at=utc_now(),
            dispose_type="destroy",
        )

        for log_id in (int(uncold.id), int(disposed.id), 9_000_000_000_000_000_041):
            with pytest.raises(ArchiveDataNotFoundError):
                await self.service().download(log_id)
