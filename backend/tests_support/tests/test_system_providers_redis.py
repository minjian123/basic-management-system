# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
# 理由：宿主日志为 JSON 行、Redis 客户端返回动态键，按运行期值断言；运行级前缀经宿主 `_redis_settings` 取得。
"""共享真实 Redis 与系统档 provider 配置验收（T5，15_07 P3，Kiwi 3553）。

验证：
- 真实十一服务宿主进程使用共享真实 Redis，运行级键前缀键可查（含各服务 WorkerId 租约键）；
- 系统档 provider 与生产有效基线一致（配置源按所有权分服务：platform=sql、其余=http；缓存 / 限流 /
  会话 / 锁 / 幂等 / 字典缓存域走 redis；事件与消费走 msg；链路走 otel；目录校验与拓扑分发开启）；
- 外部对端替身端口承接 msg 发布与 OTLP 导出返回 200，日志与清单可见；
- 宿主停止只清理本次 run 前缀键。
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import redis

from bms_core.testing.case import UnitCase
from tests_support import test_system_host as host
from tests_support.system_manifest import runtime_dir, service_keys
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3553)


def _last_providers(path: Path) -> dict[str, Any]:
    """读取服务日志中最后一条完整「插件装配完成」事件的 providers 映射。"""
    providers: dict[str, Any] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("event") == "插件装配完成" and isinstance(item.get("providers"), dict):
            table = item["providers"]
            if len(table) > len(providers):
                providers = table
    assert providers, f"日志缺少插件装配完成事件：{path}"
    return providers


class TestSystemSharedRedisProviders(UnitCase):
    """T5 真实验收：共享 Redis / provider 配置 / 外部替身 / 运行前缀清理。"""

    async def test_shared_redis_providers_and_peer_stub(self) -> None:
        """真实十一服务宿主：Redis 键带运行前缀、provider 为生产实现、外部替身可达、停止清前缀。"""
        run_id = f"t5-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        manifest_path.unlink(missing_ok=True)
        with host_test_lock():
            manifest = host.start_host(run_id=run_id, wait_seconds=120.0, manifest_path=manifest_path)
            redis_url, db, prefix = host._redis_settings(run_id)
            client = redis.Redis.from_url(redis_url, db=db, decode_responses=True, socket_timeout=3.0)
            try:
                # 外部对端替身：清单记录地址 / 进程 / 日志，msg 发布与 OTLP 端点均返回 200
                assert list(manifest.external_peers) == ["external_peer"]
                peer = manifest.external_peers["external_peer"]
                assert peer.pid > 0 and peer.base_url.startswith("http://127.0.0.1:")
                assert Path(peer.log_path).is_file()
                for path in ("/api/v1/msg/publish", "/v1/traces"):
                    request = urllib.request.Request(
                        f"{peer.base_url}{path}",
                        data=b"{}",
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(request, timeout=3.0) as response:
                        assert response.status == 200

                # 真实共享 Redis：11 服务均以本次运行级前缀写入 WorkerId 租约键（非每进程假 Redis）
                keys = [str(key) for key in client.scan_iter(match=f"{prefix}:*", count=200)]
                for key in service_keys():
                    needle = f":test:{key}:worker_id:v2:"
                    assert any(needle in item for item in keys), f"缺少服务 {key} 的 WorkerId 租约键（前缀 {prefix}）"

                # provider 与生产有效基线一致：platform 用 sql 配置源，其余服务经契约 http 读取
                platform_providers = _last_providers(Path(manifest.services["platform"].log_path))
                assert platform_providers["config_source"] == "sql"
                for name in (
                    "permission",
                    "cache",
                    "rate_limiter",
                    "session_store",
                    "distributed_lock",
                    "idempotency",
                    "consistency_barrier",
                    "dict_cache_region",
                ):
                    expected = "rbac" if name == "permission" else "redis"
                    assert platform_providers[name] == expected, f"platform.{name}={platform_providers[name]}"
                assert platform_providers["event"] == "msg"
                assert platform_providers["event_consumer"] == "msg"
                assert platform_providers["tracer"] == "otel"
                assert platform_providers["tenant_guard"] == "source"
                assert platform_providers["scope_resolver"] == "source"
                assert platform_providers["data_ownership_guard"] == "table"
                assert platform_providers["worker_id_registry"] == "redis"
                for key in (
                    "identity",
                    "tenant",
                    "txn",
                    "ai",
                    "file",
                    "notification",
                    "search",
                    "report",
                    "workflow",
                    "open",
                ):
                    providers = _last_providers(Path(manifest.services[key].log_path))
                    assert providers["config_source"] == "http", f"{key}.config_source={providers['config_source']}"
                    assert providers["cache"] == "redis"
                    assert providers["event"] == "msg"
                    assert providers["tracer"] == "otel"
                    assert providers["tenant_guard"] == "source"

                # 停止后只清理本次 run 前缀键
                stop_code = host.stop_host(manifest_path=manifest_path, timeout=20.0, flush_timeout=10.0)
                assert stop_code == 0
                remaining = [str(key) for key in client.scan_iter(match=f"{prefix}:*", count=200)]
                assert remaining == []
            finally:
                if manifest_path.exists():
                    host.stop_host(manifest_path=manifest_path, timeout=15.0, flush_timeout=5.0)
                client.close()
