"""分片会话快照与模板方法（Kiwi 2852）：会话只是加速面，校验在模板里。

为什么钉住：分片上传最容易错的两处——① 会话丢失被当成「文件丢了」（实际可用同一 upload_id
重建）；② 分片字节数不校验，少传一片也能合并出「悄悄变小的文件」并落库成功。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.context import current_tenant
from bms_core.core.exceptions import FileChecksumMismatchError, FileSizeExceededError, NotFoundError, ParamError
from bms_core.storage.base import DEFAULT_PART_SIZE, ExistingObjectRef, MultipartInit, StoredObject
from bms_core.storage.multipart import (
    PART_KEY_INFIX,
    UPLOAD_SESSION_DOMAIN,
    UPLOAD_SESSION_OBJECT,
    StorageMultipartUpload,
    UploadSession,
    UploadSessionStore,
    build_upload_session_key,
    part_key,
)
from bms_core.testing.case import UnitCase
from tests_support.redis import FakeSharedRedisClient, install_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2852)


class _MemoryUpload(StorageMultipartUpload):
    """业务端口替身：分片与对象全落内存（不碰文件系统，便于构造缺失 / 长度不符）。"""

    auto_register = False

    def __init__(self, **kwargs: Any) -> None:
        """初始化内存分片表。"""
        super().__init__(**kwargs)
        self.parts: ConcurrentStableDict[int, bytes] = ConcurrentStableDict()
        self.objects: ConcurrentStableDict[str, bytes] = ConcurrentStableDict()

    async def _write_part(self, object_key: str, part_no: int, data: bytes) -> str:
        """记录分片并回显 etag。"""
        del object_key
        self.parts[part_no] = data
        return f"etag-{part_no}"

    async def _part_size(self, object_key: str, part_no: int) -> int | None:
        """返回已记录分片长度，未记录为 None。"""
        del object_key
        data = self.parts.get(part_no)
        return None if data is None else len(data)

    async def _compose(self, session: UploadSession) -> StoredObject:
        """按序拼接到内存对象，按开关决定是否复算摘要，并清理已用分片。"""
        data = b"".join(self.parts[part_no] for part_no in range(1, session.total_parts + 1) if part_no in self.parts)
        self.objects[session.key] = data
        if self._verify_sha256:
            await self._verify_object_sha256(session.key, session.sha256)
        for part_no in range(1, session.total_parts + 1):
            await self._delete_part(session.key, part_no)
        return StoredObject(key=session.key, size=session.size, content_type=session.mime, etag="merged-etag")

    async def _delete_part(self, object_key: str, part_no: int) -> None:
        """删一片（不存在不报错）。"""
        del object_key
        self.parts.pop(part_no, None)

    async def _sha256_of(self, object_key: str) -> str:
        """复算内存对象摘要；对象不存在报不存在。"""
        data = self.objects.get(object_key)
        if data is None:
            raise NotFoundError(f"对象不存在：{object_key}")
        return hashlib.sha256(data).hexdigest()

    async def _delete_object(self, object_key: str) -> None:
        """删最终对象（幂等）。"""
        self.objects.pop(object_key, None)


class _StoreCase(UnitCase):
    """公共前置：注入进程内假 Redis 的会话存储与内存分片实现。"""

    async def setup_layer(self) -> None:
        """建假客户端与待测实例。"""
        await super().setup_layer()
        self.redis = FakeSharedRedisClient()
        self.store = UploadSessionStore(ttl_seconds=60, client=self.redis)
        self.upload = _MemoryUpload(
            store=UploadSessionStore(ttl_seconds=60, client=self.redis), part_size=4, max_parts=3
        )

    async def cleanup_layer(self) -> None:
        """释放假客户端。"""
        await self.redis.async_client().aclose()
        await super().cleanup_layer()


class TestSessionKeyHelpers(UnitCase):
    """会话 key 与分片 key 口径。"""

    def test_session_key_and_part_key(self) -> None:
        """会话 key 落 `bms:{租户|global}:files:upload:{id}`；分片 key 序号补零五位。"""
        assert build_upload_session_key(tenant=None, upload_id="u1") == "bms:global:files:upload:u1"
        assert build_upload_session_key(tenant="t1", upload_id="u1") == "bms:t1:files:upload:u1"
        assert part_key("t/files/a.bin", 3) == "t/files/a.bin.part.00003"
        assert (UPLOAD_SESSION_DOMAIN, UPLOAD_SESSION_OBJECT, PART_KEY_INFIX) == ("files", "upload", ".part.")


class TestSessionStore(_StoreCase):
    """会话快照存取。"""

    async def test_ttl_and_injected_client_are_exposed(self) -> None:
        """注入客户端优先；TTL 与来源同源可读。"""
        assert self.store.ttl_seconds == 60
        assert self.store.redis_client() is self.redis

    async def test_shared_client_fallback(self) -> None:
        """未注入时回落进程共享客户端。"""
        with install_fake_redis_client() as shared:
            store = UploadSessionStore(ttl_seconds=30)

            assert store.redis_client() is shared

    async def test_key_of_uses_tenant_context(self) -> None:
        """key 的租户位取请求上下文（调用方不传租户）。"""
        token = current_tenant.set("t1")

        try:
            assert self.store.key_of("u1") == "bms:t1:files:upload:u1"
        finally:
            current_tenant.reset(token)

    async def test_save_load_delete_round_trip(self) -> None:
        """写入带有效期、读回等价、删除后不再命中。"""
        session = UploadSession(key="t/files/a.bin", size=10, sha256="sha", mime=None, part_size=4, total_parts=3)

        await self.store.save("u1", session)

        assert await self.store.load("u1") == session
        assert await self.store.load("missing") is None

        await self.store.delete("u1")
        assert await self.store.load("u1") is None
        await self.store.delete("u1")

    async def test_save_keeps_content_type(self) -> None:
        """内容类型非空时原样往返。"""
        session = UploadSession(key="k", size=4, sha256="sha", mime="text/plain", part_size=4, total_parts=1)

        await self.store.save("u2", session)

        loaded = await self.store.load("u2")
        assert loaded is not None
        assert loaded.mime == "text/plain"

    async def test_corrupt_payload_is_treated_as_missing(self) -> None:
        """脏 JSON / 缺字段都按会话无效处理（不把异常冲进业务栈）。"""
        client = self.redis.async_client()

        await client.set(self.store.key_of("bad-json"), "{not json")
        await client.set(self.store.key_of("bad-fields"), '{"key": "k"}')

        assert await self.store.load("bad-json") is None
        assert await self.store.load("bad-fields") is None


class TestInitiate(_StoreCase):
    """初始化（或按指定标识重建）会话。"""

    async def test_initiates_and_persists_session(self) -> None:
        """分片总数按上限取整，会话写入快照。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))

        assert (session.key, session.part_size, session.total_parts) == ("k", 4, 3)
        assert session.upload_id.startswith("upload-")
        assert await self.store.load(session.upload_id) is not None

    async def test_rejects_too_many_parts(self) -> None:
        """分片总数超上限即拒（提示调大分片大小）。"""
        with pytest.raises(FileSizeExceededError):
            await self.upload.initiate(MultipartInit(key="k", size=100, sha256="sha"))

    async def test_rebuilds_session_with_given_upload_id(self) -> None:
        """指定会话标识时按原标识重建快照（断点续传恢复）。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=8, sha256="sha", upload_id="u-fixed"))

        assert session.upload_id == "u-fixed"
        assert await self.store.load("u-fixed") is not None

    async def test_default_part_size_when_not_given(self) -> None:
        """未指定分片大小时取实现缺省值。"""
        upload = _MemoryUpload(store=UploadSessionStore(ttl_seconds=60, client=self.redis))

        session = await upload.initiate(MultipartInit(key="k", size=DEFAULT_PART_SIZE, sha256="sha"))

        assert (session.part_size, session.total_parts) == (DEFAULT_PART_SIZE, 1)


class TestUploadPart(_StoreCase):
    """分片上传的会话 / 序号 / 字节数三道校验。"""

    async def test_happy_path(self) -> None:
        """尺寸符合时分片写入并回显 etag。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))

        part = await self.upload.upload_part(session.upload_id, 1, b"abcd")

        assert (part.part_no, part.etag, part.size) == (1, "etag-1", 4)

    async def test_last_part_uses_remainder(self) -> None:
        """末片按余量校验（4+4+2 的 2 字节）。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))

        assert (await self.upload.upload_part(session.upload_id, 3, b"ab")).size == 2
        with pytest.raises(ParamError):
            await self.upload.upload_part(session.upload_id, 3, b"abcd")

    async def test_missing_session_and_out_of_range(self) -> None:
        """会话失效与序号越界都按不存在处理。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))

        for upload_id, part_no in (("missing", 1), (session.upload_id, 0), (session.upload_id, 4)):
            with pytest.raises(NotFoundError):
                await self.upload.upload_part(upload_id, part_no, b"abcd")

    async def test_size_mismatch_is_param_error(self) -> None:
        """分片字节数与会话不符即参数错误（不是静默接受）。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))

        with pytest.raises(ParamError):
            await self.upload.upload_part(session.upload_id, 1, b"abc")


class TestComplete(_StoreCase):
    """合并：缺片 / 总长不符 / 摘要不符 / 成功。"""

    async def test_complete_success_clears_session(self) -> None:
        """全片齐备且摘要一致时合并成功，并删会话与分片。"""
        data = b"0123456789"
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256=hashlib.sha256(data).hexdigest()))
        for part_no, chunk in enumerate((data[:4], data[4:8], data[8:]), start=1):
            await self.upload.upload_part(session.upload_id, part_no, chunk)

        stored = await self.upload.complete(session.upload_id)

        assert (stored.key, stored.size, stored.etag) == ("k", 10, "merged-etag")
        assert await self.store.load(session.upload_id) is None
        assert not self.upload.parts

    async def test_missing_part_is_not_found(self) -> None:
        """缺片即拒（提示先补传）。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")

        with pytest.raises(NotFoundError):
            await self.upload.complete(session.upload_id)

    async def test_total_size_mismatch_is_checksum_error(self) -> None:
        """分片总字节数与声明不符即校验错误（防「悄悄变小的文件」）。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")
        await self.upload.upload_part(session.upload_id, 2, b"abcd")
        self.upload.parts[3] = b"a"

        with pytest.raises(FileChecksumMismatchError):
            await self.upload.complete(session.upload_id)

    async def test_checksum_mismatch_deletes_object(self) -> None:
        """摘要复算不符即删产物并报校验失败。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=4, sha256="0" * 64))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")

        with pytest.raises(FileChecksumMismatchError):
            await self.upload.complete(session.upload_id)

        assert "k" not in self.upload.objects

    async def test_verify_switch_off_skips_checksum(self) -> None:
        """关闭复算开关时不校验摘要（大文件场景按配置放开）。"""
        upload = _MemoryUpload(
            store=UploadSessionStore(ttl_seconds=60, client=self.redis), part_size=4, verify_sha256=False
        )
        session = await upload.initiate(MultipartInit(key="k", size=4, sha256="0" * 64))
        await upload.upload_part(session.upload_id, 1, b"abcd")

        stored = await upload.complete(session.upload_id)

        assert stored.size == 4

    async def test_missing_session(self) -> None:
        """会话不存在即报不存在（已合并 / 已过期）。"""
        with pytest.raises(NotFoundError):
            await self.upload.complete("missing")


class TestAbortAndCheck(_StoreCase):
    """取消与秒传判定。"""

    async def test_abort_clears_parts_and_session(self) -> None:
        """取消清空全部分片并删会话。"""
        session = await self.upload.initiate(MultipartInit(key="k", size=10, sha256="sha"))
        await self.upload.upload_part(session.upload_id, 1, b"abcd")

        await self.upload.abort(session.upload_id)

        assert not self.upload.parts
        assert await self.store.load(session.upload_id) is None

    async def test_abort_missing_session(self) -> None:
        """取消不存在的会话报不存在。"""
        with pytest.raises(NotFoundError):
            await self.upload.abort("missing")

    async def test_check_never_hits_in_storage_layer(self) -> None:
        """秒传判定在存储层恒未命中（索引在业务库）。"""
        assert await self.upload.check("sha", 10) is None
        assert ExistingObjectRef(key="k", size=1).key == "k"


class TestAbstractTemplate(UnitCase):
    """模板本身不可直接实例化。"""

    def test_storage_multipart_is_abstract(self) -> None:
        """模板留了六个落片 / 合并抽象方法，必须由实现给出。"""
        with pytest.raises(TypeError):
            StorageMultipartUpload()  # type: ignore[abstract]
