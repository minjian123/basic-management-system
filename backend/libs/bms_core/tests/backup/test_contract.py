"""备份执行器契约、归档打包与脱敏助手（05_02）。

覆盖：值对象 / 异常层次 / 可重试判定 / 对象 key / 脱敏（连接串凭据、口令键值、DM8 USERID、截断）；
tar.gz 打包与 manifest 读取；解包（合法、路径越界、成员与清单不一致、校验和失败、目标冲突 / 覆盖）；
`BackupExecutorSettings` 空 provider 拒绝与未知 provider 插件解析拒绝；`METRIC_NAMES` 含 4 备份指标。
"""

# pyright: reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownVariableType=false, reportUnknownMemberType=false

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from bms_core.backup import (
    BACKUP_ARCHIVE_FORMAT_VERSION,
    BACKUP_ENGINE_DM8,
    BACKUP_ENGINE_LOCAL,
    BACKUP_ENGINE_MYSQL,
    BACKUP_ENGINE_NAMES,
    BACKUP_ENGINE_POSTGRES,
    BACKUP_MANIFEST_NAME,
    BACKUP_OBJECT_KEY_PREFIX,
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupArtifact,
    BackupCommandUnavailableError,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupEntry,
    BackupExecutorError,
    BackupInvalidTargetError,
    BackupObjectEntry,
    BackupRequest,
    BackupRestoreConflictError,
    BackupRestoreUnsupportedError,
    BaseBackupExecutor,
    RestoreRequest,
    RestoreResult,
    build_backup_archive,
    build_backup_artifact,
    build_backup_object_key,
    build_object_backup_artifact,
    extract_backup_archive,
    is_retryable_backup_error,
    read_backup_manifest,
    sanitize_error_summary,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import BackupExecutorSettings
from bms_core.core.exceptions import NotFoundError, PluginError
from bms_core.core.plugin import resolve_plugin
from bms_core.core.serialization import normalize_collections
from bms_core.metrics.base import METRIC_NAMES
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3650)


