"""本地对象存储真实读写（Kiwi 2850）：原子写 + key 安全校验。

为什么钉住：本地实现是开发与单机部署的默认存储——key 校验放过一个 `..`，对象就可能写到根目录
之外；非原子写会让「读到半个文件」成为随机失败，而不是稳定的不存在错误。
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import NotFoundError
from bms_core.storage.local import DEFAULT_ROOT, LocalObjectStorage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2850)


class TestLocalStorage(UnitCase):
    """临时目录真实读写。"""

    async def test_put_get_exists_delete_round_trip(self) -> None:
        """写入后可读回同一内容，etag 为内容摘要前缀；删除幂等。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))

        stored = await storage.put("t1/files/a.txt", b"hello", content_type="text/plain")

        assert stored.size == 5
        assert stored.content_type == "text/plain"
        assert stored.etag is not None
        assert len(stored.etag) == 16
        assert await storage.get("t1/files/a.txt") == b"hello"
        assert await storage.exists("t1/files/a.txt") is True

        await storage.delete("t1/files/a.txt")
        assert await storage.exists("t1/files/a.txt") is False
        await storage.delete("t1/files/a.txt")

    async def test_write_is_atomic_without_leftover_temp(self) -> None:
        """原子写：目标目录只留最终文件，不残留临时文件。"""
        root = cast("Path", self.tmp_path)
        storage = LocalObjectStorage(root=root)

        await storage.put("a/b.txt", b"data")

        leftovers = [path.name for path in (root / "a").iterdir() if path.name.startswith(".")]

        assert leftovers == []
        assert (root / "a" / "b.txt").read_bytes() == b"data"

    async def test_get_missing_raises_not_found(self) -> None:
        """读取未命中转不存在错误（与仓储统一语义）。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))

        with pytest.raises(NotFoundError) as excinfo:
            await storage.get("missing.txt")

        self.assert_error(excinfo.value, code=ErrorCode.NOT_FOUND)

    async def test_presign_returns_file_uri(self) -> None:
        """预签名返回 file 协议绝对路径 URI（本地无远端直连）。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))

        presigned = await storage.presign("a.txt", method="PUT", expires_in=30)

        assert presigned.url.startswith("file://")
        assert (presigned.method, presigned.expires_in) == ("PUT", 30)

    def test_illegal_keys_are_rejected(self) -> None:
        """空串 / 绝对路径 / 含上级目录一律拒绝（路径穿越闸门）。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path))

        for key in ("", "/etc/passwd", "../escape.txt", "a/../../b.txt"):
            with pytest.raises(ValueError):
                storage.path_of(key)

    def test_default_root_is_repository_local(self) -> None:
        """缺省根目录为仓内 `var/storage`（已 gitignore）。"""
        assert DEFAULT_ROOT == "var/storage"
        assert LocalObjectStorage().path_of("k.txt") == Path(DEFAULT_ROOT) / "k.txt"
