"""监控域能力与依赖状态接口（Kiwi 3646）。

系统档接口用例：经真实 HTTP 访问 platform 服务，覆盖：
- `/api/v1/monitor/dependencies`：`monitor:view` 鉴权、返回项结构、默认含 database / redis / minio / catalog、
  无敏感信息；无权限 403 / 无凭证 401；
- `/api/v1/monitor/grafana`：默认未启用（`disabled`，入口字段为 null）、敏感告警键不出现；
  无权限 403 / 无凭证 401；
- 启用 / 基址为空 / 嵌入 / 非法配置（93107）等配置分支在 `services/test_monitor.py` 经服务与端点函数覆盖
  （避免直接改写共享种子参数行）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from tests_support.auth import auth_headers
from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3646)

_DEPENDENCIES_API = "/api/v1/monitor/dependencies"
_GRAFANA_API = "/api/v1/monitor/grafana"


class TestMonitorDependenciesApi(PlatformCase):
    """依赖状态查询端点。"""

    async def test_dependencies_returns_checks(self) -> None:
        """默认装配返回依赖项与标准条目结构（不泄露连接串 / 异常消息）。"""
        response = await self.http.get(_DEPENDENCIES_API)

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert isinstance(data["ok"], bool)
        entries = {item["name"]: item for item in data["checks"]}
        assert {"database", "redis", "minio"}.issubset(entries)
        assert entries["catalog"]["required"] is False
        for item in data["checks"]:
            assert set(item) == {"name", "ok", "error", "required"}
            assert isinstance(item["error"], str) or item["error"] is None
        assert entries["minio"]["ok"] is True
        text = response.text
        assert "redis://" not in text
        assert "postgresql" not in text
        assert "password" not in text

    async def test_dependencies_forbidden_without_permission(self) -> None:
        """无 `monitor:view` 的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            response = await client.get(_DEPENDENCIES_API)

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_dependencies_unauthorized_without_credentials(self) -> None:
        """无凭证：401（标准鉴权，无免登录面）。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            response = await client.get(_DEPENDENCIES_API)

        assert response.status_code == 401


class TestMonitorGrafanaDisabledApi(PlatformCase):
    """Grafana 入口默认未启用与鉴权。"""

    async def test_grafana_disabled_by_default(self) -> None:
        """默认配置（开关关闭）：200 + enabled=false + reason=disabled，入口字段为 null。"""
        response = await self.http.get(_GRAFANA_API)

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["enabled"] is False
        assert data["reason"] == "disabled"
        assert data["mode"] is None
        assert data["url"] is None
        assert data["base_url"] is None
        assert data["dashboard_path"] is None
        assert data["embed_enabled"] is False
        assert "alert_recipients" not in data
        assert "alert_webhook_url" not in data

    async def test_grafana_forbidden_without_permission(self) -> None:
        """无 `monitor:view` 的普通登录主体：403 + 30001。"""
        headers = auth_headers(subject=str(self.user_id()))
        async with self.new_http(headers=headers) as client:
            response = await client.get(_GRAFANA_API)

        assert response.status_code == 403
        assert response.json()["code"] == 30001

    async def test_grafana_unauthorized_without_credentials(self) -> None:
        """无凭证：401。"""
        async with self.new_http(headers=ConcurrentStableFrozenDict({"X-Tenant-ID": "1001"})) as client:
            response = await client.get(_GRAFANA_API)

        assert response.status_code == 401
