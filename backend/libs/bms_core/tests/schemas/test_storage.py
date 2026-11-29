"""文件分片上传契约（Kiwi 2714）：初始化请求、会话 / 分片 / 合并产物与秒传命中响应。

为什么钉住：初始化请求的 `size` 必须大于 0（空文件走分片会在合并阶段产出 0 字节对象，
前端拿到一个「成功但打不开」的文件）；`sha256` 是秒传判定与合并校验的唯一依据，不能为空；
分片序号从 1 起、分片字节数非负——序号错一位就会在合并时错位拼装，这类损坏不报错、只在打开时暴露。
"""

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from bms_core.schemas.storage import (
    DedupResponse,
    MultipartInitiateRequest,
    MultipartPartResponse,
    MultipartSessionResponse,
    StoredObjectResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2714)


class TestInitiate(UnitCase):
    """初始化请求：大小 / 摘要 / 分片大小约束。"""

    async def test_valid_request_defaults(self) -> None:
        """未指定内容类型与分片大小时留空，由基座取缺省分片大小。"""
        request = MultipartInitiateRequest(key="k", size=1, sha256="abc")

        assert request.mime is None
        assert request.part_size is None

    async def test_empty_file_is_rejected(self) -> None:
        """空文件不走分片（否则合并出 0 字节对象，前端拿到打不开的「成功」文件）。"""
        with pytest.raises(ValidationError):
            MultipartInitiateRequest(key="k", size=0, sha256="abc")

    async def test_sha256_and_key_are_required(self) -> None:
        """对象 key 与整文件摘要必填（摘要缺了秒传与合并校验都失效）。"""
        with pytest.raises(ValidationError):
            MultipartInitiateRequest(key="k", size=1, sha256="")
        with pytest.raises(ValidationError):
            MultipartInitiateRequest(key="", size=1, sha256="abc")

    async def test_part_size_must_be_positive(self) -> None:
        """显式给分片大小时必须大于 0。"""
        with pytest.raises(ValidationError):
            MultipartInitiateRequest(key="k", size=1, sha256="abc", part_size=0)


class TestResponses(UnitCase):
    """会话 / 分片 / 产物 / 秒传响应。"""

    async def test_session_shape(self) -> None:
        """会话回显目标 key 与分片总数（`part_no` 取值 1 ~ total_parts）。"""
        session = MultipartSessionResponse(upload_id="u1", key="k", part_size=1024, total_parts=3)

        assert session.total_parts == 3

    async def test_part_index_starts_at_one(self) -> None:
        """分片序号从 1 起，0 即拒绝（错一位会在合并时错位拼装）。"""
        assert MultipartPartResponse(part_no=1, etag="e", size=1024).part_no == 1
        with pytest.raises(ValidationError):
            MultipartPartResponse(part_no=0, etag="e", size=1024)
        with pytest.raises(ValidationError):
            MultipartPartResponse(part_no=1, etag="e", size=-1)

    async def test_stored_object_defaults(self) -> None:
        """合并产物缺省无内容类型与 etag（由真实实现回填）。"""
        stored = StoredObjectResponse(key="k", size=0)

        assert stored.content_type is None
        assert stored.etag is None

    async def test_dedup_carries_write_time(self) -> None:
        """秒传命中带对象写入时间（前端据此提示「已存在」而不是重新上传）。"""
        moment = datetime(2026, 1, 2, 3, 4, 5)
        dedup = DedupResponse(key="k", size=1, stored_at=moment)

        assert dedup.stored_at == moment
        assert dedup.content_type is None
