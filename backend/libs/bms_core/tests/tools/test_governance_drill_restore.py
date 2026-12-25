"""恢复演练治理脚本用例（`scripts/tools/governance/drill_restore.py`）。

覆盖：参数与引用解析、默认临时目标根与在用路径安全护栏、对象 / 记录 / 环境探针三态映射与降级、
归档清单校验与引擎分派（local 真实恢复 / 三库如实不可用）、LocalBackupExecutor 临时目标恢复与
SQLite 完整性及表数量行数校验、对象产物成员校验、异常与清理失败遗留项、RTO / RPO 只报告对照、
`--record` 经 05_03 登记接口（凭据优先级 / 幂等键 / 成功与失败分支 / 未开启与演练失败不请求）、
脱敏、文本 / JSON 输出及退出码。全部使用本地临时目录、标准库 SQLite 与假数据源 / mock 探针和 HTTP。
"""

import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from email.message import Message
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.backup.packaging import BackupEntry, build_backup_artifact, extract_backup_archive
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3656)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_GOVERNANCE_DIR = _REPO_ROOT / "scripts" / "tools" / "governance"

_NOW = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)


def _load(name: str, filename: str) -> ModuleType:
    """按文件路径加载脚本模块（`scripts/` 不是包）。"""
    spec = importlib.util.spec_from_file_location(name, _GOVERNANCE_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本模块：{filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


drill = _load("governance_drill_restore", "drill_restore.py")


class _FakeResponse:
    """`urlopen` 响应替身（上下文管理器 + `read`）。"""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        """返回固定响应体。"""
        return self._data

    def __enter__(self) -> _FakeResponse:
        """进入上下文并返回自身。"""
        return self

    def __exit__(self, *args: Any) -> None:
        """退出上下文。"""
        return None


class _FakeUrlopen:
    """可配置的 `urllib.request.urlopen` 替身（正常响应或抛出异常）。"""

    def __init__(self) -> None:
        self.response: Any = None
        self.error: BaseException | None = None

    def __call__(self, request: Any, timeout: int = 0) -> Any:
        """按配置返回响应或抛出异常。"""
        if self.error is not None:
            raise self.error
        return self.response


def _http_error(code: int, body: bytes | None) -> urllib.error.HTTPError:
    """构造带响应体的 HTTPError（hdrs 用空 Message，避免 None 类型问题）。"""
    headers: Any = Message()
    fp = io.BytesIO(body) if body is not None else None
    return urllib.error.HTTPError("http://api.example.test/x", code, "error", headers, fp)


def _setup_provider(paths: ConcurrentStableList[Path]) -> Any:
    """固定返回路径清单的环境探针假实现。"""

    def provider(options: Any) -> ConcurrentStableList[Path]:
        return paths

    return provider


def _env_builder(root: Path) -> ConcurrentStableDict[str, str]:
    """固定返回子进程环境的假实现。"""
    return ConcurrentStableDict({"PYTHONPATH": str(root)})


def _dispatch_returns(code: int) -> Any:
    """固定返回原始探针入口退出码的假实现。"""

    def runner(source: str, ref: str, output: str) -> int:
        return code

    return runner


def _const_probe(outcome: Any, payload: bytes | None = None) -> Any:
    """固定返回探针结果（可附带写出产物字节）的假实现。"""

    def runner(options: Any, source: str, ref: str, output_path: Path) -> Any:
        if payload is not None:
            output_path.write_bytes(payload)
        return outcome

    return runner


def _record_poster(result: Any) -> Any:
    """固定返回登记接口结果的假实现。"""

    def poster(*args: Any, **kwargs: Any) -> Any:
        return result

    return poster


def _manifest_support(manifest: Any) -> Any:
    """以固定清单返回值的归档能力集合。"""

    def read_manifest(payload: bytes) -> Any:
        return manifest

    return _fake_support(read_manifest)


def _manifest_support_raising(exc: BaseException) -> Any:
    """读取清单即抛指定异常的归档能力集合。"""

    def read_manifest(payload: bytes) -> Any:
        raise exc

    return _fake_support(read_manifest)


def _loading_provider(support: Any) -> Any:
    """固定返回归档能力集合的加载器替身。"""

    def loader() -> Any:
        return support

    return loader


def _empty_manifest_read(payload_bytes: bytes) -> Any:
    """返回空清单映射的假实现。"""
    return ConcurrentStableDict[str, object]()


def _restore_raising(exc: BaseException) -> Any:
    """恢复时抛出指定异常的假实现。"""

    def restore(payload_bytes: bytes, target_dir: str, kind: str) -> Any:
        raise exc

    return restore


def _restore_returning(entries: Any) -> Any:
    """返回固定成员清单的恢复假实现。"""

    def restore(payload_bytes: bytes, target_dir: str, kind: str) -> Any:
        return SimpleNamespace(restored_entries=entries)

    return restore


def _raise_permission(path: Any, *args: Any, **kwargs: Any) -> Any:
    """清理时抛出 PermissionError 的替身。"""
    raise PermissionError("locked")


class _FakeDumpFailed(Exception):
    """测试用：归档损坏 / 校验失败。"""


class _FakeConflict(Exception):
    """测试用：目标冲突。"""


class _FakeInvalid(Exception):
    """测试用：目标非法。"""


class _FakeUnsupported(Exception):
    """测试用：提供者不支持。"""


def _options(root: Path, **overrides: Any) -> Any:
    """构造测试用 Options（默认引用空、后端解释器固定假值，避开真实环境）。"""
    values: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
        {
            "root": root,
            "as_json": False,
            "archive": "",
            "object_key": "",
            "log_id": None,
            "temp_root": "",
            "env_file": root / "deploy" / ".env",
            "api_base_url": "",
            "access_token": "",
            "record": False,
            "backend_python": "fake-python",
        }
    )
    for key, value in overrides.items():
        values.set(key, value)
    return drill.Options(**values)


def _main_args(root: Path, temp_root: Path, *extra: str) -> ConcurrentStableList[str]:
    """构造主入口参数（固定表白解释器，保住测试不连真实后端）。"""
    args: ConcurrentStableList[str] = ConcurrentStableList(
        [
            "--root",
            str(root),
            "--temp-root",
            str(temp_root),
            "--backend-python",
            "fake-python",
        ]
    )
    for item in extra:
        args.add(item)
    return args


def _capture_main(capsys: Any, argv: ConcurrentStableList[str]) -> tuple[int, str]:
    """执行主入口并返回 (退出码, 标准输出)。"""
    code = drill.main(argv)
    captured = capsys.readouterr()
    return code, str(captured.out)


def _make_sqlite_bytes(path: Path, *, tables: int = 1, rows: int = 2) -> bytes:
    """生成样例 SQLite 数据库文件字节（可控制表数 / 每表行数）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(str(path))
    try:
        for index in range(tables):
            name = f"t_demo_{index}"
            connection.execute(f"CREATE TABLE {name} (id INTEGER PRIMARY KEY, value TEXT)")
            for row in range(rows):
                connection.execute(f"INSERT INTO {name} (value) VALUES (?)", (f"v{row}",))
        connection.commit()
    finally:
        connection.close()
    return path.read_bytes()


def _artifact_bytes(
    workdir: Path,
    *,
    kind: str = "db",
    engine: str = "local",
    entries: ConcurrentStableList[BackupEntry] | None = None,
    created_at: str = "2026-12-25T00:00:00Z",
) -> bytes:
    """构造样例备份产物（与 05_02 归档格式一致）。"""
    manifest: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "kind": kind,
            "target": kind,
            "engine": engine,
            "task_id": 1,
            "log_id": 2,
            "created_at": created_at,
        }
    )
    items: ConcurrentStableList[BackupEntry] = entries if entries is not None else ConcurrentStableList()
    return build_backup_artifact(items, manifest=manifest).payload


def _db_artifact_bytes(
    workdir: Path,
    *,
    name: str = "src.sqlite",
    tables: int = 1,
    rows: int = 2,
    engine: str = "local",
    created_at: str = "2026-12-25T00:00:00Z",
) -> bytes:
    """构造含样例 SQLite 库的备份产物字节。"""
    data = _make_sqlite_bytes(workdir / "source-db" / name, tables=tables, rows=rows)
    entries: ConcurrentStableList[BackupEntry] = ConcurrentStableList(
        [BackupEntry(name=f"databases/{name}", data=data)]
    )
    return _artifact_bytes(
        workdir,
        kind="db",
        engine=engine,
        entries=entries,
        created_at=created_at,
    )


def _object_artifact_bytes(
    workdir: Path,
    *,
    keys: ConcurrentStableList[str] | None = None,
    created_at: str = "2026-12-25T00:00:00Z",
) -> bytes:
    """构造对象类（minio）备份产物字节。"""
    entries: ConcurrentStableList[BackupEntry] = ConcurrentStableList()
    if keys is not None:
        for key in keys:
            entries.add(BackupEntry(name=f"objects/{key}", data=f"data-{key}".encode()))
    return _artifact_bytes(
        workdir,
        kind="minio",
        engine="local",
        entries=entries,
        created_at=created_at,
    )


def _write_file(path: Path, data: bytes) -> Path:
    """写样例文件（创建父目录）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _fake_process(result: Any) -> Any:
    """构造固定结果的子进程假实现（匹配 `run_process` 签名）。"""

    def runner(
        cmd: ConcurrentStableList[str],
        *,
        cwd: Path,
        timeout: int,
        env: ConcurrentStableDict[str, str] | None = None,
    ) -> Any:
        return result

    return runner


def _fake_capture_process(results: ConcurrentStableList[Any], captured: ConcurrentStableList[Any]) -> Any:
    """按顺序返回结果并记录命令的子进程假实现。"""

    def runner(
        cmd: ConcurrentStableList[str],
        *,
        cwd: Path,
        timeout: int,
        env: ConcurrentStableDict[str, str] | None = None,
    ) -> Any:
        captured.add(cmd)
        index = min(len(captured) - 1, len(results) - 1)
        return results[index]

    return runner


def _fake_support(read_manifest: Any, local_restore: Any = None) -> Any:
    """构造可注入的归档能力集合。"""

    def default_restore(payload: bytes, target_dir: str, kind: str) -> object:
        raise RuntimeError("not used")

    return drill.ArchiveSupport(
        read_manifest=read_manifest,
        local_restore=local_restore if local_restore is not None else default_restore,
        dump_failed=_FakeDumpFailed,
        conflict=_FakeConflict,
        invalid_target=_FakeInvalid,
        unsupported=_FakeUnsupported,
    )


def _manifest_dict(*, kind: Any = "db", engine: Any = "local", entries: Any = None) -> Any:
    """构造清单映射（用于 monkeypatch read_manifest）。"""
    items: Any = entries if entries is not None else ConcurrentStableList(["databases/a.sqlite"])
    return ConcurrentStableDict(
        {
            "kind": kind,
            "engine": engine,
            "entries": items,
            "created_at": "2026-12-25T00:00:00Z",
        }
    )


class TestConfigAndArgs(UnitCase):
    """参数解析、环境读取、解释器 / 临时根 / 归档路径与 CLI 参数校验。"""

    def test_parse_env_file_and_effective_env(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text(
            "# 注释\n\nBMS_DRILL_API_BASE_URL=\"http://api.example.test\"\nBMS_DRILL_ACCESS_TOKEN='file-token'\n",
            encoding="utf-8",
        )
        values = drill.parse_env_file(env_file)
        assert values.get("BMS_DRILL_API_BASE_URL") == "http://api.example.test"
        assert values.get("BMS_DRILL_ACCESS_TOKEN") == "file-token"
        assert drill.parse_env_file(root / "missing.env").get("X") is None

        self.monkeypatch.setenv("BMS_DRILL_ACCESS_TOKEN", "env-token")
        effective = drill.effective_env(env_file)
        assert effective.get("BMS_DRILL_ACCESS_TOKEN") == "env-token"
        assert effective.get("BMS_DRILL_API_BASE_URL") == "http://api.example.test"

    def test_parse_env_file_ignores_bad_lines(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text("=empty\nBADLINE\nA=b=c\n", encoding="utf-8")
        values = drill.parse_env_file(env_file)
        assert values.get("") is None
        assert values.get("BADLINE") is None
        assert values.get("A") == "b=c"

    def test_resolve_backend_python(self) -> None:
        self.monkeypatch.delenv("BMS_BACKEND_PYTHON", raising=False)
        root = cast("Path", self.tmp_path)
        assert drill.resolve_backend_python(root, "explicit-python") == "explicit-python"
        assert drill.resolve_backend_python(root, "") == sys.executable
        self.monkeypatch.setenv("BMS_BACKEND_PYTHON", "env-python")
        assert drill.resolve_backend_python(root, "") == "env-python"
        self.monkeypatch.delenv("BMS_BACKEND_PYTHON", raising=False)
        scripts_candidate = root / "backend" / ".venv" / "Scripts" / "python.exe"
        scripts_candidate.parent.mkdir(parents=True, exist_ok=True)
        scripts_candidate.write_text("", encoding="utf-8")
        assert drill.resolve_backend_python(root, "") == str(scripts_candidate)

    def test_resolve_default_temp_root_workspace_and_fallback(self) -> None:
        base = cast("Path", self.tmp_path)
        workspace = base / "ws"
        (workspace / "scripts").mkdir(parents=True, exist_ok=True)
        (workspace / "AGENTS.md").write_text("rule", encoding="utf-8")
        repo = workspace / "bms"
        repo.mkdir(parents=True)
        expected_ws = os.path.normcase(os.path.abspath(str(workspace / "tmp" / "drill_restore")))
        assert os.path.normcase(str(drill.resolve_default_temp_root(repo))) == expected_ws

        solo = base / "solo"
        solo.mkdir()
        expected_system = os.path.normcase(os.path.abspath(str(Path(tempfile.gettempdir()) / "bms-drill-restore")))
        assert os.path.normcase(str(drill.resolve_default_temp_root(solo))) == expected_system

    def test_resolve_temp_root_and_archive_path(self) -> None:
        root = cast("Path", self.tmp_path)
        explicit = drill.resolve_temp_root(root, "relative/tmp")
        assert os.path.normcase(str(explicit)) == os.path.normcase(os.path.abspath(str(root / "relative" / "tmp")))
        absolute = drill.resolve_temp_root(root, str(root / "abs-tmp"))
        assert os.path.normcase(str(absolute)) == os.path.normcase(os.path.abspath(str(root / "abs-tmp")))
        default = drill.resolve_temp_root(root, "")
        assert os.path.normcase(str(default)) == os.path.normcase(str(drill.resolve_default_temp_root(root)))

        archive = drill.resolve_archive_path(root, "backup.tar.gz")
        assert os.path.normcase(str(archive)) == os.path.normcase(os.path.abspath(str(root / "backup.tar.gz")))
        absolute_archive = drill.resolve_archive_path(root, str(root / "x.tar.gz"))
        assert os.path.normcase(str(absolute_archive)) == os.path.normcase(os.path.abspath(str(root / "x.tar.gz")))

    def test_new_run_id_format(self) -> None:
        run_id = drill.new_run_id(_NOW)
        assert re.match(r"^20261225T120000Z-[0-9a-f]{8}$", run_id) is not None

    def test_json_and_marker_helpers(self) -> None:
        parsed = drill._parse_json_object('{"a": 1}')
        assert parsed is not None
        assert parsed.get("a") == 1
        assert drill._parse_json_object("not-json") is None
        assert drill._parse_json_object("[1]") is None

        text = "header\nGOVERNANCE_ENV_UNAVAILABLE:OperationalError\ntail"
        assert drill._marker_value(text, drill.ENV_UNAVAILABLE_MARKER) == "OperationalError"
        assert drill._marker_name(text, drill.ENV_UNAVAILABLE_MARKER) == "OperationalError"
        assert drill._marker_name("GOVERNANCE_ENV_UNAVAILABLE:bad name!", drill.ENV_UNAVAILABLE_MARKER) is None
        assert drill._marker_missing_code("GOVERNANCE_ARTIFACT_MISSING:log_not_found") == "log_not_found"
        assert drill._marker_missing_code("GOVERNANCE_ARTIFACT_MISSING:Bad-Code") is None
        assert drill._marker_value("no marker", drill.ENV_UNAVAILABLE_MARKER) is None

        assert drill._safe_exception_name(ValueError("x")) == "ValueError"
        assert drill._format_utc_value(None) is None
        assert drill._format_utc_value(datetime(2026, 12, 25, 12, 0, 0)) == "2026-12-25T12:00:00Z"
        assert drill._format_utc_value("2026-12-25T12:00:00Z") == "2026-12-25T12:00:00Z"
        assert drill._format_utc_value("bad") is None

    @pytest.mark.dialect_literal("只验证 SQLite 连接串路径提取，不建库不建连")
    def test_sqlite_candidate_paths(self) -> None:
        base = Path("/tmp/base")
        sqlite_dir = Path("/tmp/base/data")
        relative = drill._sqlite_candidate_paths(
            "sqlite+aiosqlite:///./bms_platform.db", base_dir=base, sqlite_dir=sqlite_dir
        )
        assert any(str(item).endswith("bms_platform.db") for item in relative)
        absolute = drill._sqlite_candidate_paths(
            "sqlite+aiosqlite:////var/data/bms.db?x=1", base_dir=base, sqlite_dir=None
        )
        assert any(str(item).endswith("bms.db") for item in absolute)
        templated = drill._sqlite_candidate_paths(
            "sqlite+aiosqlite:///./bms_{service}.db", base_dir=base, sqlite_dir=None
        )
        assert len(templated) == 1
        memory = drill._sqlite_candidate_paths("sqlite+aiosqlite:///:memory:", base_dir=base, sqlite_dir=None)
        assert len(memory) == 0
        not_sqlite = drill._sqlite_candidate_paths("postgresql://h/db", base_dir=base, sqlite_dir=None)
        assert len(not_sqlite) == 0
        other = drill._sqlite_candidate_paths("sqlite+aiosqlite:///./{tenant}", base_dir=base, sqlite_dir=sqlite_dir)
        assert len(other) >= 2

    def test_cli_argument_validation(self) -> None:
        root = cast("Path", self.tmp_path)
        code, out = _capture_main(self.capsys, ConcurrentStableList(["--root", str(root / "missing")]))
        assert code == 2
        assert "根目录不存在" in out

        code, out = _capture_main(self.capsys, ConcurrentStableList(["--root", str(root)]))
        assert code == 2
        assert "必须指定" in out

        code, out = _capture_main(
            self.capsys,
            ConcurrentStableList(["--root", str(root), "--archive", "a.tar.gz", "--record"]),
        )
        assert code == 2
        assert "开启 --record 须同时提供 --log-id" in out

        with pytest.raises(SystemExit) as exc_info:
            drill.main(ConcurrentStableList(["--root", str(root), "--archive", "a", "--object-key", "k"]))
        assert exc_info.value.code == 2

        with pytest.raises(SystemExit) as bad_log:
            drill.main(ConcurrentStableList(["--root", str(root), "--log-id", "0"]))
        assert bad_log.value.code == 2

        with pytest.raises(SystemExit) as not_int:
            drill.main(ConcurrentStableList(["--root", str(root), "--log-id", "abc"]))
        assert not_int.value.code == 2

        with pytest.raises(SystemExit) as unknown:
            drill.main(ConcurrentStableList(["--root", str(root), "--unknown-flag"]))
        assert unknown.value.code == 2


class TestSafetyGuard(UnitCase):
    """安全护栏：在用路径重叠 / 临时根越界 / 已存在目标拒绝，且不提供覆盖开关。"""

    def test_paths_overlap(self) -> None:
        base = Path(os.path.abspath(str(cast("Path", self.tmp_path))))
        parent = base / "a"
        child = parent / "b"
        sibling = base / "c"
        assert drill.paths_overlap(parent, parent) is True
        assert drill.paths_overlap(parent, child) is True
        assert drill.paths_overlap(child, parent) is True
        assert drill.paths_overlap(parent, sibling) is False

    def test_static_in_use_paths(self) -> None:
        root = cast("Path", self.tmp_path)
        paths = drill.static_in_use_paths(root)
        normalized = {os.path.normcase(str(item)) for item in paths}
        for relative in (".", "backend", "deploy", "frontend", "bms文档", "database", ".git", "scripts", "ops", "test"):
            assert os.path.normcase(os.path.abspath(str(root / relative))) in normalized

    def test_guard_reject_reason_branches(self) -> None:
        base = Path(os.path.abspath(str(cast("Path", self.tmp_path))))
        temp_root = base / "temp"
        run_dir = temp_root / "run-1"
        target_dir = run_dir / "restore"
        other = base / "repo"
        in_use: ConcurrentStableList[Path] = ConcurrentStableList([other])

        assert (
            drill.guard_reject_reason(run_dir=run_dir, target_dir=target_dir, temp_root=temp_root, in_use_paths=in_use)
            is None
        )
        overlap_root: ConcurrentStableList[Path] = ConcurrentStableList([temp_root / "child"])
        assert (
            drill.guard_reject_reason(
                run_dir=run_dir, target_dir=target_dir, temp_root=temp_root, in_use_paths=overlap_root
            )
            == "临时根目录与在用路径重叠"
        )
        assert (
            drill.guard_reject_reason(
                run_dir=base / "outer",
                target_dir=target_dir,
                temp_root=temp_root,
                in_use_paths=in_use,
            )
            == "运行目录不在指定临时根目录内"
        )
        assert (
            drill.guard_reject_reason(
                run_dir=run_dir,
                target_dir=temp_root / "elsewhere",
                temp_root=temp_root,
                in_use_paths=in_use,
            )
            == "恢复目标不在本次运行目录内"
        )
        assert (
            drill.guard_reject_reason(run_dir=run_dir, target_dir=run_dir, temp_root=temp_root, in_use_paths=in_use)
            == "恢复目标不在本次运行目录内"
        )
        run_dir.mkdir(parents=True)
        try:
            assert (
                drill.guard_reject_reason(
                    run_dir=run_dir, target_dir=target_dir, temp_root=temp_root, in_use_paths=in_use
                )
                == "临时目标已存在"
            )
        finally:
            run_dir.rmdir()

        other_target: ConcurrentStableList[Path] = ConcurrentStableList([temp_root / "run-1" / "restore" / "nested"])
        assert (
            drill.guard_reject_reason(
                run_dir=run_dir, target_dir=target_dir, temp_root=temp_root, in_use_paths=other_target
            )
            == "临时根目录与在用路径重叠"
        )

    def test_main_rejects_temp_root_overlapping_repo(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        for temp_root in (root, root / "backend", root / "database"):
            code, out = _capture_main(
                self.capsys,
                _main_args(root, temp_root, "--archive", "missing.tar.gz"),
            )
            assert code == 2
            assert "安全护栏拒绝" in out
            assert "重叠" in out

    def test_main_rejects_dynamic_in_use_overlap(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        dynamic_path = temp_root / "inside"
        self.monkeypatch.setattr(
            drill,
            "probe_in_use_paths",
            _setup_provider(ConcurrentStableList([dynamic_path])),
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "missing.tar.gz"))
        assert code == 2
        assert "安全护栏拒绝" in out
        assert not (temp_root / "inside").exists()

    def test_no_overwrite_switch_in_parser(self) -> None:
        parser = drill.build_parser()
        options = {action.dest for action in parser._actions}  # type: ignore[attr-defined]
        assert "allow_overwrite" not in options
        assert "force" not in options


class TestSourceAndProbes(UnitCase):
    """产物来源解析、隐藏探针三态映射与降级、环境探针输出。"""

    def test_resolve_source_archive_missing_ok_and_unreadable(self) -> None:
        root = cast("Path", self.tmp_path)
        run_dir = root / "run"
        run_dir.mkdir()
        missing_opt = _options(root, archive="missing.tar.gz")
        missing = drill._resolve_source(missing_opt, run_dir, drill.SOURCE_ARCHIVE, "missing.tar.gz")
        assert missing.status == "fail"
        assert "不存在" in missing.reason

        _write_file(root / "backup.tar.gz", b"payload-bytes")
        ok_opt = _options(root, archive="backup.tar.gz")
        ok = drill._resolve_source(ok_opt, run_dir, drill.SOURCE_ARCHIVE, "backup.tar.gz")
        assert ok.status == "pass"
        assert ok.payload == b"payload-bytes"
        assert ok.size == 13
        assert "13 字节" in ok.evidence

        def raise_read(self_path: Any, *args: Any, **kwargs: Any) -> bytes:
            raise OSError("denied")

        self.monkeypatch.setattr(Path, "read_bytes", raise_read)
        unreadable = drill._resolve_source(ok_opt, run_dir, drill.SOURCE_ARCHIVE, "backup.tar.gz")
        assert unreadable.status == "fail"
        assert "不可读" in unreadable.reason

    def test_probe_command_maps_exit_codes_and_payloads(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()
        output_path = root / "out.bin"
        options = _options(root)
        output_path.write_bytes(b"abc")

        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_process(drill.ProcessResult(0, json.dumps({"kind": "object", "size": 3, "log": None}), "")),
        )
        ok = drill.run_artifact_probe_command(options, "object", "k", output_path)
        assert ok.status == "pass"
        assert ok.detail == "对象存储产物读取成功"
        assert ok.log_meta is None

        log_payload = json.dumps(
            {
                "kind": "log",
                "size": 3,
                "log": {"id": 7, "status": "success", "finished_at": "2026-12-25T11:00:00Z"},
            }
        )
        self.monkeypatch.setattr(drill, "run_process", _fake_process(drill.ProcessResult(0, log_payload, "")))
        ok_log = drill.run_artifact_probe_command(options, "log", "7", output_path)
        assert ok_log.status == "pass"
        assert ok_log.log_meta is not None
        assert ok_log.log_meta.get("id") == 7

        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_process(drill.ProcessResult(4, "GOVERNANCE_ARTIFACT_MISSING:log_not_found\n", "")),
        )
        missing = drill.run_artifact_probe_command(options, "log", "7", output_path)
        assert missing.status == "fail"
        assert missing.detail == "执行记录不存在或已软删"

        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_process(drill.ProcessResult(4, "GOVERNANCE_ARTIFACT_MISSING:unknown_code\n", "")),
        )
        unknown = drill.run_artifact_probe_command(options, "log", "7", output_path)
        assert unknown.status == "fail"
        assert unknown.detail == "产物或执行记录不存在"

        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_process(drill.ProcessResult(3, "GOVERNANCE_ENV_UNAVAILABLE:OperationalError\n", "")),
        )
        unavailable = drill.run_artifact_probe_command(options, "object", "k", output_path)
        assert unavailable.status == "unavailable"
        assert "OperationalError" in unavailable.detail

        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_process(drill.ProcessResult(3, "GOVERNANCE_ENV_UNAVAILABLE:bad name\n", "")),
        )
        no_name = drill.run_artifact_probe_command(options, "object", "k", output_path)
        assert no_name.status == "unavailable"
        assert "（" not in no_name.detail

        self.monkeypatch.setattr(drill, "run_process", _fake_process(None))
        timeout = drill.run_artifact_probe_command(options, "object", "k", output_path)
        assert timeout.status == "unavailable"
        assert "无法启动或超时" in timeout.detail

        self.monkeypatch.setattr(drill, "run_process", _fake_process(drill.ProcessResult(1, "", "")))
        other = drill.run_artifact_probe_command(options, "object", "k", output_path)
        assert other.status == "unavailable"
        assert "退出码 1" in other.detail

        bad_payloads = (
            "not-json",
            "[1, 2]",
            json.dumps({"kind": "object", "size": "x"}),
            json.dumps({"kind": "object", "size": True}),
            json.dumps({"kind": "object", "size": -1}),
            json.dumps({"kind": "object", "size": 3, "log": [1]}),
        )
        for payload in bad_payloads:
            self.monkeypatch.setattr(drill, "run_process", _fake_process(drill.ProcessResult(0, payload, "")))
            bad = drill.run_artifact_probe_command(options, "object", "k", output_path)
            assert bad.status == "unavailable"
            assert "输出非法" in bad.detail

    def test_probe_command_without_backend_dir(self) -> None:
        root = cast("Path", self.tmp_path)
        outcome = drill.run_artifact_probe_command(_options(root), "object", "k", root / "out.bin")
        assert outcome.status == "unavailable"
        assert "后端目录缺失" in outcome.detail

    def test_probe_in_use_paths_parsing(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()
        options = _options(root)

        self.monkeypatch.setattr(drill, "run_process", _fake_process(None))
        assert len(drill.probe_in_use_paths(options)) == 0

        self.monkeypatch.setattr(drill, "run_process", _fake_process(drill.ProcessResult(3, "", "")))
        assert len(drill.probe_in_use_paths(options)) == 0

        self.monkeypatch.setattr(drill, "run_process", _fake_process(drill.ProcessResult(0, "not-json", "")))
        assert len(drill.probe_in_use_paths(options)) == 0

        self.monkeypatch.setattr(
            drill, "run_process", _fake_process(drill.ProcessResult(0, json.dumps({"paths": "nope"}), ""))
        )
        assert len(drill.probe_in_use_paths(options)) == 0

        paths_json = json.dumps({"paths": ["  ", str(root / "database" / "bms"), 42]})
        captured: ConcurrentStableList[Any] = ConcurrentStableList()
        self.monkeypatch.setattr(drill, "_build_backend_env", _env_builder)
        self.monkeypatch.setattr(
            drill,
            "run_process",
            _fake_capture_process(ConcurrentStableList([drill.ProcessResult(0, paths_json, "")]), captured),
        )
        resolved = drill.probe_in_use_paths(options)
        assert len(resolved) == 1
        assert str(resolved[0]).endswith("bms")
        assert drill.INUSE_PROBE_FLAG in captured[0]

    def test_probe_in_use_paths_without_backend_dir(self) -> None:
        root = cast("Path", self.tmp_path)
        assert len(drill.probe_in_use_paths(_options(root))) == 0

    def test_run_artifact_probe_internal_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        out_path = root / "probe.out"
        assert drill.run_artifact_probe("bad", "x", str(out_path)) == 2
        assert drill.run_artifact_probe("log", "abc", str(out_path)) == 2
        assert drill.run_artifact_probe("log", "0", str(out_path)) == 2
        assert drill.run_artifact_probe("object", "", str(out_path)) == 2
        self.capsys.readouterr()

        async def fake_fetch(source: str, ref: str) -> tuple[bytes, ConcurrentStableDict[str, object] | None]:
            return b"abc", ConcurrentStableDict({"id": 9, "status": "success"})

        self.monkeypatch.setattr(drill, "_probe_fetch_async", fake_fetch)
        assert drill.run_artifact_probe("object", "key", str(out_path)) == 0
        assert out_path.read_bytes() == b"abc"
        payload = json.loads(self.capsys.readouterr().out)
        assert payload["size"] == 3
        assert payload["kind"] == "object"

        assert drill.run_artifact_probe("log", "9", str(out_path)) == 0
        log_payload = json.loads(self.capsys.readouterr().out)
        assert log_payload["log"]["id"] == 9

        async def missing_fetch(source: str, ref: str) -> tuple[bytes, Any]:
            raise drill._ArtifactMissing("log_not_found")

        self.monkeypatch.setattr(drill, "_probe_fetch_async", missing_fetch)
        assert drill.run_artifact_probe("log", "9", str(out_path)) == 4
        assert drill.ARTIFACT_MISSING_MARKER + "log_not_found" in self.capsys.readouterr().out

        async def broken_fetch(source: str, ref: str) -> tuple[bytes, Any]:
            raise ZeroDivisionError("x")

        self.monkeypatch.setattr(drill, "_probe_fetch_async", broken_fetch)
        assert drill.run_artifact_probe("object", "key", str(out_path)) == 3
        assert drill.ENV_UNAVAILABLE_MARKER + "ZeroDivisionError" in self.capsys.readouterr().out

    def test_internal_probe_dispatch_from_main(self) -> None:
        self.monkeypatch.setattr(drill, "run_inuse_probe", lambda: 7)
        assert drill.main(ConcurrentStableList([drill.INUSE_PROBE_FLAG])) == 7
        self.monkeypatch.setattr(drill, "run_artifact_probe", _dispatch_returns(9))
        assert (
            drill.main(
                ConcurrentStableList(
                    [
                        drill.PROBE_FLAG,
                        drill.PROBE_SOURCE_FLAG,
                        "object",
                        drill.PROBE_REF_FLAG,
                        "k",
                        drill.PROBE_OUTPUT_FLAG,
                        "o",
                    ]
                )
            )
            == 9
        )

    def test_run_inuse_probe_success_and_failure(self) -> None:
        root = cast("Path", self.tmp_path)
        paths: ConcurrentStableList[Path] = ConcurrentStableList([root / "database"])
        self.monkeypatch.setattr(drill, "collect_configured_in_use_paths", lambda: paths)
        assert drill.run_inuse_probe() == 0
        payload = json.loads(self.capsys.readouterr().out)
        assert payload["paths"] == [str(root / "database")]

        def raise_config() -> Any:
            raise ValueError("bad config")

        self.monkeypatch.setattr(drill, "collect_configured_in_use_paths", raise_config)
        assert drill.run_inuse_probe() == 3
        assert drill.ENV_UNAVAILABLE_MARKER + "ValueError" in self.capsys.readouterr().out

    def test_main_object_and_log_source_probe_paths(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        archive_bytes = _db_artifact_bytes(root, name="p.sqlite")

        captured_refs: ConcurrentStableList[Any] = ConcurrentStableList()

        def fake_probe(options: Any, source: str, ref: str, output_path: Path) -> Any:
            captured_refs.add((source, ref))
            output_path.write_bytes(archive_bytes)
            meta: Any = None
            if source == "log":
                meta = drill.ConcurrentStableFrozenDict(
                    {
                        "id": 42,
                        "task_id": 1,
                        "status": "success",
                        "file_key": "bms:global:backups:1/42.tar.gz",
                        "finished_at": "2026-12-25T11:00:00Z",
                    }
                )
            return drill.ProbeOutcome(drill.STATUS_PASS, "ok", meta)

        self.monkeypatch.setattr(drill, "run_artifact_probe_command", fake_probe)
        self.monkeypatch.setattr(drill, "utc_now", lambda: _NOW)

        code, out = _capture_main(
            self.capsys, _main_args(root, temp_root, "--object-key", "bms:global:backups:1/42.tar.gz")
        )
        assert code == 0
        assert "对象存储产物读取成功" in out
        assert captured_refs[0] == ("object", "bms:global:backups:1/42.tar.gz")

        code, out = _capture_main(
            self.capsys,
            _main_args(root, temp_root, "--log-id", "42", "--json"),
        )
        payload = json.loads(out)
        assert code == 0
        assert payload["artifact"]["ref_type"] == "log_id"
        assert payload["artifact"]["log"]["status"] == "success"
        assert payload["artifact"]["log"]["finished_at"] == "2026-12-25T11:00:00Z"
        assert payload["metrics"]["rpo_reference_seconds"] == 3600
        assert payload["metrics"]["rpo_scope"] == "reference_only"
        assert captured_refs[1] == ("log", "42")

    def test_main_probe_failures_and_cleanup(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"

        self.monkeypatch.setattr(
            drill,
            "run_artifact_probe_command",
            _const_probe(drill.ProbeOutcome(drill.STATUS_FAIL, "对象存储产物不存在")),
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--object-key", "k"))
        assert code == 1
        assert "异常 产物来源解析" in out
        assert "对象存储产物不存在" in out
        assert "临时目标清理：本次运行临时目录已清理" in out
        assert temp_root.is_dir()
        assert len(list(temp_root.iterdir())) == 0

        self.monkeypatch.setattr(
            drill,
            "run_artifact_probe_command",
            _const_probe(
                drill.ProbeOutcome(drill.STATUS_UNAVAILABLE, "依赖缺失或配置 / 数据源不可用（OperationalError）")
            ),
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--object-key", "k"))
        assert code == 1
        assert "不可用 产物来源解析" in out
        assert "结论：不可用" in out

        self.monkeypatch.setattr(
            drill,
            "run_artifact_probe_command",
            _const_probe(drill.ProbeOutcome(drill.STATUS_PASS, "ok")),
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--log-id", "5"))
        assert code == 1
        assert "读取产物临时文件失败" in out


class TestManifestAndEngines(UnitCase):
    """归档清单校验、引擎分派与依赖导入降级。"""

    def test_manifest_local_and_minio_success(self) -> None:
        root = cast("Path", self.tmp_path)
        db_payload = _db_artifact_bytes(root, name="db.sqlite", rows=3)
        item, info, support = drill._manifest_step(db_payload)
        assert item.status == "pass"
        assert info is not None
        assert (info.kind, info.engine, info.entries_count) == ("db", "local", 1)
        assert info.created_at == "2026-12-25T00:00:00Z"
        assert support is not None

        object_payload = _object_artifact_bytes(root, keys=ConcurrentStableList(["a.txt"]))
        obj_item, obj_info, _ = drill._manifest_step(object_payload)
        assert obj_item.status == "pass"
        assert obj_info is not None
        assert obj_info.kind == "minio"

        empty_payload = _object_artifact_bytes(root, keys=ConcurrentStableList())
        empty_item, empty_info, _ = drill._manifest_step(empty_payload)
        assert empty_item.status == "pass"
        assert empty_info is not None
        assert empty_info.entries_count == 0

    def test_manifest_three_db_engines_are_unavailable(self) -> None:
        root = cast("Path", self.tmp_path)
        for engine in ("mysql", "postgres", "dm8"):
            payload = _db_artifact_bytes(root, name=f"{engine}.sqlite", engine=engine)
            item, info, _ = drill._manifest_step(payload)
            assert item.status == "unavailable"
            assert "三库临时库恢复归部署阶段" in item.reason
            assert info is not None
            assert info.engine == engine

    def test_manifest_unknown_engine_and_corrupt_archive(self) -> None:
        root = cast("Path", self.tmp_path)
        payload = _db_artifact_bytes(root, name="u.sqlite", engine="oracle")
        item, info, _ = drill._manifest_step(payload)
        assert item.status == "fail"
        assert item.reason == "不支持的执行器引擎"
        assert info is not None

        corrupt_item, corrupt_info, support = drill._manifest_step(b"not-a-tar")
        assert corrupt_item.status == "fail"
        assert corrupt_info is None
        assert support is not None

    def test_manifest_shape_and_mapping_errors(self) -> None:
        exit_item, exit_info, _ = drill._manifest_step(b"x")
        assert exit_item.status == "fail"
        assert exit_info is None

        cases: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                (_manifest_dict(kind="bad"), "目标类别非法"),
                (_manifest_dict(kind="db", engine="  "), "缺少执行器引擎"),
                (_manifest_dict(kind="db", engine="local", entries="bad"), "清单成员清单非法"),
            ]
        )
        self.monkeypatch.setattr(
            drill, "load_archive_support", _loading_provider(_manifest_support(ConcurrentStableList()))
        )
        item, _, _ = drill._manifest_step(b"x")
        assert item.status == "fail"
        assert item.reason == "归档清单不是对象"

        for manifest, expected_reason in cases:
            self.monkeypatch.setattr(drill, "load_archive_support", _loading_provider(_manifest_support(manifest)))
            item, _, _ = drill._manifest_step(b"x")
            assert item.status == "fail"
            assert expected_reason in item.reason

        self.monkeypatch.setattr(drill, "load_archive_support", _loading_provider(_manifest_support({"a": 1})))
        non_mapping, _, _ = drill._manifest_step(b"x")
        assert non_mapping.status == "fail"
        assert "格式异常" in non_mapping.evidence

        self.monkeypatch.setattr(
            drill,
            "load_archive_support",
            _loading_provider(_manifest_support_raising(_FakeDumpFailed("bad"))),
        )
        dump_item, _, _ = drill._manifest_step(b"x")
        assert dump_item.status == "fail"
        assert "损坏或缺失" in dump_item.evidence

        self.monkeypatch.setattr(
            drill,
            "load_archive_support",
            _loading_provider(_manifest_support_raising(ValueError("boom"))),
        )
        generic_item, _, _ = drill._manifest_step(b"x")
        assert generic_item.status == "unavailable"
        assert "ValueError" in generic_item.reason

    def test_manifest_dependency_unavailable(self) -> None:
        def raise_unavailable() -> Any:
            raise drill.DrillUnavailableError("后端归档依赖不可用（ImportError）")

        self.monkeypatch.setattr(drill, "load_archive_support", raise_unavailable)
        item, info, support = drill._manifest_step(b"x")
        assert item.status == "unavailable"
        assert "ImportError" in item.reason
        assert info is None
        assert support is None

    def test_load_archive_support_import_failure(self) -> None:
        self.monkeypatch.setitem(sys.modules, "bms_core.backup.local", None)
        with pytest.raises(drill.DrillUnavailableError):
            drill.load_archive_support()

    def test_resolve_restore_driver(self) -> None:
        assert drill.resolve_restore_driver("local") == "local"
        assert drill.resolve_restore_driver("mysql") == "three_db"
        assert drill.resolve_restore_driver("postgres") == "three_db"
        assert drill.resolve_restore_driver("dm8") == "three_db"
        assert drill.resolve_restore_driver("oracle") == "unknown"


class TestRestoreVerifyCleanup(UnitCase):
    """恢复、四层校验、异常 / 三库降级、清理与遗留项。"""

    def test_verify_sqlite_tables_rows_and_empty(self) -> None:
        root = cast("Path", self.tmp_path)
        db_artifact = _db_artifact_bytes(root, name="a.sqlite", tables=2, rows=3)
        target = root / "restored-ok"
        entries = extract_backup_archive(db_artifact, str(target))
        item = drill.verify_restored(entries, target, "db")
        assert item.status == "pass"
        assert "SQLite 库 1 个，表 2 张，行 6 行" in item.evidence

        empty_artifact = _db_artifact_bytes(root, name="empty.sqlite", tables=0)
        empty_target = root / "restored-empty"
        empty_entries = extract_backup_archive(empty_artifact, str(empty_target))
        empty_item = drill.verify_restored(empty_entries, empty_target, "db")
        assert empty_item.status == "fail"
        assert "表数量为 0" in empty_item.evidence

        no_sqlite = drill.verify_restored(ConcurrentStableList(["objects/a"]), target, "db")
        assert no_sqlite.status == "fail"
        assert "无 SQLite 成员" in no_sqlite.reason

    def test_verify_minio_members(self) -> None:
        target = cast("Path", self.tmp_path)
        empty = drill.verify_restored(ConcurrentStableList(), target, "minio")
        assert empty.status == "pass"
        assert "对象成员 0 个" in empty.evidence
        two = drill.verify_restored(ConcurrentStableList(["objects/a", "objects/b", "other"]), target, "minio")
        assert two.status == "pass"
        assert "对象成员 2 个" in two.evidence
        bad_kind = drill.verify_restored(ConcurrentStableList(), target, "bad")
        assert bad_kind.status == "fail"
        assert bad_kind.reason == "不支持的校验类别"

    def test_verify_sqlite_errors_and_unreadable(self) -> None:
        target = cast("Path", self.tmp_path)
        bad_file = target / "databases" / "bad.sqlite"
        bad_file.parent.mkdir(parents=True)
        bad_file.write_bytes(b"not a sqlite db")
        broken = drill.verify_restored(ConcurrentStableList(["databases/bad.sqlite"]), target, "db")
        assert broken.status == "fail"
        assert "结构读取失败" in broken.evidence

        def raise_oserror(*args: Any, **kwargs: Any) -> Any:
            raise OSError("denied")

        self.monkeypatch.setattr(sqlite3, "connect", raise_oserror)
        unreadable = drill.verify_restored(ConcurrentStableList(["databases/bad.sqlite"]), target, "db")
        assert unreadable.status == "fail"
        assert "不可读" in unreadable.evidence

    def test_restore_step_error_mapping(self) -> None:
        payload = b"payload"
        target = Path("/tmp/restore-target")

        cases: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                (_FakeDumpFailed("x"), "fail"),
                (_FakeConflict("x"), "fail"),
                (_FakeInvalid("x"), "fail"),
                (_FakeUnsupported("x"), "unavailable"),
                (RuntimeError("x"), "unavailable"),
            ]
        )
        for exc, expected in cases:
            support = _fake_support(_empty_manifest_read, _restore_raising(exc))
            item, entries = drill._restore_step(support, payload, target, "db")
            assert item.status == expected
            assert entries is None

        success_entries = ConcurrentStableFrozenList(["databases/a.sqlite"])
        support_ok = _fake_support(_empty_manifest_read, _restore_returning(success_entries))
        item, entries = drill._restore_step(support_ok, payload, target, "db")
        assert item.status == "pass"
        assert "已恢复成员 1 个" in item.evidence
        assert entries is success_entries

    def test_main_local_archive_success_and_cleans(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        artifact = _write_file(root / "backup.tar.gz", _db_artifact_bytes(root, name="ok.sqlite", tables=2, rows=2))

        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", artifact.name))
        assert code == 0
        assert "通过 临时目标准备" in out
        assert "通过 产物来源解析" in out
        assert "通过 归档清单校验" in out
        assert "通过 恢复至临时目标" in out
        assert "SQLite 库 1 个，表 2 张，行 4 行" in out
        assert "通过 临时目标清理" in out
        assert "结论：通过；退出码 0" in out
        assert "RTO 目标 ≤ 14400 秒（4 小时）：达标" in out
        assert "RPO 目标 ≤ 3600 秒（1 小时）" in out
        assert "登记：未开启 --record（未调用登记接口）" in out
        assert "遗留项：无" in out
        assert temp_root.is_dir()
        assert len(list(temp_root.iterdir())) == 0

    def test_main_empty_tables_fails_but_cleans(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(root / "empty.tar.gz", _db_artifact_bytes(root, name="empty.sqlite", tables=0))
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "empty.tar.gz"))
        assert code == 1
        assert "异常 恢复后校验" in out
        assert "表数量为 0" in out
        assert "结论：异常；退出码 1" in out
        assert len(list(temp_root.iterdir())) == 0

    def test_main_corrupt_archive_and_three_db(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(root / "bad.tar.gz", b"broken")
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "bad.tar.gz"))
        assert code == 1
        assert "异常 归档清单校验" in out
        assert "归档清单损坏或缺失" in out

        _write_file(root / "mysql.tar.gz", _db_artifact_bytes(root, name="m.sqlite", engine="mysql"))
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "mysql.tar.gz"))
        assert code == 1
        assert "不可用 归档清单校验" in out
        assert "三库临时库恢复归部署阶段" in out
        assert "结论：不可用；退出码 1" in out
        assert len(list(temp_root.iterdir())) == 0

    def test_main_minio_empty_objects_passes(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(root / "objects.tar.gz", _object_artifact_bytes(root, keys=ConcurrentStableList()))
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "objects.tar.gz"))
        assert code == 0
        assert "对象成员 0 个" in out

        _write_file(
            root / "objects2.tar.gz", _object_artifact_bytes(root, keys=ConcurrentStableList(["a.txt", "b.txt"]))
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "objects2.tar.gz"))
        assert code == 0
        assert "对象成员 2 个" in out

    def test_main_changed_manifest_created_at_rpo_unavailable(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(
            root / "no-time.tar.gz",
            _db_artifact_bytes(root, name="t.sqlite", created_at="not-a-time"),
        )
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "no-time.tar.gz"))
        assert code == 0
        assert "RPO 目标 ≤ 3600 秒（1 小时）：不可用（无产物时间参照）" in out

    def test_cleanup_failure_leaves_leftover(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(root / "backup.tar.gz", _db_artifact_bytes(root, name="c.sqlite"))
        run_dir = temp_root / "run-cleanup"
        run_dir.mkdir(parents=True)
        run_dir.joinpath("x").write_text("x", encoding="utf-8")

        real_rmtree = shutil.rmtree

        def fail_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
            raise PermissionError("locked")

        self.monkeypatch.setattr(shutil, "rmtree", fail_rmtree)
        item, leftovers = drill._cleanup_step(run_dir)
        assert item.status == "fail"
        assert "清理失败" in item.reason
        assert len(leftovers) == 1
        assert "本次运行临时目录未删除（run-cleanup）" in leftovers[0]

        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "backup.tar.gz"))
        assert code == 1
        assert "异常 临时目标清理" in out
        assert "遗留项：本次运行临时目录未删除" in out
        self.monkeypatch.setattr(shutil, "rmtree", real_rmtree)
        leftovers_dirs = [p for p in temp_root.iterdir() if p.is_dir() and p.name != "run-cleanup"]
        for leftover in leftovers_dirs:
            real_rmtree(leftover)

    def test_cleanup_step_when_missing_or_success(self) -> None:
        base = cast("Path", self.tmp_path)
        missing = base / "not-created"
        item, leftovers = drill._cleanup_step(missing)
        assert item.status == "pass"
        assert "不存在（无需清理）" in item.evidence
        assert len(leftovers) == 0
        existing = base / "run-ok"
        existing.mkdir()
        existing.joinpath("f").write_text("x", encoding="utf-8")
        ok_item, ok_left = drill._cleanup_step(existing)
        assert ok_item.status == "pass"
        assert "已清理" in ok_item.evidence
        assert not existing.exists()
        assert len(ok_left) == 0

    def test_run_steps_target_create_failure(self) -> None:
        base = cast("Path", self.tmp_path)
        run_dir = base / "run-fail"
        target_dir = run_dir / "restore"

        def fail_mkdir(self_path: Any, *args: Any, **kwargs: Any) -> None:
            raise OSError("cannot create")

        self.monkeypatch.setattr(Path, "mkdir", fail_mkdir)
        steps = drill._run_steps(_options(base), run_dir, target_dir, drill.SOURCE_ARCHIVE, "a.tar.gz")
        assert len(steps.items) == 1
        assert steps.items[0].status == "unavailable"
        assert "临时目录不可用" in steps.items[0].reason
        assert steps.duration_ms is None


