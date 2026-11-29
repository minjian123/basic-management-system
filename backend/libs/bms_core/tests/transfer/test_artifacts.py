"""导出产物端口与对象 key（Kiwi 2836）：key 口径、扩展名白名单与对象存储委托。

为什么钉住：产物 key 是「编排层不自拼路径」的唯一约束——租户位缺失会把租户导出写成全局产物，
扩展名绕过白名单则可能把任意后缀内容当导出件回给前端。
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import ParamError
from bms_core.storage.local import LocalObjectStorage
from bms_core.testing.case import UnitCase
from bms_core.transfer.artifacts import (
    EXPORT_ARTIFACT_EXTS,
    ExportArtifactStore,
    ObjectStorageExportArtifactStore,
    build_export_object_key,
)

pytestmark = pytest.mark.kiwi_id(2836)


class TestExportObjectKey(UnitCase):
    """产物对象 key 拼接与扩展名校验。"""

    def test_tenant_scope_and_global_fallback(self) -> None:
        """租户位有值原样落，缺位回落 global；扩展名白名单只收 xlsx / pdf。"""
        assert build_export_object_key("t1", "users", "tk", "xlsx") == "t1/exports/users/tk.xlsx"
        assert build_export_object_key(None, "users", "tk", "pdf") == "global/exports/users/tk.pdf"
        assert list(EXPORT_ARTIFACT_EXTS) == ["xlsx", "pdf"]

    def test_rejects_extension_outside_whitelist(self) -> None:
        """扩展名不在白名单即拒（编码错误，不是用户输入错误）。"""
        with pytest.raises(ParamError) as excinfo:
            build_export_object_key("t1", "users", "tk", "exe")

        self.assert_error(excinfo.value, code=ErrorCode.PARAM)


class TestArtifactStoreContract(UnitCase):
    """产物存储契约与对象存储实现。"""

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（写 / 取址 / 删除三件缺一不可）。"""
        with pytest.raises(TypeError):
            ExportArtifactStore()  # type: ignore[abstract]

    async def test_object_storage_delegates_all_three(self) -> None:
        """对象存储实现把写入 / 取址 / 删除原样透传给存储端口。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))
        store = ObjectStorageExportArtifactStore(storage)
        key = build_export_object_key("t1", "users", "tk-1", "xlsx")

        await store.put(key, b"payload", content_type="application/vnd.ms-excel")
        assert storage.path_of(key).read_bytes() == b"payload"

        presigned = await store.presign(key, expires_in=60)
        assert presigned.url.startswith("file://")
        assert presigned.expires_in == 60

        await store.delete(key)
        assert storage.path_of(key).exists() is False
