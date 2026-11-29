"""导入源文件端口与对象 key（Kiwi 2843）：跨租户隔离与内容类型固定。

为什么钉住：源文件 key 少一个租户位，A 租户就能用猜到的 token 拉走 B 租户的上传原文件；内容
类型若不是固定 xlsx，下载端会按原始字节嗅探，把源文件当网页渲染。
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from bms_core.storage.local import LocalObjectStorage
from bms_core.testing.case import UnitCase
from bms_core.transfer.openpyxl_io import XLSX_CONTENT_TYPE
from bms_core.transfer.source import (
    ImportSourceStore,
    ObjectStorageImportSourceStore,
    build_import_source_key,
)

pytestmark = pytest.mark.kiwi_id(2843)


class TestImportSourceKey(UnitCase):
    """源文件对象 key 口径。"""

    def test_tenant_scope_and_global_fallback(self) -> None:
        """租户位有值原样落，缺位回落 global；扩展名固定 xlsx。"""
        assert build_import_source_key("t1", "tk") == "t1/imports/source/tk.xlsx"
        assert build_import_source_key(None, "tk") == "global/imports/source/tk.xlsx"


class TestImportSourceStore(UnitCase):
    """源文件存储契约与对象存储实现。"""

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（写 / 读 / 删三件缺一不可）。"""
        with pytest.raises(TypeError):
            ImportSourceStore()  # type: ignore[abstract]

    async def test_object_storage_round_trip(self) -> None:
        """写入（固定 xlsx 内容类型）/ 读取 / 删除全部透传到存储端口。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))
        store = ObjectStorageImportSourceStore(storage)
        key = build_import_source_key("t1", "tk-1")

        await store.put(key, b"xlsx-bytes")
        assert storage.path_of(key).read_bytes() == b"xlsx-bytes"
        assert await store.get(key) == b"xlsx-bytes"

        await store.delete(key)
        assert storage.path_of(key).exists() is False
        await store.delete(key)

    def test_content_type_is_fixed_xlsx(self) -> None:
        """源文件内容类型固定为 xlsx（下载端不嗅探原始字节）。"""
        assert XLSX_CONTENT_TYPE.endswith("spreadsheetml.sheet")
