"""对象存储与分片占位实现（Kiwi 2855）：固定返回 + 内存会话表。

为什么钉住：未接入真实存储时装配仍要能启动——占位若抛错，上传入口直接崩；占位分片会话表还要
保持「未知会话 / 序号越界报不存在」与真实实现同口径，否则上层分支在占位期永不执行。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import NotFoundError
from bms_core.storage.base import (
    DEFAULT_PART_SIZE,
    DEFAULT_PRESIGN_TTL,
    NULL_ETAG,
    NULL_PRESIGNED_URL,
    NULL_UPLOAD_ID,
    MultipartInit,
)
from bms_core.storage.null import NullMultipartUpload, NullObjectStorage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2855)


class TestNullObjectStorage(UnitCase):
    """占位对象存储：固定返回、不落盘。"""

    async def test_put_echoes_metadata_with_null_etag(self) -> None:
        """写入只取长度回显，etag 为占位值。"""
        stored = await NullObjectStorage().put("k", b"12345", content_type="text/plain")

        assert (stored.key, stored.size, stored.content_type, stored.etag) == ("k", 5, "text/plain", NULL_ETAG)

    async def test_read_delete_exists_presign(self) -> None:
        """读取空字节 / 删除空操作 / 恒存在 / 固定预签名。"""
        storage = NullObjectStorage()

        assert await storage.get("k") == b""
        assert await storage.delete("k") is None
        assert await storage.exists("k") is True

        presigned = await storage.presign("k", method="PUT")
        assert presigned.url == NULL_PRESIGNED_URL
        assert (presigned.method, presigned.expires_in) == ("PUT", DEFAULT_PRESIGN_TTL)
        assert isinstance(storage, BaseNullObject)


class TestNullMultipartUpload(UnitCase):
    """占位分片上传：内存会话表 + 固定返回。"""

    async def test_initiate_sequence_and_default_part_size(self) -> None:
        """会话标识按前缀递增；分片大小缺省取 5MB，总数按上限取整。"""
        upload = NullMultipartUpload()

        first = await upload.initiate(MultipartInit(key="k", size=DEFAULT_PART_SIZE + 1, sha256="s"))
        second = await upload.initiate(MultipartInit(key="k2", size=6, sha256="s", part_size=4))

        assert first.upload_id == f"{NULL_UPLOAD_ID}-1"
        assert first.part_size == DEFAULT_PART_SIZE
        assert first.total_parts == 2
        assert (second.upload_id, second.part_size, second.total_parts) == (f"{NULL_UPLOAD_ID}-2", 4, 2)

    async def test_upload_part_echo_and_bounds(self) -> None:
        """分片回显占位 etag；序号越界与会话缺失都报不存在。"""
        upload = NullMultipartUpload()
        session = await upload.initiate(MultipartInit(key="k", size=8, sha256="s", part_size=4))

        part = await upload.upload_part(session.upload_id, 2, b"xxxx")
        assert (part.part_no, part.etag, part.size) == (2, NULL_ETAG, 4)

        for upload_id, part_no in ((session.upload_id, 0), (session.upload_id, 3), ("missing", 1)):
            with pytest.raises(NotFoundError) as excinfo:
                await upload.upload_part(upload_id, part_no, b"x")

            self.assert_error(excinfo.value, code=ErrorCode.NOT_FOUND)

    async def test_complete_and_abort_close_session(self) -> None:
        """合并回显会话 key / size / mime 并结束会话；取消同样结束会话。"""
        upload = NullMultipartUpload()
        session = await upload.initiate(MultipartInit(key="k", size=6, sha256="s", part_size=4, mime="text/plain"))

        stored = await upload.complete(session.upload_id)
        assert (stored.key, stored.size, stored.content_type, stored.etag) == ("k", 6, "text/plain", NULL_ETAG)

        with pytest.raises(NotFoundError):
            await upload.complete(session.upload_id)

        other = await upload.initiate(MultipartInit(key="k2", size=4, sha256="s", part_size=4))
        assert await upload.abort(other.upload_id) is None

        with pytest.raises(NotFoundError):
            await upload.abort(other.upload_id)

    async def test_check_never_hits(self) -> None:
        """秒传判定恒未命中（避免上层跳过上传）。"""
        assert await NullMultipartUpload().check("s", 10) is None
