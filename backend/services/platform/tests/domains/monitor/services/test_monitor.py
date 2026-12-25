"""系统监控域服务（Kiwi 3646）：依赖状态聚合与 Grafana 入口解析分支。

覆盖口径：
- 依赖状态复用健康检查注册表：必需项 / 非必需项、单项失败按项返回、注册表 Null / 空 / 聚合抛错 → 93108；
- Grafana 入口：`MonitorConfig.load` 回落读取、未启用 / 基址为空、启用跳转 / 嵌入、非法基址 / 看板路径 → 93107。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.config.base import BaseConfigSource
from bms_core.config.monitor_config import (
    GRAFANA_BASE_URL_KEY,
    GRAFANA_DASHBOARD_PATH_KEY,
    GRAFANA_EMBED_ENABLED_KEY,
    GRAFANA_ENABLED_KEY,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import GrafanaConfigUnavailableError, MonitorDependencyQueryFailedError
from bms_core.health.base import BaseHealthCheck, HealthCheckReport, HealthCheckResult
from bms_core.health.null import NullHealthCheckRegistry
from bms_core.health.registry import HealthCheckRegistry
from bms_platform.domains.monitor.api.monitor import get_dependencies, get_grafana
from bms_platform.domains.monitor.services.monitor import (
    GRAFANA_MODE_IFRAME,
    GRAFANA_MODE_REDIRECT,
    GRAFANA_REASON_BASE_URL_MISSING,
    GRAFANA_REASON_DISABLED,
    MonitorDependencyService,
    MonitorGrafanaService,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3646)


class _Check(BaseHealthCheck):
    """可配置成功 / 失败的检查项替身。"""

    def __init__(self, key: str, *, required: bool = True, error: BaseException | None = None) -> None:
        self._key = key
        self.required = required
        self._error = error

    @property
    def key(self) -> str:
        """检查项键。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return self._key

    async def check(self) -> HealthCheckResult:
        """按配置抛错或返回就绪。"""
        if self._error is not None:
            raise self._error
        return HealthCheckResult(name=self._key, ok=True)


class _BrokenRegistry(HealthCheckRegistry):
    """聚合恒抛未预期异常的注册表（验证 93108 兜底）。"""

    async def aggregate(self):  # type: ignore[no-untyped-def]
        """恒抛运行时错误。"""
        raise RuntimeError("aggregate boom")


class _ExtraResultRegistry(HealthCheckRegistry):
    """聚合返回未登记检查项名（验证 `required` 未命中默认 True 的防御分支）。"""

    async def aggregate(self) -> HealthCheckReport:
        """返回不在 `checks()` 映射中的结果。"""
        return HealthCheckReport(
            ok=False,
            checks=ConcurrentStableFrozenList([HealthCheckResult(name="extra", ok=False, error="X")]),
        )