class TestRecordChannel(UnitCase):
    """`--record` 登记通道：凭据优先级、幂等键、HTTP 响应归一与退出语义。"""

    def _success_artifact(self, root: Path) -> Path:
        return _write_file(root / "backup.tar.gz", _db_artifact_bytes(root, name="r.sqlite"))

    def test_record_success_request_shape_and_exit_zero(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        self._success_artifact(root)
        captured: ConcurrentStableList[Any] = ConcurrentStableList()

        def fake_post(url: str, token: str, idempotency_key: str, timeout: int) -> Any:
            captured.add((url, token, idempotency_key, timeout))
            return drill.HttpRecordResult(drill.STATUS_PASS)

        def fake_probe(options: Any, source: str, ref: str, output_path: Path) -> Any:
            output_path.write_bytes(drill.resolve_archive_path(root, "backup.tar.gz").read_bytes())
            meta: Any = drill.ConcurrentStableFrozenDict(
                {"id": 77, "status": "success", "finished_at": "2026-12-25T11:30:00Z"}
            )
            return drill.ProbeOutcome(drill.STATUS_PASS, "ok", meta)

        self.monkeypatch.setattr(drill, "http_post_restore_verify", fake_post)
        self.monkeypatch.setattr(drill, "run_artifact_probe_command", fake_probe)
        self.monkeypatch.setattr(drill, "utc_now", lambda: _NOW)

        with pytest.raises(SystemExit):
            drill.main(_main_args(root, temp_root, "--archive", "backup.tar.gz", "--record", "--log-id", "77"))
        self.capsys.readouterr()

        code, out = _capture_main(
            self.capsys,
            _main_args(root, temp_root, "--archive", "backup.tar.gz", "--record"),
        )
        assert code == 2
        assert "开启 --record 须同时提供 --log-id" in out
        assert len(captured) == 0

        code, out = _capture_main(
            self.capsys,
            _main_args(
                root,
                temp_root,
                "--log-id",
                "77",
                "--record",
                "--json",
                "--access-token",
                "secret-token",
                "--api-base-url",
                "http://api.example.test",
            ),
        )
        payload = json.loads(out)
        assert code == 0
        assert payload["verdict"] == "pass"
        assert payload["record"]["status"] == "pass"
        assert payload["record"]["detail"] == "恢复演练已登记"
        assert len(captured) == 1
        url, token, idem, timeout = captured[0]
        assert url == "http://api.example.test/api/v1/backup/logs/77/restore-verify"
        assert token == "secret-token"
        assert idem == "drill-restore:77:20261225"
        assert timeout == 20
        assert "secret-token" not in out

    def test_record_missing_credentials_branches(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        for key in ("BMS_DRILL_API_BASE_URL", "BMS_DRILL_ACCESS_TOKEN"):
            self.monkeypatch.delenv(key, raising=False)

        def fail_post(url: str, token: str, idempotency_key: str, timeout: int) -> Any:
            raise AssertionError("缺凭据时不应发起请求")

        self.monkeypatch.setattr(drill, "http_post_restore_verify", fail_post)
        both = drill.call_record(_options(root), 5, _NOW)
        assert both.status == "unavailable"
        assert "缺登记接口地址或访问令牌" in both.detail
        assert both.detail.startswith("演练通过、登记未完成（")

        only_base = drill.call_record(_options(root, api_base_url="http://api.example.test"), 5, _NOW)
        assert only_base.status == "unavailable"
        assert "缺访问令牌" in only_base.detail

        only_token = drill.call_record(_options(root, access_token="tok"), 5, _NOW)
        assert only_token.status == "unavailable"
        assert "缺登记接口地址" in only_token.detail

    def test_record_credentials_env_file_and_env_var_priority(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        env_file = root / "deploy" / ".env"
        _write_file(
            env_file,
            b"BMS_DRILL_API_BASE_URL=http://file.example.test\nBMS_DRILL_ACCESS_TOKEN=file-token\n",
        )
        captured: ConcurrentStableList[Any] = ConcurrentStableList()

        def fake_post(url: str, token: str, idempotency_key: str, timeout: int) -> Any:
            captured.add((url, token))
            return drill.HttpRecordResult(drill.STATUS_PASS)

        self.monkeypatch.setattr(drill, "http_post_restore_verify", fake_post)
        for key in ("BMS_DRILL_API_BASE_URL", "BMS_DRILL_ACCESS_TOKEN"):
            self.monkeypatch.delenv(key, raising=False)
        from_file = drill.call_record(_options(root), 3, _NOW)
        assert from_file.status == "pass"
        assert captured[0] == ("http://file.example.test/api/v1/backup/logs/3/restore-verify", "file-token")

        self.monkeypatch.setenv("BMS_DRILL_API_BASE_URL", "http://env.example.test")
        self.monkeypatch.setenv("BMS_DRILL_ACCESS_TOKEN", "env-token")
        from_env = drill.call_record(_options(root), 3, _NOW)
        assert from_env.status == "pass"
        assert captured[1] == ("http://env.example.test/api/v1/backup/logs/3/restore-verify", "env-token")

        explicit = drill.call_record(
            _options(root, api_base_url="http://arg.example.test/", access_token="arg-token"),
            3,
            _NOW,
        )
        assert explicit.status == "pass"
        assert captured[2] == ("http://arg.example.test/api/v1/backup/logs/3/restore-verify", "arg-token")

    def test_http_post_restore_verify_success_and_body_variants(self) -> None:
        fake_urlopen = _FakeUrlopen()
        self.monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

        fake_urlopen.response = _FakeResponse(b'{"code": 0, "data": {}}')
        ok = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert ok.kind == "pass"

        for body, expected_code in (
            (b'{"code": 94005, "message": "invalid"}', 94005),
            (b"not-json", None),
            (b"[1]", None),
            (b'{"message": "no code"}', None),
            (b'{"code": true}', None),
            (b'{"code": "94005"}', None),
        ):
            fake_urlopen.response = _FakeResponse(body)
            result = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
            assert result.kind == "fail"
            assert result.code == expected_code
            assert result.http_status is None

        fake_urlopen.error = _http_error(409, b'{"code": 94005, "message": "secret-body"}')
        rejected = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert rejected.kind == "fail"
        assert rejected.http_status == 409
        assert rejected.code == 94005

        fake_urlopen.error = _http_error(500, b"secret-body")
        unparsable = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert unparsable.kind == "fail"
        assert unparsable.http_status == 500
        assert unparsable.code is None

        fake_urlopen.error = urllib.error.URLError("unreachable")
        unreachable = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert unreachable.kind == "unavailable"

        fake_urlopen.error = TimeoutError("timeout")
        timed_out = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert timed_out.kind == "unavailable"

    def test_http_error_none_body_branch(self) -> None:
        fake_urlopen = _FakeUrlopen()
        fake_urlopen.error = _http_error(401, None)
        self.monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        result = drill.http_post_restore_verify("http://api.example.test/x", "tok", "key", 20)
        assert result.kind == "fail"
        assert result.http_status == 401
        assert result.code is None

    def test_call_record_detail_mapping(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        options = _options(root, api_base_url="http://api.example.test", access_token="secret-token")
        responses: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                (
                    drill.HttpRecordResult(drill.STATUS_FAIL, http_status=409, code=94005),
                    "fail",
                    "HTTP 409，业务码 94005",
                ),
                (drill.HttpRecordResult(drill.STATUS_FAIL, http_status=500), "fail", "HTTP 500）"),
                (drill.HttpRecordResult(drill.STATUS_FAIL, code=7), "fail", "业务码 7"),
                (drill.HttpRecordResult(drill.STATUS_FAIL), "fail", "业务码缺失"),
                (drill.HttpRecordResult(drill.STATUS_UNAVAILABLE), "unavailable", "不可达或超时"),
            ]
        )
        for result, expected_status, text in responses:
            self.monkeypatch.setattr(drill, "http_post_restore_verify", _record_poster(result))
            outcome = drill.call_record(options, 9, _NOW)
            assert outcome.status == expected_status
            assert "演练通过、登记未完成" in outcome.detail
            assert text in outcome.detail
            assert "secret-token" not in outcome.detail

    def test_record_idempotency_key_and_uncalled_cases(self) -> None:
        assert drill.record_idempotency_key(5, _NOW) == "drill-restore:5:20261225"
        assert drill.record_idempotency_key(5, datetime(2026, 12, 25, 23, 59, tzinfo=UTC)) == "drill-restore:5:20261225"

        def fail_post(url: str, token: str, idempotency_key: str, timeout: int) -> Any:
            raise AssertionError("不应调用登记接口")

        self.monkeypatch.setattr(drill, "http_post_restore_verify", fail_post)
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        self._success_artifact(root)

        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "backup.tar.gz"))
        assert code == 0
        assert "未开启 --record（未调用登记接口）" in out

        self.monkeypatch.setattr(
            drill,
            "run_artifact_probe_command",
            _const_probe(drill.ProbeOutcome(drill.STATUS_FAIL, "对象存储产物不存在")),
        )
        code, out = _capture_main(
            self.capsys,
            _main_args(
                root,
                temp_root,
                "--log-id",
                "8",
                "--record",
                "--api-base-url",
                "http://api.example.test",
                "--access-token",
                "tok",
            ),
        )
        assert code == 1
        assert "演练未通过，未调用登记接口" in out

        real_rmtree = shutil.rmtree

        def fake_probe(options: Any, source: str, ref: str, output_path: Path) -> Any:
            output_path.write_bytes(drill.resolve_archive_path(root, "backup.tar.gz").read_bytes())
            return drill.ProbeOutcome(drill.STATUS_PASS, "ok")

        self.monkeypatch.setattr(drill, "run_artifact_probe_command", fake_probe)
        self.monkeypatch.setattr(shutil, "rmtree", _raise_permission)
        code, out = _capture_main(
            self.capsys,
            _main_args(
                root,
                temp_root,
                "--log-id",
                "8",
                "--record",
                "--api-base-url",
                "http://api.example.test",
                "--access-token",
                "tok",
            ),
        )
        assert code == 1
        assert "演练未通过，未调用登记接口" in out
        self.monkeypatch.setattr(shutil, "rmtree", real_rmtree)
        for path in temp_root.iterdir():
            real_rmtree(path)

    def test_record_record_not_requested_with_log_id_but_probe_success(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        payload = _db_artifact_bytes(root, name="n.sqlite")

        def fake_probe(options: Any, source: str, ref: str, output_path: Path) -> Any:
            output_path.write_bytes(payload)
            return drill.ProbeOutcome(
                drill.STATUS_PASS,
                "ok",
                drill.ConcurrentStableFrozenDict({"id": 6, "status": "success", "started_at": "2026-12-25T11:00:00Z"}),
            )

        self.monkeypatch.setattr(drill, "run_artifact_probe_command", fake_probe)
        self.monkeypatch.setattr(drill, "utc_now", lambda: _NOW)

        def fail_post(url: str, token: str, idempotency_key: str, timeout: int) -> Any:
            raise AssertionError("未开启 --record 时不应请求登记")

        self.monkeypatch.setattr(drill, "http_post_restore_verify", fail_post)
        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--log-id", "6", "--json"))
        assert code == 0
        payload_json = json.loads(out)
        assert payload_json["record"]["enabled"] is False
        assert payload_json["artifact"]["log"]["id"] == 6


class TestMetricsAndVerdict(UnitCase):
    """RTO / RPO 指标、时间源优先级、结论与退出码。"""

    def test_select_rpo_time_priority(self) -> None:
        meta = drill.ConcurrentStableFrozenDict(
            {"finished_at": "2026-12-25T11:00:00Z", "started_at": "2026-12-25T10:00:00Z"}
        )
        assert drill.select_rpo_time(meta, "2026-12-25T09:00:00Z") == "2026-12-25T11:00:00Z"
        started_only = drill.ConcurrentStableFrozenDict(
            {"finished_at": "bad-time", "started_at": "2026-12-25T10:00:00Z"}
        )
        assert drill.select_rpo_time(started_only, "2026-12-25T09:00:00Z") == "2026-12-25T10:00:00Z"
        assert drill.select_rpo_time(meta, "") != ""
        no_time = drill.ConcurrentStableFrozenDict({"finished_at": None, "started_at": "bad"})
        assert drill.select_rpo_time(no_time, "2026-12-25T09:00:00Z") == "2026-12-25T09:00:00Z"
        assert drill.select_rpo_time(no_time, "bad") is None
        assert drill.select_rpo_time(None, "") is None

    def test_build_metrics_and_targets(self) -> None:
        rpo_time = (_NOW - timedelta(seconds=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
        metrics = drill.build_metrics(1000, rpo_time, _NOW)
        assert metrics.duration_ms == 1000
        assert metrics.rto_target_seconds == 14400
        assert metrics.rpo_target_seconds == 3600
        assert metrics.rpo_reference_seconds == 100
        assert metrics.rpo_scope == "reference_only"
        assert drill.rto_met(metrics) is True
        assert drill.rpo_reference_met(metrics) is True

        over = drill.build_metrics(14401 * 1000, rpo_time, _NOW)
        assert drill.rto_met(over) is False
        assert drill.rto_met(drill.build_metrics(None, rpo_time, _NOW)) is None

        future_time = (_NOW + timedelta(seconds=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future_metrics = drill.build_metrics(500, future_time, _NOW)
        assert future_metrics.rpo_reference_seconds == 0

        missing = drill.build_metrics(500, None, _NOW)
        assert missing.rpo_reference_seconds is None
        assert missing.rpo_scope == "unavailable"
        assert drill.rpo_reference_met(missing) is None

        over_rpo_time = (_NOW - timedelta(seconds=3601)).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert drill.rpo_reference_met(drill.build_metrics(500, over_rpo_time, _NOW)) is False

    def test_metrics_parse_utc_and_naive_now(self) -> None:
        assert drill._parse_utc("2026-12-25T12:00:00+08:00") == datetime(2026, 12, 25, 4, 0, 0, tzinfo=UTC)
        assert drill._parse_utc(datetime(2026, 12, 25, 12, 0, 0)) == _NOW
        assert drill._parse_utc("bad") is None
        assert drill._parse_utc(None) is None
        assert drill._parse_utc(123) is None
        naive_now = datetime(2026, 12, 25, 12, 0, 0)
        metrics = drill.build_metrics(10, "2026-12-25T11:00:00Z", naive_now)
        assert metrics.rpo_reference_seconds == 3600

    def test_verdict_and_exit_code_matrix(self) -> None:
        def items(*statuses: str) -> Any:
            result: ConcurrentStableList[Any] = ConcurrentStableList()
            for index, status in enumerate(statuses):
                result.add(drill.DrillItem(f"i{index}", "项", status, "证据"))
            return result

        skipped = drill.RecordOutcome(False, "skipped", "未开启")
        passed_record = drill.RecordOutcome(True, "pass", "已登记")
        failed_record = drill.RecordOutcome(True, "fail", "登记未完成")
        unavailable_record = drill.RecordOutcome(True, "unavailable", "登记未完成")

        assert drill.compute_verdict(items("pass", "pass"), skipped) == "pass"
        assert drill.compute_verdict(items("pass", "unavailable"), skipped) == "unavailable"
        assert drill.compute_verdict(items("pass", "fail"), skipped) == "fail"
        assert drill.compute_verdict(items("pass", "unavailable"), failed_record) == "fail"
        assert drill.compute_verdict(items("pass", "pass"), unavailable_record) == "unavailable"
        assert drill.compute_verdict(items("pass", "pass"), passed_record) == "pass"
        assert drill.compute_exit_code("pass") == 0
        assert drill.compute_exit_code("fail") == 1
        assert drill.compute_exit_code("unavailable") == 1

    def test_summarize_counts(self) -> None:
        items: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                drill.DrillItem("a", "项", "pass", "e"),
                drill.DrillItem("b", "项", "pass", "e"),
                drill.DrillItem("c", "项", "fail", "e"),
                drill.DrillItem("d", "项", "unavailable", "e"),
            ]
        )
        summary = drill.summarize(items)
        assert summary["passed"] == 2
        assert summary["failed"] == 1
        assert summary["unavailable"] == 1


class TestOutputRedactionAndCli(UnitCase):
    """脱敏、文本 / JSON 报告结构、RTO 行文案与 JSON CLI 输出。"""

    def test_redact_text_redacts_sensitive_patterns(self) -> None:
        raw = (
            "扫描 http://192.168.0.10:8080/a 与 10.0.0.8，连接 postgresql://user:secretpass@db.example/x，"
            "令牌 glpat-secret-value，token:abc123 password=hunter2 secret=xyz api_key=keyvalue，"
            "达梦 USERID=SYSDBA/sysdba@127.0.0.1"
        )
        redacted = drill.redact_text(raw)
        for secret in (
            "192.168.0.10",
            "10.0.0.8",
            "secretpass",
            "user:secretpass",
            "glpat-secret-value",
            "abc123",
            "hunter2",
            "xyz",
            "keyvalue",
            "SYSDBA/sysdba",
            "127.0.0.1",
            "http://",
            "postgresql://",
        ):
            assert secret not in redacted
        assert "[已脱敏]" in redacted

    def test_redact_text_preserves_plain_chinese(self) -> None:
        text = "通过 恢复后校验：SQLite 库 1 个，表 2 张，行 4 行"
        assert drill.redact_text(text) == text

    def _report(
        self,
        base: Path,
        *,
        items: ConcurrentStableList[Any],
        metrics: Any = None,
        record: Any = None,
        leftovers: Any = None,
        log_meta: Any = None,
        ref: str = "backup.tar.gz",
    ) -> Any:
        metric_values = metrics if metrics is not None else drill.build_metrics(12, "2026-12-25T11:59:00Z", _NOW)
        return drill.DrillReport(
            generated_at="2026-12-25T12:00:00+00:00",
            root=str(base),
            ref_type="archive",
            ref=ref,
            artifact_size=2048,
            log_meta=log_meta,
            items=ConcurrentStableFrozenList([*items]),
            metrics=metric_values,
            record=record
            if record is not None
            else drill.RecordOutcome(False, "skipped", "未开启 --record（未调用登记接口）"),
            leftovers=ConcurrentStableFrozenList([*(leftovers if leftovers is not None else [])]),
        )

    def test_render_text_full_lines_and_redaction(self) -> None:
        base = cast("Path", self.tmp_path)
        items: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                drill.DrillItem("target", "临时目标准备", "pass", "安全护栏通过"),
                drill.DrillItem("verify", "恢复后校验", "fail", "校验失败", "password=hunter2 http://10.0.0.5"),
            ]
        )
        report = self._report(base, items=items, leftovers=["本次运行临时目录未删除（run-x）"], ref="glpat-secret")
        text = drill.render_text(report, "fail", 1)
        assert "== 恢复演练 ==" in text
        assert "[1/2] 通过 临时目标准备：安全护栏通过" in text
        assert "[2/2] 异常 恢复后校验：校验失败（原因：[已脱敏] [已脱敏]）" in text
        assert "password=" not in text
        assert "hunter2" not in text
        assert "10.0.0.5" not in text
        assert "glpat-secret" not in text
        assert "耗时与目标对照：" in text
        assert "RTO 目标 ≤ 14400 秒（4 小时）：达标" in text
        assert "RPO 目标 ≤ 3600 秒（1 小时）：参照值 60 秒（达标，仅报告，不参与成败判定）" in text
        assert "遗留项：本次运行临时目录未删除（run-x）" in text
        assert "汇总：通过 1 / 异常 1 / 不可用 0；结论：异常；退出码 1" in text

    def test_render_metrics_variants(self) -> None:
        base = cast("Path", self.tmp_path)
        items: ConcurrentStableList[Any] = ConcurrentStableList([drill.DrillItem("a", "项", "pass", "ok")])
        over = drill.build_metrics(14401 * 1000, "2026-12-25T01:00:00Z", _NOW)
        over_report = self._report(base, items=items, metrics=over)
        text = drill.render_text(over_report, "pass", 0)
        assert "RTO 目标 ≤ 14400 秒（4 小时）：超阈（仅报告）" in text
        assert "参照值 39600 秒（超阈，仅报告，不参与成败判定）" in text
        assert "结论：通过；退出码 0" in text

        none_report = self._report(base, items=items, metrics=drill.build_metrics(None, None, _NOW))
        none_text = drill.render_text(none_report, "pass", 0)
        assert "RTO 目标 ≤ 14400 秒（4 小时）：未执行" in none_text
        assert "RPO 目标 ≤ 3600 秒（1 小时）：不可用（无产物时间参照）" in none_text

    def test_report_payload_fields_and_serializable(self) -> None:
        base = cast("Path", self.tmp_path)
        log_meta = drill.ConcurrentStableFrozenDict(
            {
                "id": 7,
                "status": "success",
                "file_key": "bms:global:backups:1/7.tar.gz",
                "finished_at": "2026-12-25T11:00:00Z",
            }
        )
        items: ConcurrentStableList[Any] = ConcurrentStableList(
            [drill.DrillItem("verify", "恢复后校验", "fail", "校验失败 secret=hunter2", "token=abc123")]
        )
        report = self._report(
            base,
            items=items,
            record=drill.RecordOutcome(True, "fail", "演练通过、登记未完成（登记接口拒绝（HTTP 409，业务码 94005））"),
            leftovers=["本次运行临时目录未删除（run-y）"],
            log_meta=log_meta,
            ref="http://192.168.1.2/ref",
        )
        payload = drill.report_payload(report, "fail", 1)
        normalized = drill.normalize_collections(payload)
        dumped = json.dumps(normalized, ensure_ascii=False)
        assert "hunter2" not in dumped
        assert "abc123" not in dumped
        assert "192.168.1.2" not in dumped
        data = json.loads(dumped)
        assert list(data.keys()) == [
            "generated_at",
            "root",
            "artifact",
            "summary",
            "verdict",
            "exit_code",
            "items",
            "metrics",
            "record",
            "leftovers",
        ]
        assert data["verdict"] == "fail"
        assert data["exit_code"] == 1
        assert data["summary"]["failed"] == 1
        assert data["artifact"]["ref_type"] == "archive"
        assert data["artifact"]["log"]["id"] == 7
        assert data["metrics"]["duration_ms"] == 12
        assert data["metrics"]["rto_met"] is True
        assert data["metrics"]["rpo_reference_seconds"] == 60
        assert data["metrics"]["rpo_reference_met"] is True
        assert data["metrics"]["rpo_scope"] == "reference_only"
        assert data["record"]["enabled"] is True
        assert data["record"]["status"] == "fail"
        assert data["leftovers"] == ["本次运行临时目录未删除（run-y）"]
        assert data["items"][0]["id"] == "verify"
        assert "[已脱敏]" in data["items"][0]["evidence"]

    def test_main_json_and_text_end_to_end(self) -> None:
        base = cast("Path", self.tmp_path)
        root = base / "repo"
        root.mkdir()
        temp_root = base / "work-tmp"
        _write_file(
            root / "backup.tar.gz",
            _db_artifact_bytes(root, name="json.sqlite", tables=1, rows=2, created_at="2026-12-25T11:59:00Z"),
        )
        self.monkeypatch.setattr(drill, "utc_now", lambda: _NOW)

        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "backup.tar.gz", "--json"))
        payload = json.loads(out)
        assert code == 0
        assert payload["verdict"] == "pass"
        assert payload["exit_code"] == 0
        assert payload["artifact"]["ref_type"] == "archive"
        assert payload["artifact"]["ref"] == "backup.tar.gz"
        assert payload["artifact"]["log"] is None
        assert [item["id"] for item in payload["items"]] == [
            "target",
            "source",
            "manifest",
            "restore",
            "verify",
            "cleanup",
        ]
        assert payload["summary"] == {"passed": 6, "failed": 0, "unavailable": 0}
        assert payload["metrics"]["rto_met"] is True
        assert payload["metrics"]["rpo_reference_seconds"] == 60
        assert payload["record"]["status"] == "skipped"
        assert payload["leftovers"] == []
        assert isinstance(payload["metrics"]["duration_seconds"], (int, float))

        code, out = _capture_main(self.capsys, _main_args(root, temp_root, "--archive", "backup.tar.gz"))
        assert code == 0
        assert "汇总：通过 6 / 异常 0 / 不可用 0；结论：通过；退出码 0" in out
        assert len(list(temp_root.iterdir())) == 0
