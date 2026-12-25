"""storage 能力域：本地文件系统实现（真实读写；04-1）。

- `LocalObjectStorage`：键经安全校验（拒绝空 / 绝对路径 / `..`）后映射到根目录下相对路径；
  写入走「临时文件 + `os.replace`」原子写；阻塞 IO 统一 `asyncio.to_thread`（不阻塞事件循环）。
- 根目录经 `[storage].options.root` 注入（缺省 `var/storage`；`BMS_STORAGE__OPTIONS__ROOT` 可覆盖）；
  `__init__` 不建目录，写入路径按需创建。
- `presign` 返回 `file://` 绝对路径 URI（本地实现无远端直连；消费方仍走统一契约）。
"""

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import NotFoundError
from bms_core.storage.base import DEFAULT_PRESIGN_TTL, BaseObjectStorage, PresignedUrl, StoredObject

__all__ = ["DEFAULT_ROOT", "LocalObjectStorage"]

DEFAULT_ROOT = "var/storage"
"""本地存储根目录缺省值（相对运行目录；仓库根 `var/` 已 gitignore）。"""

_ETAG_LENGTH = 16
"""本地 etag 取 SHA256 摘要前缀长度（十六进制字符数）。"""


class LocalObjectStorage(BaseObjectStorage):
    """本地文件系统对象存储：真实读写（零外部依赖）。"""

    def __init__(self, *, root: str | Path = DEFAULT_ROOT) -> None:
        """初始化。

        Args:
            root: 存储根目录（不存在时于写入路径按需创建）。
        """
        self._root = Path(root)

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """写入对象（原子写：临时文件 + `os.replace`）。

        Args:
            key: 对象 key。
            data: 对象内容。
            content_type: 内容类型（可选）。

        Returns:
            StoredObject: 对象元数据（etag 取内容 SHA256 摘要前缀）。

        Raises:
            ValueError: 对象 key 非法（空 / 绝对路径 / 含 `..`）。
        """
        path = self._resolve(key)
        await asyncio.to_thread(self._write_atomic, path, data)
        return StoredObject(
            key=key,
            size=len(data),
            content_type=content_type,
            etag=hashlib.sha256(data).hexdigest()[:_ETAG_LENGTH],
        )

    async def get(self, key: str) -> bytes:
        """读取对象内容。

        Args:
            key: 对象 key。

        Returns:
            bytes: 对象内容。

        Raises:
            NotFoundError: 对象不存在。
            ValueError: 对象 key 非法。
        """
        path = self._resolve(key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise NotFoundError(f"对象不存在：{key}") from exc

    async def delete(self, key: str) -> None:
        """删除对象（幂等，不存在不报错）。

        Args:
            key: 对象 key。
        """
        path = self._resolve(key)
        await asyncio.to_thread(path.unlink, True)

    async def exists(self, key: str) -> bool:
        """对象是否存在。

        Args:
            key: 对象 key。

        Returns:
            bool: 存在为 True。
        """
        path = self._resolve(key)
        return await asyncio.to_thread(path.is_file)

    async def presign(
        self,
        key: str,
        *,
        method: str = "GET",
        expires_in: int = DEFAULT_PRESIGN_TTL,
    ) -> PresignedUrl:
        """生成 `file://` 绝对路径 URI（本地实现无远端直连）。

        Args:
            key: 对象 key。
            method: HTTP 方法（本地实现透传）。
            expires_in: 有效期（本地实现透传）。

        Returns:
            PresignedUrl: 本地文件 URI。
        """
        path = self._resolve(key)
        absolute = await asyncio.to_thread(path.resolve)
        return PresignedUrl(url=absolute.as_uri(), expires_in=expires_in, method=method)

    async def list_keys(self, prefix: str = "") -> ConcurrentStableList[str]:
        """按前缀列举本地对象 key（遍历根目录下文件，按相对 POSIX 路径升序）。

        Args:
            prefix: 对象 key 前缀（空串表示全部）。

        Returns:
            ConcurrentStableList[str]: 命中的对象 key 列表（升序）。

        Raises:
            ValueError: 前缀非法（绝对路径 / 含 `..`）。
        """
        candidate = PurePosixPath(prefix) if prefix else None
        if candidate is not None and (candidate.is_absolute() or ".." in candidate.parts):
            raise ValueError(f"非法对象 key 前缀：{prefix!r}")
        return await asyncio.to_thread(self._list_keys_sync, prefix)

    def _list_keys_sync(self, prefix: str) -> ConcurrentStableList[str]:
        """遍历根目录收集匹配前缀的文件 key（线程内执行）。

        Args:
            prefix: 对象 key 前缀。

        Returns:
            ConcurrentStableList[str]: 命中的对象 key 列表（升序）。
        """
        if not self._root.is_dir():
            return ConcurrentStableList()
        keys: ConcurrentStableList[str] = ConcurrentStableList()
        for path in sorted(self._root.rglob("*")):
            if not path.is_file():
                continue
            decoded = "/".join(unquote(part) for part in path.relative_to(self._root).parts)
            if decoded.startswith(prefix):
                keys.add(decoded)
        return ConcurrentStableList(sorted(keys))

    def path_of(self, key: str) -> Path:
        """把对象 key 映射为根目录下的文件路径（分片实现复用同一 key 空间 / 安全校验）。

        Args:
            key: 对象 key。

        Returns:
            Path: 目标文件路径。

        Raises:
            ValueError: 对象 key 非法（空 / 绝对路径 / 含 `..`）。
        """
        return self._resolve(key)

    def _resolve(self, key: str) -> Path:
        """键安全校验并映射为根目录下路径。

        Args:
            key: 对象 key。

        Returns:
            Path: 目标文件路径。

        Raises:
            ValueError: 对象 key 非法（空 / 绝对路径 / 含 `..`）。
        """
        candidate = PurePosixPath(key)
        if not key or candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(f"非法对象 key：{key!r}")
        # 逻辑 key 可含 Windows 文件名非法字符（如 `bms:global:backups:...`）：逐段做路径安全转义，
        # 读取列举时反向解码还原逻辑 key，避免在 Windows 本地存储落盘失败且保持跨平台一致。
        encoded = [quote(part, safe="._-") for part in candidate.parts]
        return self._root.joinpath(*encoded)

    def _write_atomic(self, path: Path, data: bytes) -> None:
        """原子写（同目录临时文件 + `os.replace`）。

        Args:
            path: 目标文件路径。
            data: 对象内容。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
