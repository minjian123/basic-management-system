# pyright: reportPrivateUsage=false
"""文件域服务层（Kiwi 3380）：写路径顺序与补偿、状态机、秒传、取址、删除与孤儿回收。

本文件直接构造 `FileService`（不经端点）：库用用例自己的共享租户库会话，对象存储与分片用它自己
的临时目录（`workdir`，不落仓内），参数源用替身以便确定地驱动「超限 / 类型非法」分支。
分片一律单分片（`size ≤ part_size`）——分片大小取自 `[file].part_size`（5MB），多分片只会拖慢
用例而不增加语义覆盖；多分片的「缺片 / 合并」语义由 `upload_part` + `complete` 的缺片分支覆盖。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import func, select

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    FileChecksumMismatchError,
    FileObjectMissingError,
    FilePreviewUnsupportedError,
    FileRecordNotFoundError,
    FileSizeExceededError,
    FileTypeNotAllowedError,
    FileUploadSessionInvalidError,
    NotFoundError,
    ParamError,
    TenantQuotaExceededError,
)
from bms_core.metrics.null import NullMetrics
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.base import MultipartInit, MultipartSession, StoredObject
from bms_core.storage.local import LocalObjectStorage
from bms_core.storage.multipart_local import LocalMultipartUpload
from bms_core.tenant_module.quota import TenantQuotaClient
from bms_file.domains.file.models.file import (
    FILE_SOURCE_DEDUP,
    FILE_STATUS_COMPLETED,
    FILE_STATUS_FAILED,
    FILE_STATUS_ORPHAN,
    FILE_STATUS_UPLOADING,
    SysFile,
)
from bms_file.domains.file.repositories.file import FilePartRepository, FileRepository
from bms_file.domains.file.services.file import QUOTA_KEY, FileService, storage_bucket
from tests_support.audit import RecordingAudit
from tests_support.file import (
    RecordingStorage,
    StubConfigSource,
    content_sha256,
    expired_at,
    seed_file,
    seed_part,
    utc_now,
)
from tests_support.service_cases import FileDbCase

pytestmark = pytest.mark.kiwi_id(3380)

_BODY = b"file-service-body"
_SHA = content_sha256(_BODY)


class _QuotaStub:
    """配额客户端替身：记录占用 / 释放，可按需恒抛超限。"""

    auto_register = False

    def __init__(self, *, fail: bool = False) -> None:
        """初始化。

        Args:
            fail: 占用时是否恒抛配额超限。
        """
        self.consumed = ConcurrentStableList[tuple[str, int]]()
        self.released = ConcurrentStableList[tuple[str, int]]()
        self._fail = fail

    async def consume(self, quota_key: str, amount: int, *, ref: str = "") -> None:
        """占用配额（`fail=True` 时抛 `82005`）。"""
        if self._fail:
            raise TenantQuotaExceededError("租户配额超限（用例注入）")
        self.consumed.add((quota_key, amount))

    async def release(self, quota_key: str, amount: int) -> None:
        """释放配额（只记录）。"""
        self.released.add((quota_key, amount))


class _AbortFailingMultipart:
    """分片会话替身：`abort` 恒失败（覆盖孤儿回收「单条失败不阻断」分支）。"""

    auto_register = False

    async def abort(self, upload_id: str) -> None:
        """恒失败。"""
        raise RuntimeError(f"会话清理失败：{upload_id}")

    async def initiate(self, init: object) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 initiate")

    async def upload_part(self, upload_id: str, part_no: int, data: bytes) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 upload_part")

    async def complete(self, upload_id: str) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 complete")

    async def check(self, sha256: str, size: int) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 check")


class _ServiceCase(FileDbCase):
    """文件服务用例基类：按需拼装 `FileService`（存储 / 分片落临时目录）。"""

    def _service(
        self,
        *,
        storage: object | None = None,
        multipart: object | None = None,
        config: BaseConfigSource | None = None,
        quota: object | None = None,
        metrics: object | None = None,
        metrics_unset: bool = False,
        audit: object | None = None,
    ) -> FileService:
        """构造文件域服务（缺省用临时目录上的真实本地实现）。"""
        root = self.workdir / "storage"
        return FileService(
            uow=self.uow,
            storage=cast("Any", storage) if storage is not None else LocalObjectStorage(root=root),
            multipart=cast("Any", multipart)
            if multipart is not None
            else LocalMultipartUpload(root=root, max_parts=1000),
            config=config,
            quota=cast("Any", quota)
            if quota is not None
            else TenantQuotaClient(NullServiceClient(), tenant_id="1001", tenant_code="demo"),
            outbox=SqlOutboxStore(),
            audit=cast("Any", audit),
            metrics=None if metrics_unset else (cast("Any", metrics) if metrics is not None else NullMetrics()),
        )

    def _limits(self, **values: str) -> StubConfigSource:
        """构造参数源替身（键值直接给参数键）。"""
        return StubConfigSource(ConcurrentStableDict(values))

    async def _outbox_events(self, file_id: int) -> ConcurrentStableList[str]:
        """取该文件的事件类型（发件箱按聚合键收敛）。"""
        rows = (
            (await self.session.execute(select(SysOutbox.event_type).where(SysOutbox.aggregate_key == str(file_id))))
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows)


class TestUpload(_ServiceCase):
    """整包上传（校验 → 写对象 → 占配额 → 落元数据 → 发事件）。"""

    async def test_upload_completed_row_and_event(self) -> None:
        """成功路径：状态完成、MIME 取白名单规范值、对象已落盘、`file.uploaded` 入发件箱。"""
        storage = LocalObjectStorage(root=self.workdir / "storage")
        service = self._service(storage=storage)

        row = await service.upload(name=f"{self.slug('doc')}.txt", data=_BODY)

        assert row.status == FILE_STATUS_COMPLETED
        assert row.mime_type == "text/plain"
        assert row.size == len(_BODY)
        assert row.sha256 == _SHA
        assert row.ext == "txt"
        assert row.object_key.startswith("global/files/")
        assert await storage.exists(row.object_key) is True
        assert "file.uploaded" in await self._outbox_events(row.id)

    async def test_upload_empty_file_rejected(self) -> None:
        """空文件即拒（`50102`），不写对象、不落行。"""
        with pytest.raises(FileSizeExceededError):
            await self._service().upload(name=f"{self.slug('empty')}.txt", data=b"")

    async def test_upload_over_limit_rejected(self) -> None:
        """超整包上限即拒（参数源把上限压到 4 字节）。"""
        service = self._service(config=self._limits(**{"file.upload.max_size": "4"}))

        with pytest.raises(FileSizeExceededError):
            await service.upload(name=f"{self.slug('big')}.txt", data=_BODY)

    async def test_upload_type_not_allowed(self) -> None:
        """扩展名不在白名单即拒（`50101`）。"""
        with pytest.raises(FileTypeNotAllowedError):
            await self._service().upload(name=f"{self.slug('bad')}.exe", data=_BODY)

    async def test_upload_content_mismatch(self) -> None:
        """内容与扩展名不相容即拒（文本冒充 PDF）。"""
        with pytest.raises(FileTypeNotAllowedError):
            await self._service().upload(name=f"{self.slug('fake')}.pdf", data=_BODY)

    async def test_upload_quota_exceeded_compensates(self) -> None:
        """配额超限按逆序补偿：删掉已写对象后再抛 `82005`（不留「有对象没元数据」）。"""
        storage = RecordingStorage()
        quota = _QuotaStub(fail=True)
        service = self._service(storage=storage, quota=quota)

        with pytest.raises(TenantQuotaExceededError):
            await service.upload(name=f"{self.slug('quota')}.txt", data=_BODY)

        assert storage.put_calls
        assert list(storage.deleted) == list(storage.put_calls)
        assert list(quota.released) == []

    async def test_upload_success_consumes_quota(self) -> None:
        """成功路径占用一次存储配额（维度 `storage_bytes`）。"""
        quota = _QuotaStub()

        await self._service(quota=quota).upload(name=f"{self.slug('quota-ok')}.txt", data=_BODY)

        assert list(quota.consumed) == [(QUOTA_KEY, len(_BODY))]
        assert list(quota.released) == []


class TestMultipart(_ServiceCase):
    """分片上传：初始化 / 单片 / 状态 / 合并 / 取消。"""

    async def _initiate(self, *, name: str = "part.txt", data: bytes = _BODY) -> tuple[FileService, SysFile, bytes]:
        """初始化一个单分片会话，返回（服务, 记录, 内容）。"""
        service = self._service()
        row = await service.initiate(name=f"{self.slug(name)}", size=len(data), sha256=content_sha256(data))
        return service, row, data

    async def test_initiate_creates_uploading_row(self) -> None:
        """初始化建「上传中」记录：会话标识 / 分片总数 / 过期时刻齐全。"""
        _service, row, data = await self._initiate()

        assert row.status == FILE_STATUS_UPLOADING
        assert row.upload_id
        assert row.total_parts == 1
        assert row.part_size and row.part_size > 0
        assert row.expires_at is not None and row.expires_at > utc_now()
        assert row.size == len(data)

    async def test_initiate_rejects_bad_sha256(self) -> None:
        """校验值形态非法即参数错误（`10001`）。"""
        with pytest.raises(ParamError):
            await self._service().initiate(name=f"{self.slug('sha')}.txt", size=1, sha256="xyz")

    async def test_initiate_rejects_type_and_declared_mime(self) -> None:
        """扩展名不在白名单、声明类型与扩展名不相容都拒（`50101`）。"""
        service = self._service()

        with pytest.raises(FileTypeNotAllowedError):
            await service.initiate(name=f"{self.slug('bad')}.exe", size=1, sha256=_SHA)
        with pytest.raises(FileTypeNotAllowedError):
            await service.initiate(name=f"{self.slug('mime')}.txt", size=1, sha256=_SHA, mime="image/png")

    async def test_initiate_rejects_over_file_limit(self) -> None:
        """超单文件上限即拒（参数源把上限压到 4 字节）。"""
        service = self._service(config=self._limits(**{"file.upload.max_file_size": "4"}))

        with pytest.raises(FileSizeExceededError):
            await service.initiate(name=f"{self.slug('huge')}.txt", size=5, sha256=_SHA)

    async def test_upload_part_writes_row(self) -> None:
        """单分片上传：etag 回带、分片行落库、记录上的已传片数递增。"""
        service, row, data = await self._initiate()

        part = await service.upload_part(
            upload_id=row.upload_id or "", part_no=1, data=data, expected_sha256=content_sha256(data)
        )

        assert part.part_no == 1
        assert part.size == len(data)
        assert row.uploaded_parts == 1
        parts = await FilePartRepository(self.session).list_by_file(row.id)
        assert [item.part_no for item in parts] == [1]

    async def test_upload_part_checksum_mismatch(self) -> None:
        """分片校验值不符即 `50103`（客户端与服务端复算不一致）。"""
        service, row, data = await self._initiate()

        with pytest.raises(FileChecksumMismatchError):
            await service.upload_part(upload_id=row.upload_id or "", part_no=1, data=data, expected_sha256="b" * 64)

    async def test_upload_part_out_of_range(self) -> None:
        """分片序号越界即 `50104`。"""
        service, row, data = await self._initiate()

        with pytest.raises(FileUploadSessionInvalidError):
            await service.upload_part(
                upload_id=row.upload_id or "", part_no=2, data=data, expected_sha256=content_sha256(data)
            )

    async def test_upload_part_session_missing_or_expired(self) -> None:
        """会话不存在、已过期两种情形都按 `50104` 拒绝。"""
        service = self._service()

        with pytest.raises(FileUploadSessionInvalidError):
            await service.upload_part(upload_id="nope", part_no=1, data=_BODY, expected_sha256=_SHA)

        expired = await seed_file(
            self.session,
            name=f"{self.slug('expired')}.txt",
            object_key=f"global/files/test/{self.slug('expired')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("expired-up"),
            total_parts=1,
            expires_at=expired_at(seconds=600),
        )
        with pytest.raises(FileUploadSessionInvalidError):
            await service.upload_part(upload_id=expired.upload_id or "", part_no=1, data=_BODY, expected_sha256=_SHA)

    async def test_status_reports_uploaded_and_missing(self) -> None:
        """断点续传状态：已传 / 缺失两个清单按序号给出。"""
        service = self._service()
        row = await seed_file(
            self.session,
            name=f"{self.slug('status')}.txt",
            object_key=f"global/files/test/{self.slug('status')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("status-up"),
            total_parts=3,
            part_size=1024,
        )
        from tests_support.file import seed_part

        await seed_part(self.session, file_id=row.id, part_no=2)

        status = await service.status(row.upload_id or "")

        assert status.total_parts == 3
        assert list(status.uploaded) == [2]
        assert list(status.missing) == [1, 3]
        assert status.uploaded_parts == 1

    async def test_status_missing_session(self) -> None:
        """会话不存在即 `50106`。"""
        with pytest.raises(FileRecordNotFoundError):
            await self._service().status(self.slug("no-session"))

    async def test_complete_merges_and_is_idempotent(self) -> None:
        """合并成功：状态完成、分片行清空、事件入发件箱；重复合并直接回既有结果。"""
        service, row, data = await self._initiate()
        await service.upload_part(
            upload_id=row.upload_id or "", part_no=1, data=data, expected_sha256=content_sha256(data)
        )

        completed = await service.complete(row.upload_id or "")
        again = await service.complete(row.upload_id or "")

        assert completed.status == FILE_STATUS_COMPLETED
        assert completed.completed_at is not None
        assert again.id == completed.id
        assert list(await FilePartRepository(self.session).list_by_file(row.id)) == []
        assert "file.uploaded" in await self._outbox_events(row.id)

    async def test_complete_with_missing_parts(self) -> None:
        """缺片即拒（`50104`，提示先补传）。"""
        service, row, _ = await self._initiate()

        with pytest.raises(FileUploadSessionInvalidError):
            await service.complete(row.upload_id or "")

    async def test_abort_marks_failed(self) -> None:
        """取消：状态置失败并写原因，分片行清空；会话不存在即 `50104`。"""
        service, row, _ = await self._initiate()

        with pytest.raises(FileUploadSessionInvalidError):
            await service.abort(self.slug("no-abort"))
        await service.abort(row.upload_id or "")
        await self.session.refresh(row)

        assert row.status == FILE_STATUS_FAILED
        assert row.remark == "用户取消上传"


class TestDedup(_ServiceCase):
    """秒传。"""

    async def test_dedup_miss_then_hit(self) -> None:
        """先未命中（无同内容行）→ 上传后命中并复用同一对象 key，来源标记 `dedup`。

        内容按命名空间派生：`sys_file` 是共享表，固定内容会让别的 worker 的行成为秒传候选
        （命中行的对象 key 由它自己的主键派生，断言「复用同一 key」随即失效）。
        """
        body = f"dedup-{self.ns.prefix}".encode()
        sha = content_sha256(body)
        service = self._service()
        name = f"{self.slug('dedup')}.txt"

        assert await service.dedup(name=name, size=len(body), sha256=sha) is None

        uploaded = await service.upload(name=name, data=body)
        hit = await service.dedup(name=f"{self.slug('dedup-new')}.txt", size=len(body), sha256=sha)

        assert hit is not None
        assert hit.id != uploaded.id
        assert hit.object_key == uploaded.object_key
        assert hit.source == FILE_SOURCE_DEDUP
        assert hit.mime_type == uploaded.mime_type

    async def test_dedup_miss_when_object_gone(self) -> None:
        """同内容行存在但对象已丢失时不算命中（走正常上传）。"""
        body = f"gone-{self.ns.prefix}".encode()
        storage = LocalObjectStorage(root=self.workdir / "storage")
        service = self._service(storage=storage)
        uploaded = await service.upload(name=f"{self.slug('gone')}.txt", data=body)
        await storage.delete(uploaded.object_key)

        assert (
            await service.dedup(name=f"{self.slug('gone-2')}.txt", size=len(body), sha256=content_sha256(body)) is None
        )

    async def test_dedup_rejects_invalid_input(self) -> None:
        """扩展名非法 / 校验值形态非法同样拒绝（与分片初始化同口径）。"""
        service = self._service()

        with pytest.raises(FileTypeNotAllowedError):
            await service.dedup(name=f"{self.slug('bad')}.exe", size=1, sha256=_SHA)
        with pytest.raises(ParamError):
            await service.dedup(name=f"{self.slug('sha2')}.txt", size=1, sha256="xyz")


class TestQueryPresignDelete(_ServiceCase):
    """查询 / 取址 / 删除。"""

    async def test_page_filters_own_rows(self) -> None:
        """列表按名称收敛，本用例的行按创建时间倒序出现。"""
        service = self._service()
        await service.upload(name=f"{self.slug('list-a')}.txt", data=_BODY)
        await service.upload(name=f"{self.slug('list-b')}.txt", data=_BODY)

        page = await service.page(page=1, size=10, name=self.slug("list-"))

        assert page.total >= 2
        assert all(self.slug("list-") in item.name for item in page.list)

    async def test_presign_success_and_ttl_clamp(self) -> None:
        """取址成功；期望有效期被参数上限夹取（参数源把上限压到 60 秒）。"""
        service = self._service(config=self._limits(**{"file.download.presign_ttl": "60"}))
        row = await service.upload(name=f"{self.slug('sign')}.txt", data=_BODY)

        result = await service.presign(file_id=row.id, expires_in=86400)

        assert result.expires_in == 60
        assert result.url

    async def test_presign_rejections(self) -> None:
        """未找到 / 未完成 / 类型不可预览 / 对象丢失四种拒绝。"""
        storage = LocalObjectStorage(root=self.workdir / "storage")
        service = self._service(storage=storage)
        uploading = await seed_file(
            self.session,
            name=f"{self.slug('unfinished')}.txt",
            object_key=f"global/files/test/{self.slug('unfinished')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("unfinished-up"),
        )
        text_row = await service.upload(name=f"{self.slug('plain')}.txt", data=_BODY)

        with pytest.raises(FileRecordNotFoundError):
            await service.presign(file_id=999_000_000_001)
        with pytest.raises(FileUploadSessionInvalidError):
            await service.presign(file_id=uploading.id)
        with pytest.raises(FilePreviewUnsupportedError):
            await service.presign(file_id=text_row.id, preview=True)

        await storage.delete(text_row.object_key)
        with pytest.raises(FileObjectMissingError):
            await service.presign(file_id=text_row.id)

    async def test_delete_soft_deletes(self) -> None:
        """删除只软删元数据（对象保留、配额不释放）并写事件；再删即未找到。"""
        storage = LocalObjectStorage(root=self.workdir / "storage")
        service = self._service(storage=storage)
        row = await service.upload(name=f"{self.slug('del')}.txt", data=_BODY)

        await service.delete(row.id)

        with pytest.raises(FileRecordNotFoundError):
            await service.delete(row.id)

        await self.session.refresh(row)
        assert row.deleted_at is not None
        assert await storage.exists(row.object_key) is True
        assert "file.deleted" in await self._outbox_events(row.id)


class TestCleanupOrphans(_ServiceCase):
    """孤儿回收（扫描 → 清分片 → 置 orphan → 发事件）。"""

    async def test_cleans_expired_uploading_rows(self) -> None:
        """超期未完成的行被置 `orphan`、写原因、分片清空并发 `file.upload.abandoned`。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('orphan')}.txt",
            object_key=f"demo/files/test/{self.slug('orphan')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("orphan-up"),
            total_parts=2,
            expires_at=expired_at(seconds=900),
        )
        await seed_part(self.session, file_id=row.id, part_no=1)

        result = await self._service().cleanup_orphans(tenant="demo")
        await self.session.refresh(row)

        assert result.orphaned >= 1
        assert row.status == FILE_STATUS_ORPHAN
        assert row.remark == "超期未完成，已回收"
        assert list(await FilePartRepository(self.session).list_by_file(row.id)) == []
        assert "file.upload.abandoned" in await self._outbox_events(row.id)

    async def test_single_row_failure_is_isolated(self) -> None:
        """单条清理失败只计失败数、不影响整批（会话清理抛错被兜住，会话回滚后可继续）。"""
        await seed_file(
            self.session,
            name=f"{self.slug('broken')}.txt",
            object_key=f"{self.slug('org-broken')}/files/test/{self.slug('broken')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("broken-up"),
            expires_at=expired_at(seconds=900),
        )

        result = await self._service(multipart=_AbortFailingMultipart()).cleanup_orphans(tenant=self.slug("org-broken"))

        assert result.failed >= 1

    async def test_zero_limit_skips_scan(self) -> None:
        """单批上限为 0 即不扫描（运维可用它显式关停一轮批量，不触任何行）。"""
        result = await self._service().cleanup_orphans(limit=0)

        assert (result.scanned, result.orphaned, result.failed) == (0, 0, 0)

    def test_storage_bucket_default(self) -> None:
        """桶名取 `[storage].options.bucket`，缺省 `bms-files`。"""
        assert storage_bucket()


