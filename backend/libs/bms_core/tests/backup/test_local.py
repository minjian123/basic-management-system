"""local 备份执行器真实备份与临时目标恢复（05_02）。

覆盖：真实 SQLite 库经在线备份 API 生成归档、成员与 manifest 校验、恢复至临时目标并校验数据与完整性；
目标不存在 / 非 SQLite / 空范围 / 损坏 SQLite；`target=minio` 对象条目打包（含空清单与非法 key）；
恢复目标冲突、归档损坏、SQLite 完整性校验失败；测试全程使用临时目录，不触碰共享库。
"""

# pyright: reportArgumentType=false, reportPrivateUsage=false

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import cast

import pytest

from bms_core.backup import (
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupArtifact,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupEntry,
    BackupInvalidTargetError,
    BackupObjectEntry,
    BackupRequest,
    BackupRestoreConflictError,
    RestoreRequest,
    build_backup_artifact,
    read_backup_manifest,
)
from bms_core.backup.local import LocalBackupExecutor, _verify_sqlite
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase
from tests_support.init_channel import create_temporary_sqlite_file

pytestmark = pytest.mark.kiwi_id(3650)


def _db_request(targets: ConcurrentStableList[BackupDbTarget]) -> BackupRequest:
    """构造数据库备份请求。

    Args:
        targets: 数据库目标清单。

    Returns:
        BackupRequest: 请求。
    """
    return BackupRequest(
        task_id=11,
        log_id=22,
        target=BACKUP_SCOPE_DB,
        trigger_source="manual",
        engine="local",
        db_targets=targets,
        created_at="2026-12-25T10:00:00Z",
    )


