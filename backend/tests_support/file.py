"""文件域测试支撑：造数（`sys_file` / `sys_file_part`）+ 对象存储记录型替身。

口径（《测试规范》§4 / `tests_support/README.md`）：

- **不建表、不建库**：两张表由初始化通道建在共享租户库，本模块只造用例自己的行；
- **只写自己的行**：文件名由命名空间派生（`{前缀}_{后缀}`），查询与断言只认这些行；
- **写入即提交**：服务侧另开会话读取，未提交的行它看不到；
- **对象存储替身只记录**：清理类用例需要断言「删了哪些 key」，用 `RecordingStorage` 记录调用，
  真正落盘的对象存储由用例按需用 `LocalObjectStorage(root=workdir)` 承载。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.storage.base import (
    DEFAULT_PRESIGN_TTL,
    BaseObjectStorage,
    PresignedUrl,
    StoredObject,
)
from bms_file.domains.file.models.file import (
    FILE_SOURCE_UPLOAD,
    FILE_STATUS_COMPLETED,
    SysFile,
    SysFilePart,
)

__all__ = [
    "DEFAULT_BUCKET",
    "RecordingStorage",
    "StubConfigSource",
    "content_sha256",
    "expired_at",
    "seed_file",
    "seed_part",
    "utc_now",
]

DEFAULT_BUCKET = "bms-files"
"""测试库里文件行缺省桶名（与 `[storage].options.bucket` 缺省同值）。"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库列口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def content_sha256(data: bytes) -> str:
    """计算字节内容的 SHA256（十六进制小写）。

    Args:
        data: 字节内容。

    Returns:
        str: 64 位十六进制摘要。
    """
    return hashlib.sha256(data).hexdigest()


async def seed_file(
    session: DbSession,
    *,
    name: str,
    object_key: str,
    size: int = 16,
    sha256: str | None = None,
    mime_type: str = "text/plain",
    status: str = FILE_STATUS_COMPLETED,
    upload_id: str | None = None,
    total_parts: int | None = None,
    uploaded_parts: int | None = None,
    part_size: int | None = None,
    expires_at: datetime | None = None,
    completed_at: datetime | None = None,
    source: str = FILE_SOURCE_UPLOAD,
    uploader_id: int | None = None,
) -> SysFile:
    """造一条文件元数据行并提交。

    Args:
        session: 租户库会话。
        name: 原始文件名（用例按命名空间派生）。
        object_key: 对象 key（用例按主键 / 命名空间派生）。
        size: 字节数。
        sha256: 整文件 SHA256（None 时按 `name` 派生一个稳定值）。
        mime_type: 内容类型。
        status: 状态（`completed` / `uploading` / `failed` / `orphan`）。
        upload_id: 分片会话标识（整包为 None）。
        total_parts: 分片总数。
        uploaded_parts: 已上传片数。
        part_size: 会话分片大小。
        expires_at: 会话过期时刻（孤儿回收候选判据）。
        completed_at: 完成时刻。
        source: 来源（`upload` / `dedup` / `print` / `export`）。
        uploader_id: 上传人主键。

    Returns:
        SysFile: 已落库的文件行。
    """
    row = SysFile(
        name=name,
        ext=name.rsplit(".", 1)[-1].lower() if "." in name else None,
        bucket=DEFAULT_BUCKET,
        object_key=object_key,
        size=size,
        mime_type=mime_type,
        sha256=sha256 if sha256 is not None else hashlib.sha256(name.encode()).hexdigest(),
        uploader_id=uploader_id,
        source=source,
        status=status,
        upload_id=upload_id,
        total_parts=total_parts,
        uploaded_parts=uploaded_parts,
        part_size=part_size,
        expires_at=expires_at,
        completed_at=completed_at if completed_at is not None else utc_now(),
    )
    session.add(row)
    await session.commit()
    return row


async def seed_part(
    session: DbSession,
    *,
    file_id: int,
    part_no: int,
    size: int = 1,
    sha256: str | None = None,
    etag: str = "etag",
) -> SysFilePart:
    """造一条分片行并提交（`sys_file_part` 只做硬删，故主键即唯一键 `mid + part_no`）。

    Args:
        session: 租户库会话。
        file_id: 所属文件主键（明细归属列 `mid`）。
        part_no: 分片序号（从 1 起）。
        size: 分片字节数。
        sha256: 分片 SHA256（None 时按序号派生）。
        etag: 存储侧 etag。

    Returns:
        SysFilePart: 已落库的分片行。
    """
    row = SysFilePart(
        mid=file_id,
        part_no=part_no,
        size=size,
        sha256=sha256 if sha256 is not None else hashlib.sha256(f"{file_id}:{part_no}".encode()).hexdigest(),
        etag=etag,
    )
    session.add(row)
    await session.commit()
    return row


