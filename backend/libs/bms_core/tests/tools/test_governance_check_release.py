"""发布检查治理脚本用例（`scripts/tools/governance/check_release.py`）。

覆盖：配置与项目 / 提交解析、敏感信息脱敏、CI 流水线三态、ops 只读检查子进程映射、
备份探针三态与降级、契约快照归档与零漂移组合判定、文本 / JSON 输出、退出码与严格模式。
全部用假数据源 / mock 执行器，不依赖真实 GitLab、平台库或部署机。
"""

import importlib.util
import json
import sys
import urllib.error
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3655)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_GOVERNANCE_DIR = _REPO_ROOT / "scripts" / "tools" / "governance"


def _load(name: str, filename: str) -> ModuleType:
    """按文件路径加载脚本模块（`scripts/` 不是包，且各仓复用同名脚本）。"""
    spec = importlib.util.spec_from_file_location(name, _GOVERNANCE_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本模块：{filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_release = _load("governance_check_release", "check_release.py")


def _fake_git(remote: str | None) -> Any:
    """构造固定返回值的只读 git 假实现。"""

    def runner(root: Path, args: ConcurrentStableFrozenList[str]) -> str | None:
        return remote

    return runner


def _fake_http(payload: object) -> Any:
    """构造固定响应体的 HTTP 假实现。"""

    def handler(url: str, token: str, timeout: int) -> object:
        return payload

    return handler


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


def _fake_ops(mapping: Any) -> Any:
    """构造按模块名返回结果的 `_run_ops_check` 假实现。"""

    def runner(
        root: Path,
        python: str,
        module: str,
        argv: ConcurrentStableFrozenList[str],
        **kwargs: Any,
    ) -> Any:
        return mapping[module]

    return runner


def _options(root: Path, **overrides: Any) -> Any:
    """构造测试用 Options（默认固定提交 / 项目与假解释器，避开真实 git 与环境）。"""
    values = {
        "root": root,
        "strict": False,
        "as_json": False,
        "env_file": root / "deploy" / ".env",
        "commit": "abcdef1234567890",
        "project": "123",
        "backend_python": "backend-python",
    }
    values.update(overrides)
    return check_release.Options(**values)


def _write_contracts(root: Path, snapshots: ConcurrentStableList[str], baselines: ConcurrentStableList[str]) -> None:
    """在临时仓库根写契约快照 / 基线文件。"""
    contracts = root / "deploy" / "contracts"
    (contracts / "baseline").mkdir(parents=True, exist_ok=True)
    for name in snapshots:
        (contracts / name).write_text("{}", encoding="utf-8")
    for name in baselines:
        (contracts / "baseline" / name).write_text("{}", encoding="utf-8")


class TestConfigAndResolution(UnitCase):
    """配置解析、解释器探测与项目 / 提交解析。"""

    def test_parse_env_file_ignores_comments_and_strips_quotes(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text(
            "# 注释\n\nGITLAB_API_URL=\"http://example/api/v4\"\nTOKEN='value'\nHAS=eq=1\n=empty-key\nBADLINE\n",
            encoding="utf-8",
        )

        values = check_release.parse_env_file(env_file)

        assert values.get("GITLAB_API_URL") == "http://example/api/v4"
        assert values.get("TOKEN") == "value"
        assert values.get("HAS") == "eq=1"
        assert values.get("") is None
        assert values.get("BADLINE") is None

    def test_parse_env_file_missing_returns_empty(self) -> None:
        root = cast("Path", self.tmp_path)
        values = check_release.parse_env_file(root / "missing.env")
        assert len(values) == 0
        assert values.get("ANY") is None

    def test_effective_env_process_overrides_file(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text("GITLAB_API_URL=file-url\nGITLAB_API_TOKEN=file-token\n", encoding="utf-8")
        self.monkeypatch.setenv("GITLAB_API_URL", "env-url")
        self.monkeypatch.setenv("GITLAB_API_TOKEN", "   ")

        env = check_release.effective_env(env_file)

        assert env.get("GITLAB_API_URL") == "env-url"
        assert env.get("GITLAB_API_TOKEN") == "file-token"

    def test_resolve_backend_python_explicit_env_venv_and_fallback(self) -> None:
        root = cast("Path", self.tmp_path)
        self.monkeypatch.delenv("BMS_BACKEND_PYTHON", raising=False)

        assert check_release.resolve_backend_python(root, "explicit-python") == "explicit-python"
        self.monkeypatch.setenv("BMS_BACKEND_PYTHON", "env-python")
        assert check_release.resolve_backend_python(root) == "env-python"
        self.monkeypatch.delenv("BMS_BACKEND_PYTHON", raising=False)
        assert check_release.resolve_backend_python(root) == sys.executable

        venv_python = root / "backend" / ".venv" / "Scripts" / "python.exe"
        venv_python.parent.mkdir(parents=True, exist_ok=True)
        venv_python.write_text("", encoding="utf-8")
        assert check_release.resolve_backend_python(root) == str(venv_python)

    def test_parse_project_path_from_remote_variants(self) -> None:
        assert check_release.parse_project_path_from_remote("https://git.example.test/group/sub/repo.git") == (
            "group%2Fsub%2Frepo"
        )
        assert check_release.parse_project_path_from_remote("git@git.example.test:group/repo.git") == "group%2Frepo"
        assert (
            check_release.parse_project_path_from_remote("ssh://git@git.example.test:2222/group/repo.git")
            == "group%2Frepo"
        )
        assert check_release.parse_project_path_from_remote("http://host/repo.git") is None
        assert check_release.parse_project_path_from_remote("not-a-url") is None
        assert check_release.parse_project_path_from_remote("   ") is None

    def test_resolve_project_ref_explicit_env_and_remote(self) -> None:
        root = cast("Path", self.tmp_path)
        env: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        explicit_path = check_release.resolve_project_ref(_options(root, project="group/repo"), env)
        assert explicit_path == "group%2Frepo"
        assert check_release.resolve_project_ref(_options(root, project="42"), env) == "42"
        assert check_release.resolve_project_ref(_options(root, project="repo"), env) is None

        env.set("CI_PROJECT_ID", "7")
        assert check_release.resolve_project_ref(_options(root, project=""), env) == "7"
        path_env = ConcurrentStableDict({"CI_PROJECT_PATH": "group/sub/repo"})
        assert check_release.resolve_project_ref(_options(root, project=""), path_env) == "group%2Fsub%2Frepo"

        self.monkeypatch.setattr(check_release, "_run_git", _fake_git("git@host:group/repo.git"))
        assert check_release.resolve_project_ref(_options(root, project=""), ConcurrentStableDict()) == "group%2Frepo"
        self.monkeypatch.setattr(check_release, "_run_git", _fake_git(None))
        assert check_release.resolve_project_ref(_options(root, project=""), ConcurrentStableDict()) is None

    def test_resolve_commit_explicit_env_and_git(self) -> None:
        root = cast("Path", self.tmp_path)
        env: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        assert check_release.resolve_commit(_options(root, commit="abc123"), env) == "abc123"
        assert (
            check_release.resolve_commit(_options(root, commit=""), ConcurrentStableDict({"CI_COMMIT_SHA": "envsha"}))
            == "envsha"
        )
        self.monkeypatch.setattr(check_release, "_run_git", _fake_git("headsha"))
        assert check_release.resolve_commit(_options(root, commit=""), ConcurrentStableDict()) == "headsha"
        self.monkeypatch.setattr(check_release, "_run_git", _fake_git(None))
        assert check_release.resolve_commit(_options(root, commit=""), ConcurrentStableDict()) is None


class TestRedaction(UnitCase):
    """输出脱敏：URL / IPv4 / 令牌 / 密钥赋值。"""

    def test_redact_text_hides_sensitive_patterns(self) -> None:
        raw = (
            "访问 http://192.168.0.10:8080/api 与 10.0.0.8，令牌 glpat-secret-value，"
            "token:abc123 password=hunter2 secret=xyz api_key=keyvalue"
        )

        redacted = check_release.redact_text(raw)

        assert "192.168" not in redacted
        assert "10.0.0.8" not in redacted
        assert "http://" not in redacted
        assert "glpat" not in redacted
        assert "hunter2" not in redacted
        assert "abc123" not in redacted
        assert "xyz" not in redacted
        assert "keyvalue" not in redacted
        assert "[已脱敏]" in redacted

    def test_redact_text_keeps_plain_chinese_text(self) -> None:
        text = "通过 迁移与建表就绪：退出码 0"
        assert check_release.redact_text(text) == text


class TestCiPipeline(UnitCase):
    """CI 流水线检查：GitLab API 三态与降级。"""

    def _env(self) -> ConcurrentStableDict[str, str]:
        return ConcurrentStableDict(
            {"GITLAB_API_URL": "http://git.example.test/api/v4/", "GITLAB_API_TOKEN": "glpat-secret-token"}
        )

    def _assert_no_secret(self, result: Any) -> None:
        assert "glpat-secret-token" not in result.evidence
        assert "glpat-secret-token" not in result.reason
        assert "git.example.test" not in result.evidence
        assert "git.example.test" not in result.reason

    def test_success_passes(self) -> None:
        captured: ConcurrentStableList[str] = ConcurrentStableList()

        def fake_http(url: str, token: str, timeout: int) -> object:
            captured.add(url)
            return [{"id": 9, "status": "success"}]

        self.monkeypatch.setattr(check_release, "http_get_json", fake_http)
        result = check_release.check_ci_pipeline(_options(cast("Path", self.tmp_path)), self._env())

        assert result.status == "pass"
        assert "#9" in result.evidence
        assert "abcdef12" in result.evidence
        assert captured[0].startswith("http://git.example.test/api/v4/projects/123/pipelines?sha=abcdef1234567890")
        self._assert_no_secret(result)

    def test_failed_and_canceled_are_abnormal(self) -> None:
        for status in ("failed", "canceled"):
            payload: object = [{"id": 5, "status": status}]
            self.monkeypatch.setattr(check_release, "http_get_json", _fake_http(payload))
            result = check_release.check_ci_pipeline(_options(cast("Path", self.tmp_path)), self._env())
            assert result.status == "fail"
            assert status in result.evidence
            self._assert_no_secret(result)

    def test_non_terminal_and_malformed_responses_are_unavailable(self) -> None:
        responses = ConcurrentStableList[object](
            [
                [{"id": 6, "status": "running"}],
                [],
                {"not": "list"},
                ["not-a-dict"],
            ]
        )
        for response in responses:
            self.monkeypatch.setattr(check_release, "http_get_json", _fake_http(response))
            result = check_release.check_ci_pipeline(_options(cast("Path", self.tmp_path)), self._env())
            assert result.status == "unavailable"
            self._assert_no_secret(result)

    def test_missing_config_project_or_commit_is_unavailable(self) -> None:
        root = cast("Path", self.tmp_path)
        no_api = ConcurrentStableDict({"GITLAB_API_TOKEN": "glpat-secret-token"})
        no_token = ConcurrentStableDict({"GITLAB_API_URL": "http://git.example.test/api/v4"})
        assert check_release.check_ci_pipeline(_options(root), no_api).status == "unavailable"
        assert check_release.check_ci_pipeline(_options(root), no_token).status == "unavailable"

        self.monkeypatch.setattr(check_release, "_run_git", _fake_git(None))
        no_project = check_release.check_ci_pipeline(_options(root, project=""), self._env())
        assert no_project.status == "unavailable"
        no_commit = check_release.check_ci_pipeline(_options(root, commit=""), self._env())
        assert no_commit.status == "unavailable"

    def test_http_network_and_json_failures_are_unavailable(self) -> None:
        root = cast("Path", self.tmp_path)

        def raise_http(url: str, token: str, timeout: int) -> object:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", cast("Any", None), cast("Any", None))

        self.monkeypatch.setattr(check_release, "http_get_json", raise_http)
        http_result = check_release.check_ci_pipeline(_options(root), self._env())
        assert http_result.status == "unavailable"
        assert "401" in http_result.reason
        self._assert_no_secret(http_result)

        def raise_network(url: str, token: str, timeout: int) -> object:
            raise urllib.error.URLError("down")

        self.monkeypatch.setattr(check_release, "http_get_json", raise_network)
        network_result = check_release.check_ci_pipeline(_options(root), self._env())
        assert network_result.status == "unavailable"
        self._assert_no_secret(network_result)

        def raise_json(url: str, token: str, timeout: int) -> object:
            raise ValueError("bad json")

        self.monkeypatch.setattr(check_release, "http_get_json", raise_json)
        json_result = check_release.check_ci_pipeline(_options(root), self._env())
        assert json_result.status == "unavailable"
        self._assert_no_secret(json_result)


class TestSubprocessAndOps(UnitCase):
    """子进程封装与 ops 只读检查映射。"""

    def test_run_process_handles_results_oserror_and_timeout(self) -> None:
        cmd: ConcurrentStableList[str] = ConcurrentStableList(["python", "-c", "pass"])
        root = cast("Path", self.tmp_path)

        class _FakeProc:
            returncode = 0
            stdout = "out"
            stderr = None

        def fake_proc_run(*args: Any, **kwargs: Any) -> Any:
            return _FakeProc()

        self.monkeypatch.setattr(check_release.subprocess, "run", fake_proc_run)
        ok = check_release.run_process(cmd, cwd=root, timeout=5)
        assert ok is not None
        assert ok.returncode == 0
        assert ok.stdout == "out"
        assert ok.stderr == ""

        def raise_oserror(*args: object, **kwargs: object) -> object:
            raise OSError("missing")

        self.monkeypatch.setattr(check_release.subprocess, "run", raise_oserror)
        assert check_release.run_process(cmd, cwd=root, timeout=5) is None

        def raise_timeout(*args: object, **kwargs: object) -> object:
            raise check_release.subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        self.monkeypatch.setattr(check_release.subprocess, "run", raise_timeout)
        assert check_release.run_process(cmd, cwd=root, timeout=5) is None

    def test_env_unavailable_name_filters_identifiers(self) -> None:
        assert check_release._env_unavailable_name("noise\nGOVERNANCE_ENV_UNAVAILABLE:OperationalError\n") == (
            "OperationalError"
        )
        assert check_release._env_unavailable_name("GOVERNANCE_ENV_UNAVAILABLE:bad name;drop\n") == ""
        assert check_release._env_unavailable_name("no marker") == ""

    def test_run_ops_check_maps_exit_codes(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()
        argv = check_release.MIGRATE_DRY_RUN_ARGS

        outcomes = [
            (check_release.ProcessResult(0, "", ""), "pass", "退出码 0"),
            (check_release.ProcessResult(1, "", ""), "fail", "退出码 1"),
            (
                check_release.ProcessResult(3, "GOVERNANCE_ENV_UNAVAILABLE:ConfigError\n", ""),
                "unavailable",
                "依赖缺失或配置不可用（ConfigError）",
            ),
            (check_release.ProcessResult(3, "plain", ""), "unavailable", "依赖缺失或配置不可用"),
            (check_release.ProcessResult(2, "", ""), "unavailable", "子进程异常（退出码 2）"),
            (None, "unavailable", "后端子进程无法启动或超时"),
        ]
        for outcome, kind, detail in outcomes:
            self.monkeypatch.setattr(check_release, "run_process", _fake_process(outcome))
            result = check_release._run_ops_check(root, "backend-python", "ops.migrate_tenants", argv)
            assert result.kind == kind
            assert result.detail == detail

        self.monkeypatch.setattr(check_release, "run_process", _fake_process(check_release.ProcessResult(1, "", "")))
        config_unavailable = check_release._run_ops_check(
            root,
            "backend-python",
            "ops.migrate_tenants",
            argv,
            exit_one_is_unavailable=True,
        )
        assert config_unavailable.kind == "unavailable"
        assert "退出码 1" in config_unavailable.detail

        missing_backend = check_release._run_ops_check(root / "missing", "backend-python", "ops.migrate_tenants", argv)
        assert missing_backend.kind == "unavailable"
        assert missing_backend.detail == "后端目录缺失"

    def test_check_migration_schema_combinations(self) -> None:
        root = cast("Path", self.tmp_path)
        pass_probe = check_release.ProbeResult("pass", "退出码 0")
        fail_probe = check_release.ProbeResult("fail", "退出码 1")
        unavailable_probe = check_release.ProbeResult("unavailable", "依赖缺失或配置不可用（ConfigError）")
        cases = [
            (pass_probe, pass_probe, "pass"),
            (fail_probe, pass_probe, "fail"),
            (pass_probe, unavailable_probe, "unavailable"),
            (fail_probe, unavailable_probe, "fail"),
            (unavailable_probe, unavailable_probe, "unavailable"),
        ]
        for plan, tables, expected in cases:
            mapping = {"ops.migrate_tenants": plan, "ops.check_tables": tables}
            self.monkeypatch.setattr(check_release, "_run_ops_check", _fake_ops(mapping))
            result = check_release.check_migration_schema(root, "backend-python")
            assert result.status == expected
            assert "迁移清单预演" in result.evidence
            assert "表归属离线校验" in result.evidence


class TestBackupToday(UnitCase):
    """当日备份检查：探针结果解析与降级。"""

    def test_probe_called_and_count_positive_passes(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()
        captured: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()
        payload = json.dumps({"count": 2, "latest": "2026-12-25T02:00:00Z"})

        def fake_run(cmd: ConcurrentStableList[str], **kwargs: object) -> Any:
            captured.add(cmd)
            return check_release.ProcessResult(0, payload, "")

        self.monkeypatch.setattr(check_release, "run_process", fake_run)
        result = check_release.check_backup_today(_options(root), today=date(2026, 12, 25))

        assert result.status == "pass"
        assert "2 条" in result.evidence
        assert "2026-12-25T02:00:00Z" in result.evidence
        assert check_release.PROBE_FLAG in captured[0]
        assert "2026-12-25" in captured[0]

    def test_count_zero_is_abnormal_and_invalid_latest_is_ignored(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()

        bad_latest = check_release.ProcessResult(0, json.dumps({"count": 1, "latest": "bad"}), "")
        self.monkeypatch.setattr(check_release, "run_process", _fake_process(bad_latest))
        result = check_release.check_backup_today(_options(root), today=date(2026, 12, 25))
        assert result.status == "pass"
        assert "最近开始" not in result.evidence

        zero_count = check_release.ProcessResult(0, json.dumps({"count": 0}), "")
        self.monkeypatch.setattr(check_release, "run_process", _fake_process(zero_count))
        zero = check_release.check_backup_today(_options(root), today=date(2026, 12, 25))
        assert zero.status == "fail"
        assert "2026-12-25" in zero.evidence

    def test_unavailable_and_invalid_probe_outputs(self) -> None:
        root = cast("Path", self.tmp_path)
        (root / "backend").mkdir()
        outcomes = ConcurrentStableList[tuple[Any, str]](
            [
                (
                    check_release.ProcessResult(3, "GOVERNANCE_ENV_UNAVAILABLE:OperationalError\n", ""),
                    "OperationalError",
                ),
                (check_release.ProcessResult(3, "plain", ""), "备份记录查询不可用"),
                (check_release.ProcessResult(2, "", ""), "子进程异常"),
                (None, "无法启动或超时"),
                (check_release.ProcessResult(0, "not-json", ""), "不是合法 JSON"),
                (check_release.ProcessResult(0, "[]", ""), "响应格式异常"),
                (check_release.ProcessResult(0, json.dumps({"count": "2"}), ""), "缺有效计数"),
                (check_release.ProcessResult(0, json.dumps({"count": True}), ""), "缺有效计数"),
                (check_release.ProcessResult(0, json.dumps({"count": -1}), ""), "缺有效计数"),
                (check_release.ProcessResult(0, json.dumps({}), ""), "缺有效计数"),
            ]
        )
        for outcome, needle in outcomes:
            self.monkeypatch.setattr(check_release, "run_process", _fake_process(outcome))
            result = check_release.check_backup_today(_options(root), today=date(2026, 12, 25))
            assert result.status == "unavailable"
            assert needle in f"{result.evidence}{result.reason}"

        missing_backend = check_release.check_backup_today(_options(root / "missing"), today=date(2026, 12, 25))
        assert missing_backend.status == "unavailable"
        assert missing_backend.reason == "无法执行备份记录只读查询"

    def test_internal_probe_cli_date_validation_and_dispatch(self) -> None:
        assert check_release.main(ConcurrentStableList([check_release.PROBE_FLAG])) == 2
        assert (
            check_release.main(
                ConcurrentStableList([check_release.PROBE_FLAG, check_release.PROBE_DAY_FLAG, "bad-date"])
            )
            == 2
        )
        captured: ConcurrentStableList[date] = ConcurrentStableList()

        def fake_probe(day: date) -> int:
            captured.add(day)
            return 0

        self.monkeypatch.setattr(check_release, "run_backup_probe", fake_probe)
        assert (
            check_release.main(
                ConcurrentStableList([check_release.PROBE_FLAG, check_release.PROBE_DAY_FLAG, "2026-12-25"])
            )
            == 0
        )
        assert list(captured) == [date(2026, 12, 25)]

    def test_format_probe_latest(self) -> None:
        assert check_release._format_probe_latest(datetime(2026, 12, 25, 2, 0, 0, tzinfo=UTC)) == (
            "2026-12-25T02:00:00Z"
        )
        assert check_release._format_probe_latest("2026-12-25T02:00:00Z") == "2026-12-25T02:00:00Z"
        assert check_release._format_probe_latest("bad") is None
        assert check_release._format_probe_latest(None) is None


class TestContractSnapshot(UnitCase):
    """契约快照归档与零漂移组合判定。"""

    def test_archive_pairs_and_drift_pass(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_contracts(
            root,
            ConcurrentStableList(["a.json", "b.json"]),
            ConcurrentStableList(["a.json", "b.json"]),
        )
        self.monkeypatch.setattr(
            check_release,
            "_run_ops_check",
            _fake_ops({"ops.contract_snapshot": check_release.ProbeResult("pass", "退出码 0")}),
        )

        result = check_release.check_contract_snapshot(root, "backend-python")

        assert result.status == "pass"
        assert "快照 2 份与基线成对" in result.evidence
        assert "退出码 0" in result.evidence

    def test_archive_failures_are_abnormal(self) -> None:
        root = cast("Path", self.tmp_path)
        self.monkeypatch.setattr(
            check_release,
            "_run_ops_check",
            _fake_ops({"ops.contract_snapshot": check_release.ProbeResult("pass", "退出码 0")}),
        )
        no_dir = check_release.check_contract_snapshot(root, "backend-python")
        assert no_dir.status == "fail"
        assert "缺契约快照目录" in no_dir.evidence

        (root / "deploy" / "contracts").mkdir(parents=True)
        empty = check_release.check_contract_snapshot(root, "backend-python")
        assert empty.status == "fail"
        assert "缺契约快照文件" in empty.evidence

        _write_contracts(root, ConcurrentStableList(["a.json"]), ConcurrentStableList())
        missing_baseline = check_release.check_contract_snapshot(root, "backend-python")
        assert missing_baseline.status == "fail"
        assert "缺基线 1 份" in missing_baseline.evidence

        _write_contracts(
            root,
            ConcurrentStableList(["a.json"]),
            ConcurrentStableList(["a.json", "extra.json"]),
        )
        orphan = check_release.check_contract_snapshot(root, "backend-python")
        assert orphan.status == "fail"
        assert "无对应快照的基线 1 份" in orphan.evidence

    def test_drift_failure_and_unavailable(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_contracts(root, ConcurrentStableList(["a.json"]), ConcurrentStableList(["a.json"]))

        self.monkeypatch.setattr(
            check_release,
            "_run_ops_check",
            _fake_ops({"ops.contract_snapshot": check_release.ProbeResult("fail", "退出码 1")}),
        )
        fail_result = check_release.check_contract_snapshot(root, "backend-python")
        assert fail_result.status == "fail"
        assert "退出码 1" in fail_result.evidence

        self.monkeypatch.setattr(
            check_release,
            "_run_ops_check",
            _fake_ops({"ops.contract_snapshot": check_release.ProbeResult("unavailable", "依赖缺失或配置不可用")}),
        )
        unavailable = check_release.check_contract_snapshot(root, "backend-python")
        assert unavailable.status == "unavailable"


class TestReportAndCli(UnitCase):
    """报告渲染、退出码、严格模式与 CLI 行为。"""

    def _item(self, item_id: str, name: str, status: str, evidence: str = "证据", reason: str = "") -> Any:
        return check_release.CheckResult(item_id, name, status, evidence, reason)

    def _report(
        self,
        items: ConcurrentStableList[Any],
        *,
        strict: bool = False,
        root: str = ".",
    ) -> Any:
        return check_release.ReleaseReport(
            generated_at="2026-12-25T00:00:00+00:00",
            root=root,
            strict=strict,
            items=ConcurrentStableFrozenList([*items]),
        )

    def test_summarize_and_exit_codes(self) -> None:
        items = ConcurrentStableList(
            [
                self._item("a", "通过项", "pass"),
                self._item("b", "不可用项", "unavailable"),
                self._item("c", "人工项", "manual"),
            ]
        )
        report = self._report(items, strict=False)
        summary = check_release.summarize(report.items)
        assert summary["passed"] == 1
        assert summary["unavailable"] == 1
        assert summary["manual"] == 1
        assert summary["failed"] == 0
        assert check_release.compute_exit_code(report) == 0

        strict_report = self._report(items, strict=True)
        assert check_release.compute_exit_code(strict_report) == 1

        manual_only = self._report(ConcurrentStableList([self._item("m", "人工项", "manual")]), strict=True)
        assert check_release.compute_exit_code(manual_only) == 0

        failed = self._report(ConcurrentStableList([self._item("f", "异常项", "fail")]), strict=False)
        assert check_release.compute_exit_code(failed) == 1

    def test_render_text_redacts_and_formats(self) -> None:
        items = ConcurrentStableList(
            [
                self._item("a", "通过项", "pass", "访问 http://192.168.1.2 与 glpat-secret"),
                self._item("f", "异常项", "fail", "失败", "token=abc"),
                self._item("m", "人工项", "manual", "需人工确认"),
            ]
        )
        report = self._report(items, strict=False)
        text = check_release.render_text(report, 0)

        assert "== 发布检查 ==" in text
        assert "通过 通过项" in text
        assert "异常 异常项" in text
        assert "人工确认 人工项" in text
        assert "192.168" not in text
        assert "glpat" not in text
        assert "token=abc" not in text
        assert "汇总：通过 1 / 异常 1 / 不可用 0 / 人工确认 1；退出码 0" in text
        strict_text = check_release.render_text(self._report(items, strict=True), 1)
        assert "（严格模式）" in strict_text

    def test_report_payload_is_json_serializable_and_redacted(self) -> None:
        items = ConcurrentStableList(
            [self._item("a", "通过项", "pass", "secret=hunter2"), self._item("f", "异常项", "fail")]
        )
        report = self._report(items)
        payload = check_release.report_payload(report, 1)
        normalized = check_release.normalize_collections(payload)
        dumped = json.dumps(normalized, ensure_ascii=False)

        assert payload["exit_code"] == 1
        assert payload["strict"] is False
        assert payload["summary"]["passed"] == 1
        assert "hunter2" not in dumped
        data = json.loads(dumped)
        assert data["items"][0]["id"] == "a"
        assert data["items"][0]["status"] == "pass"

    def test_main_text_json_and_options(self) -> None:
        root = cast("Path", self.tmp_path)
        captured_options: ConcurrentStableList[Any] = ConcurrentStableList()
        items = ConcurrentStableList(
            [
                self._item("ci_pipeline", "CI 流水线绿色", "pass", "ok"),
                self._item("migration_schema", "迁移与建表就绪", "pass", "ok"),
                self._item("backup_today", "当日备份可恢复", "pass", "ok"),
                self._item("contract_snapshot", "契约快照已归档且零漂移", "pass", "ok"),
                self._item("release_manual", "发布说明与人工确认", "manual", "需人工确认"),
            ]
        )

        def fake_build(options: Any) -> Any:
            captured_options.add(options)
            return self._report(items, strict=options.strict, root=options.root.as_posix())

        self.monkeypatch.setattr(check_release, "build_report", fake_build)

        exit_code = check_release.main(
            ConcurrentStableList(
                [
                    "--root",
                    str(root),
                    "--env-file",
                    "custom.env",
                    "--commit",
                    "sha123",
                    "--project",
                    "group/repo",
                    "--backend-python",
                    "custom-python",
                ]
            )
        )
        out = self.capsys.readouterr().out
        assert exit_code == 0
        assert "[1/5] 通过 CI 流水线绿色：ok" in out
        assert "[5/5] 人工确认 发布说明与人工确认：需人工确认" in out
        options = captured_options[0]
        assert options.root == root.resolve()
        assert options.env_file == root.resolve() / "custom.env"
        assert options.commit == "sha123"
        assert options.project == "group/repo"
        assert options.backend_python == "custom-python"

        json_code = check_release.main(ConcurrentStableList(["--root", str(root), "--json"]))
        payload = json.loads(self.capsys.readouterr().out)
        assert json_code == 0
        assert payload["exit_code"] == 0
        assert payload["summary"]["passed"] == 4
        assert payload["summary"]["manual"] == 1
        assert len(payload["items"]) == 5
        assert payload["items"][0]["id"] == "ci_pipeline"

        unavailable_items = ConcurrentStableList(
            [
                self._item("ci_pipeline", "CI 流水线绿色", "unavailable", "缺配置"),
                *[item for item in items if item.item_id != "ci_pipeline"],
            ]
        )

        def fake_report(options: Any) -> Any:
            return self._report(unavailable_items, strict=options.strict)

        self.monkeypatch.setattr(check_release, "build_report", fake_report)
        assert check_release.main(ConcurrentStableList(["--root", str(root)])) == 0
        assert check_release.main(ConcurrentStableList(["--root", str(root), "--strict"])) == 1
        self.capsys.readouterr()
        assert check_release.main(ConcurrentStableList(["--root", str(root), "--strict", "--json"])) == 1
        strict_payload = json.loads(self.capsys.readouterr().out)
        assert strict_payload["exit_code"] == 1
        assert strict_payload["strict"] is True

    def test_main_root_missing_and_unknown_argument(self) -> None:
        root = cast("Path", self.tmp_path) / "missing"
        assert check_release.main(ConcurrentStableList(["--root", str(root)])) == 2
        assert "根目录不存在" in self.capsys.readouterr().out
        with pytest.raises(SystemExit) as excinfo:
            check_release.main(ConcurrentStableList(["--root", ".", "--unknown-flag"]))
        assert excinfo.value.code == 2
        self.capsys.readouterr()

    def test_main_handles_manual_and_default_options(self) -> None:
        root = cast("Path", self.tmp_path)
        captured_options: ConcurrentStableList[Any] = ConcurrentStableList()

        def fake_build(options: Any) -> Any:
            captured_options.add(options)
            return self._report(ConcurrentStableList([self._item("release_manual", "发布说明与人工确认", "manual")]))

        self.monkeypatch.setattr(check_release, "build_report", fake_build)
        assert check_release.main(ConcurrentStableList(["--root", str(root)])) == 0
        out = self.capsys.readouterr().out
        assert "人工确认" in out
        options = captured_options[0]
        assert options.env_file == root.resolve() / "deploy" / ".env"
        assert options.commit == ""
        assert options.project == ""
        assert options.as_json is False
