"""本地分片合并与校验（Kiwi 2853）：流式拼接 + 摘要复算 + 分片清理。

为什么钉住：本地合并是唯一把分片「拼成最终对象」的地方——拼接顺序错一位内容就永久损坏（且
摘要校验若被跳过就查不出来）；合并后不删分片，磁盘会被已完成的会话无限占满。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import cast

import pytest

from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import FileChecksumMismatchError, NotFoundError
from bms_core.storage.base import MultipartInit
from bms_core.storage.multipart import UploadSession, UploadSessionStore
from bms_core.storage.multipart_local import ETAG_LENGTH, LocalMultipartUpload
from bms_core.testing.case import UnitCase
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2853)

_DATA = b"0123456789"
"""待上传内容（10 字节 → 按 4 字节分片为 4 + 4 + 2）。"""

_KEY = "t1/files/a.bin"
"""目标对象 key。"""


class _LocalCase(UnitCase):
    """公共前置：临时根目录 + 进程内假 Redis 会话存储。"""

    async def setup_layer(self) -> None:
        """建待测实现（默认开启摘要复算）。"""
        await super().setup_layer()
        self.root = cast("Path", self.tmp_path)
        self.redis = FakeSharedRedisClient()
        self.upload = self._build()

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        await self.redis.async_client().aclose()
        await super().cleanup_layer()

    def _build(self, *, verify_sha256: bool = True) -> LocalMultipartUpload:
        """构造待测实现（按需覆盖摘要开关）。

        Args:
            verify_sha256: 是否复算整文件摘要。

        Returns:
            LocalMultipartUpload: 本地分片实现。
        """
        return LocalMultipartUpload(
            root=self.root,
            part_size=4,
            verify_sha256=verify_sha256,
            store=UploadSessionStore(ttl_seconds=60, client=self.redis),
        )

    def _part_path(self, part_no: int) -> Path:
        """分片文件路径。

        Args:
            part_no: 分片序号。

        Returns:
            Path: 分片文件路径。
        """
        return self.root / f"{_KEY}.part.{part_no:05d}"


class TestFullFlow(_LocalCase):
    """初始化 → 分片 → 合并的完整链路。"""

    async def test_merge_writes_final_object_and_clears_parts(self) -> None:
        """合并产物内容与摘要正确，分片被清理。"""
        session = await self.upload.initiate(
            MultipartInit(key=_KEY, size=len(_DATA), sha256=hashlib.sha256(_DATA).hexdigest(), mime="text/plain")
        )
        for part_no, chunk in enumerate((_DATA[:4], _DATA[4:8], _DATA[8:]), start=1):
            await self.upload.upload_part(session.upload_id, part_no, chunk)

        stored = await self.upload.complete(session.upload_id)

        assert (self.root / _KEY).read_bytes() == _DATA
        assert stored.size == len(_DATA)
        assert stored.content_type == "text/plain"
        assert stored.etag == hashlib.sha256(_DATA).hexdigest()[:ETAG_LENGTH]
        assert [path for path in (self.root / "t1" / "files").iterdir() if ".part." in path.name] == []

    async def test_checksum_mismatch_removes_product(self) -> None:
        """声明摘要不符时删掉已写产物并报校验失败。"""
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=len(_DATA), sha256="0" * 64))
        for part_no, chunk in enumerate((_DATA[:4], _DATA[4:8], _DATA[8:]), start=1):
            await self.upload.upload_part(session.upload_id, part_no, chunk)

        with pytest.raises(FileChecksumMismatchError):
            await self.upload.complete(session.upload_id)

        assert (self.root / _KEY).exists() is False

    async def test_verify_switch_off_accepts_any_checksum(self) -> None:
        """关闭复算时不校验声明摘要。"""
        upload = self._build(verify_sha256=False)
        session = await upload.initiate(MultipartInit(key=_KEY, size=4, sha256="0" * 64))
        await upload.upload_part(session.upload_id, 1, b"abcd")

        stored = await upload.complete(session.upload_id)

        assert stored.etag == hashlib.sha256(b"abcd").hexdigest()[:ETAG_LENGTH]

    async def test_missing_part_is_not_found(self) -> None:
        """缺片即报不存在（不进拼接）。"""
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=len(_DATA), sha256="sha"))
        await self.upload.upload_part(session.upload_id, 1, _DATA[:4])

        with pytest.raises(NotFoundError):
            await self.upload.complete(session.upload_id)

    async def test_abort_removes_parts(self) -> None:
        """取消清空已落分片。"""
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=len(_DATA), sha256="sha"))
        await self.upload.upload_part(session.upload_id, 1, _DATA[:4])

        await self.upload.abort(session.upload_id)

        assert self._part_path(1).exists() is False


class TestPartPrimitives(_LocalCase):
    """分片层小件：存在判定 / 摘要复算 / 删除。"""

    async def test_part_size_none_when_missing(self) -> None:
        """未上传的分片长度为 None。"""
        assert await self.upload._part_size(_KEY, 1) is None

    async def test_sha256_of_missing_object(self) -> None:
        """对象不存在时复算摘要转不存在错误。"""
        with pytest.raises(NotFoundError) as excinfo:
            await self.upload._sha256_of("missing.bin")

        self.assert_error(excinfo.value, code=ErrorCode.NOT_FOUND)

    async def test_delete_object_is_idempotent(self) -> None:
        """删除最终对象幂等（不存在不报错）。"""
        await self.upload._delete_object("missing.bin")
        (self.root / "x.bin").write_bytes(b"x")

        await self.upload._delete_object("x.bin")

        assert (self.root / "x.bin").exists() is False

    async def test_concat_reports_missing_part(self) -> None:
        """拼接阶段发现缺片即报不存在（会话校验被绕过时的兜底）。"""
        session = UploadSession(key=_KEY, size=4, sha256="sha", mime=None, part_size=4, total_parts=1)

        with pytest.raises(NotFoundError):
            self.upload._concat(session)

    async def test_hash_file_streams_content(self) -> None:
        """流式复算与内容摘要一致。"""
        path = self.root / "h.bin"
        path.write_bytes(_DATA)

        assert LocalMultipartUpload._hash_file(path) == hashlib.sha256(_DATA).hexdigest()
