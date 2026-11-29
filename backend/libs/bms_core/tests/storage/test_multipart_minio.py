"""MinIO 服务端组合分片（Kiwi 2854）：组合对象 + 摘要复算 + 错误语义。

为什么钉住：MinIO 合并走服务端组合（不把内容拉回进程），一旦分片 key 派生错或组合源顺序错，
产物内容就永久错乱且不会报错；摘要复算是唯一能发现它的地方，失败必须删产物再抛错。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import hashlib
from typing import Any, cast

import pytest
from minio.error import S3Error

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import FileChecksumMismatchError, FileSizeExceededError, NotFoundError
from bms_core.storage.base import STORAGE_BUCKET, MultipartInit
from bms_core.storage.multipart import UploadSession, UploadSessionStore
from bms_core.storage.multipart_minio import ETAG_LENGTH, MinioMultipartUpload
from bms_core.testing.case import UnitCase
from tests_support.redis import FakeSharedRedisClient

pytestmark = pytest.mark.kiwi_id(2854)

_DATA = b"0123456789"
"""待上传内容（10 字节 → 4 + 4 + 2 三片）。"""

_KEY = "t1/files/a.bin"
"""目标对象 key。"""


def _s3_error(code: str) -> S3Error:
    """构造指定错误码的 S3 异常。

    Args:
        code: S3 错误码。

    Returns:
        S3Error: 服务端异常实例。
    """
    response = cast("Any", _Response(b""))
    return S3Error(response, code, "message", "resource", "request-id", "host-id")


class _Response:
    """SDK 响应替身：按块返回内容。"""

    def __init__(self, data: bytes) -> None:
        """记录响应体。"""
        self._data = data
        self.offset = 0

    def read(self, size: int | None = None) -> bytes:
        """按块读取（size 为空时一次读完）。"""
        end = len(self._data) if size is None else self.offset + size
        chunk = self._data[self.offset : end]
        self.offset += len(chunk)
        return chunk

    def close(self) -> None:
        """空关闭。"""

    def release_conn(self) -> None:
        """空释放。"""


class _Client:
    """MinIO 客户端替身：记录调用并按需抛错。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.puts: ConcurrentStableList[tuple[str, str, int]] = ConcurrentStableList()
        self.removes: ConcurrentStableList[str] = ConcurrentStableList()
        self.composed: ConcurrentStableList[tuple[str, int, Any]] = ConcurrentStableList()
        self.sizes: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        self.error: S3Error | None = None
        self.put_etag: str | None = "server-etag"
        self.payload = _DATA
        self.size = len(_DATA)

    def put_object(self, bucket: str, key: str, data: Any, length: int) -> object:
        """记录分片写入（含长度）并回显结果对象。"""
        del data
        self.puts.append((bucket, key, length))
        self.sizes[key] = length
        return _PutResult(self.put_etag)

    def stat_object(self, bucket: str, key: str) -> object:
        """返回对象元数据（已写分片取真实长度），或按预设抛错。"""
        del bucket
        if self.error is not None:
            raise self.error
        return _StatResult(self.sizes.get(key, self.size))

    def remove_object(self, bucket: str, key: str) -> None:
        """记录删除，或按预设抛错。"""
        del bucket
        if self.error is not None:
            raise self.error
        self.removes.append(key)

    def compose_object(self, bucket: str, key: str, sources: Any, metadata: Any = None) -> None:
        """记录组合请求（源个数与元数据）。"""
        del bucket, key
        self.composed.append(("compose", len(sources), metadata))

    def get_object(self, bucket: str, key: str) -> _Response:
        """返回响应体，或按预设抛错。"""
        del bucket, key
        if self.error is not None:
            raise self.error
        return _Response(self.payload)


class _PutResult:
    """写入结果替身（etag 可缺省）。"""

    def __init__(self, etag: str | None) -> None:
        """记录 etag。"""
        if etag is not None:
            self.etag = etag


class _StatResult:
    """对象元数据替身。"""

    def __init__(self, size: int) -> None:
        """记录字节数。"""
        self.size = size


class _MinioCase(UnitCase):
    """公共前置：注入替身客户端 + 假 Redis 会话存储。"""

    async def setup_layer(self) -> None:
        """建待测实现。"""
        await super().setup_layer()
        self.redis = FakeSharedRedisClient()
        self.fake_client = _Client()
        self.upload = self._build()

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        await self.redis.async_client().aclose()
        await super().cleanup_layer()

    def _build(self, *, max_parts: int = 10000, verify_sha256: bool = True) -> MinioMultipartUpload:
        """构造待测实现（注入替身客户端）。

        Args:
            max_parts: 分片数上限。
            verify_sha256: 是否复算整文件摘要。

        Returns:
            MinioMultipartUpload: MinIO 分片实现。
        """
        upload = MinioMultipartUpload(
            endpoint="127.0.0.1:9000",
            access_key="ak",
            secret_key="sk",
            part_size=4,
            max_parts=max_parts,
            verify_sha256=verify_sha256,
            store=UploadSessionStore(ttl_seconds=60, client=self.redis),
        )
        upload._client = self.fake_client
        return upload


