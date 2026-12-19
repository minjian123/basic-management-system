# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# 理由：本文件验证宿主运行清单与运行级 Redis 清理，直接调用宿主内部辅助与 redis 客户端。
"""全局测试宿主全量启动与停止（T1，Kiwi 3547）。

覆盖：10 服务一服务一进程启动、就绪探针、运行清单字段与日志路径、`status` / `flush-coverage` /
`stop` 行为、停止后无残留进程与运行级 Redis 键清理。
"""

from __future__ import annotations

import json
import os
import time

import pytest

from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.system_manifest import (
    SCHEMA_VERSION,
    _pid_alive,
    read_manifest,
    runtime_dir,
    service_keys,
    status_manifest,
    validate_manifest_ready,
)
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3547)


class TestSystemHostStartup(UnitCase):
    """宿主全量启动 / 运行清单 / 停止无孤儿。"""

    async def test_start_all_nine_services_status_flush_and_stop(self) -> None:
        run_id = f"t1-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        if manifest_path.exists():
            manifest_path.unlink()
        with host_test_lock():
            manifest = host.start_host(run_id=run_id, wait_seconds=120.0, manifest_path=manifest_path)
            try:
                assert list(manifest.services.keys()) == list(service_keys())
                assert len(manifest.services) == 10
                assert manifest.schema_version == SCHEMA_VERSION
                assert manifest.coverage_data_file
                assert manifest.init.get("services")
                assert manifest.init.get("tenants")
                assert len(str(manifest.init.get("databases", [])).split(",")) > 0
                raw_text = manifest_path.read_text(encoding="utf-8")
                json.loads(raw_text)
                for forbidden in ("password", "private_key", "secret", "keys"):
                    assert forbidden not in raw_text.lower()
                for key, record in manifest.services.items():
                    assert record.pid > 0
                    assert _pid_alive(record.pid), f"服务 {key} 进程不在"
                    assert record.base_url.startswith("http://127.0.0.1:")
                    assert record.port > 0
                    assert record.log_path.endswith(f"{key}.log")
                    assert os.path.isfile(record.log_path)
                assert validate_manifest_ready(manifest) == {}
                assert read_manifest(manifest_path).run_id == run_id
                assert host.status_host(manifest_path) == 0
                healthy, _lines = status_manifest(manifest)
                assert healthy

                # 覆盖率刷盘确认（本会话未启用采集器时包装器 ack 为 disabled，通道仍可用）
                flush_code, failures = host.flush_coverage(manifest_path, timeout=10.0)
                assert flush_code == 0, failures

                # 写入一个运行级 Redis 键，验证 stop 按前缀清理
                import redis

                redis_url, _db, prefix = host._redis_settings(run_id)
                client = redis.Redis.from_url(redis_url, socket_timeout=3.0, socket_connect_timeout=3.0)
                try:
                    client.set(f"{prefix}:probe", "1")
                    assert client.exists(f"{prefix}:probe") == 1
                    stop_code = host.stop_host(manifest_path=manifest_path, timeout=15.0, flush_timeout=5.0)
                    assert stop_code == 0
                    assert client.exists(f"{prefix}:probe") == 0
                finally:
                    client.close()
            finally:
                if manifest_path.exists():
                    host.stop_host(manifest_path=manifest_path, timeout=10.0, flush_timeout=2.0)
            assert not manifest_path.exists()
            for record in manifest.services.values():
                assert not _pid_alive(record.pid)