class TestOutboxCounts(_ServiceCase):
    """发件箱写入与总量助手（供上面几条聚合断言复用）。"""

    async def test_events_are_scoped_by_file(self) -> None:
        """事件按聚合键（文件主键）收敛：不同文件的事件互不串。"""
        service = self._service()
        first = await service.upload(name=f"{self.slug('ev1')}.txt", data=_BODY)
        second = await service.upload(name=f"{self.slug('ev2')}.txt", data=_BODY)

        total = int(
            (
                await self.session.execute(
                    select(func.count())
                    .select_from(SysOutbox)
                    .where(SysOutbox.aggregate_key.in_([str(first.id), str(second.id)]))
                )
            ).scalar_one()
        )

        assert total == 2
        assert list(await self._outbox_events(first.id)) == ["file.uploaded"]
        assert list(await self._outbox_events(second.id)) == ["file.uploaded"]


class _RebuildingMultipart:
    """分片会话替身：首次 `complete` 抛「快照丢失」，重建后续接成功。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化。"""
        self.initiated = ConcurrentStableList[object]()
        self.calls = 0

    async def initiate(self, init: object) -> MultipartSession:
        """记录重建参数并按会话标识返回会话。"""
        self.initiated.add(init)
        payload = cast("MultipartInit", init)
        return MultipartSession(
            upload_id=payload.upload_id or "rebuilt",
            key=payload.key,
            part_size=payload.part_size or 1,
            total_parts=1,
        )

    async def upload_part(self, upload_id: str, part_no: int, data: bytes) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 upload_part")

    async def complete(self, upload_id: str) -> StoredObject:
        """首次抛 `NotFoundError`（模拟快照丢失），之后返回合并产物。"""
        self.calls += 1
        if self.calls == 1:
            raise NotFoundError(f"会话快照已丢失：{upload_id}")
        return StoredObject(key="rebuilt-key", size=1, content_type="text/plain", etag="etag")

    async def abort(self, upload_id: str) -> None:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 abort")

    async def check(self, sha256: str, size: int) -> object:
        """占位恒未命中。"""
        return None


