"""归档销毁服务（Kiwi 3256）：二次确认、批次文件销毁与单行销毁两条链。

口径（14_01）：
- **合规销毁必须二次确认**（`confirm=false` 即 `93006`）；
- 批次文件销毁：删数据 + 清单对象 → 原记录置 `disposed_at` / `dispose_type=destroy` → 新增一条
  `target=destroy` 的留痕记录（`detail` 记被销毁的批次主键）；
- 单行销毁：删归档库行 → 留痕记录 `target=destroy`、无文件 key（没有对象可删）。

真实本地存储（根目录落用例临时目录）：先真写数据 / 清单对象，销毁后按路径断言已被删除。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ArchiveDataNotFoundError, ArchiveDestroyConfirmRequiredError
from bms_core.models.platform.archive import SysArchiveLog
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.archive.repositories.record import ArchiveRecordRepository
from bms_platform.domains.archive.services.cold import MANIFEST_SUFFIX
from bms_platform.domains.archive.services.dispose import ArchiveDisposeService
from tests_support.archive import seed_log, seed_record, utc_now
from tests_support.cases import PlatformArchiveDbCase

pytestmark = pytest.mark.kiwi_id(3256)


class _DisposeCase(PlatformArchiveDbCase):
    """服务用例公共构造（平台库 + 归档库双会话 + 真实本地存储）。"""

    def service(self) -> ArchiveDisposeService:
        """构造销毁服务（存储根目录落本用例临时目录）。"""
        return ArchiveDisposeService(
            self.platform_session,
            self.session,
            storage=LocalObjectStorage(root=self.workdir),
        )

    async def cold_file(self, file_key: str) -> None:
        """真写一份数据 + 清单对象（销毁断言用）。"""
        storage = LocalObjectStorage(root=self.workdir)
        await storage.put(file_key, b"data")
        await storage.put(f"{file_key}{MANIFEST_SUFFIX}", b"{}")


class TestDestroyLog(_DisposeCase):
    """批次文件销毁。"""

    async def test_requires_confirmation(self) -> None:
        """未二次确认（93006）。"""
        with pytest.raises(ArchiveDestroyConfirmRequiredError):
            await self.service().destroy_log(9_000_000_000_000_000_050, confirm=False, operator_id=None)

    async def test_rejects_missing_uncold_or_disposed(self) -> None:
        """记录不存在 / 未冷化 / 已处置一律 93005。"""
        uncold = await seed_log(self.platform_session, table_name=self.slug("dis-uncold"))
        disposed = await seed_log(
            self.platform_session,
            table_name=self.slug("dis-disposed"),
            target="minio",
            file_key=f"archive/{self.ns.prefix}/disposed.ndjson.gz",
            disposed_at=utc_now(),
            dispose_type="destroy",
        )

        for log_id in (int(uncold.id), int(disposed.id), 9_000_000_000_000_000_051):
            with pytest.raises(ArchiveDataNotFoundError):
                await self.service().destroy_log(log_id, confirm=True, operator_id=None)

    async def test_destroys_objects_and_marks_disposed(self) -> None:
        """删数据 + 清单对象、置处置标记，并新增 `destroy` 留痕记录。"""
        file_key = f"archive/{self.ns.prefix}/batch.ndjson.gz"
        await self.cold_file(file_key)
        source = await seed_log(
            self.platform_session,
            table_name=self.slug("dis-ok"),
            target="minio",
            file_key=file_key,
            tenant_id=self.user_id(),
        )

        record = await self.service().destroy_log(int(source.id), confirm=True, operator_id=self.user_id())
        await self.platform_session.commit()
        original = await self.platform_session.get(SysArchiveLog, int(source.id), populate_existing=True)

        assert not (self.workdir / file_key).exists()
        assert not (self.workdir / f"{file_key}{MANIFEST_SUFFIX}").exists()
        assert original is not None
        assert original.disposed_at is not None
        assert original.dispose_type == "destroy"
        assert record.target == "destroy"
        assert record.status == "success"
        assert record.archived_count == 1
        assert record.detail is not None
        assert str(int(source.id)) in record.detail

    async def test_destroy_log_without_policy(self) -> None:
        """无策略（手工批次）也能销毁：批次键的策略段落 `none`。"""
        file_key = f"archive/{self.ns.prefix}/manual.ndjson.gz"
        await self.cold_file(file_key)
        source = await seed_log(
            self.platform_session,
            table_name=self.slug("dis-manual"),
            target="minio",
            file_key=file_key,
        )

        record = await self.service().destroy_log(int(source.id), confirm=True, operator_id=None)

        assert record.target == "destroy"
        assert record.policy_id is None


class TestDestroyRecord(_DisposeCase):
    """单行销毁。"""

    async def test_requires_confirmation(self) -> None:
        """未二次确认（93006）。"""
        with pytest.raises(ArchiveDestroyConfirmRequiredError):
            await self.service().destroy_record(
                source_table=self.slug("t"), source_id="1", confirm=False, operator_id=None
            )

    async def test_rejects_missing(self) -> None:
        """归档行不存在（93005）。"""
        with pytest.raises(ArchiveDataNotFoundError):
            await self.service().destroy_record(
                source_table=self.slug("absent"), source_id="1", confirm=True, operator_id=None
            )

    async def test_deletes_row_and_writes_trace(self) -> None:
        """删归档库行，留痕记录带源表 / 租户 / 明细。"""
        table_name = self.slug("dis-row")
        tenant = self.user_id()
        row = await seed_record(
            self.session,
            source_table=table_name,
            source_id="91",
            tenant_id=tenant,
            policy_id=3,
            batch_id=4,
        )

        record = await self.service().destroy_record(
            source_table=table_name, source_id="91", confirm=True, operator_id=tenant
        )
        gone = await ArchiveRecordRepository(self.session).get_by_source(table_name, "91")

        assert gone is None
        assert record.target == "destroy"
        assert record.table_name == table_name
        assert record.tenant_id == tenant
        assert record.file_key is None
        assert record.detail is not None
        assert "91" in record.detail
        assert int(row.id) > 0
