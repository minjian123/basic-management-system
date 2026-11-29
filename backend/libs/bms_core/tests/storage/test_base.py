"""对象存储与分片契约及提供者（Kiwi 2849）：参数校验与插件身份。

为什么钉住：分片初始化参数是「空文件 / 零字节分片」的唯一入口闸门——`size` 允许 0 会让分片总
数算成 0，合并出 0 字节对象且永不报错；提供者取错配置位则装配后静默回落占位实现。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME
from bms_core.storage.base import (
    DEFAULT_PART_SIZE,
    DEFAULT_PRESIGN_TTL,
    NULL_ETAG,
    NULL_PRESIGNED_URL,
    NULL_UPLOAD_ID,
    STORAGE_BUCKET,
    BaseMultipartUpload,
    BaseObjectStorage,
    ExistingObjectRef,
    MultipartInit,
    MultipartPart,
    MultipartSession,
    PresignedUrl,
    StoredObject,
    get_multipart_upload,
    get_object_storage,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2849)


class TestConstants(UnitCase):
    """契约常量口径。"""

    def test_bucket_and_ttl_and_part_size(self) -> None:
        """默认私有桶 / 预签名有效期 1 小时 / 分片 5MB（S3 下限）。"""
        assert STORAGE_BUCKET == "bms-files"
        assert DEFAULT_PRESIGN_TTL == 3600
        assert DEFAULT_PART_SIZE == 5 * 1024 * 1024

    def test_null_placeholders_are_fixed(self) -> None:
        """占位返回值固定（便于上层断言）。"""
        assert NULL_ETAG == "null-etag"
        assert NULL_PRESIGNED_URL == "null-presigned-url"
        assert NULL_UPLOAD_ID == "null-upload-id"


class TestValueContracts(UnitCase):
    """对象元数据 / 预签名 / 分片契约。"""

    def test_stored_object_and_presigned_defaults(self) -> None:
        """元数据可空内容类型与 etag；预签名默认 GET。"""
        stored = StoredObject(key="k", size=3)
        presigned = PresignedUrl(url="u", expires_in=60)

        assert (stored.content_type, stored.etag) == (None, None)
        assert presigned.method == "GET"

    def test_multipart_init_rejects_empty_file_and_zero_part_size(self) -> None:
        """空文件与非正分片大小即拒（空文件不走分片上传）。"""
        with pytest.raises(ValidationError):
            MultipartInit(key="k", size=0, sha256="s")

        with pytest.raises(ValidationError):
            MultipartInit(key="k", size=10, sha256="s", part_size=0)

    def test_multipart_init_keeps_optional_fields(self) -> None:
        """可选内容类型 / 分片大小 / 指定会话标识按传入保留。"""
        init = MultipartInit(key="k", size=10, sha256="s", mime="text/plain", part_size=4, upload_id="u1")

        assert init.part_size is not None
        assert (init.mime, init.part_size, init.upload_id) == ("text/plain", 4, "u1")

    def test_part_and_session_and_existing_ref(self) -> None:
        """分片序号自 1 起、字节数非负；秒传引用字段可空。"""
        part = MultipartPart(part_no=1, etag="e", size=0)
        session = MultipartSession(upload_id="u", key="k", part_size=4, total_parts=3)
        existing = ExistingObjectRef(key="k", size=5)

        assert (part.part_no, part.size) == (1, 0)
        assert session.total_parts == 3
        assert (existing.content_type, existing.etag, existing.stored_at) == (None, None, None)

    def test_part_rejects_zero_part_no(self) -> None:
        """分片序号必须自 1 起（S3 / MinIO 口径）。"""
        with pytest.raises(ValidationError):
            MultipartPart(part_no=0, etag="e", size=1)


class TestContracts(UnitCase):
    """两个契约的插件身份与抽象性。"""

    def test_plugin_identity(self) -> None:
        """插件键 / 占位名 / 契约版本均与插件基座同口径。"""
        assert (BaseObjectStorage.key, BaseObjectStorage.plugin_key) == ("object_storage", "object_storage")
        assert (BaseMultipartUpload.key, BaseMultipartUpload.plugin_key) == ("multipart_upload", "multipart_upload")
        assert BaseObjectStorage.plugin_name == NULL_PLUGIN_NAME
        assert BaseObjectStorage.contract_version == DEFAULT_CONTRACT_VERSION

    def test_contracts_are_abstract(self) -> None:
        """两个契约都不可直接实例化。"""
        with pytest.raises(TypeError):
            BaseObjectStorage()  # type: ignore[abstract]

        with pytest.raises(TypeError):
            BaseMultipartUpload()  # type: ignore[abstract]


class TestProviders(UnitCase):
    """依赖注入提供者：按应用配置的实现名解析插件。"""

    def test_object_storage_provider(self) -> None:
        """对象存储提供者取 `storage.provider` 并带契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.monkeypatch.setattr("bms_core.storage.base.resolve_plugin", _recorder(calls, sentinel))
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_object_storage(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "object_storage",
            settings.storage.provider,
            BaseObjectStorage.contract_version,
        )

    def test_multipart_upload_provider(self) -> None:
        """分片上传提供者取 `multipart_upload.provider` 并带契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.monkeypatch.setattr("bms_core.storage.base.resolve_plugin", _recorder(calls, sentinel))
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_multipart_upload(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "multipart_upload",
            settings.multipart_upload.provider,
            BaseMultipartUpload.contract_version,
        )


def _recorder(calls: ConcurrentStableDict[str, object], result: object) -> Any:
    """构造记录调用参数的解析替身。

    Args:
        calls: 参数记录表。
        result: 解析返回值。

    Returns:
        Any: 可替换 `resolve_plugin` 的同步函数。
    """

    def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
        """记录参数并返回预设结果。"""
        calls.set("args", (plugin_key, provider, expected_version))
        return result

    return _resolve
