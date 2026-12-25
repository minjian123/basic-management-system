"""backup 能力域：local 提供者（SQLite / 本地文件真实备份与临时目标恢复，05_02）。

- `backup(target=db)`：对 SQLite 目标经标准库 `sqlite3` 的在线备份 API 生成一致快照并打包为
  `databases/{db_key}.sqlite`；目标不存在 / 非 SQLite 明确抛错；
- `backup(target=minio)`：把范围枚举收集的对象条目打包为 `objects/{object_key}`；
- `restore`：解包并校验 SHA256 到临时目标目录，SQLite 成员执行 `PRAGMA integrity_check` 校验；
  拒绝覆盖非空目标目录（除非显式允许）；不实现生产恢复操作。
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
from pathlib import Path

from bms_core.backup.base import (
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupArtifact,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupInvalidTargetError,
    BackupRequest,
    BaseBackupExecutor,
    RestoreRequest,
    RestoreResult,
)
from bms_core.backup.packaging import (
    BackupEntry,
    build_backup_artifact,
    build_object_backup_artifact,
    extract_backup_archive,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

__all__ = ["LocalBackupExecutor"]


class LocalBackupExecutor(BaseBackupExecutor):
    """SQLite / 本地文件备份执行器（真实备份与临时目标恢复）。"""

    plugin_name: str = "local"
    auto_register: bool = False

    async def backup(self, request: BackupRequest) -> BackupArtifact:
        """按目标生成归档产物。

        Args:
            request: 备份请求（`db` 的 SQLite 目标清单或 `minio` 的对象条目清单）。

        Returns:
            BackupArtifact: 单产物 `tar.gz`。

        Raises:
            BackupInvalidTargetError: 目标非法 / 无目标 / 非 SQLite 目标。
            BackupDumpFailedError: SQLite 备份失败（可重试）。
        """
        if request.target == BACKUP_SCOPE_MINIO:
            return build_object_backup_artifact(request)
        if request.target != BACKUP_SCOPE_DB:
            raise BackupInvalidTargetError("不支持的备份目标")
        if not request.db_targets:
            raise BackupInvalidTargetError("没有可备份的数据库目标")
        entries: ConcurrentStableList[BackupEntry] = ConcurrentStableList()
        for target in request.db_targets:
            if target.engine != "sqlite":
                raise BackupInvalidTargetError(f"local 执行器不支持目标引擎：{target.engine}")
            data = await asyncio.to_thread(_snapshot_sqlite, target)
            entries.add(BackupEntry(name=f"databases/{target.db_key}.sqlite", data=data))
        manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "kind": BACKUP_SCOPE_DB,
                "target": BACKUP_SCOPE_DB,
                "engine": request.engine,
                "task_id": request.task_id,
                "log_id": request.log_id,
                "created_at": request.created_at,
            }
        )
        return build_backup_artifact(entries, manifest=manifest)

    async def restore(self, request: RestoreRequest) -> RestoreResult:
        """恢复到临时目标目录并校验。

        Args:
            request: 恢复请求（归档字节 / 临时目标目录 / 目标类别）。

        Returns:
            RestoreResult: 恢复结果（成员清单与校验结论）。

        Raises:
            BackupInvalidTargetError: 恢复目标类别非法。
            BackupRestoreConflictError: 临时目标非空且未允许覆盖。
            BackupDumpFailedError: 归档损坏 / 校验和或一致性校验失败。
        """
        if request.target_kind not in (BACKUP_SCOPE_DB, BACKUP_SCOPE_MINIO):
            raise BackupInvalidTargetError("不支持的恢复目标类别")
        restored = await asyncio.to_thread(
            extract_backup_archive,
            request.payload,
            request.target_dir,
            allow_overwrite=request.allow_overwrite,
        )
        if request.target_kind == BACKUP_SCOPE_DB:
            root = Path(request.target_dir)
            for name in restored:
                if not name.endswith(".sqlite"):
                    continue
                verified = await asyncio.to_thread(_verify_sqlite, root.joinpath(*name.split("/")))
                if not verified:
                    raise BackupDumpFailedError("恢复校验失败：SQLite 完整性检查未通过")
        return RestoreResult(target_dir=request.target_dir, restored_entries=restored, verified=True)


def _snapshot_sqlite(target: BackupDbTarget) -> bytes:
    """用 SQLite 在线备份 API 生成数据库一致快照字节（线程内执行）。

    Args:
        target: 数据库备份目标（`database` 为 SQLite 文件路径）。

    Returns:
        bytes: 快照文件字节。

    Raises:
        BackupInvalidTargetError: SQLite 目标文件不存在。
        BackupDumpFailedError: 备份失败（可重试）。
    """
    path = Path(target.database)
    if not path.is_file():
        raise BackupInvalidTargetError("SQLite 备份目标不存在")
    temporary_path = ""
    try:
        handle, temporary_path = tempfile.mkstemp(prefix="bms-sqlite-backup-", suffix=".db")
        _close_fd(handle)
        source = sqlite3.connect(str(path))
        try:
            destination = sqlite3.connect(temporary_path)
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        return Path(temporary_path).read_bytes()
    except (sqlite3.Error, OSError) as exc:
        raise BackupDumpFailedError("SQLite 备份失败") from exc
    finally:
        if temporary_path:
            Path(temporary_path).unlink(missing_ok=True)


def _close_fd(fd: int) -> None:
    """关闭临时文件描述符（Windows 下需先关闭才能再次打开）。

    Args:
        fd: 文件描述符。
    """
    os.close(fd)


def _verify_sqlite(path: Path) -> bool:
    """校验恢复出的 SQLite 文件完整性（`PRAGMA integrity_check` 返回 `ok`）。

    Args:
        path: SQLite 文件路径。

    Returns:
        bool: 完整性检查通过 True。
    """
    if not path.is_file():
        return False
    try:
        connection = sqlite3.connect(str(path))
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return False
    return row is not None and str(row[0]).lower() == "ok"
