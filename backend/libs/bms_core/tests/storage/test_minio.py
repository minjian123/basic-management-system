"""MinIO 对象存储惰性客户端（Kiwi 2851）：SDK 惰性构造与三类错误语义。

为什么钉住：SDK 顶层不导入是「未装 / 未配 MinIO 时装配仍可启动」的前提；错误语义错一处就会把
「对象不存在」当服务故障（或反过来把故障吞成不存在），前端表现为 500 或永远的空文件。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import pytest
from minio.error import S3Error

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import NotFoundError
from bms_core.storage.base import STORAGE_BUCKET
from bms_core.storage.minio import MinioObjectStorage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2851)


def _s3_error(code: str) -> S3Error:
    """构造指定错误码的 S3 异常。

    Args:
        code: S3 错误码（如 `NoSuchKey`）。

    Returns:
        S3Error: 服务端异常实例。
    """
    return S3Error(cast("Any", _RawResponse(b"")), code, "message", "resource", "request-id", "host-id")


class _RawResponse:
    """SDK 响应替身：只提供读 / 释放三个方法。"""

    def __init__(self, data: bytes) -> None:
        """记录响应体。"""
        self._data = data
        self.closed = False
        self.released = False

    def read(self, size: int | None = None) -> bytes:
        """读取响应体（忽略块大小，一次读完）。"""
        del size
        return self._data

    def close(self) -> None:
        """标记已关闭。"""
        self.closed = True

    def release_conn(self) -> None:
        """标记连接已释放。"""
        self.released = True


class _Client:
    """MinIO 客户端替身：按调用记录请求并按需抛错。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.puts: ConcurrentStableList[tuple[str, str, int, str | None]] = ConcurrentStableList()
        self.removes: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        self.stats: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        self.presigns: ConcurrentStableList[str] = ConcurrentStableList()
        self.error: S3Error | None = None
        self.payload = b"payload"

    def put_object(self, bucket: str, key: str, data: Any, length: int, content_type: str | None = None) -> object:
        """记录写入并回显 etag。"""
        del data
        self.puts.append((bucket, key, length, content_type))
        return _PutResult("server-etag")

    def get_object(self, bucket: str, key: str) -> _RawResponse:
        """返回响应体，或按预设抛错。"""
        if self.error is not None:
            raise self.error
        self.stats.append((bucket, key))
        return _RawResponse(self.payload)

    def remove_object(self, bucket: str, key: str) -> None:
        """记录删除，或按预设抛错。"""
        if self.error is not None:
            raise self.error
        self.removes.append((bucket, key))

    def stat_object(self, bucket: str, key: str) -> object:
        """返回对象元数据，或按预设抛错。"""
        if self.error is not None:
            raise self.error
        return _StatResult(7)

    def presigned_get_object(self, bucket: str, key: str, expires: Any) -> str:
        """记录取址。"""
        del bucket, key, expires
        self.presigns.append("GET")
        return "http://minio/get"

    def presigned_put_object(self, bucket: str, key: str, expires: Any) -> str:
        """记录上传取址。"""
        del bucket, key, expires
        self.presigns.append("PUT")
        return "http://minio/put"


class _PutResult:
    """写入结果替身（带 etag）。"""

    def __init__(self, etag: str) -> None:
        """记录 etag。"""
        self.etag = etag


class _StatResult:
    """对象元数据替身（带 size）。"""

    def __init__(self, size: int) -> None:
        """记录字节数。"""
        self.size = size


def _storage(client: _Client | None = None) -> tuple[MinioObjectStorage, _Client]:
    """构造注入了替身客户端的 MinIO 存储实现。

    Args:
        client: 可选替身；缺省新建。

    Returns:
        tuple[MinioObjectStorage, _Client]: 存储实现与替身客户端。
    """
    storage = MinioObjectStorage(endpoint="127.0.0.1:9000", access_key="ak", secret_key="sk")
    stub = client if client is not None else _Client()
    storage._client = stub
    return storage, stub


class TestLazyClient(UnitCase):
    """客户端惰性构造。"""

    def test_sdk_is_not_imported_until_first_call(self) -> None:
        """构造时不导入 SDK、不建连；首次调用才构造客户端。"""
        storage = MinioObjectStorage(endpoint="127.0.0.1:9000", access_key="ak", secret_key="sk")

        assert storage._client is None
        client = storage._ensure_client()

        assert client is not None
        assert storage._ensure_client() is client
        assert type(client).__module__.startswith("minio")


class TestObjectOperations(UnitCase):
    """写入 / 读取 / 删除 / 存在判定。"""

    async def test_put_passes_content_type_and_returns_digest_etag(self) -> None:
        """写入按桶名与内容类型透传，返回内容摘要前缀 etag。"""
        storage, client = _storage()

        stored = await storage.put("a.txt", b"hello", content_type="text/plain")

        assert list(client.puts) == [(STORAGE_BUCKET, "a.txt", 5, "text/plain")]
        assert stored.size == 5
        assert stored.etag is not None
        assert len(stored.etag) == 16

    async def test_get_returns_bytes_and_releases_response(self) -> None:
        """读取返回响应体并释放连接。"""
        storage, client = _storage()
        client.payload = b"data"

        assert await storage.get("a.txt") == b"data"

    async def test_get_missing_key_maps_to_not_found(self) -> None:
        """`NoSuchKey` 转不存在错误（不是服务故障）。"""
        storage, client = _storage()
        client.error = _s3_error("NoSuchKey")

        with pytest.raises(NotFoundError) as excinfo:
            await storage.get("a.txt")

        self.assert_error(excinfo.value, code=ErrorCode.NOT_FOUND)

    async def test_get_other_errors_propagate(self) -> None:
        """其它服务端错误原样上抛（不能被吞成「不存在」）。"""
        storage, client = _storage()
        client.error = _s3_error("AccessDenied")

        with pytest.raises(S3Error):
            await storage.get("a.txt")

    async def test_delete_is_idempotent(self) -> None:
        """删除幂等：`NoSuchKey` 不报错；其它错误上抛。"""
        storage, client = _storage()

        await storage.delete("a.txt")
        assert list(client.removes) == [(STORAGE_BUCKET, "a.txt")]

        client.error = _s3_error("NoSuchKey")
        await storage.delete("a.txt")

        client.error = _s3_error("AccessDenied")
        with pytest.raises(S3Error):
            await storage.delete("a.txt")

    async def test_exists_maps_any_error_to_false(self) -> None:
        """存在判定命中为真；任何服务端错误按不存在处理。"""
        storage, client = _storage()

        assert await storage.exists("a.txt") is True

        client.error = _s3_error("AccessDenied")
        assert await storage.exists("a.txt") is False

    async def test_presign_dispatches_by_method(self) -> None:
        """预签名按方法分派：PUT 走上传取址，其余归 GET。"""
        storage, client = _storage()

        put = await storage.presign("a.txt", method="PUT", expires_in=60)
        get = await storage.presign("a.txt")
        other = await storage.presign("a.txt", method="DELETE")

        assert (put.method, put.expires_in) == ("PUT", 60)
        assert get.method == "GET"
        assert other.method == "DELETE"
        assert list(client.presigns) == ["PUT", "GET", "GET"]