class TestPartPrimitives(_MinioCase):
    """分片写入 / 长度 / 删除。"""

    async def test_put_part_uses_server_etag(self) -> None:
        """分片写对象，etag 取服务端返回值。"""
        etag = await self.upload._write_part(_KEY, 1, b"abcd")

        assert etag == "server-etag"
        assert list(self.fake_client.puts) == [(STORAGE_BUCKET, f"{_KEY}.part.00001", 4)]

    async def test_put_part_falls_back_to_digest(self) -> None:
        """服务端未给 etag 时回落内容摘要前缀。"""
        self.fake_client.put_etag = None

        etag = await self.upload._write_part(_KEY, 2, b"abcd")

        assert etag == hashlib.sha256(b"abcd").hexdigest()[:ETAG_LENGTH]

    async def test_part_size(self) -> None:
        """分片存在取声明字节数；服务端异常按不存在。"""
        assert await self.upload._part_size(_KEY, 1) == len(_DATA)

        self.fake_client.error = _s3_error("NoSuchKey")
        assert await self.upload._part_size(_KEY, 1) is None

    async def test_remove_is_idempotent(self) -> None:
        """删除幂等：`NoSuchKey` 不报错；其它错误上抛。"""
        await self.upload._delete_part(_KEY, 1)
        assert list(self.fake_client.removes) == [f"{_KEY}.part.00001"]

        self.fake_client.error = _s3_error("NoSuchKey")
        await self.upload._delete_object(_KEY)

        self.fake_client.error = _s3_error("AccessDenied")
        with pytest.raises(S3Error):
            await self.upload._delete_part(_KEY, 1)


class TestCompose(_MinioCase):
    """服务端组合与摘要复算。"""

    async def test_compose_without_content_type(self) -> None:
        """无内容类型时组合元数据为空，源个数与分片数一致。"""
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=len(_DATA), sha256=_sha(_DATA)))
        for part_no, chunk in enumerate((_DATA[:4], _DATA[4:8], _DATA[8:]), start=1):
            await self.upload.upload_part(session.upload_id, part_no, chunk)

        stored = await self.upload.complete(session.upload_id)

        assert (stored.key, stored.size) == (_KEY, len(_DATA))
        assert stored.etag == _sha(_DATA)[:ETAG_LENGTH]
        assert list(self.fake_client.composed) == [("compose", 3, None)]

    async def test_compose_passes_content_type_metadata(self) -> None:
        """有内容类型时按 `Content-Type` 元数据提交组合。"""
        self.fake_client.payload = b"abcd"
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=4, sha256=_sha(b"abcd"), mime="text/plain"))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")

        await self.upload.complete(session.upload_id)

        assert list(self.fake_client.composed) == [("compose", 1, {"Content-Type": "text/plain"})]

    async def test_compose_rejects_too_many_parts(self) -> None:
        """组合前再校验分片数上限（会话可能是重建的旧快照）。"""
        upload = self._build(max_parts=1)
        await upload.session_store.save(
            "u-old",
            UploadSession(key=_KEY, size=8, sha256=_sha(b"abcdefgh"), mime=None, part_size=4, total_parts=2),
        )
        await upload.upload_part("u-old", 1, b"abcd")
        await upload.upload_part("u-old", 2, b"abcd")

        with pytest.raises(FileSizeExceededError):
            await upload.complete("u-old")

    async def test_checksum_mismatch_removes_object(self) -> None:
        """摘要复算不符时删产物并报校验失败。"""
        session = await self.upload.initiate(MultipartInit(key=_KEY, size=4, sha256="0" * 64))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")

        with pytest.raises(FileChecksumMismatchError):
            await self.upload.complete(session.upload_id)

        assert _KEY in self.fake_client.removes

    async def test_verify_switch_off_skips_checksum(self) -> None:
        """关闭复算时不读回对象（不产生额外取流）。"""
        upload = self._build(verify_sha256=False)
        session = await upload.initiate(MultipartInit(key=_KEY, size=4, sha256="0" * 64))
        await upload.upload_part(session.upload_id, 1, b"abcd")

        stored = await upload.complete(session.upload_id)

        assert stored.size == 4


class TestHashAndClient(_MinioCase):
    """摘要复算与惰性客户端。"""

    async def test_hash_reads_stream(self) -> None:
        """流式复算走分块读取，结果与内容摘要一致。"""
        self.fake_client.payload = b"x" * (1024 * 1024 + 1)

        assert await self.upload._sha256_of(_KEY) == hashlib.sha256(b"x" * (1024 * 1024 + 1)).hexdigest()

    async def test_hash_missing_object_maps_to_not_found(self) -> None:
        """对象不存在转不存在错误。"""
        self.fake_client.error = _s3_error("NoSuchKey")

        with pytest.raises(NotFoundError) as excinfo:
            await self.upload._sha256_of(_KEY)

        self.assert_error(excinfo.value, code=ErrorCode.NOT_FOUND)

    async def test_hash_other_errors_propagate(self) -> None:
        """其它服务端错误上抛（不被吞成不存在）。"""
        self.fake_client.error = _s3_error("AccessDenied")

        with pytest.raises(S3Error):
            await self.upload._sha256_of(_KEY)

    def test_client_is_lazy(self) -> None:
        """未注入时首次调用才导入 SDK 构造客户端。"""
        upload = MinioMultipartUpload(endpoint="127.0.0.1:9000", access_key="ak", secret_key="sk")

        client = upload._ensure_client()

        assert type(client).__module__.startswith("minio")
        assert upload._ensure_client() is client


def _sha(data: bytes) -> str:
    """内容摘要。

    Args:
        data: 内容字节。

    Returns:
        str: 十六进制 SHA256。
    """
    return hashlib.sha256(data).hexdigest()