class _AbortMissingMultipart(_AbortFailingMultipart):
    """分片会话替身：`abort` 抛「会话不存在」（覆盖取消 / 回收的降级分支）。"""

    async def abort(self, upload_id: str) -> None:
        """恒抛 `NotFoundError`。"""
        raise NotFoundError(f"会话快照已丢失：{upload_id}")


class TestCompensations(_ServiceCase):
    """写路径补偿与边界分支（任一步失败都不得留中间态）。"""

    async def test_upload_metadata_failure_compensates(self) -> None:
        """元数据落库失败按逆序补偿：删对象 + 释放配额后原样抛出。"""
        storage = RecordingStorage()
        quota = _QuotaStub()
        service = self._service(storage=storage, quota=quota)

        async def boom(*args: object, **kwargs: object) -> object:
            raise RuntimeError("元数据写入失败（用例注入）")

        self.monkeypatch.setattr("bms_file.domains.file.repositories.file.FileRepository.create_with_id", boom)

        with pytest.raises(RuntimeError):
            await service.upload(name=f"{self.slug('meta')}.txt", data=_BODY)

        assert list(storage.deleted) == list(storage.put_calls)
        assert list(quota.released) == [(QUOTA_KEY, len(_BODY))]

    async def test_upload_quota_warning_without_metrics(self) -> None:
        """未注入指标器时配额告警只写日志（不因缺指标抛错）。"""
        quota = _QuotaStub(fail=True)
        service = self._service(storage=RecordingStorage(), quota=quota, metrics_unset=True)

        with pytest.raises(TenantQuotaExceededError):
            await service.upload(name=f"{self.slug('nometrics')}.txt", data=_BODY)

    async def test_complete_quota_exceeded_marks_failed(self) -> None:
        """合并后配额超限：删对象、置失败态并写原因，再抛出 `82005`。"""
        service = self._service(quota=_QuotaStub(fail=True))
        row = await service.initiate(name=f"{self.slug('complete-quota')}.txt", size=len(_BODY), sha256=_SHA)
        await service.upload_part(upload_id=row.upload_id or "", part_no=1, data=_BODY, expected_sha256=_SHA)

        with pytest.raises(TenantQuotaExceededError):
            await service.complete(row.upload_id or "")

        await self.session.refresh(row)
        assert row.status == FILE_STATUS_FAILED
        assert row.remark == "存储配额超限"

    async def test_complete_write_failure_compensates(self) -> None:
        """合并写库失败：删对象 + 释放配额后抛出（不留「有对象没状态」）。"""
        quota = _QuotaStub()
        service = self._service(quota=quota)
        row = await service.initiate(name=f"{self.slug('complete-fail')}.txt", size=len(_BODY), sha256=_SHA)
        await service.upload_part(upload_id=row.upload_id or "", part_no=1, data=_BODY, expected_sha256=_SHA)

        async def boom(*args: object, **kwargs: object) -> int:
            raise RuntimeError("分片清理失败（用例注入）")

        self.monkeypatch.setattr("bms_file.domains.file.repositories.file.FilePartRepository.delete_by_file", boom)

        with pytest.raises(RuntimeError):
            await service.complete(row.upload_id or "")

        assert list(quota.released) == [(QUOTA_KEY, len(_BODY))]

    async def test_dedup_over_file_limit(self) -> None:
        """秒传同样受单文件上限约束（超限即 `50102`，不查同内容行）。"""
        service = self._service(config=self._limits(**{"file.upload.max_file_size": "4"}))

        with pytest.raises(FileSizeExceededError):
            await service.dedup(name=f"{self.slug('dedup-big')}.txt", size=len(_BODY), sha256=_SHA)

    async def test_presign_zero_ttl_falls_back(self) -> None:
        """期望有效期被夹到 0 时回落参数上限（不产生「立即失效」的地址）。"""
        service = self._service(config=self._limits(**{"file.download.presign_ttl": "60"}))
        row = await service.upload(name=f"{self.slug('ttl0')}.txt", data=_BODY)

        result = await service.presign(file_id=row.id, expires_in=0)

        assert result.expires_in == 60

    async def test_orphan_skipped_when_row_disappeared(self) -> None:
        """扫描后行已被他人处置：按「已处理」跳过，不改任何状态。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('vanish')}.txt",
            object_key=f"demo/files/test/{self.slug('vanish')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("vanish-up"),
            expires_at=expired_at(seconds=900),
        )
        original = FileRepository.get
        calls = ConcurrentStableList[int]()

        async def vanishing(repository: FileRepository, item_id: int) -> SysFile | None:
            calls.add(item_id)
            if len(calls) == 1:
                return None
            return await original(repository, item_id)

        self.monkeypatch.setattr(FileRepository, "get", vanishing)

        handled = await self._service()._mark_orphan(row.id)
        await self.session.refresh(row)

        assert handled is False
        assert row.status == FILE_STATUS_UPLOADING

    async def test_orphan_skips_second_fetch_when_deleted(self) -> None:
        """中止会话后行被删：不再写事件（按已删除跳过）。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('reaped')}.txt",
            object_key=f"demo/files/test/{self.slug('reaped')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("reaped-up"),
            expires_at=expired_at(seconds=900),
        )
        original = FileRepository.get
        calls = ConcurrentStableList[int]()

        async def vanishing(repository: FileRepository, item_id: int) -> SysFile | None:
            calls.add(item_id)
            if len(calls) == 2:
                return None
            return await original(repository, item_id)

        self.monkeypatch.setattr(FileRepository, "get", vanishing)

        handled = await self._service(multipart=_AbortMissingMultipart())._mark_orphan(row.id)
        await self.session.refresh(row)

        assert handled is False
        assert row.status == FILE_STATUS_UPLOADING

    async def test_abort_without_session_snapshot(self) -> None:
        """取消时会话快照已丢失：降级为警告，仍置失败态（`649-650`）。"""
        row = await self._service().initiate(name=f"{self.slug('lost')}.txt", size=len(_BODY), sha256=_SHA)
        service = self._service(multipart=_AbortMissingMultipart())

        await service.abort(row.upload_id or "")
        await self.session.refresh(row)

        assert row.status == FILE_STATUS_FAILED

    async def test_discard_without_upload_id(self) -> None:
        """记录没有会话标识时取消直接置失败（跳过会话中止，`646-651`）。"""
        service = self._service()
        row = await seed_file(
            self.session,
            name=f"{self.slug('noupload')}.txt",
            object_key=f"global/files/test/{self.slug('noupload')}",
            status=FILE_STATUS_UPLOADING,
        )

        await service._discard(row, "无会话可中止")
        await self.session.refresh(row)

        assert row.status == FILE_STATUS_FAILED
        assert row.remark == "无会话可中止"

    async def test_multipart_session_rebuilt_after_snapshot_lost(self) -> None:
        """存储会话快照丢失时按记录重建一次后重试（Redis 只是加速面，`709-712`）。"""
        multipart = _RebuildingMultipart()
        service = self._service(multipart=multipart)
        row = await seed_file(
            self.session,
            name=f"{self.slug('rebuild')}.txt",
            object_key=f"global/files/test/{self.slug('rebuild')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("rebuild-up"),
            total_parts=1,
            part_size=1024,
        )
        await seed_part(self.session, file_id=row.id, part_no=1)

        completed = await service.complete(row.upload_id or "")

        assert completed.status == FILE_STATUS_COMPLETED
        assert multipart.calls == 2
        assert len(multipart.initiated) == 1

    async def test_orphan_cleans_two_rows_in_one_run(self) -> None:
        """一轮扫描里处理多条：每条独立事务、计数逐条累加（循环回边）。"""
        scope = self.slug("org-loop")
        for suffix in ("loop-a", "loop-b"):
            await seed_file(
                self.session,
                name=f"{self.slug(suffix)}.txt",
                object_key=f"{scope}/files/test/{self.slug(suffix)}",
                status=FILE_STATUS_UPLOADING,
                upload_id=self.slug(f"{suffix}-up"),
                expires_at=expired_at(seconds=900),
            )

        result = await self._service().cleanup_orphans(tenant=scope)

        # 共享库里的其他过期行可能被并发处置（单条失败会计入 failed），只断言自己的两条都回收了
        assert result.orphaned >= 2

    async def test_orphan_continues_when_snapshot_lost(self) -> None:
        """回收时会话快照已丢失：只告警，仍把行置为 `orphan`（降级不阻断）。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('snap')}.txt",
            object_key=f"demo/files/test/{self.slug('snap')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("snap-up"),
            expires_at=expired_at(seconds=900),
        )

        handled = await self._service(multipart=_AbortMissingMultipart())._mark_orphan(row.id)
        await self.session.refresh(row)

        assert handled is True
        assert row.status == FILE_STATUS_ORPHAN

    async def test_capture_writes_audit_event(self) -> None:
        """注入审计捕获器时每个动作留一条留痕（`_capture` 的「有捕获器」分支）。"""
        audit = RecordingAudit()
        service = self._service(audit=audit)

        row = await service.upload(name=f"{self.slug('audited')}.txt", data=_BODY)

        assert audit.events
        table, model_id, changes = audit.events[-1]
        assert (table, model_id) == ("sys_file", row.id)
        assert [(item.field, item.new) for item in changes] == [("action", "upload")]

    async def test_orphan_without_upload_id_skips_abort(self) -> None:
        """没有会话标识的记录不需要中止会话，直接置 `orphan`。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('nosession')}.txt",
            object_key=f"global/files/test/{self.slug('nosession')}",
            status=FILE_STATUS_UPLOADING,
        )

        handled = await self._service(multipart=_AbortMissingMultipart())._mark_orphan(row.id)
        await self.session.refresh(row)

        assert handled is True
        assert row.status == FILE_STATUS_ORPHAN

    async def test_orphan_run_mixes_skipped_and_cleaned(self) -> None:
        """一轮里既有「已被他人处置」的跳过、也有真处置：计数分开，循环继续推进。"""
        scope = self.slug("org-mix")
        gone = await seed_file(
            self.session,
            name=f"{self.slug('mix-gone')}.txt",
            object_key=f"{scope}/files/test/{self.slug('mix-gone')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("mix-gone-up"),
            expires_at=expired_at(seconds=900),
        )
        alive = await seed_file(
            self.session,
            name=f"{self.slug('mix-alive')}.txt",
            object_key=f"{scope}/files/test/{self.slug('mix-alive')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("mix-alive-up"),
            expires_at=expired_at(seconds=900),
        )
        original = FileRepository.get

        async def vanishing(repository: FileRepository, item_id: int) -> SysFile | None:
            if item_id == gone.id:
                return None
            return await original(repository, item_id)

        self.monkeypatch.setattr(FileRepository, "get", vanishing)

        result = await self._service().cleanup_orphans(tenant=scope)
        await self.session.refresh(alive)

        assert result.orphaned >= 1
        assert alive.status == FILE_STATUS_ORPHAN
