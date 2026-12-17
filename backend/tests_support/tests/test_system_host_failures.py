"""全局测试宿主启动失败与清理（T2，Kiwi 3548）。"""

from __future__ import annotations

import os
import subprocess
import threading
import time

import pytest

from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.system_manifest import runtime_dir
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3548)


def _processes_for_run(run_id: str) -> list[int]:
    """按命令行含 run_id 查找残留包装进程（仅测试诊断）。"""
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
        if run_id in line and "system_host_service" in line and "test_system_host_failures" not in line:
            pids.append(int(line.strip().split()[0]))
    return pids


class TestSystemHostFailureCleanup(UnitCase):
    """启动失败 / 就绪超时：非 0、日志可诊断、已起进程全清理。"""

    async def test_single_service_failure_cleans_started_processes(self) -> None:
        run_id = f"t2-fail-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        with host_test_lock():
            self.monkeypatch.setenv("BMS_TEST_SYSTEM_FAIL_SERVICE", "txn")
            try:
                with pytest.raises(host.HostError) as exc_info:
                    host.start_host(run_id=run_id, wait_seconds=60.0, manifest_path=manifest_path)
            finally:
                self.monkeypatch.delenv("BMS_TEST_SYSTEM_FAIL_SERVICE", raising=False)
            message = str(exc_info.value)
            assert exc_info.value.code == 1
            assert "服务 txn 启动失败" in message
            assert "日志末尾" in message
            assert f"{run_id}" in message or "txn.log" in message
            assert not manifest_path.exists()
            # 已启动的 platform / tenant 必须被清理（不残留包装进程）
            threading.Event().wait(0.2)
            assert _processes_for_run(run_id) == []

    async def test_readiness_timeout_cleans_started_processes(self) -> None:
        run_id = f"t2-timeout-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        with host_test_lock():
            with pytest.raises(host.HostError) as exc_info:
                host.start_host(run_id=run_id, wait_seconds=0.05, manifest_path=manifest_path)
            message = str(exc_info.value)
            assert exc_info.value.code == 1
            assert "/readyz 就绪超时" in message or "启动失败" in message
            assert not manifest_path.exists()
            threading.Event().wait(0.2)
            assert _processes_for_run(run_id) == []
