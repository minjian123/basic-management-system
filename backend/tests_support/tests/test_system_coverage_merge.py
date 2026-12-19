# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnnecessaryComparison=false, reportAttributeAccessIssue=false
# 理由：覆盖率报告为 coverage 库导出的动态 JSON，字段按运行期取值断言；宿主测试直接调内部校验助手。
"""跨进程覆盖率合并验收用例（T7，15_07，Kiwi 3552）。

覆盖：

- engkit 服务分片清理与宿主启动清理口径（宿主 start 只清 `svc` 旧分片、不误删 pytest 分片）；
- 真实十服务宿主开启覆盖率后，刷盘确认校验每服务 ack 与分片文件存在，缺失分片负例失败；
- 服务进程导入期采集与真实 HTTP 请求触达的端点行 / 分支进入 engkit 合并报告；
- 普通 `cleanup()` 不误删服务分片，`cleanup_service_shards()` 才清理服务分片。
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from engkit import coverage as engkit_coverage

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.service_token import service_http
from tests_support.system_manifest import (
    MANIFEST_ENV,
    SCHEMA_VERSION,
    SECRETS_ENV,
    ServiceRecord,
    SystemManifest,
    repo_root,
    runtime_dir,
    secrets_path,
    write_manifest,
)
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3552)


def _copy_service_shards(source: Path, target: Path) -> None:
    """把覆盖率目录中的服务分片复制到独立快照目录（便于前后对照）。

    Args:
        source: 宿主覆盖率目录。
        target: 快照目录。
    """
    target.mkdir(parents=True, exist_ok=True)
    for path in source.glob(".coverage.svc*"):
        if path.is_file():
            shutil.copy2(path, target / path.name)


def _merge_report(directory: Path) -> tuple[int, Any]:
    """合并快照目录内的服务分片并导出 JSON 报告。

    Args:
        directory: 含 `.coverage.svc*` 分片的快照目录。

    Returns:
        tuple[int, Any]: （合并分片数, 报告内容）。
    """
    base = directory / ".coverage"
    count = engkit_coverage.combine(base)
    payload = engkit_coverage.export_json(base, directory / "report.json")
    return count, payload


def _entry_for(payload: Any, suffix: str) -> dict[str, Any]:
    """在覆盖率报告里按路径后缀取文件条目。

    Args:
        payload: `export_json` 报告内容。
        suffix: 仓根相对路径后缀（posix 形态）。

    Returns:
        dict[str, Any]: 文件条目。

    Raises:
        AssertionError: 报告中没有该文件。
    """
    files = payload.get("files") if isinstance(payload, dict) else None
    table = files if isinstance(files, dict) else {}
    for path, entry in table.items():
        if str(path).replace("\\", "/").endswith(suffix) and isinstance(entry, dict):
            return entry
    raise AssertionError(f"覆盖率报告缺少文件：{suffix}")


def _function_lines(relative: str, name: str) -> tuple[int, int]:
    """取源文件中指定函数的起止行号（用于判断 HTTP 请求是否新增执行端点函数体）。

    Args:
        relative: 相对 `backend/` 的源文件路径。
        name: 函数名。

    Returns:
        tuple[int, int]: （起始行, 结束行）。

    Raises:
        AssertionError: 源文件或函数不存在。
    """
    source = repo_root() / "backend" / relative
    assert source.is_file(), f"源文件不存在：{source}"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            assert node.end_lineno is not None
            return node.lineno, node.end_lineno
    raise AssertionError(f"源文件缺少函数：{name}")


def _ack_when_flush_requested(log_dir: Path, key: str, shard: str) -> None:
    """测试线程：收到 `flush` 请求后把带指定分片路径的 ack 写回（模拟包装器确认）。"""
    request = log_dir / f"{key}.flush"
    deadline = time.time() + 5.0
    while time.time() < deadline and not request.is_file():
        threading.Event().wait(0.05)
    token = request.read_text(encoding="utf-8").strip() if request.is_file() else ""
    temp = log_dir / f".{key}.flush.ack.tmp"
    temp.write_text(
        json.dumps(
            {
                "token": token,
                "status": "flushed",
                "pid": os.getpid(),
                "service": key,
                "shard": shard,
                "error": "",
                "at": time.time(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    os.replace(temp, log_dir / f"{key}.flush.ack")


class TestFlushCoverageGate(UnitCase):
    """宿主刷盘门禁：分片缺失负例失败并指出服务键与分片路径。"""

    async def test_missing_service_shard_fails_flush_gate(self) -> None:
        """ack 声明 flushed 但分片文件不存在 ⇒ flush-coverage 返回 1 并列出服务键与缺失分片。"""
        log_dir = self.workdir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        missing = log_dir / ".coverage.svc999999"
        manifest = SystemManifest(
            schema_version=SCHEMA_VERSION,
            run_id=f"t7-missing-{os.getpid()}-{time.time_ns()}",
            started_at="2026-12-18T00:00:00+00:00",
            services=ConcurrentStableDict(
                {
                    "txn": ServiceRecord(
                        base_url="http://127.0.0.1:1",
                        health_url="http://127.0.0.1:1/healthz",
                        ready_url="http://127.0.0.1:1/readyz",
                        pid=1,
                        port=1,
                        log_path=str(log_dir / "txn.log"),
                        status="running",
                    )
                }
            ),
            coverage_data_file=str(log_dir / ".coverage"),
            init=ConcurrentStableDict({"services": [], "tenants": [], "databases": []}),
        )
        manifest_path = self.workdir / "runtime.json"
        write_manifest(manifest, manifest_path)
        worker = threading.Thread(target=_ack_when_flush_requested, args=(log_dir, "txn", str(missing)), daemon=True)
        worker.start()
        try:
            code, failures = host.flush_coverage(manifest_path, timeout=5.0)
        finally:
            worker.join(timeout=5.0)
        assert code == 1
        assert any("覆盖率分片缺失" in item and str(missing) in item for item in failures)


class TestCrossProcessCoverageMerge(UnitCase):
    """真实十服务宿主跨进程覆盖率合并与清理验收。"""

    async def test_real_host_service_shards_merge_http_and_cleanup(self) -> None:
        """起真实宿主：导入期行与 HTTP 端点行 / 分支进入合并报告，清理不误删服务分片。"""
        run_id = f"t7-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        manifest_path.unlink(missing_ok=True)
        coverage_dir = self.workdir / "coverage"
        coverage_dir.mkdir(parents=True, exist_ok=True)
        base = coverage_dir / ".coverage"
        stale_service = coverage_dir / ".coverage.svc999999"
        stale_service.write_text("stale", encoding="utf-8")
        pytest_shard = coverage_dir / ".coverage.123456"
        pytest_shard.write_text("stale", encoding="utf-8")
        self.monkeypatch.setenv("BMS_COVERAGE_DATA", str(base))
        self.monkeypatch.setenv("BMS_COVERAGE_SOURCE", "bms_core,bms_txn")
        self.monkeypatch.setenv(MANIFEST_ENV, str(manifest_path))
        self.monkeypatch.setenv(SECRETS_ENV, str(secrets_path(run_id)))

        with host_test_lock():
            manifest = host.start_host(run_id=run_id, wait_seconds=120.0, manifest_path=manifest_path)
            stop_code = 1
            try:
                # 宿主 start 只清理旧服务分片，不动 pytest 纯数字分片
                assert not stale_service.exists()
                assert pytest_shard.exists()
                pytest_shard.unlink()

                code, failures = host.flush_coverage(manifest_path, timeout=10.0)
                assert code == 0, failures
                shard_count = len(list(coverage_dir.glob(".coverage.svc*")))
                assert shard_count == len(manifest.services)

                # 导入期采集：HTTP 请求前服务进程分片已能合并出 bms_txn 模块级执行行
                first_dir = self.workdir / "first"
                _copy_service_shards(coverage_dir, first_dir)
                first_count, first_payload = _merge_report(first_dir)
                assert first_count == len(manifest.services)
                main_entry = _entry_for(first_payload, "bms_txn/main.py")
                assert int(main_entry["summary"]["covered_lines"]) > 0
                ledger_entry = _entry_for(first_payload, "bms_txn/domains/txn/api/ledger.py")
                before_lines = {int(number) for number in (ledger_entry.get("executed_lines") or [])}
                before_missing_branches = ledger_entry.get("missing_branches") or []

                # 外部 HTTP 请求：经真实宿主调用 txn 开启接口
                async with service_http("txn", "identity") as client:
                    response = await client.post(
                        "/api/v1/txn/global",
                        json={"branches": [{"branch_id": "p2-t7-b1", "service": "identity", "db_key": "platform"}]},
                    )
                assert response.status_code == 200
                assert response.json().get("code") == 0

                code, failures = host.flush_coverage(manifest_path, timeout=10.0)
                assert code == 0, failures
                second_dir = self.workdir / "second"
                _copy_service_shards(coverage_dir, second_dir)
                second_count, second_payload = _merge_report(second_dir)
                assert second_count == len(manifest.services)
                ledger_after = _entry_for(second_payload, "bms_txn/domains/txn/api/ledger.py")
                after_lines = {int(number) for number in (ledger_after.get("executed_lines") or [])}
                added = after_lines - before_lines
                endpoint_start, endpoint_end = _function_lines(
                    "services/txn/src/bms_txn/domains/txn/api/ledger.py", "begin_global_txn"
                )
                assert any(endpoint_start <= line <= endpoint_end for line in added)
                after_missing_branches = ledger_after.get("missing_branches") or []
                assert after_missing_branches != before_missing_branches
            finally:
                if manifest_path.exists():
                    stop_code = host.stop_host(manifest_path=manifest_path, timeout=15.0, flush_timeout=10.0)
                    manifest_path.unlink(missing_ok=True)
            assert stop_code == 0
            assert not manifest_path.exists()

            # 普通清理只清 pytest 侧，不误删服务分片；专项清理才删服务分片
            service_shards = sorted(coverage_dir.glob(".coverage.svc*"))
            assert service_shards
            probe_pytest = coverage_dir / ".coverage.654321"
            probe_pytest.write_text("stale", encoding="utf-8")
            engkit_coverage.cleanup(base)
            assert not probe_pytest.exists()
            assert all(path.exists() for path in service_shards)
            engkit_coverage.cleanup_service_shards(base)
            assert list(coverage_dir.glob(".coverage.svc*")) == []