class RecordingStorage(BaseObjectStorage):
    """对象存储记录型替身：记录读写调用，不触真实文件系统。

    为什么需要它：打印产物清理 / 文件取址的断言目标是「调了哪些 key、删了几次」，
    真落盘只会带来清理负担；本替身只服务这几类断言，未注入的路径仍走真实本地存储。
    """

    auto_register = False
    """非插件实现（仅用例内注入），不参与插件自动登记。"""

    def __init__(self, *, existing: ConcurrentStableList[str] | None = None) -> None:
        """初始化。

        Args:
            existing: 预置存在的对象 key（`exists` 只对这些返回 True）。
        """
        self.put_calls = ConcurrentStableList[str]()
        """`put` 记录的 key（按调用序）。"""
        self.deleted = ConcurrentStableList[str]()
        """`delete` 记录的 key（按调用序）。"""
        self.presign_calls = ConcurrentStableList[tuple[str, int]]()
        """`presign` 记录 `(key, expires_in)`。"""
        self._existing = ConcurrentStableList(existing or ())
        self._data: ConcurrentStableDict[str, bytes] = ConcurrentStableDict()

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """记录写入并返回产物元数据。

        Args:
            key: 对象 key。
            data: 字节内容。
            content_type: 内容类型。

        Returns:
            StoredObject: 产物元数据。
        """
        self.put_calls.add(key)
        self._data[key] = data
        return StoredObject(key=key, size=len(data), content_type=content_type, etag="etag")

    async def get(self, key: str) -> bytes:
        """取回已写入的内容（未写入返回空字节）。

        Args:
            key: 对象 key。

        Returns:
            bytes: 字节内容。
        """
        return self._data.get(key, b"")

    async def delete(self, key: str) -> None:
        """记录删除（不存在不报错）。

        Args:
            key: 对象 key。
        """
        self.deleted.add(key)

    async def exists(self, key: str) -> bool:
        """判定对象是否存在（预置集合 + 已写入内容）。

        Args:
            key: 对象 key。

        Returns:
            bool: 存在为 True。
        """
        return key in self._data or key in self._existing

    async def presign(self, key: str, *, method: str = "GET", expires_in: int = DEFAULT_PRESIGN_TTL) -> PresignedUrl:
        """记录取址并返回固定地址。

        Args:
            key: 对象 key。
            method: HTTP 方法。
            expires_in: 有效期（秒）。

        Returns:
            PresignedUrl: 固定地址。
        """
        self.presign_calls.add((key, expires_in))
        return PresignedUrl(url=f"http://storage.test/{key}", method=method, expires_in=expires_in)


class StubConfigSource(BaseConfigSource):
    """系统参数取数替身：按给定键值表返回（业务端口替身，不连参数库）。

    为什么需要它：文件域的限额 / 白名单全部来自 `sys_config`，而要覆盖「超限 / 非法值 / 缺失」
    这几条分支就必须能**确定地**给出参数值——注入本替身后 `FileLimits.load` 走与生产相同的
    解析路径（批量取数 + 回落），只是取数结果由用例给定。
    """

    auto_register = False
    """非插件实现（仅用例内注入），不参与插件自动登记。"""

    def __init__(self, values: ConcurrentStableDict[str, str] | None = None) -> None:
        """初始化。

        Args:
            values: 参数键 → 值（缺省空表，等价「全缺失」）。
        """
        self.values = ConcurrentStableDict(values or {})

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键取值（未给的键不出现在结果里）。

        Args:
            keys: 参数键清单。

        Returns:
            ConcurrentStableDict[str, str]: 命中的键值。
        """
        resolved: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            value = self.values.get(key)
            if value is not None:
                resolved.set(key, value)
        return resolved


def expired_at(*, seconds: int = 60) -> datetime:
    """构造「已过期」的会话时刻（UTC naive）。

    Args:
        seconds: 相对当前时刻往前推的秒数。

    Returns:
        datetime: 过期时刻。
    """
    return utc_now() - timedelta(seconds=seconds)
