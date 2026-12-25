"""MySQL / PostgreSQL / DM8 dump 封装（05_02）：命令参数、凭据不入 argv、缺失 / 失败 / 超时分支。

子进程经替身 `subprocess.run` 注入，不真执行外部命令；断言注入口令只经环境变量或临时参数文件，
产物被打包为对应成员，失败摘要只含退出码，不泄露口令 / 路径 / stderr 原文。
"""

# pyright: reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportPrivateUsage=false

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.backup import (
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupCommandUnavailableError,
    BackupDbTarget,
    BackupDumpFailedError,
    BackupInvalidTargetError,
    BackupObjectEntry,
    BackupRequest,
    BackupRestoreUnsupportedError,
    RestoreRequest,
    extract_backup_archive,
    read_backup_manifest,
)
from bms_core.backup.dm8 import Dm8BackupExecutor
from bms_core.backup.dump import DEFAULT_DUMP_TIMEOUT_SECONDS
from bms_core.backup.mysql import MysqlBackupExecutor
from bms_core.backup.postgres import PostgresBackupExecutor
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3650)


class _FakeRun:
    """`subprocess.run` 替身：记录调用并返回预置结果 / 抛错 / 执行回调。"""

    def __init__(
        self,
        *,
        result: object | None = None,
        error: BaseException | None = None,
        callback: Any = None,
    ) -> None:
        self.result = result
        self.error = error
        self.callback = callback
        self.calls: ConcurrentStableList[tuple[ConcurrentStableList[str], ConcurrentStableDict[str, Any]]] = (
            ConcurrentStableList()
        )

    def __call__(self, argv: ConcurrentStableList[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """执行替身。"""
        self.calls.add((list(argv), dict(kwargs)))
        if self.error is not None:
            raise self.error
        if self.callback is not None:
            return self.callback(argv, kwargs)
        if callable(self.result):
            return cast("Any", self.result)(argv, kwargs)
        if isinstance(self.result, subprocess.CompletedProcess):
            return self.result
        return subprocess.CompletedProcess(argv, 0, b"", b"")


def _completed(
    argv: ConcurrentStableList[str], code: int, stdout: bytes = b"", stderr: bytes = b""
) -> subprocess.CompletedProcess[bytes]:
    """构造 CompletedProcess。"""
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


def _request(target: BackupDbTarget) -> BackupRequest:
    """构造单目标数据库备份请求。"""
    return BackupRequest(
        task_id=5,
        log_id=6,
        target=BACKUP_SCOPE_DB,
        trigger_source="manual",
        engine=target.engine,
        db_targets=[target],
        created_at="2026-12-25T10:00:00Z",
    )


class TestDumpExecutors(UnitCase):
    """三库 dump 封装行为。"""

    async def test_mysql_success_args_env_and_artifact(self) -> None:
        """MySQL 成功：参数含库 / 选项，口令仅经 `MYSQL_PWD` 环境变量，产物打包为 `.sql`。"""
        fake = _FakeRun(result=lambda argv, kwargs: _completed(argv, 0, b"CREATE TABLE t;"))
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
        executor = MysqlBackupExecutor(binary="mysqldump", password_lookup=lambda slot: f"pw-{slot}")
        target = BackupDbTarget(
            db_key="platform_platform",
            kind="platform",
            engine="mysql",
            database="bms_platform",
            host="db.local",
            port=3307,
            username="bms",
            credential_slot="platform",
        )

        artifact = await executor.backup(_request(target))

        assert list(artifact.entry_names) == ["databases/platform_platform.sql"]
        argv, kwargs = fake.calls[0]
        assert argv[0] == "mysqldump"
        assert "--host=db.local" in argv and "--port=3307" in argv and "--user=bms" in argv
        assert argv[-2:] == ["--databases", "bms_platform"]
        assert "pw-platform" not in " ".join(argv)
        assert kwargs["env"]["MYSQL_PWD"] == "pw-platform"
        assert kwargs["timeout"] == DEFAULT_DUMP_TIMEOUT_SECONDS
        restore_dir = cast("Path", self.tmp_path) / "r"
        extract_backup_archive(artifact.payload, str(restore_dir))
        restored = restore_dir / "databases" / "platform_platform.sql"
        assert restored.read_bytes() == b"CREATE TABLE t;"

    async def test_mysql_defaults_and_failures(self) -> None:
        """缺省主机 / 端口；命令缺失 / 非零退出 / 空输出 / 超时 / OSError 分支明确返回。"""
        target = BackupDbTarget(db_key="t", kind="tenant", engine="mysql", database="bms_x", credential_slot="tenants")
        cases: ConcurrentStableList[tuple[object, type[Exception], str]] = ConcurrentStableList(
            (
                (_FakeRun(error=FileNotFoundError("no binary")), BackupCommandUnavailableError, "命令不可用"),
                (_FakeRun(error=PermissionError("denied")), BackupCommandUnavailableError, "命令无法启动"),
                (_FakeRun(error=subprocess.TimeoutExpired(["mysqldump"], 5)), BackupDumpFailedError, "超时"),
                (_FakeRun(result=lambda argv, kwargs: _completed(argv, 2, b"x")), BackupDumpFailedError, "exit=2"),
                (_FakeRun(result=lambda argv, kwargs: _completed(argv, 0, b"")), BackupDumpFailedError, "exit=0"),
            )
        )
        for fake, expected, text in cases:
            self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
            executor = MysqlBackupExecutor(binary="mysqldump", password_lookup=lambda slot: "pw")
            with pytest.raises(expected, match=text):
                await executor.backup(_request(target))
        ok_fake = _FakeRun(result=lambda argv, kwargs: _completed(argv, 0, b"sql"))
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", ok_fake)
        executor = MysqlBackupExecutor(binary="mysqldump", password_lookup=lambda slot: "pw")
        await executor.backup(_request(target))
        argv, kwargs = ok_fake.calls[0]
        assert "--host=localhost" in argv and "--port=3306" in argv
        assert kwargs["env"]["MYSQL_PWD"] == "pw"

    async def test_postgres_success_and_failure(self) -> None:
        """PostgreSQL：缺省端口回落 5432、`PGPASSWORD` 传口令、响应非零 / 超时失败。"""
        fake = _FakeRun(result=lambda argv, kwargs: _completed(argv, 0, b"SELECT 1;"))
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
        executor = PostgresBackupExecutor(binary="pg_dump", password_lookup=lambda slot: "pg-secret")
        target = BackupDbTarget(
            db_key="archive",
            kind="archive",
            engine="postgres",
            database="bms_archive",
            host="",
            port=None,
            username="postgres",
            credential_slot="archive",
        )
        artifact = await executor.backup(_request(target))
        assert list(artifact.entry_names) == ["databases/archive.sql"]
        argv, kwargs = fake.calls[0]
        assert argv[0] == "pg_dump"
        assert "--host=localhost" in argv and "--port=5432" in argv and "--username=postgres" in argv
        assert "--dbname=bms_archive" in argv
        assert kwargs["env"]["PGPASSWORD"] == "pg-secret"
        assert "pg-secret" not in " ".join(argv)
        failing = _FakeRun(result=lambda argv, kwargs: _completed(argv, 3))
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", failing)
        with pytest.raises(BackupDumpFailedError, match="PostgreSQL dump 失败（exit=3）"):
            await executor.backup(_request(target))
        assert "pg-secret" not in str(artifact.payload)

    async def test_dm8_parfile_credentials_and_cleanup(self) -> None:
        """DM8：口令写临时 PARFILE（argv 仅 PARFILE=），读取 `.dmp` 后清理临时目录。"""
        base = cast("Path", self.tmp_path)
        workdir = base / "dm-work"
        seen: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        def callback(
            argv: ConcurrentStableList[str], kwargs: ConcurrentStableDict[str, Any]
        ) -> subprocess.CompletedProcess[bytes]:
            assert argv[0] == "dexp"
            assert argv[1].startswith("PARFILE=")
            parfile = Path(argv[1].split("=", 1)[1])
            content = parfile.read_text(encoding="utf-8")
            seen["content"] = content
            directory = ""
            file_name = ""
            for line in content.splitlines():
                if line.startswith("DIRECTORY="):
                    directory = line.split("=", 1)[1]
                if line.startswith("FILE="):
                    file_name = line.split("=", 1)[1]
            assert directory and file_name
            seen["directory"] = directory
            (Path(directory) / file_name).write_bytes(b"DMPDATA")
            return _completed(argv, 0)

        fake = _FakeRun(result=callback)
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
        executor = Dm8BackupExecutor(
            binary="dexp", password_lookup=lambda slot: "dm-secret", workdir=str(workdir), dump_timeout_seconds=7
        )
        target = BackupDbTarget(
            db_key="tenant_platform_demo",
            kind="tenant",
            engine="dm8",
            database="BMS_PLATFORM_DEMO",
            host="dm.local",
            port=5236,
            username="SYSDBA",
            credential_slot="tenants",
        )
        artifact = await executor.backup(_request(target))
        assert list(artifact.entry_names) == ["databases/tenant_platform_demo.dmp"]
        argv, kwargs = fake.calls[0]
        assert "dm-secret" not in " ".join(argv)
        assert "dm-secret" in seen["content"]
        assert "USERID=SYSDBA/dm-secret@dm.local:5236" in seen["content"]
        assert kwargs["timeout"] == 7
        assert Path(seen["directory"]).exists() is False
        restore_dir = base / "dm-restore"
        extract_backup_archive(artifact.payload, str(restore_dir))
        assert (restore_dir / "databases" / "tenant_platform_demo.dmp").read_bytes() == b"DMPDATA"

    async def test_dm8_failure_branches_and_default_workdir(self) -> None:
        """DM8：退出码非 0 / 无产物 / 空产物失败；缺省 workdir 取系统临时目录。"""
        target = BackupDbTarget(
            db_key="archive",
            kind="archive",
            engine="dm8",
            database="BMS_ARCHIVE",
            host="h",
            username="u",
            credential_slot="archive",
        )
        executor = Dm8BackupExecutor(binary="dexp", password_lookup=lambda slot: "pw")
        for payload, match in ((None, "exit=4"), (b"", "exit=0")):

            def callback(
                argv: ConcurrentStableList[str],
                kwargs: ConcurrentStableDict[str, Any],
                data: bytes | None = payload,
            ) -> subprocess.CompletedProcess[bytes]:
                if data is not None:
                    parfile = Path(argv[1].split("=", 1)[1])
                    lines = parfile.read_text(encoding="utf-8").splitlines()
                    directory = next(line.split("=", 1)[1] for line in lines if line.startswith("DIRECTORY="))
                    file_name = next(line.split("=", 1)[1] for line in lines if line.startswith("FILE="))
                    (Path(directory) / file_name).write_bytes(data)
                    return _completed(argv, 0)
                return _completed(argv, 4)

            self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", _FakeRun(result=callback))
            with pytest.raises(BackupDumpFailedError, match=match):
                await executor.backup(_request(target))

    async def test_dump_common_targets_and_restore_unsupported(self) -> None:
        """dump 执行器：minio 打包对象、空范围 / 非法目标 / 引擎不匹配拒绝、恢复明确不支持。"""
        fake = _FakeRun()
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
        provider = MysqlBackupExecutor(binary="mysqldump", password_lookup=lambda slot: "")
        minio_artifact = await provider.backup(
            BackupRequest(
                task_id=1,
                log_id=2,
                target=BACKUP_SCOPE_MINIO,
                trigger_source="schedule",
                engine="mysql",
                object_entries=[BackupObjectEntry(key="a/b.txt", data=b"B")],
            )
        )
        assert list(minio_artifact.entry_names) == ["objects/a/b.txt"]
        assert read_backup_manifest(minio_artifact.payload).get("kind") == "minio"
        for request in (
            BackupRequest(task_id=1, log_id=2, target="bad", trigger_source="manual", engine="mysql"),
            BackupRequest(task_id=1, log_id=2, target=BACKUP_SCOPE_DB, trigger_source="manual", engine="mysql"),
            BackupRequest(
                task_id=1,
                log_id=2,
                target=BACKUP_SCOPE_DB,
                trigger_source="manual",
                engine="mysql",
                db_targets=[
                    BackupDbTarget(db_key="archive", kind="archive", engine="postgres", database="bms_archive")
                ],
            ),
        ):
            with pytest.raises(BackupInvalidTargetError):
                await provider.backup(request)
        assert fake.calls == []
        with pytest.raises(BackupRestoreUnsupportedError, match="不实现生产恢复操作"):
            await provider.restore(RestoreRequest(payload=b"x", target_dir="t"))

    async def test_password_from_settings_and_options_defaults(self) -> None:
        """口令回落 `Settings.database.*.password`；构造超时 0 回落缺省；目标为空口令不注入。"""
        fake_settings = SimpleNamespace(
            database=SimpleNamespace(
                platform=SimpleNamespace(password="sl-pw"),
                tenants=SimpleNamespace(password=""),
                archive=SimpleNamespace(password=""),
            )
        )
        fake = _FakeRun(result=lambda argv, kwargs: _completed(argv, 0, b"sql"))
        self.monkeypatch.setattr("bms_core.backup.dump.subprocess.run", fake)
        executor = MysqlBackupExecutor(
            binary="mysqldump", settings=cast("Settings", fake_settings), dump_timeout_seconds=0
        )
        target = BackupDbTarget(
            db_key="platform_platform",
            kind="platform",
            engine="mysql",
            database="bms_platform",
            credential_slot="platform",
        )
        await executor.backup(_request(target))
        assert fake.calls[0][1]["env"]["MYSQL_PWD"] == "sl-pw"
        assert fake.calls[0][1]["timeout"] == DEFAULT_DUMP_TIMEOUT_SECONDS
        assert executor._password_for("") == ""
        assert executor._password_for("archive") == ""
