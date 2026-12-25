"""backup 能力域：备份归档（单产物 `tar.gz` + `manifest.json`）打包、读取、校验与解包（05_02）。

- 归档格式：`tar.gz` 根下 `manifest.json` + 各成员文件；`manifest.json` 记录
  `format_version`、非敏感元数据（`kind` / `target` / `engine` / `created_at` 等）与
  `entries`（成员名 / 字节数 / SHA256，按名称升序）；
- 安全性：成员名拒绝绝对路径 / `..` / 反斜杠；解包逐一校验大小与 SHA256 并拒绝覆盖非空目标目录；
- 产物上传 / 清理均走统一对象存储能力域，本模块不触碰存储与原文件系统临时目录。
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from bms_core.backup.base import (
    BACKUP_ARCHIVE_CONTENT_TYPE,
    BACKUP_SCOPE_MINIO,
    BackupArtifact,
    BackupDumpFailedError,
    BackupInvalidTargetError,
    BackupObjectEntry,
    BackupRequest,
    BackupRestoreConflictError,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.serialization import normalize_collections

__all__ = [
    "BACKUP_ARCHIVE_FORMAT_VERSION",
    "BACKUP_MANIFEST_NAME",
    "BackupEntry",
    "build_backup_archive",
    "build_backup_artifact",
    "build_object_backup_artifact",
    "extract_backup_archive",
    "read_backup_manifest",
]

BACKUP_MANIFEST_NAME = "manifest.json"
"""归档清单成员名。"""

BACKUP_ARCHIVE_FORMAT_VERSION = "1"
"""归档格式版本。"""


@dataclass(frozen=True)
class BackupEntry(BaseValueObject):
    """归档成员（名称 + 字节）。"""

    name: str
    """成员名（相对路径，如 `databases/platform_platform.sqlite` / `objects/...`）。"""

    data: bytes
    """成员内容字节。"""


def _checked_member_name(name: str) -> str:
    """校验归档成员名（拒绝空 / 绝对路径 / `..` / 反斜杠 / 驱动盘形态）。

    Args:
        name: 成员名。

    Returns:
        str: 校验通过的成员名。

    Raises:
        ValueError: 成员名非法。
    """
    if not name or name.startswith("/") or "\\" in name or ":" in name.split("/")[0]:
        raise ValueError("非法归档成员名")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("非法归档成员名")
    if name == BACKUP_MANIFEST_NAME:
        raise ValueError("成员名不得占用清单文件")
    return name


def build_backup_archive(
    entries: Iterable[BackupEntry],
    *,
    manifest: ConcurrentStableDict[str, object] | None = None,
) -> bytes:
    """按成员与元数据生成单产物 `tar.gz` 归档字节。

    Args:
        entries: 归档成员集合（名称须唯一且合法）。
        manifest: 写入 `manifest.json` 的非敏感元数据（`format_version` 与 `entries` 由本函数覆盖）。

    Returns:
        bytes: `tar.gz` 归档字节。

    Raises:
        BackupInvalidTargetError: 成员名非法或重名。
    """
    ordered: ConcurrentStableList[BackupEntry] = ConcurrentStableList(sorted(entries, key=lambda item: item.name))
    records: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    seen: ConcurrentStableDict[str, bool] = ConcurrentStableDict()
    for entry in ordered:
        try:
            checked = _checked_member_name(entry.name)
        except ValueError as exc:
            raise BackupInvalidTargetError("归档成员名非法") from exc
        if seen.get(checked):
            raise BackupInvalidTargetError("归档成员名重复")
        seen.set(checked, True)
        record: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "name": checked,
                "size": len(entry.data),
                "sha256": hashlib.sha256(entry.data).hexdigest(),
            }
        )
        records.add(record)
    manifest_payload: ConcurrentStableDict[str, object] = (
        ConcurrentStableDict(manifest) if manifest is not None else ConcurrentStableDict()
    )
    manifest_payload.set("format_version", BACKUP_ARCHIVE_FORMAT_VERSION)
    manifest_payload.set("entries", records)
    manifest_bytes = json.dumps(normalize_collections(manifest_payload), ensure_ascii=False, sort_keys=True).encode(
        "utf-8"
    )
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for entry in ordered:
            info = tarfile.TarInfo(name=entry.name)
            info.size = len(entry.data)
            info.mtime = 0
            info.mode = 0o600
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(entry.data))
        manifest_info = tarfile.TarInfo(name=BACKUP_MANIFEST_NAME)
        manifest_info.size = len(manifest_bytes)
        manifest_info.mtime = 0
        manifest_info.mode = 0o600
        manifest_info.uid = 0
        manifest_info.gid = 0
        manifest_info.uname = ""
        manifest_info.gname = ""
        tar.addfile(manifest_info, io.BytesIO(manifest_bytes))
    return buffer.getvalue()


def build_backup_artifact(
    entries: Iterable[BackupEntry],
    *,
    manifest: ConcurrentStableDict[str, object] | None = None,
) -> BackupArtifact:
    """由成员与元数据构造归档产物（含大小、SHA256 与成员名清单）。

    Args:
        entries: 归档成员集合。
        manifest: 写入 `manifest.json` 的非敏感元数据。

    Returns:
        BackupArtifact: 备份产物。
    """
    ordered: ConcurrentStableList[BackupEntry] = ConcurrentStableList(sorted(entries, key=lambda item: item.name))
    payload = build_backup_archive(ordered, manifest=manifest)
    names: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(entry.name for entry in ordered)
    return BackupArtifact(
        payload=payload,
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        entry_names=names,
        content_type=BACKUP_ARCHIVE_CONTENT_TYPE,
    )


def build_object_backup_artifact(request: BackupRequest) -> BackupArtifact:
    """把对象存储条目列表打包为备份产物（`target=minio` 各提供者共用）。

    Args:
        request: 备份请求（`object_entries` 为待打包对象条目）。

    Returns:
        BackupArtifact: 备份产物。

    Raises:
        BackupInvalidTargetError: 对象 key 非法。
    """
    entries: ConcurrentStableList[BackupEntry] = ConcurrentStableList()
    for item in request.object_entries:
        key = _safe_object_key(item)
        entries.add(BackupEntry(name=f"objects/{key}", data=item.data))
    manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "kind": BACKUP_SCOPE_MINIO,
            "target": BACKUP_SCOPE_MINIO,
            "engine": request.engine,
            "task_id": request.task_id,
            "log_id": request.log_id,
            "created_at": request.created_at,
        }
    )
    return build_backup_artifact(entries, manifest=manifest)


def _safe_object_key(item: BackupObjectEntry) -> str:
    """校验对象 key 并返回（复用成员名校验，禁止越界路径）。

    Args:
        item: 对象条目。

    Returns:
        str: 校验通过的对象 key。

    Raises:
        BackupInvalidTargetError: 对象 key 非法。
    """
    try:
        return _checked_member_name(item.key)
    except ValueError as exc:
        raise BackupInvalidTargetError("对象 key 非法") from exc


def read_backup_manifest(payload: bytes) -> ConcurrentStableDict[str, object]:
    """读取归档 `manifest.json`（未命中 / 非法 JSON / 非对象均抛 `BackupDumpFailedError`）。

    Args:
        payload: 归档字节。

    Returns:
        ConcurrentStableDict[str, object]: 清单键值。

    Raises:
        BackupDumpFailedError: 归档损坏或清单缺失 / 非法。
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
            member = tar.getmember(BACKUP_MANIFEST_NAME)
            handle = tar.extractfile(member)
            if handle is None:  # pragma: no cover - 清单由本模块写入，恒为普通文件
                raise BackupDumpFailedError("备份归档缺少有效清单")
            raw = handle.read()
    except (tarfile.TarError, KeyError, OSError) as exc:
        raise BackupDumpFailedError("备份归档缺少有效清单") from exc
    try:
        parsed: object = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupDumpFailedError("备份归档清单非法") from exc
    if not isinstance(parsed, dict):
        raise BackupDumpFailedError("备份归档清单非法")
    return ConcurrentStableDict(cast("dict[str, object]", parsed))


