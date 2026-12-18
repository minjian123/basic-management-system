# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false
# 理由：CI YAML / 动态脚本日志按运行期结构断言；提交前预检模块按路径动态导入。
"""engkit 宿主生命周期接线验收（T8，15_07，Kiwi 3557）。

覆盖：

- bms `engkit.toml [test_system]` 通用契约配置；
- `.gitlab-ci.yml` `backend-test` 与 `deploy/ci/templates/backend-service.yml` `service-test` 接线内容；
- engkit `run_selected` 多轮扩圈只启停一次宿主、每轮门禁前刷盘、启动 / 刷盘失败阻断；
- 提交前预检测试步骤共享一次启停、门禁前刷盘、异常必停。
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import io
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from engkit import preflight as engkit_preflight
from engkit import system_host as engkit_system_host
from engkit.config import TestSystemConfig as SystemHostConfig
from engkit.config import load

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3557)

_BMS_ROOT = Path(__file__).resolve().parents[3]
"""bms 仓库根（本文件位于 `backend/tests_support/tests/` 下）。"""

_FAKE_HOST = """import os
import sys
from pathlib import Path

action = sys.argv[1]
log = Path(sys.argv[2])
with log.open("a", encoding="utf-8") as handle:
    handle.write(action + "\\n")
if os.environ.get("WIRING_FAIL", "") == action:
    print("fail-" + action, flush=True)
    sys.exit(7)
print("ok-" + action, flush=True)
"""

_MINI_CONFIG = """
[docs]
root = "docs"

[backend]
root = "backend"
groups = ["libs", "services"]
projects = ["libs/pkg"]
coverage_packages = ["pkg"]

[coverage]
data_env = "BMS_COVERAGE_DATA"
source_env = "BMS_COVERAGE_SOURCE"
data_file = ".cache/coverage/.coverage"

[pytest]
cmd = "python -m pytest"
cwd = "backend"
jobs = "off"

[preflight]
steps = []
since = "HEAD"

