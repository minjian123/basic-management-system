"""对象存储列举扩展（05_02）：local 遍历排序与安全校验、null 空列表、MinIO 列举参数与排序。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.storage.base import BaseObjectStorage
from bms_core.storage.local import LocalObjectStorage
from bms_core.storage.minio import MinioObjectStorage
from bms_core.storage.null import NullObjectStorage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3650)


class _FakeMinioClient:
    """MinIO 客户端替身：记录列举参数并返回预置对象清单。"""

    def __init__(self, names: ConcurrentStableList[str]) -> None:
        self.names = names
        self.calls: ConcurrentStableList[tuple[str, str | None, bool]] = ConcurrentStableList()

    def list_objects(
        self, bucket: str, *, prefix: str | None = None, recursive: bool = False
    ) -> ConcurrentStableList[Any]:
        """返回对象名替身列表。

        Args:
            bucket: 桶名。
            prefix: 前缀。
            recursive: 是否递归。

        Returns:
            ConcurrentStableList[Any]: 对象名替身列表。
        """
        self.calls.add((bucket, prefix, recursive))
        return ConcurrentStableList(SimpleNamespace(object_name=name) for name in self.names)


class TestListKeys(UnitCase):
    """对象存储列举行为。"""

    async def test_local_list_keys_sorted_with_prefix(self) -> None:
        """本地实现遍历根目录、按相对 POSIX 路径升序，并支持前缀过滤。"""
        root = cast("Path", self.tmp_path)
        storage = LocalObjectStorage(root=root)

        await storage.put("b/2.txt", b"b2")
        await storage.put("a/1.txt", b"a1")
        await storage.put("a/10.txt", b"a10")

        assert list(await storage.list_keys("")) == ["a/1.txt", "a/10.txt", "b/2.txt"]
        assert list(await storage.list_keys("a/")) == ["a/1.txt", "a/10.txt"]
        assert list(await storage.list_keys("zzz/")) == []

    async def test_local_list_keys_missing_root_and_illegal_prefix(self) -> None:
        """根目录不存在返回空列表；绝对路径 / `..` 前缀拒绝。"""
        root = cast("Path", self.tmp_path) / "not-created"
        storage = LocalObjectStorage(root=root)

        assert list(await storage.list_keys("")) == []
        for prefix in ("/etc", "../escape", "a/../b"):
            with pytest.raises(ValueError):
                await storage.list_keys(prefix)

    async def test_null_list_keys_empty(self) -> None:
        """占位实现恒定返回空列表。"""
        assert list(await NullObjectStorage().list_keys("any")) == []

    async def test_minio_list_keys_calls_sdk_and_sorts(self) -> None:
        """MinIO 实现按空前缀传 None 调 list_objects，并按对象名升序返回。"""
        client = _FakeMinioClient(ConcurrentStableList(["z/2.bin", "a/1.bin"]))
        storage = MinioObjectStorage(endpoint="minio.local:9000", access_key="ak", secret_key="sk", bucket="bms-files")
        storage._client = client

        keys = await storage.list_keys("")

        assert list(keys) == ["a/1.bin", "z/2.bin"]
        assert list(client.calls) == [("bms-files", None, True)]

        client.calls.clear()
        await storage.list_keys("a/")
        assert list(client.calls) == [("bms-files", "a/", True)]

    async def test_base_default_and_put_after_list(self) -> None:
        """基础默认列举返回空列表；本地写入后可命中。"""
        assert list(await BaseObjectStorage.list_keys(NullObjectStorage(), "x")) == []
        assert list(await NullObjectStorage().list_keys()) == []
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))
        await storage.put("x/y.bin", b"1")
        assert list(await storage.list_keys("x/")) == ["x/y.bin"]