def _parse_expected_entries(manifest: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, tuple[int, str]]:
    """解析清单中的成员期望（名称 → 大小 + SHA256），非法即抛错。

    Args:
        manifest: 清单键值。

    Returns:
        ConcurrentStableDict[str, tuple[int, str]]: 期望成员表。

    Raises:
        BackupDumpFailedError: 清单条目非法 / 重名。
    """
    raw_entries = manifest.get("entries")
    if not isinstance(raw_entries, list):
        raise BackupDumpFailedError("备份归档清单缺少成员清单")
    expected: ConcurrentStableDict[str, tuple[int, str]] = ConcurrentStableDict()
    for item in cast("list[object]", raw_entries):
        if not isinstance(item, dict):
            raise BackupDumpFailedError("备份归档清单条目非法")
        row = cast("dict[str, object]", item)
        name = row.get("name")
        size = row.get("size")
        sha256 = row.get("sha256")
        if (
            not isinstance(name, str)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or not isinstance(sha256, str)
        ):
            raise BackupDumpFailedError("备份归档清单条目非法")
        try:
            checked = _checked_member_name(name)
        except ValueError as exc:
            raise BackupDumpFailedError("备份归档成员名非法") from exc
        if expected.get(checked) is not None:
            raise BackupDumpFailedError("备份归档成员名重复")
        expected.set(checked, (size, sha256))
    return expected