def _tar_with_manifest(manifest: object) -> bytes:
    """构造仅含指定 `manifest.json` 内容的最小 tar.gz。

    Args:
        manifest: 清单对象（dict / list / 字符串等）。

    Returns:
        bytes: tar.gz 字节。
    """
    raw = manifest if isinstance(manifest, str) else json.dumps(normalize_collections(manifest), ensure_ascii=False)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        data = raw.encode("utf-8")
        info = tarfile.TarInfo(name=BACKUP_MANIFEST_NAME)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _tar_with_members(
    members: ConcurrentStableList[tuple[str, bytes]], manifest: ConcurrentStableDict[str, object]
) -> bytes:
    """构造自定义成员与清单的 tar.gz（用于校验失败分支）。

    Args:
        members: 成员（名称, 字节）列表。
        manifest: 清单对象。

    Returns:
        bytes: tar.gz 字节。
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        raw = json.dumps(normalize_collections(manifest), ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo(name=BACKUP_MANIFEST_NAME)
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
    return buffer.getvalue()


def _entry_record(name: str, data: bytes, *, sha: str | None = None) -> ConcurrentStableDict[str, object]:
    """构造清单成员记录。

    Args:
        name: 成员名。
        data: 成员字节。
        sha: 覆盖 SHA256（缺省按内容计算）。

    Returns:
        ConcurrentStableDict[str, object]: 成员记录。
    """
    return ConcurrentStableDict({"name": name, "size": len(data), "sha256": sha or hashlib.sha256(data).hexdigest()})


class _StubExecutor(BaseBackupExecutor):
    """契约测试用最小执行器实现（不参与插件自动登记）。"""

    auto_register = False

    async def backup(self, request: BackupRequest) -> BackupArtifact:
        """返回空归档产物。"""
        return BackupArtifact(payload=b"", size=0, sha256="")

    async def restore(self, request: RestoreRequest) -> RestoreResult:
        """返回空恢复结果。"""
        return RestoreResult(target_dir=request.target_dir, verified=True)


class TestBackupContract(UnitCase):
    """契约、值对象、异常与脱敏。"""

    def test_executor_contract_and_engines(self) -> None:
        """契约插件键 / 版本 / 实例可构造；引擎清单固定。"""
        executor = _StubExecutor()

        assert executor.plugin_key == "backup_executor"
        assert executor.key == "backup_executor"
        assert executor.contract_version == "0.1.0"
        assert list(BACKUP_ENGINE_NAMES) == [
            BACKUP_ENGINE_LOCAL,
            BACKUP_ENGINE_MYSQL,
            BACKUP_ENGINE_POSTGRES,
            BACKUP_ENGINE_DM8,
        ]
        assert (BACKUP_SCOPE_DB, BACKUP_SCOPE_MINIO) == ("db", "minio")

    def test_object_key_and_value_objects(self) -> None:
        """对象 key 规范前缀与默认值对象构造。"""
        key = build_backup_object_key(1001, 2002)

        assert key == "bms:global:backups:1001/2002.tar.gz"
        assert key.startswith(BACKUP_OBJECT_KEY_PREFIX)
        assert (
            BackupDbTarget(db_key="platform_platform", kind="platform", engine="sqlite", database="/tmp/p.db").host
            == ""
        )
        request = BackupRequest(task_id=1, log_id=2, target="db", trigger_source="manual", engine="local")
        assert (len(request.db_targets), len(request.object_entries), request.created_at) == (0, 0, "")
        assert _StubExecutor.plugin_name == "null"

    def test_retryable_classification(self) -> None:
        """命令缺失 / 不支持恢复 / 目标非法 / 覆盖冲突 / 不存在均不可重试；dump 失败与未知异常可重试。"""
        for exc in (
            BackupCommandUnavailableError("x"),
            BackupRestoreUnsupportedError("x"),
            BackupInvalidTargetError("x"),
            BackupRestoreConflictError("x"),
            NotFoundError("x"),
        ):
            assert isinstance(exc, (BackupExecutorError, NotFoundError))
            assert is_retryable_backup_error(exc) is False, type(exc).__name__
        assert is_retryable_backup_error(BackupDumpFailedError("x")) is True
        assert is_retryable_backup_error(RuntimeError("x")) is True

    def test_sanitize_error_summary_masks_and_truncates(self) -> None:
        """URL 凭据 / 口令键值 / DM8 USERID 掩码；空摘要回落；超长截断 512。"""
        masked = sanitize_error_summary(
            "connect mysql://root:secret@db.local:3306/bms password=abc MYSQL_PWD=xyz token: t1 "
            "USERID=SYSDBA/DmSecret@host:5236"
        )
        assert "secret" not in masked
        assert "password=***" in masked
        assert "MYSQL_PWD=***" in masked
        assert "token:***" in masked
        assert "userid=SYSDBA/***@host:5236" in masked
        assert sanitize_error_summary("   ") == "备份执行失败"
        long_text = "x" * 600
        assert len(sanitize_error_summary(long_text)) == 512
        assert len(sanitize_error_summary(long_text, limit=0)) == 1
        assert sanitize_error_summary("line1\nline2") == "line1\nline2"

    def test_executor_settings_rejects_blank_and_trims(self) -> None:
        """`[backup_executor].provider` 默认 local；空白拒启；首尾空白归一。"""
        assert BackupExecutorSettings().provider == "local"
        assert BackupExecutorSettings(provider="  mysql ").provider == "mysql"
        with pytest.raises(ValidationError, match=r"backup_executor\.provider 不得为空"):
            BackupExecutorSettings(provider="   ")

    def test_unknown_provider_rejected_by_plugin_resolution(self) -> None:
        """未知 provider 由插件解析抛 `PluginError`（装配期拒启）。"""
        with pytest.raises(PluginError, match="未注册的 backup_executor 实现"):
            resolve_plugin("backup_executor", "definitely-not-registered")

    def test_metric_names_registered(self) -> None:
        """4 个备份指标登记在 `METRIC_NAMES`。"""
        for name in (
            "bms_backup_run_total",
            "bms_backup_run_duration_seconds",
            "bms_backup_last_success_timestamp_seconds",
            "bms_backup_cleanup_total",
        ):
            assert name in METRIC_NAMES


class TestBackupPackaging(UnitCase):
    """归档打包 / 清单 / 解包与校验。"""

    def test_archive_round_trip_and_manifest(self) -> None:
        """打包后可按清单读取并解包，成员内容 / 大小 / SHA 一致。"""
        entries = [
            BackupEntry(name="databases/platform_platform.sqlite", data=b"sqlite-bytes"),
            BackupEntry(name="objects/a/1.txt", data=b"hello"),
        ]
        manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict({"kind": "db", "engine": "local"})
        artifact = build_backup_artifact(entries, manifest=manifest)

        assert artifact.size == len(artifact.payload)
        assert artifact.sha256 == hashlib.sha256(artifact.payload).hexdigest()
        assert list(artifact.entry_names) == ["databases/platform_platform.sqlite", "objects/a/1.txt"]
        loaded = read_backup_manifest(artifact.payload)
        assert loaded.get("format_version") == BACKUP_ARCHIVE_FORMAT_VERSION
        assert loaded.get("kind") == "db"
        restored = extract_backup_archive(artifact.payload, str(cast("Path", self.tmp_path) / "restore"))
        assert list(restored) == ["databases/platform_platform.sqlite", "objects/a/1.txt"]
        base = cast("Path", self.tmp_path) / "restore"
        assert (base / "objects" / "a" / "1.txt").read_bytes() == b"hello"

    def test_archive_without_manifest_and_invalid_json(self) -> None:
        """无 manifest / 非法 tar / 非法 JSON / 非对象清单均明确失败。"""
        for payload in (b"not-a-tar", _tar_with_manifest("not-json"), _tar_with_manifest("[]")):
            with pytest.raises(BackupDumpFailedError):
                read_backup_manifest(payload)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            data = b"x"
            info = tarfile.TarInfo(name="a.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        with pytest.raises(BackupDumpFailedError):
            read_backup_manifest(buffer.getvalue())

    def test_build_rejects_invalid_and_duplicate_names(self) -> None:
        """非法成员名与重名被拒绝。"""
        for name in ("", "/abs.txt", "a\\b.txt", "c:/x", "a//b", "a/./b", "a/../b", "manifest.json"):
            with pytest.raises(BackupInvalidTargetError):
                build_backup_archive([BackupEntry(name=name, data=b"x")])
        with pytest.raises(BackupInvalidTargetError):
            build_backup_archive([BackupEntry(name="a.txt", data=b"1"), BackupEntry(name="a.txt", data=b"2")])

    def test_object_backup_artifact_and_invalid_key(self) -> None:
        """对象备份打包 `objects/{key}`；清单记录 target/engine；非法 key 拒绝。"""
        request = BackupRequest(
            task_id=1,
            log_id=2,
            target=BACKUP_SCOPE_MINIO,
            trigger_source="manual",
            engine="local",
            object_entries=[
                BackupObjectEntry(key="t1/files/a.txt", data=b"A"),
                BackupObjectEntry(key="t2/files/b.txt", data=b"B"),
            ],
            created_at="2026-12-25T10:00:00Z",
        )
        artifact = build_object_backup_artifact(request)
        manifest = read_backup_manifest(artifact.payload)
        assert manifest.get("kind") == "minio"
        assert list(artifact.entry_names) == ["objects/t1/files/a.txt", "objects/t2/files/b.txt"]
        bad = BackupRequest(
            task_id=1,
            log_id=2,
            target=BACKUP_SCOPE_MINIO,
            trigger_source="manual",
            engine="local",
            object_entries=[BackupObjectEntry(key="../escape", data=b"X")],
        )
        with pytest.raises(BackupInvalidTargetError):
            build_object_backup_artifact(bad)

    def test_manifest_entry_validation_errors(self) -> None:
        """清单缺少成员表 / 条目非法 / 名称非法 / 重名均抛出校验失败。"""
        cases: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict({"format_version": "1"}),
                ConcurrentStableDict({"entries": ["bad"]}),
                ConcurrentStableDict({"entries": [{"name": 1, "size": 1, "sha256": "x"}]}),
                ConcurrentStableDict({"entries": [{"name": "a.txt", "size": True, "sha256": "x"}]}),
                ConcurrentStableDict({"entries": [{"name": "../a.txt", "size": 1, "sha256": "x"}]}),
                ConcurrentStableDict({"entries": [_entry_record("a.txt", b"1"), _entry_record("a.txt", b"1")]}),
            )
        )
        for manifest in cases:
            with pytest.raises(BackupDumpFailedError):
                extract_backup_archive(_tar_with_manifest(manifest), str(cast("Path", self.tmp_path) / "x"))

    def test_extract_rejects_member_mismatch_and_tamper(self) -> None:
        """成员缺失 / 多余 / 非普通文件 / 重名 / 大小不符 / 校验和不符均失败。"""
        target = str(cast("Path", self.tmp_path) / "t")
        valid_manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"entries": [_entry_record("a.txt", b"hello")]}
        )
        payloads: ConcurrentStableList[bytes] = ConcurrentStableList(
            (
                _tar_with_members([], valid_manifest),
                _tar_with_members([("a.txt", b"hello"), ("b.txt", b"x")], valid_manifest),
                _tar_with_members([("a.txt", b"hell")], valid_manifest),
                _tar_with_members([("a.txt", b"world")], valid_manifest),
                _tar_with_members([("a.txt", b"hello"), ("a.txt", b"hello")], valid_manifest),
                _tar_with_members(
                    [("a.txt", b"hello")],
                    ConcurrentStableDict({"entries": [_entry_record("a.txt", b"hello", sha="0" * 64)]}),
                ),
                _tar_with_members([("b.txt", b"x")], ConcurrentStableDict({"entries": [_entry_record("a.txt", b"x")]})),
                _tar_with_members(
                    [("a.txt", b"hello")],
                    ConcurrentStableDict({"entries": [_entry_record("a.txt", b"hello"), _entry_record("b.txt", b"x")]}),
                ),
            )
        )
        for payload in payloads:
            with pytest.raises(BackupDumpFailedError):
                extract_backup_archive(payload, target)
        # 非普通文件成员（目录）与非法成员名
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            directory = tarfile.TarInfo(name="a.txt")
            directory.type = tarfile.DIRTYPE
            tar.addfile(directory)
            raw = json.dumps(normalize_collections(valid_manifest)).encode("utf-8")
            info = tarfile.TarInfo(name=BACKUP_MANIFEST_NAME)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
        with pytest.raises(BackupDumpFailedError):
            extract_backup_archive(buffer.getvalue(), target)
        bad_member_manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"entries": [_entry_record("a.txt", b"hello")]}
        )
        payload_bad_name = _tar_with_members([("/abs.txt", b"hello")], bad_member_manifest)
        with pytest.raises(BackupDumpFailedError):
            extract_backup_archive(payload_bad_name, target)

    def test_extract_os_error_is_wrapped(self) -> None:
        """解包写盘 OSError 统一转为 `BackupDumpFailedError`。"""
        payload = build_backup_archive([BackupEntry(name="a.txt", data=b"x")])
        target = str(cast("Path", self.tmp_path) / "os-error")
        with (
            patch.object(Path, "write_bytes", side_effect=OSError("disk full")),
            pytest.raises(BackupDumpFailedError, match="备份归档恢复失败"),
        ):
            extract_backup_archive(payload, target)

    def test_extract_conflict_and_overwrite(self) -> None:
        """目标为文件 / 非空目录默认拒绝；允许覆盖时成功写入。"""
        payload = build_backup_archive([BackupEntry(name="a.txt", data=b"data")])
        base = cast("Path", self.tmp_path)
        file_target = base / "file.txt"
        file_target.write_text("x", encoding="utf-8")
        with pytest.raises(BackupRestoreConflictError):
            extract_backup_archive(payload, str(file_target))
        nonempty = base / "nonempty"
        nonempty.mkdir()
        (nonempty / "old.txt").write_text("old", encoding="utf-8")
        with pytest.raises(BackupRestoreConflictError):
            extract_backup_archive(payload, str(nonempty))
        restored = extract_backup_archive(payload, str(nonempty), allow_overwrite=True)
        assert list(restored) == ["a.txt"]
        assert (nonempty / "a.txt").read_bytes() == b"data"
        assert (nonempty / "old.txt").exists()
