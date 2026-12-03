"""文件域契约（Kiwi 3379）：请求字段边界、响应形态与雪花主键字符串化。

契约是前后端唯一对接面：字段名 / 必填性 / 长度边界一旦漂移，前端会在运行期才炸。本文件只做
**声明层**断言（不取库、不发请求），字段口径以《数据库设计》与《API接口规范》为准。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_file.domains.file.models.file import FILE_STATUS_COMPLETED, SysFile
from bms_file.domains.file.schemas.file import (
    CleanupResult,
    DedupRequest,
    DedupResult,
    FileItem,
    FilePage,
    MultipartCompleteResult,
    MultipartInitiateRequest,
    MultipartInitiateResult,
    MultipartPartResult,
    MultipartStatusResult,
    PresignResult,
    UploadResult,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3379)

_SHA = "a" * 64
_NOW = datetime(2026, 3, 9, 8, 0, tzinfo=UTC)


class TestFileItem(ServiceUnitCase):
    """文件元数据视图。"""

    def test_from_orm_row_serializes_ids_as_strings(self) -> None:
        """从 ORM 行构造：雪花主键在 JSON 里是字符串，内部仍是整数。"""
        row = SysFile(
            id=1234567890123456,
            name="a.txt",
            ext="txt",
            bucket="bms-files",
            object_key="demo/files/2026/03/1",
            size=3,
            mime_type="text/plain",
            sha256=_SHA,
            uploader_id=1001,
            source="upload",
            status=FILE_STATUS_COMPLETED,
            version=1,
            created_at=_NOW,
        )

        item = FileItem.model_validate(row)
        payload = item.model_dump(mode="json")

        assert item.id == 1234567890123456
        assert payload["id"] == "1234567890123456"
        assert payload["uploader_id"] == "1001"
        assert payload["ext"] == "txt"

    def test_missing_system_fields_rejected(self) -> None:
        """缺主键 / 名称 / 状态等必填字段即拒（不允许半条视图）。"""
        with pytest.raises(ValidationError):
            FileItem.model_validate({"name": "a.txt"})

    def test_page_wraps_items(self) -> None:
        """分页响应固定四字段（list / total / page / size）。"""
        page = FilePage(list=ConcurrentStableList(), total=0, page=1, size=20)

        assert page.total == 0
        assert list(page.list) == []


class TestRequests(ServiceUnitCase):
    """请求契约边界。"""

    def test_multipart_initiate_requires_valid_shape(self) -> None:
        """名称非空、字节数大于 0、校验值恰好 64 位。"""
        request = MultipartInitiateRequest(name="a.txt", size=1, sha256=_SHA)

        assert request.mime is None

        for broken in (
            {"name": "", "size": 1, "sha256": _SHA},
            {"name": "a.txt", "size": 0, "sha256": _SHA},
            {"name": "a.txt", "size": 1, "sha256": "short"},
            {"name": "x" * 256, "size": 1, "sha256": _SHA},
        ):
            with pytest.raises(ValidationError):
                MultipartInitiateRequest.model_validate(broken)

    def test_dedup_request_same_boundaries(self) -> None:
        """秒传请求与分片初始化同形态（名称 / 大小 / 校验值）。"""
        request = DedupRequest(name="a.txt", size=10, sha256=_SHA, mime="text/plain")

        assert request.mime == "text/plain"

        with pytest.raises(ValidationError):
            DedupRequest(name="a.txt", size=10, sha256=_SHA[:-1])


class TestResponses(ServiceUnitCase):
    """响应契约形态。"""

    def test_upload_result(self) -> None:
        """整包上传结果字段齐全且主键字符串化。"""
        body = UploadResult(
            file_id=9,
            name="a.txt",
            mime_type="text/plain",
            size=3,
            sha256=_SHA,
            status=FILE_STATUS_COMPLETED,
        ).model_dump(mode="json")

        assert body["file_id"] == "9"
        assert body["status"] == "completed"

    def test_multipart_results(self) -> None:
        """初始化 / 分片 / 合并三份结果的关键字段。"""
        init = MultipartInitiateResult(file_id=9, upload_id="u-1", part_size=1024, total_parts=2, expires_at=_NOW)
        part = MultipartPartResult(part_no=2, etag="e", size=10)
        complete = MultipartCompleteResult(
            file_id=9, size=11, sha256=_SHA, status=FILE_STATUS_COMPLETED, completed_at=_NOW
        )

        assert init.total_parts == 2
        assert part.part_no == 2
        assert complete.completed_at == _NOW

    def test_multipart_status_lists(self) -> None:
        """断点续传状态：已上传 / 缺失两个序号清单都按契约输出（集合类型插入序）。"""
        status = MultipartStatusResult(
            file_id=9,
            upload_id="u-1",
            status="uploading",
            part_size=1024,
            total_parts=3,
            uploaded_parts=1,
            uploaded=ConcurrentStableList((1,)),
            missing=ConcurrentStableList((2, 3)),
            expires_at=_NOW,
        ).model_dump(mode="json")

        assert status["uploaded"] == [1]
        assert status["missing"] == [2, 3]

    def test_presign_and_dedup_and_cleanup(self) -> None:
        """取址 / 秒传命中 / 清理摘要三份结果。"""
        presign = PresignResult(file_id=9, url="http://s/x", expires_in=60, method="GET")
        dedup = DedupResult(file_id=9, size=10)
        cleanup = CleanupResult(scanned=3, orphaned=2, failed=1)

        assert presign.method == "GET"
        assert dedup.dedup is True
        assert (cleanup.scanned, cleanup.orphaned, cleanup.failed) == (3, 2, 1)

    def test_multipart_part_rejects_zero(self) -> None:
        """分片序号从 1 起（契约层拦住 0 / 负数）。"""
        with pytest.raises(ValidationError):
            MultipartPartResult(part_no=0, etag="e", size=1)
