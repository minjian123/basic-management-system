"""运行清单失效与重复启动（T3，Kiwi 3549）。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.system_manifest import (
    SCHEMA_VERSION,
    ManifestError,
    ServiceRecord,
    SystemManifest,
    read_manifest,
    runtime_dir,
    write_manifest,
)

pytestmark = pytest.mark.kiwi_id(3549)


class _ReadyHandler(BaseHTTPRequestHandler):
    """极小 `/readyz` 探针服务（200）。"""

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def _dummy_manifest(pid: int, port: int) -> SystemManifest:
    record = ServiceRecord(
        base_url=f"http://127.0.0.1:{port}",
        health_url=f"http://127.0.0.1:{port}/healthz",
        ready_url=f"http://127.0.0.1:{port}/readyz",
        pid=pid,
        port=port,
        log_path=str(runtime_dir() / "dummy.log"),
        status="running",
    )
    services: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    services.set("platform", record)
    return SystemManifest(
        schema_version=SCHEMA_VERSION,
        run_id="t3-dummy",
        started_at="2026-01-01T00:00:00+00:00",
        services=services,
        coverage_data_file="",
        init=ConcurrentStableDict({"services": [], "tenants": [], "databases": []}),
    )


class TestSystemManifestValidation(UnitCase):
    """缺失 / 非法清单报错，重复 start 拒绝，过期清单状态不健康。"""

    async def test_missing_manifest_reports_exit_codes(self) -> None:
        path = runtime_dir() / f"missing-{os.getpid()}-{time.time_ns()}.json"
        with pytest.raises(ManifestError):
            read_manifest(path)
        assert host.status_host(path) == 2
        code, failures = host.flush_coverage(path, timeout=0.2)
        assert code == 2
        assert failures
        assert host.stop_host(manifest_path=path, timeout=0.2, flush_timeout=0.2) == 2

    async def test_invalid_manifest_rejected(self) -> None:
        path = runtime_dir() / f"invalid-{os.getpid()}-{time.time_ns()}.json"
        try:
            path.write_text("{not json", encoding="utf-8")
            with pytest.raises(ManifestError):
                read_manifest(path)
            assert host.status_host(path) == 2
            path.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")
            with pytest.raises(ManifestError, match="结构版本不匹配"):
                read_manifest(path)
            bad = _dummy_manifest(123, 9).to_dict()
            bad["services"] = {"platform": {"pid": "not-int"}}
            path.write_text(json.dumps(bad, default=str), encoding="utf-8")
            with pytest.raises(ManifestError):
                read_manifest(path)
        finally:
            path.unlink(missing_ok=True)

    async def test_duplicate_start_rejected_when_manifest_healthy(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadyHandler)
        port = int(server.server_address[1])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        path = runtime_dir() / f"dup-{os.getpid()}-{time.time_ns()}.json"
        try:
            write_manifest(_dummy_manifest(dummy.pid, port), path)
            with pytest.raises(host.HostError) as exc_info:
                host.start_host(run_id="t3-dup", wait_seconds=1.0, manifest_path=path)
            assert exc_info.value.code == 1
            assert "已有有效宿主运行中" in str(exc_info.value)
        finally:
            dummy.terminate()
            dummy.wait(timeout=5)
            server.shutdown()
            server.server_close()
            path.unlink(missing_ok=True)

    async def test_stale_manifest_reports_unhealthy(self) -> None:
        path = runtime_dir() / f"stale-{os.getpid()}-{time.time_ns()}.json"
        try:
            write_manifest(_dummy_manifest(99999999, 1), path)
            assert host.status_host(path) == 1
        finally:
            path.unlink(missing_ok=True)