class _MapSource:
    """配置源替身：按映射返回值，可模拟取数异常。"""

    def __init__(
        self,
        values: ConcurrentStableFrozenDict[str, str] | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.values: ConcurrentStableDict[str, str] = (
            ConcurrentStableDict(values) if values is not None else ConcurrentStableDict()
        )
        self.error = error
        self.requested: ConcurrentStableList[str] = ConcurrentStableList()

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按 `MonitorConfig.load` 约定返回命中键值。"""
        self.requested = ConcurrentStableList(keys)
        if self.error is not None:
            raise self.error
        hits: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            if key in self.values:
                hits.set(key, self.values[key])
        return hits


def _source(
    values: ConcurrentStableFrozenDict[str, str] | None = None,
    *,
    error: BaseException | None = None,
) -> BaseConfigSource:
    """把替身强转为配置源契约类型（仅供服务构造）。"""
    return cast("BaseConfigSource", _MapSource(values, error=error))


def _registry(*checks: BaseHealthCheck) -> HealthCheckRegistry:
    """构造并登记检查项的真实注册表。"""
    registry = HealthCheckRegistry()
    for check in checks:
        registry.register(check)
    return registry


class TestMonitorDependencyService(PlatformUnitCase):
    """依赖状态聚合服务。"""

    async def test_returns_ordered_items_with_required_flags(self) -> None:
        """按注册顺序返回 `{name, ok, error, required}`，单项失败不抛。"""
        registry = _registry(
            _Check("database"),
            _Check("redis", error=ConnectionError("down")),
            _Check("catalog", required=False, error=ValueError("catalog down")),
        )

        view = await MonitorDependencyService(registry).query()

        assert [item.name for item in view.checks] == ["database", "redis", "catalog"]
        assert view.ok is False
        database, redis, catalog = view.checks
        assert (database.ok, database.error, database.required) == (True, None, True)
        assert (redis.ok, redis.error, redis.required) == (False, "ConnectionError", True)
        assert (catalog.ok, catalog.error, catalog.required) == (False, "ValueError", False)

    async def test_non_required_failure_keeps_overall_ok(self) -> None:
        """非必需项（catalog）失败时整体 `ok` 仍为 True。"""
        registry = _registry(
            _Check("database"),
            _Check("catalog", required=False, error=RuntimeError("snapshot missing")),
        )

        view = await MonitorDependencyService(registry).query()

        assert view.ok is True
        assert view.checks[-1].ok is False
        assert view.checks[-1].required is False

    async def test_null_registry_raises_93108(self) -> None:
        """注册表为 Null 占位 → 93108 / 503。"""
        with pytest.raises(MonitorDependencyQueryFailedError) as exc:
            await MonitorDependencyService(NullHealthCheckRegistry()).query()

        assert exc.value.code == 93108
        assert exc.value.http_status == 503

    async def test_empty_registry_raises_93108(self) -> None:
        """注册表无检查项 → 93108 / 503（不伪装健康）。"""
        with pytest.raises(MonitorDependencyQueryFailedError):
            await MonitorDependencyService(HealthCheckRegistry()).query()

    async def test_aggregate_failure_raises_93108(self) -> None:
        """聚合抛未预期异常 → 93108 / 503。"""
        registry = _BrokenRegistry()
        registry.register(_Check("database"))

        with pytest.raises(MonitorDependencyQueryFailedError) as exc:
            await MonitorDependencyService(registry).query()

        assert exc.value.code == 93108

    async def test_unknown_check_key_defaults_required_true(self) -> None:
        """检查结果名未在注册表检查项映射命中时按必需项兜底（防御分支）。"""
        registry = _ExtraResultRegistry()
        registry.register(_Check("database"))

        view = await MonitorDependencyService(registry).query()

        assert view.checks[0].name == "extra"
        assert view.checks[0].required is True


class TestMonitorGrafanaService(PlatformUnitCase):
    """Grafana 入口解析服务。"""

    async def test_default_disabled(self) -> None:
        """未配置：返回未启用 `disabled`，入口字段为 null。"""
        view = await MonitorGrafanaService(None).entry()

        assert view.enabled is False
        assert view.reason == GRAFANA_REASON_DISABLED
        assert view.mode is None
        assert view.url is None
        assert view.base_url is None
        assert view.dashboard_path is None
        assert view.embed_enabled is False

    async def test_enabled_redirect_with_dashboard_path(self) -> None:
        """启用 + 跳转：规范化基址、拼接看板路径。"""
        source = _source(
            ConcurrentStableFrozenDict(
                {
                    GRAFANA_ENABLED_KEY: "true",
                    GRAFANA_BASE_URL_KEY: " https://grafana.example.test/ ",
                    GRAFANA_EMBED_ENABLED_KEY: "false",
                    GRAFANA_DASHBOARD_PATH_KEY: " /d/bms-overview?orgId=1 ",
                }
            )
        )

        view = await MonitorGrafanaService(source).entry()

        assert view.enabled is True
        assert view.reason is None
        assert view.mode == GRAFANA_MODE_REDIRECT
        assert view.base_url == "https://grafana.example.test"
        assert view.dashboard_path == "/d/bms-overview?orgId=1"
        assert view.url == "https://grafana.example.test/d/bms-overview?orgId=1"
        assert view.embed_enabled is False

    async def test_enabled_embed_without_dashboard_path(self) -> None:
        """启用 + 嵌入 + 空看板路径：mode=iframe、url 取基址、dashboard_path 为 null。"""
        source = _source(
            ConcurrentStableFrozenDict(
                {
                    GRAFANA_ENABLED_KEY: "true",
                    GRAFANA_BASE_URL_KEY: "https://grafana.example.test",
                    GRAFANA_EMBED_ENABLED_KEY: "true",
                    GRAFANA_DASHBOARD_PATH_KEY: "",
                }
            )
        )

        view = await MonitorGrafanaService(source).entry()

        assert view.enabled is True
        assert view.mode == GRAFANA_MODE_IFRAME
        assert view.base_url == "https://grafana.example.test"
        assert view.dashboard_path is None
        assert view.url == "https://grafana.example.test"
        assert view.embed_enabled is True

    async def test_missing_base_url_returns_disabled_reason(self) -> None:
        """开关开但基址为空（含纯空白）：200 未启用 `base_url_missing`，不回显入口。"""
        for raw in ("", "   "):
            source = _source(
                ConcurrentStableFrozenDict(
                    {
                        GRAFANA_ENABLED_KEY: "true",
                        GRAFANA_BASE_URL_KEY: raw,
                        GRAFANA_EMBED_ENABLED_KEY: "true",
                    }
                )
            )

            view = await MonitorGrafanaService(source).entry()

            assert view.enabled is False
            assert view.reason == GRAFANA_REASON_BASE_URL_MISSING
            assert view.base_url is None
            assert view.url is None
            assert view.embed_enabled is True

    async def test_source_failure_falls_back_to_settings(self) -> None:
        """配置源取数失败：回落 `[monitor]` 默认（不抛错）。"""
        source = _source(error=ConnectionError("config store down"))

        view = await MonitorGrafanaService(source).entry()

        assert view.enabled is False
        assert view.reason == GRAFANA_REASON_DISABLED

    async def test_invalid_bool_falls_back_to_disabled(self) -> None:
        """非法布尔值：回落默认开关 false。"""
        source = _source(ConcurrentStableFrozenDict({GRAFANA_ENABLED_KEY: "maybe"}))

        view = await MonitorGrafanaService(source).entry()

        assert view.enabled is False
        assert view.reason == GRAFANA_REASON_DISABLED

    @pytest.mark.parametrize(
        "base_url",
        [
            "ftp://grafana.example.test",
            "http:///no-host",
            "https://user:secret@grafana.example.test",
            "https://grafana.example.test/a b",
            "https://grafana.example.test/?orgId=1",
            "https://grafana.example.test/#frag",
            "https://grafana.example.test\\evil",
            "https://[bad",
        ],
    )
    async def test_invalid_base_url_raises_93107(self, base_url: str) -> None:
        """启用且基址非法：93107 / 503，异常消息不携带原值。"""
        source = _source(ConcurrentStableFrozenDict({GRAFANA_ENABLED_KEY: "true", GRAFANA_BASE_URL_KEY: base_url}))

        with pytest.raises(GrafanaConfigUnavailableError) as exc:
            await MonitorGrafanaService(source).entry()

        assert exc.value.code == 93107
        assert exc.value.http_status == 503
        assert "secret" not in str(exc.value)

    @pytest.mark.parametrize(
        "dashboard_path",
        ["//evil.example", "dashboard", "https://evil.example/d/1", "\\evil", "/d/a b"],
    )
    async def test_invalid_dashboard_path_raises_93107(self, dashboard_path: str) -> None:
        """启用且看板路径非法：93107 / 503。"""
        source = _source(
            ConcurrentStableFrozenDict(
                {
                    GRAFANA_ENABLED_KEY: "true",
                    GRAFANA_BASE_URL_KEY: "https://grafana.example.test",
                    GRAFANA_DASHBOARD_PATH_KEY: dashboard_path,
                }
            )
        )

        with pytest.raises(GrafanaConfigUnavailableError) as exc:
            await MonitorGrafanaService(source).entry()

        assert exc.value.code == 93107


def _request() -> Request:
    """构造最小 Starlette 请求（端点函数直调：只验证响应封装 / 审计声明 / 异常码）。"""
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/monitor/test",
            "headers": [],
            "query_string": b"",
            "scheme": "http",
            "server": ("testserver", 80),
        }
    )


def _api_data(response: Any) -> Any:
    """取端点统一响应 `data`（dict 形态）。"""
    return response.data.model_dump(mode="json") if hasattr(response.data, "model_dump") else response.data


class TestMonitorEndpoints(PlatformUnitCase):
    """端点函数直调：统一响应封装 / 读审计声明 / 93107 与 93108 抛出。"""

    async def test_dependencies_endpoint_marks_audit_read(self) -> None:
        """依赖状态端点：返回统一响应并声明读取审计。"""
        request = _request()

        response = await get_dependencies(request, _registry(_Check("database")))

        assert response.code == 0
        data = _api_data(response)
        assert data["ok"] is True
        assert data["checks"][0]["name"] == "database"
        assert request.scope["state"]["audit_read"] is True

    async def test_dependencies_endpoint_raises_93108_on_null_registry(self) -> None:
        """注册表为 Null 时端点抛 93108。"""
        with pytest.raises(MonitorDependencyQueryFailedError):
            await get_dependencies(_request(), NullHealthCheckRegistry())

    async def test_grafana_endpoint_returns_entry_and_marks_audit_read(self) -> None:
        """Grafana 端点：启用配置返回完整入口并声明读取审计。"""
        request = _request()
        source = _source(
            ConcurrentStableFrozenDict(
                {
                    GRAFANA_ENABLED_KEY: "true",
                    GRAFANA_BASE_URL_KEY: "https://grafana.example.test",
                    GRAFANA_DASHBOARD_PATH_KEY: "/d/overview",
                }
            )
        )

        response = await get_grafana(request, source)

        data = _api_data(response)
        assert response.code == 0
        assert data["enabled"] is True
        assert data["mode"] == GRAFANA_MODE_REDIRECT
        assert data["url"] == "https://grafana.example.test/d/overview"
        assert request.scope["state"]["audit_read"] is True

    async def test_grafana_endpoint_raises_93107_on_invalid_config(self) -> None:
        """Grafana 端点：启用但基址非法时抛 93107。"""
        source = _source(ConcurrentStableFrozenDict({GRAFANA_ENABLED_KEY: "true", GRAFANA_BASE_URL_KEY: "not-a-url"}))

        with pytest.raises(GrafanaConfigUnavailableError) as exc:
            await get_grafana(_request(), source)

        assert exc.value.code == 93107