def extract_backup_archive(
    payload: bytes,
    target_dir: str,
    *,
    allow_overwrite: bool = False,
) -> ConcurrentStableFrozenList[str]:
    """校验并解包归档到临时目标目录（拒绝越界成员、校验大小与 SHA256、拒绝覆盖非空目录）。

    Args:
        payload: 归档字节。
        target_dir: 临时目标目录。
        allow_overwrite: 目标目录非空时是否允许覆盖（默认拒绝）。

    Returns:
        ConcurrentStableFrozenList[str]: 已恢复成员名（升序）。

    Raises:
        BackupDumpFailedError: 归档损坏 / 清单或成员不一致 / 写盘失败。
        BackupRestoreConflictError: 临时目标存在且非空 / 非目录（未允许覆盖）。
    """
    manifest = read_backup_manifest(payload)
    expected = _parse_expected_entries(manifest)
    target = Path(target_dir)
    if target.exists():
        if not target.is_dir():
            raise BackupRestoreConflictError("恢复目标不是目录")
        if any(target.iterdir()) and not allow_overwrite:
            raise BackupRestoreConflictError("恢复目标目录非空")
    restored: ConcurrentStableList[str] = ConcurrentStableList()
    try:
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
            members: ConcurrentStableDict[str, tarfile.TarInfo] = ConcurrentStableDict()
            for member in tar.getmembers():
                if member.name == BACKUP_MANIFEST_NAME:
                    continue
                try:
                    checked = _checked_member_name(member.name)
                except ValueError as exc:
                    raise BackupDumpFailedError("备份归档成员名非法") from exc
                if not member.isfile() or members.get(checked) is not None:
                    raise BackupDumpFailedError("备份归档成员非法")
                members.set(checked, member)
            if len(members) != len(expected):
                raise BackupDumpFailedError("备份归档成员与清单不一致")
            for name, (size, sha256) in expected.items():
                member = members.get(name)
                if member is None or member.size != size:
                    raise BackupDumpFailedError("备份归档成员与清单不一致")
                handle = tar.extractfile(member)
                if handle is None:  # pragma: no cover - 已校验 member.isfile()
                    raise BackupDumpFailedError("备份归档成员不可读")
                data = handle.read()
                if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                    raise BackupDumpFailedError("备份归档成员校验和校验失败")
                destination = target.joinpath(*name.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                restored.add(name)
    except BackupDumpFailedError:
        raise
    except (tarfile.TarError, KeyError, OSError) as exc:
        raise BackupDumpFailedError("备份归档恢复失败") from exc
    return ConcurrentStableFrozenList(sorted(restored))
