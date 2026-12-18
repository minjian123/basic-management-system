"""本地单文件 / 单节点兜底验收（T9，15_07，Kiwi 3556）。

覆盖：无外部宿主时插件自动起停临时全局宿主（真实九服务）并无孤儿；已有外部宿主时复用且不停止
外部宿主；纯单元 / 纯库用例不启动服务宿主；临时宿主启动失败时退出码正确、输出可诊断且无孤儿。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.system_manifest import (
    MANIFEST_ENV,
    RUN_ID_ENV,
    SECRETS_ENV,
    read_manifest,
    runtime_dir,
    secrets_path,
)
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3556)

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
"""backend 根（子进程 pytest 工作目录）。"""

_SYSTEM_NODE = "services/txn/tests/test_system_model_pilot.py::TestTxnSystemModelPilot::test_query_via_real_http"
"""真实系统单节点（需宿主）。"""

_UNIT_NODE = "libs/bms_core/tests/testing/test_namespace.py::TestPrefix::test_shape_is_worker_bit_plus_eight_hex"
"""纯单元单节点（不启服务宿主）。"""

_DB_NODE = "libs/bms_core/tests/testing/test_transaction.py::TestSessionFacade::test_commit_on_success_persists_row"
"""纯库单节点（不启服务宿主）。"""

_COVERAGE_ENVS = ("BMS_COVERAGE_DATA", "BMS_COVERAGE_SOURCE")
"""子进程不继承覆盖率采集环境变量（避免额外采集与分片噪声）。"""

_CHILD_RUNNER = (
    "import sys\n"
    "from pathlib import Path\n"
    "import pytest\n"
    "from tests_support import system_manifest, test_system_host as host\n"
    "manifest = Path(sys.argv[1])\n"
    "system_manifest.default_manifest_path = lambda: manifest\n"
    "host.default_manifest_path = lambda: manifest\n"
    "raise SystemExit(pytest.main(sys.argv[2:]))\n"
)
"""子进程承载脚本：把默认运行清单重定向到隔离路径后跑 pytest（避免与外部宿主默认清单冲突）。"""


def _processes_for_run(run_id: str) -> list[int]:
    """按命令行含 run_id 查找残留服务包装进程（仅测试诊断）。"""
    if os.name == "nt":
        script = (
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' "
            "-and $_.CommandLine -like '*system_host_service*' -and $_.CommandLine -like '*"
            + run_id
            + "*' } | ForEach-Object { $_.ProcessId }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, check=False
        )
        return [int(item) for item in proc.stdout.split() if item.strip().isdigit()]
    proc = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, check=False)
    pids: list[int] = []
    for line in proc.stdout.splitlines():
        if run_id in line and "system_host_service" in line and "test_system_local_fallback" not in line:
            pids.append(int(line.strip().split()[0]))
    return pids


def _base_env() -> dict[str, str]:
    """子进程环境副本：剔除覆盖率采集变量与父 xdist worker 标记（子会话按独立本地会话运行）。"""
    env = dict(os.environ)
    for key in _COVERAGE_ENVS:
        env.pop(key, None)
    for key in tuple(env):
        if key.startswith("PYTEST_XDIST"):
            env.pop(key, None)
    return env


def _child_basetemp(workdir: Path, name: str) -> Path:
    """子进程独立 basetemp（避免子会话清理父会话的 `.cache/pytest`）。"""
    return workdir / f"basetemp-{name}"


class TestLocalHostFallback(UnitCase):
    """本地兜底真实行为（子进程 pytest 会话）。"""

    async def test_no_external_host_auto_start_and_stop(self) -> None:
        """无外部宿主：自动启动临时九服务宿主、用例通过、退出后清单清理与无孤儿。"""
        run_id = f"t9-auto-{os.getpid()}-{time.time_ns()}"
        manifest_path = self.workdir / f"auto-{run_id}.json"
        env = _base_env()
        env.pop(MANIFEST_ENV, None)
        env.pop(SECRETS_ENV, None)
        env[RUN_ID_ENV] = run_id
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                _CHILD_RUNNER,
                str(manifest_path),
                _SYSTEM_NODE,
                "-q",
                "-n",
                "0",
                "--no-header",
                "--basetemp",
                str(_child_basetemp(self.workdir, "auto")),
            ],
            cwd=str(_BACKEND_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        output = proc.stdout + proc.stderr
        assert proc.returncode == 0, output
        assert "1 passed" in proc.stdout
        assert not manifest_path.exists()
        assert _processes_for_run(run_id) == []
        assert (runtime_dir() / run_id / "platform.log").is_file()

    async def test_existing_external_host_reused_without_new_processes(self) -> None:
        """已有外部宿主：子会话复用原宿主，原清单与进程保持不变且不启动新宿主。"""
        external = os.environ.get(MANIFEST_ENV, "").strip()
        if external and Path(external).is_file():
            before = read_manifest(Path(external))
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    _SYSTEM_NODE,
                    "-q",
                    "-n",
                    "0",
                    "--no-header",
                    "--basetemp",
                    str(_child_basetemp(self.workdir, "reuse-external")),
                ],
                cwd=str(_BACKEND_ROOT),
                env=_base_env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            output = proc.stdout + proc.stderr
            assert proc.returncode == 0, output
            assert "1 passed" in proc.stdout
            after_path = Path(external)
            assert after_path.is_file()
            after = read_manifest(after_path)
            assert after.run_id == before.run_id
            assert {key: record.pid for key, record in after.services.items()} == {
                key: record.pid for key, record in before.services.items()
            }
            return

        run_id = f"t9-reuse-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        manifest_path.unlink(missing_ok=True)
        self.monkeypatch.setenv(MANIFEST_ENV, str(manifest_path))
        self.monkeypatch.setenv(SECRETS_ENV, str(secrets_path(run_id)))
        self.monkeypatch.setenv(RUN_ID_ENV, run_id)
        with host_test_lock():
            manifest = host.start_host(run_id=run_id, wait_seconds=120.0, manifest_path=manifest_path)
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        _SYSTEM_NODE,
                        "-q",
                        "-n",
                        "0",
                        "--no-header",
                        "--basetemp",
                        str(_child_basetemp(self.workdir, "reuse-local")),
                    ],
                    cwd=str(_BACKEND_ROOT),
                    env=_base_env(),
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=300,
                )
                output = proc.stdout + proc.stderr
                assert proc.returncode == 0, output
                assert "1 passed" in proc.stdout
                assert manifest_path.is_file()
                after = read_manifest(manifest_path)
                assert after.run_id == run_id
                assert {key: record.pid for key, record in after.services.items()} == {
                    key: record.pid for key, record in manifest.services.items()
                }
            finally:
                host.stop_host(manifest_path=manifest_path, timeout=20.0, flush_timeout=5.0)
                assert not manifest_path.exists()

    async def test_pure_unit_and_db_cases_do_not_start_service_host(self) -> None:
        """纯单元 / 纯库用例不启动服务宿主：无清单、无运行日志目录、无孤儿。"""
        for label, node in (("unit", _UNIT_NODE), ("db", _DB_NODE)):
            run_id = f"t9-{label}-{os.getpid()}-{time.time_ns()}"
            manifest_path = self.workdir / f"{label}-{run_id}.json"
            env = _base_env()
            env.pop(MANIFEST_ENV, None)
            env.pop(SECRETS_ENV, None)
            env[RUN_ID_ENV] = run_id
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    _CHILD_RUNNER,
                    str(manifest_path),
                    node,
                    "-q",
                    "-n",
                    "0",
                    "--no-header",
                    "--basetemp",
                    str(_child_basetemp(self.workdir, label)),
                ],
                cwd=str(_BACKEND_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            output = proc.stdout + proc.stderr
            assert proc.returncode == 0, output
            assert "1 passed" in proc.stdout
            assert not manifest_path.exists()
            assert not (runtime_dir() / run_id).exists()
            assert _processes_for_run(run_id) == []

    async def test_local_host_start_failure_exits_nonzero_without_orphans(self) -> None:
        """临时宿主启动失败：退出码非 0（pytest 用法错误 4）、输出可诊断、无残留进程。"""
        run_id = f"t9-fail-{os.getpid()}-{time.time_ns()}"
        manifest_path = self.workdir / f"fail-{run_id}.json"
        env = _base_env()
        env.pop(MANIFEST_ENV, None)
        env.pop(SECRETS_ENV, None)
        env[RUN_ID_ENV] = run_id
        env["BMS_TEST_SYSTEM_FAIL_SERVICE"] = "txn"
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                _CHILD_RUNNER,
                str(manifest_path),
                _SYSTEM_NODE,
                "-q",
                "-n",
                "0",
                "--no-header",
                "--basetemp",
                str(_child_basetemp(self.workdir, "fail")),
            ],
            cwd=str(_BACKEND_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        output = proc.stdout + proc.stderr
        assert proc.returncode == 4, output
        assert "自动启动全局测试宿主失败" in output
        assert not manifest_path.exists()
        threading.Event().wait(0.3)
        assert _processes_for_run(run_id) == []
