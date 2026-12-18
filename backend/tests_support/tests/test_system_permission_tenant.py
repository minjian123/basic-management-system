# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false
# 理由：真实 HTTP 响应为动态 JSON，按运行期字段断言。
"""系统档真实权限与租户解析验收（T6，15_07 P3，Kiwi 3554）。

验证：
- 无权限请求真实返回 403（30001），经写库 + 共享 Redis 权限版本递增后同一令牌生效（无本地缓存复位）；
- 真实租户源解析：未知租户拒绝 80001、已播种租户编码由真实注册表解析（非 FakeTenantSource）；
- 生产 config.toml 全局内部配置入口精确豁免且不需要演示租户回落（按租户内部入口不豁免）。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from bms_core.testing.case import UnitCase
from tests_support import permission_admin
from tests_support import test_system_host as host
from tests_support.auth import auth_headers
from tests_support.service_token import issue_service_token
from tests_support.system_manifest import (
    MANIFEST_ENV,
    RUN_ID_ENV,
    SECRETS_ENV,
    runtime_dir,
    secrets_path,
)
from tests_support.tests.host_lock import host_test_lock

pytestmark = pytest.mark.kiwi_id(3554)


def _body(response: httpx.Response) -> dict[str, Any]:
    """取统一响应 JSON 体（非对象返回空）。

    Args:
        response: HTTP 响应。

    Returns:
        dict[str, Any]: 响应体映射。
    """
    data = response.json()
    return cast("dict[str, Any]", data) if isinstance(data, dict) else {}


class TestSystemPermissionTenant(UnitCase):
    """T6 真实验收：真实 RBAC、权限版本失效、真实租户解析、全局入口豁免。"""

    async def test_real_permission_version_and_tenant_resolution(self) -> None:
        """真实权限 403→授权后 200、真实租户解析与全局内部入口精确豁免。"""
        run_id = f"t6-{os.getpid()}-{time.time_ns()}"
        manifest_path = runtime_dir() / f"runtime-{run_id}.json"
        manifest_path.unlink(missing_ok=True)
        self.monkeypatch.setenv(MANIFEST_ENV, str(manifest_path))
        self.monkeypatch.setenv(SECRETS_ENV, str(secrets_path(run_id)))
        self.monkeypatch.setenv(RUN_ID_ENV, run_id)
        with host_test_lock():
            manifest = host.start_host(run_id=run_id, wait_seconds=120.0, manifest_path=manifest_path)
            try:
                platform_url = manifest.services["platform"].base_url
                async with httpx.AsyncClient(base_url=platform_url, timeout=30.0) as http:
                    # 真实租户源：未知租户 80001；已播种 demo 租户可解析（过中间件后到达鉴权 401）；
                    # 平台日志可见经 HTTP 调 tenant 服务租户注册契约（非进程内假租户源）
                    unknown = await http.get("/api/v1/users", headers={"X-Tenant-ID": "unknown_tenant"})
                    assert unknown.status_code == 404
                    assert _body(unknown).get("code") == 80001
                    known_demo = await http.get("/api/v1/users", headers={"X-Tenant-ID": "demo"})
                    assert known_demo.status_code == 401
                    no_source = await http.get("/api/v1/users")
                    assert no_source.status_code == 404
                    assert _body(no_source).get("code") == 80001
                    platform_log = Path(manifest.services["platform"].log_path).read_text(
                        encoding="utf-8", errors="replace"
                    )
                    assert "tenant-registry?code=demo" in platform_log
                    assert "tenant-registry?code=unknown_tenant" in platform_log

                    # 真实 RBAC：无权限用户 403 / 30001；写库授权 + 递增共享 Redis 权限版本后 200
                    uid = 800000000 + (time.time_ns() % 100000000)
                    headers = auth_headers(subject=str(uid), session_id=str(uid), tenant="1001")
                    denied = await http.get("/api/v1/users", params={"page": 1, "size": 1}, headers=headers)
                    assert denied.status_code == 403, denied.text
                    assert _body(denied).get("code") == 30001
                    await permission_admin.grant_system_admin(uid)
                    await permission_admin.bump_permission_version()
                    granted = await http.get("/api/v1/users", params={"page": 1, "size": 1}, headers=headers)
                    assert granted.status_code == 200, granted.text
                    detail = await http.get("/api/v1/users", headers={**headers, "X-Tenant-ID": "demo"})
                    assert detail.status_code == 200, detail.text

                    # 全局内部配置入口精确豁免（服务 JWT、无租户头）：全局入口 200，按租户入口不豁免
                    service_headers = {"Authorization": f"Bearer {issue_service_token('identity')}"}
                    snapshot = await http.get("/api/v1/modules/snapshot", headers=service_headers)
                    assert snapshot.status_code == 200, snapshot.text
                    topologies = await http.get("/api/v1/platform/internal/tenant-topologies", headers=service_headers)
                    assert topologies.status_code == 200, topologies.text
                    per_tenant = await http.post(
                        "/api/v1/platform/internal/configs/resolve", json={"keys": ["captcha.scene.login.ttl"]}
                    )
                    assert per_tenant.status_code in (401, 404)
            finally:
                if manifest_path.exists():
                    code = host.stop_host(manifest_path=manifest_path, timeout=20.0, flush_timeout=10.0)
                    assert code == 0
                    manifest_path.unlink(missing_ok=True)