[test_system]
enabled = true
cwd = "backend"
manifest_path = ".cache/test/system_host/runtime.json"
start_cmd = ["{python}", "fake_host.py", "start", "calls.log"]
status_cmd = ["{python}", "fake_host.py", "status", "calls.log"]
stop_cmd = ["{python}", "fake_host.py", "stop", "calls.log"]
flush_cmd = ["{python}", "fake_host.py", "flush", "calls.log"]
manifest_env = "BMS_TEST_SYSTEM_MANIFEST"
run_id_env = "BMS_TEST_RUN_ID"
"""


def _read_calls(log: Path) -> list[str]:
    """读取假宿主 / 门禁调用日志。"""
    if not log.is_file():
        return []
    return [line.strip() for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_precommit_module() -> Any:
    """按路径加载 bms 提交前预检脚本（文件名含中文，不走包导入）。"""
    script = _BMS_ROOT / "scripts" / "tools" / "preflight" / "提交前预检.py"
    spec = importlib.util.spec_from_file_location("bms_precommit_wiring", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestSystemWiring(UnitCase):
    """P5 engkit / CI / 预检接线验收。"""

    async def test_bms_config_and_ci_templates_wired(self) -> None:
        """bms 配置与两份 CI 模板接入统一宿主、生产库拓扑、真实 Redis 与统一覆盖率基址。"""
        cfg = load(_BMS_ROOT / "engkit.toml")
        ts = cfg.test_system
        assert ts is not None and ts.enabled
        assert ts.cwd == "backend"
        assert ts.manifest_path == ".cache/test/system_host/runtime.json"
        assert ts.manifest_env == "BMS_TEST_SYSTEM_MANIFEST"
        assert ts.run_id_env == "BMS_TEST_RUN_ID"
        for action, command in (
            ("start", ts.start_cmd),
            ("status", ts.status_cmd),
            ("stop", ts.stop_cmd),
            ("flush-coverage", ts.flush_cmd),
        ):
            assert "tests_support.test_system_host" in command
            assert action in command

        main_ci = cast("dict[str, Any]", yaml.safe_load((_BMS_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")))
        backend_test = cast("dict[str, Any]", main_ci["backend-test"])
        services = backend_test.get("services", [])
        assert any(
            isinstance(item, dict) and item.get("name") == "redis:8" and item.get("alias") == "redis"
            for item in services
        )
        variables = cast("dict[str, Any]", backend_test["variables"])
        assert variables["BMS_TEST_REDIS_URL"] == "redis://redis:6379/0"
        assert "BMS_TEST_DB_URL" in variables
        assert "BMS_TEST_TENANT_DB_URL" not in variables
        assert "BMS_TEST_ARCHIVE_DB_URL" not in variables
        main_script = "\n".join(str(line) for line in cast("list[Any]", backend_test["script"]))
        assert "--scope system --execute" in main_script
        assert "--scope all" not in main_script

        template = cast(
            "dict[str, Any]",
            yaml.safe_load((_BMS_ROOT / "deploy/ci/templates/backend-service.yml").read_text(encoding="utf-8")),
        )
        service_test = cast("dict[str, Any]", template["service-test"])
        service_services = service_test.get("services", [])
        assert any(
            isinstance(item, dict) and item.get("name") == "redis:8" and item.get("alias") == "redis"
            for item in service_services
        )
        service_vars = cast("dict[str, Any]", service_test["variables"])
        assert service_vars["BMS_TEST_REDIS_URL"] == "redis://redis:6379/0"
        assert "BMS_TEST_TENANT_DB_URL" not in service_vars
        assert "BMS_TEST_ARCHIVE_DB_URL" not in service_vars
        service_script = "\n".join(str(line) for line in cast("list[Any]", service_test["script"]))
        assert "--scope system --execute" in service_script
        assert ".cache/coverage/.coverage" in service_script
        assert ".coverage-service" not in service_script
        assert "trap cleanup_host EXIT" in service_script
        assert "system-host start --config" in service_script
        assert "system-host flush-coverage --config" in service_script
        assert "system-host stop --config" in service_script
        assert "coverage_gate.py" in service_script
        assert "services/platform/tests" in service_script
        start_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if "system-host start" in str(line)
        )
        identity_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if "services/platform/tests" in str(line)
        )
        pytest_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if '"services/$SERVICE/tests"' in str(line)
        )
        flush_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if "system-host flush-coverage" in str(line) and "cleanup_host" not in str(line)
        )
        gate_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if "coverage_gate.py" in str(line)
        )
        stop_at = next(
            index
            for index, line in enumerate(cast("list[Any]", service_test["script"]))
            if "system-host stop" in str(line) and "&& HOST_STARTED=0" in str(line)
        )
        assert start_at < identity_at < pytest_at < flush_at < gate_at < stop_at

    async def test_ops_test_db_plan_cli_accepts_missing_scope(self) -> None:
        """CI `ops.test_db plan --engine mysql` 不带 `--scope` 正常输出三对象规划（#2185 回归）。"""
        result = subprocess.run(
            [sys.executable, "-m", "ops.test_db", "plan", "--engine", "mysql"],
            cwd=_BMS_ROOT / "backend",
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "[test-db] mysql platform" in result.stdout
        assert "[test-db] mysql tenant" in result.stdout
        assert "[test-db] mysql archive" in result.stdout
        system = subprocess.run(
            [sys.executable, "-m", "ops.test_db", "plan", "--engine", "postgres", "--scope", "system"],
            cwd=_BMS_ROOT / "backend",
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "BMS_TEST_DB_URL": "postgresql+psycopg://u:p@127.0.0.1:5432/bms_test_pg"},
        )
        assert system.returncode == 0, system.stderr
        assert "bms_test_platform" in system.stdout

    async def test_engkit_run_selected_starts_host_once_and_flushes_before_gate(self) -> None:
        """engkit run_selected：多轮扩圈共享一次启停，每轮门禁前刷盘、环境注入正确。"""
        repo = self.workdir / "mini"
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg").mkdir(parents=True)
        (repo / "backend" / "libs" / "pkg" / "tests").mkdir(parents=True)
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg" / "mod.py").write_text(
            "def f():\n    return 1\n", encoding="utf-8"
        )
        (repo / "backend" / "libs" / "pkg" / "tests" / "test_mod.py").write_text(
            "def test_f():\n    assert True\n", encoding="utf-8"
        )
        (repo / "backend" / "fake_host.py").write_text(_FAKE_HOST, encoding="utf-8")
        (repo / "engkit.toml").write_text(textwrap.dedent(_MINI_CONFIG), encoding="utf-8")
        cfg = load(repo / "engkit.toml")
        log = repo / "backend" / "calls.log"
        seen_env: dict[str, str] = {}

        def fake_run(argv: Any, workdir: Any, env: Any, limit: Any) -> tuple[int, list[str]]:
            seen_env["manifest"] = str(env.get("BMS_TEST_SYSTEM_MANIFEST", ""))
            seen_env["run_id"] = str(env.get("BMS_TEST_RUN_ID", ""))
            seen_env["coverage_data"] = str(env.get("BMS_COVERAGE_DATA", ""))
            seen_env["coverage_source"] = str(env.get("BMS_COVERAGE_SOURCE", ""))
            return 0, ["1 passed in 0.10s"]

        def gate_command(*args: Any) -> list[str]:
            count_path = repo / "gate_count.txt"
            count = int(count_path.read_text(encoding="utf-8")) if count_path.is_file() else 0
            count += 1
            count_path.write_text(str(count), encoding="utf-8")
            code = 1 if count == 1 else 0
            script = (
                "import sys; from pathlib import Path; "
                f"Path({str(log)!r}).open('a', encoding='utf-8').write('gate\\n'); sys.exit({code})"
            )
            return [sys.executable, "-c", script]

        self.monkeypatch.setattr(engkit_preflight, "run_pytest_once", fake_run)
        self.monkeypatch.setattr(engkit_preflight, "xdist_available", lambda config, cwd=None: True)
        self.monkeypatch.setattr(engkit_preflight, "gate_command", gate_command)
        self.monkeypatch.setattr(engkit_preflight.selection, "expand_from_coverage", lambda path, modules: ["pkg.mod"])
        self.monkeypatch.setattr(
            engkit_preflight.selection,
            "tests_for_modules",
            lambda config, modules: ["libs/pkg/tests/test_mod.py"],
        )
        self.monkeypatch.setattr(
            engkit_preflight.selection,
            "build_selection",
            lambda *args, **kwargs: type(
                "Selection",
                (),
                {
                    "reason": "",
                    "notes": (),
                    "ci_offload": (),
                    "test_paths": ConcurrentStableList(["libs/pkg/tests/test_mod.py"]),
                    "cov_modules": ConcurrentStableList(["pkg.mod"]),
                    "total": 1,
                    "picked": 1,
                    "degraded": False,
                },
            )(),
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = engkit_preflight.run_selected(
                cfg,
                changed=["backend/libs/pkg/src/pkg/mod.py"],
                cov=True,
            )
        assert code == 0, out.getvalue()
        calls = _read_calls(log)
        assert calls == ["start", "flush", "gate", "flush", "gate", "stop"]
        assert out.getvalue().count("[test_system] 启动宿主") == 1
        assert seen_env["manifest"] == str((repo / ".cache/test/system_host/runtime.json").resolve())
        assert seen_env["run_id"]
        assert seen_env["coverage_data"] == str((repo / ".cache/coverage/.coverage").resolve())
        assert seen_env["coverage_source"] == "pkg"

    async def test_engkit_run_selected_start_and_flush_failures(self) -> None:
        """宿主启动失败不跑 pytest；刷盘失败门禁失败且不执行门禁。"""
        repo = self.workdir / "mini-fail"
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg").mkdir(parents=True)
        (repo / "backend" / "libs" / "pkg" / "tests").mkdir(parents=True)
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "backend" / "libs" / "pkg" / "src" / "pkg" / "mod.py").write_text(
            "def f():\n    return 1\n", encoding="utf-8"
        )
        (repo / "backend" / "libs" / "pkg" / "tests" / "test_mod.py").write_text(
            "def test_f():\n    assert True\n", encoding="utf-8"
        )
        (repo / "backend" / "fake_host.py").write_text(_FAKE_HOST, encoding="utf-8")
        (repo / "engkit.toml").write_text(textwrap.dedent(_MINI_CONFIG), encoding="utf-8")
        cfg = load(repo / "engkit.toml")
        log = repo / "backend" / "calls.log"
        pytest_calls: list[int] = []

        def selection(config: Any, changed: Any, **kwargs: Any) -> Any:
            return type(
                "Selection",
                (),
                {
                    "reason": "",
                    "notes": (),
                    "ci_offload": (),
                    "test_paths": ConcurrentStableList(["libs/pkg/tests/test_mod.py"]),
                    "cov_modules": ConcurrentStableList(["pkg.mod"]),
                    "total": 1,
                    "picked": 1,
                    "degraded": False,
                },
            )()

        self.monkeypatch.setattr(engkit_preflight.selection, "build_selection", selection)
        self.monkeypatch.setattr(engkit_preflight, "run_pytest_once", lambda *args: pytest_calls.append(1) or (0, []))
        self.monkeypatch.setattr(engkit_preflight, "gate_command", lambda *args: [sys.executable, "-c", "pass"])
        self.monkeypatch.setenv("WIRING_FAIL", "start")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert engkit_preflight.run_selected(cfg, changed=["backend/libs/pkg/src/pkg/mod.py"], cov=True) == 1
        assert pytest_calls == []
        assert "启动宿主失败" in out.getvalue()

        self.monkeypatch.setenv("WIRING_FAIL", "flush")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert engkit_preflight.run_selected(cfg, changed=["backend/libs/pkg/src/pkg/mod.py"], cov=True) == 1
        assert pytest_calls
        assert "宿主覆盖率刷盘失败" in out.getvalue()
        assert "gate" not in _read_calls(log)

    async def test_commit_precheck_shares_host_lifecycle(self) -> None:
        """提交前预检全部测试步骤共享一次启停、门禁前刷盘、启动失败跳过测试步骤。"""
        module = _load_precommit_module()
        root = self.workdir / "precommit"
        root.mkdir()
        log = root / "calls.log"
        fake = root / "fake_host.py"
        fake.write_text(_FAKE_HOST, encoding="utf-8")
        cfg = load(_BMS_ROOT / "engkit.toml")

        def _cmd(action: str) -> tuple[str, ...]:
            return (sys.executable, str(fake), action, str(log))

        config = SystemHostConfig(
            enabled=True,
            cwd="",
            manifest_path=".cache/test/system_host/runtime.json",
            start_cmd=_cmd("start"),
            status_cmd=_cmd("status"),
            stop_cmd=_cmd("stop"),
            flush_cmd=_cmd("flush"),
            manifest_env="BMS_TEST_SYSTEM_MANIFEST",
            run_id_env="BMS_TEST_RUN_ID",
        )
        patched = dataclasses.replace(cfg, test_system=config)
        planned = ConcurrentStableList(
            [
                module.PlannedStep(
                    label="改动文件测试", cmd=ConcurrentStableList((sys.executable, "-c", "pass")), cwd="", host=True
                ),
                module.PlannedStep(
                    label="覆盖率门禁（改动行）",
                    cmd=ConcurrentStableList((sys.executable, "-c", "pass")),
                    cwd="",
                    host=True,
                    host_flush=True,
                ),
            ]
        )
        self.monkeypatch.setattr(
            module, "staged_files", lambda root_path, changed_from: ConcurrentStableList(["backend/x.py"])
        )
        self.monkeypatch.setattr(module, "gated_files", lambda files: ConcurrentStableList(files))
        self.monkeypatch.setattr(module, "load_for", lambda root_path, config_file: patched)
        self.monkeypatch.setattr(engkit_system_host.coverage, "cleanup", lambda path: None)
        self.monkeypatch.setattr(
            module,
            "plan_steps",
            lambda *args, **kwargs: (planned, ConcurrentStableList(), ConcurrentStableList()),
        )

        def fake_run_step(step: Any, *, root: Path) -> tuple[bool, float]:
            with log.open("a", encoding="utf-8") as handle:
                handle.write(f"step:{step.label}\n")
            return True, 0.0

        self.monkeypatch.setattr(module, "run_step", fake_run_step)
        self.monkeypatch.delenv("BMS_TEST_SYSTEM_MANIFEST", raising=False)
        self.monkeypatch.delenv("BMS_TEST_RUN_ID", raising=False)
        self.monkeypatch.delenv("WIRING_FAIL", raising=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert module.main(["--root", str(root)]) == 0
        calls = _read_calls(log)
        assert calls == ["start", "step:改动文件测试", "flush", "step:覆盖率门禁（改动行）", "stop"]

        log.unlink()
        self.monkeypatch.setenv("WIRING_FAIL", "start")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert module.main(["--root", str(root)]) == 1
        assert not any(line.startswith("step:") for line in _read_calls(log))
        assert "测试宿主启动失败" in out.getvalue()

        self.monkeypatch.setenv("WIRING_FAIL", "flush")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert module.main(["--root", str(root)]) == 1
        assert "宿主覆盖率刷盘失败" in out.getvalue()
        assert "step:覆盖率门禁（改动行）" not in _read_calls(log)