class TestLocalBackupExecutor(UnitCase):
    """local 执行器备份与恢复。"""

    async def test_backup_sqlite_and_restore_temp_target(self) -> None:
        """真实 SQLite 备份为 `databases/{db_key}.sqlite`；恢复到临时目标后数据一致且校验通过。"""
        base = cast("Path", self.tmp_path)
        source = create_temporary_sqlite_file(base / "source.sqlite")
        executor = LocalBackupExecutor()
        target = BackupDbTarget(
            db_key="platform_platform",
            kind="platform",
            engine="sqlite",
            database=str(source),
            credential_slot="platform",
        )

        artifact = await executor.backup(_db_request([target]))

        assert isinstance(artifact, BackupArtifact)
        assert artifact.content_type == "application/gzip"
        assert list(artifact.entry_names) == ["databases/platform_platform.sqlite"]
        manifest = read_backup_manifest(artifact.payload)
        assert manifest.get("kind") == "db"
        assert manifest.get("task_id") == 11
        restore_dir = base / "restore"
        result = await executor.restore(RestoreRequest(payload=artifact.payload, target_dir=str(restore_dir)))
        assert result.verified is True
        assert list(result.restored_entries) == ["databases/platform_platform.sqlite"]
        restored_db = restore_dir / "databases" / "platform_platform.sqlite"
        connection = sqlite3.connect(str(restored_db))
        try:
            row = connection.execute("SELECT name FROM demo").fetchone()
        finally:
            connection.close()
        assert row == ("alpha",)
        restored_artifact = await executor.restore(
            RestoreRequest(payload=artifact.payload, target_dir=str(restore_dir), allow_overwrite=True)
        )
        assert restored_artifact.verified is True

    async def test_backup_target_errors_and_invalid_sqlite(self) -> None:
        """范围为空 / 目标非法 / 非 SQLite 引擎 / 文件不存在 / 损坏库文件均明确失败。"""
        base = cast("Path", self.tmp_path)
        executor = LocalBackupExecutor()
        with pytest.raises(BackupInvalidTargetError):
            await executor.backup(
                BackupRequest(task_id=1, log_id=2, target="bogus", trigger_source="manual", engine="local")
            )
        with pytest.raises(BackupInvalidTargetError):
            await executor.backup(_db_request([]))
        with pytest.raises(BackupInvalidTargetError):
            await executor.backup(
                _db_request(
                    [
                        BackupDbTarget(
                            db_key="t", kind="tenant", engine="mysql", database="db", credential_slot="tenants"
                        )
                    ]
                )
            )
        with pytest.raises(BackupInvalidTargetError):
            await executor.backup(
                _db_request(
                    [
                        BackupDbTarget(
                            db_key="t",
                            kind="tenant",
                            engine="sqlite",
                            database=str(base / "missing.sqlite"),
                            credential_slot="tenants",
                        )
                    ]
                )
            )
        broken = base / "broken.sqlite"
        broken.write_bytes(b"not a sqlite database")
        with pytest.raises(BackupDumpFailedError):
            await executor.backup(
                _db_request(
                    [
                        BackupDbTarget(
                            db_key="t", kind="tenant", engine="sqlite", database=str(broken), credential_slot="tenants"
                        )
                    ]
                )
            )

    async def test_backup_minio_entries_and_empty(self) -> None:
        """`target=minio` 打包对象条目（含空清单）。"""
        executor = LocalBackupExecutor()
        request = BackupRequest(
            task_id=1,
            log_id=2,
            target=BACKUP_SCOPE_MINIO,
            trigger_source="schedule",
            engine="local",
            object_entries=[
                BackupObjectEntry(key="t1/files/a.txt", data=b"A"),
                BackupObjectEntry(key="t2/files/b.txt", data=b"B"),
            ],
        )
        artifact = await executor.backup(request)
        assert list(artifact.entry_names) == ["objects/t1/files/a.txt", "objects/t2/files/b.txt"]
        assert read_backup_manifest(artifact.payload).get("kind") == "minio"
        empty = await executor.backup(
            BackupRequest(task_id=1, log_id=2, target=BACKUP_SCOPE_MINIO, trigger_source="schedule", engine="local")
        )
        assert list(empty.entry_names) == []
        assert read_backup_manifest(empty.payload).get("entries") == []
        with pytest.raises(BackupInvalidTargetError):
            await executor.backup(
                BackupRequest(
                    task_id=1,
                    log_id=2,
                    target=BACKUP_SCOPE_MINIO,
                    trigger_source="schedule",
                    engine="local",
                    object_entries=[BackupObjectEntry(key="../escape", data=b"X")],
                )
            )

    async def test_restore_errors_and_integrity_check(self) -> None:
        """恢复目标类别非法 / 目标冲突 / 完整性校验失败 / 非库文件校验。"""
        base = cast("Path", self.tmp_path)
        executor = LocalBackupExecutor()
        valid_payload = build_backup_artifact(
            [BackupEntry(name="databases/archive.sqlite", data=b"")],
            manifest={"kind": "db"},
        ).payload
        with pytest.raises(BackupInvalidTargetError):
            await executor.restore(RestoreRequest(payload=valid_payload, target_dir=str(base / "x"), target_kind="bad"))
        conflict = base / "conflict"
        conflict.mkdir()
        (conflict / "old").write_text("x", encoding="utf-8")
        with pytest.raises(BackupRestoreConflictError):
            await executor.restore(RestoreRequest(payload=valid_payload, target_dir=str(conflict)))
        with pytest.raises(BackupDumpFailedError):
            await executor.restore(
                RestoreRequest(
                    payload=build_backup_artifact(
                        [BackupEntry(name="databases/archive.sqlite", data=b"broken")], manifest={"kind": "db"}
                    ).payload,
                    target_dir=str(base / "bad"),
                )
            )
        minio_payload = build_backup_artifact(
            [BackupEntry(name="objects/a.txt", data=b"A")], manifest={"kind": "minio"}
        ).payload
        minio_result = await executor.restore(
            RestoreRequest(payload=minio_payload, target_dir=str(base / "minio"), target_kind=BACKUP_SCOPE_MINIO)
        )
        assert minio_result.verified is True
        mixed_payload = build_backup_artifact(
            [BackupEntry(name="objects/a.txt", data=b"A")], manifest={"kind": "db"}
        ).payload
        mixed_result = await executor.restore(
            RestoreRequest(payload=mixed_payload, target_dir=str(base / "mixed"), target_kind=BACKUP_SCOPE_DB)
        )
        assert mixed_result.verified is True
        assert _verify_sqlite(base / "missing.sqlite") is False
        with pytest.raises(BackupDumpFailedError):
            await executor.restore(RestoreRequest(payload=b"corrupt", target_dir=str(base / "corrupt")))
