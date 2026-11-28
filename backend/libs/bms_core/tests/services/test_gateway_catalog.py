"""网关配置生成（Kiwi 2653）：上游、服务路由、登录限流、产品级路由拓扑与确定性 YAML。

为什么这层要测：网关是唯一对外入口，生成件错了不是「一个接口 500」，而是**整站入口**级故障：
① 上游漏一个服务 = 该服务全部 502；多一个 = 把流量导到不存在的单元；
② 产品级路由与平台服务级路由重叠 = 谁先命中不确定，外部契约直接串味；
③ 拓扑 `disabled` 的域必须「不生成路由」而不是「生成了再拒」——否则停用域仍对外暴露；
④ 输出不确定 = Git 零漂移门禁失效，每次发布都带一份假 diff。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.edge.headers import GATEWAY_IDENTITY_HEADER, GATEWAY_IDENTITY_VALUE
from bms_core.services import gateway_catalog as gw
from bms_core.services.gateway_catalog import (
    API_PREFIX,
    FORWARD_AUTH_PLUGIN,
    GATEWAY_PATH_PREFIX,
    LOGIN_RATE_LIMIT_COUNT,
    LOGIN_ROUTE_ID,
    LOGIN_ROUTE_PRIORITY,
    ROUTE_HEADERS_SET,
    ROUTE_PLUGINS,
    RouteTarget,
    validate_route_topology,
)
from bms_core.services.module_registry import (
    ModuleRecord,
    ModuleStatus,
    ProductRouteRecord,
    ServiceGroup,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2653)


def _service(**fields: object) -> ModuleRecord:
    """造一条平台服务行（默认启用、非产品分组）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "svc",
            "name": "演示服务",
            "table_prefix": "svc_",
            "event_domain": "svc",
            "service_key": "svc",
            "service_group": ServiceGroup.FOUNDATION,
        }
    )
    base.update(fields.items())
    return ModuleRecord(**base)


def _product_service(**fields: object) -> ModuleRecord:
    """造一条产品分组服务行（默认启用）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "shop",
            "name": "商城服务",
            "table_prefix": "shop_",
            "event_domain": "shop",
            "service_key": "shop",
            "service_group": ServiceGroup.PRODUCT,
            "product_key": "biz",
        }
    )
    base.update(fields.items())
    return ModuleRecord(**base)


def _route(**fields: object) -> ProductRouteRecord:
    """造一条产品级路由映射。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"product_key": "biz", "domain": "dept", "service_key": "shop"}
    )
    base.update(fields.items())
    return ProductRouteRecord(**base)


def _topology(**entries: str) -> ConcurrentStableFrozenDict[str, RouteTarget]:
    """按「域 = 单元」造拓扑（值为空串时造空单元）。"""
    return ConcurrentStableFrozenDict({domain: RouteTarget(unit_key=unit) for domain, unit in entries.items()})


def _patch_catalog(
    monkeypatch: pytest.MonkeyPatch,
    modules: ConcurrentStableList[ModuleRecord],
    routes: ConcurrentStableList[ProductRouteRecord] | None = None,
) -> None:
    """把网关模块读到的三个运行期视图换成用例数据。"""
    product_routes = ConcurrentStableList() if routes is None else routes
    monkeypatch.setattr(gw, "service_catalog_view", lambda: modules)
    monkeypatch.setattr(gw, "product_routes_view", lambda: product_routes)
    monkeypatch.setattr(
        gw,
        "domain_service_view",
        lambda: ConcurrentStableDict({record.domain: record.service_key for record in product_routes}),
    )


class TestPluginFactories(UnitCase):
    """插件配置构造（限流 / 认证）与路由目标语义。"""

    def test_env_var_placeholder(self) -> None:
        assert gw.env_var("HOST", "redis") == "${{HOST:=redis}}"

    def test_rate_limit_plugin_uses_shared_redis(self) -> None:
        plugin = gw.rate_limit_plugin(count=5, window=30)

        assert plugin.get("count") == 5
        assert plugin.get("time_window") == 30
        assert plugin.get("policy") == "redis"
        assert plugin.get("key_type") == "var_combination"
        assert plugin.get("redis_port") == 6379
        assert plugin.get("rejected_code") == 429
        assert plugin.get("redis_host") == "${{GATEWAY_REDIS_HOST:=redis}}"

    def test_rate_limit_plugin_accepts_custom_key(self) -> None:
        plugin = gw.rate_limit_plugin(count=1, window=1, key="$remote_addr")

        assert plugin.get("key") == "$remote_addr"

    def test_forward_auth_plugin_points_to_introspect(self) -> None:
        plugin = gw.forward_auth_plugin()

        assert plugin.get("uri") == "http://${{GATEWAY_AUTH_HOST:=identity}}:8000/api/v1/auth/introspect"
        assert plugin.get("status_on_error") == 503
        assert plugin.get("timeout") == 3000
        request_headers: Any = plugin.get("request_headers")
        upstream_headers: Any = plugin.get("upstream_headers")
        assert "Authorization" in request_headers
        assert "X-User-Subject" in upstream_headers

    def test_route_target_enabled(self) -> None:
        assert RouteTarget(unit_key="svc").enabled is True
        assert RouteTarget(unit_key="svc", status="disabled").enabled is False


class TestServiceViews(UnitCase):
    """参与网关的服务视图。"""

    def test_gateway_services_include_product_group(self, monkeypatch: pytest.MonkeyPatch) -> None:
        modules: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [
                _service(),
                _product_service(),
                _service(module_key="plan", table_prefix="plan_", service_key="plan", status=ModuleStatus.PLANNED),
                _service(module_key="off", table_prefix="off_", service_key="off", status=ModuleStatus.DISABLED),
            ]
        )
        _patch_catalog(monkeypatch, modules)

        assert [item.service_key for item in gw.gateway_services()] == ["svc", "shop"]

    def test_platform_route_services_exclude_product_group(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]))

        assert [item.service_key for item in gw.platform_route_services()] == ["svc"]

    def test_route_prefix_and_upstream_node(self) -> None:
        assert gw.route_prefix("identity") == f"{GATEWAY_PATH_PREFIX}/identity/v1"
        assert gw.upstream_node("identity") == "identity:8000"


class TestUpstreams(UnitCase):
    """上游段：每启用服务一条 + 产品路由的部署单元。"""

    def test_one_upstream_per_enabled_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]))

        upstreams = gw.render_upstreams(ConcurrentStableList(), _topology())

        assert [item.get("id") for item in upstreams] == ["svc", "shop"]
        assert upstreams[0].get("type") == "roundrobin"
        assert upstreams[0].get("nodes") == {"svc:8000": 1}

    def test_merged_unit_added_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(
            [_route(domain="dept"), _route(domain="order")]
        )
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)
        topology = _topology(dept="merged", order="merged")

        upstreams = gw.render_upstreams(routes, topology)

        assert [item.get("id") for item in upstreams] == ["svc", "shop", "merged"]

    def test_missing_disabled_or_empty_unit_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(
            [
                _route(domain="missing"),
                _route(domain="off"),
                _route(domain="empty"),
            ]
        )
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)
        topology: ConcurrentStableFrozenDict[str, RouteTarget] = ConcurrentStableFrozenDict(
            {
                "off": RouteTarget(unit_key="merged", status=gw.ROUTE_TARGET_DISABLED),
                "empty": RouteTarget(unit_key=""),
            }
        )

        upstreams = gw.render_upstreams(routes, topology)

        assert [item.get("id") for item in upstreams] == ["svc", "shop"]


class TestServiceRoutes(UnitCase):
    """服务级路由：前缀重写、身份标记与插件。"""

    def test_route_shape_and_plugins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))

        routes = gw.render_routes()

        assert len(routes) == 1
        route = routes[0]
        assert route.get("id") == "route-svc"
        assert route.get("uris") == ["/api/svc/v1", "/api/svc/v1/*"]
        assert route.get("upstream_id") == "svc"
        plugins: Any = route.get("plugins")
        assert plugins.get("proxy-rewrite").get("regex_uri") == ["^/api/svc/v1(.*)$", f"{API_PREFIX}$1"]
        assert (
            plugins.get("proxy-rewrite").get("headers").get("set").get(GATEWAY_IDENTITY_HEADER)
            == GATEWAY_IDENTITY_VALUE
        )
        assert FORWARD_AUTH_PLUGIN in plugins
        assert plugins.get("limit-count").get("count") == 300
        assert plugins.get("prometheus") == {}

    def test_product_group_service_has_no_service_route(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]))

        assert [route.get("id") for route in gw.render_routes()] == ["route-svc"]

    def test_route_hooks_are_merged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))
        saved_headers = ConcurrentStableList(ROUTE_HEADERS_SET.to_list())
        saved_plugins = ConcurrentStableList(ROUTE_PLUGINS.to_list())
        saved_gray = ConcurrentStableList(gw.GRAY_TRAFFIC.to_list())
        ROUTE_HEADERS_SET.set("svc", ConcurrentStableDict({"X-Extra": "1"}))
        ROUTE_PLUGINS.set("svc", ConcurrentStableDict({"custom-plugin": ConcurrentStableDict({"on": True})}))
        gw.GRAY_TRAFFIC.set("svc", ConcurrentStableDict({"weighted_upstreams": []}))
        try:
            route = gw.render_routes()[0]
            plugins: Any = route.get("plugins")
            headers: Any = plugins.get("proxy-rewrite").get("headers").get("set")

            assert headers.get("X-Extra") == "1"
            assert headers.get(GATEWAY_IDENTITY_HEADER) == GATEWAY_IDENTITY_VALUE
            assert plugins.get("custom-plugin") == {"on": True}
            assert plugins.get("traffic-split") == {"weighted_upstreams": []}
        finally:
            for target, saved in (
                (ROUTE_HEADERS_SET, saved_headers),
                (ROUTE_PLUGINS, saved_plugins),
                (gw.GRAY_TRAFFIC, saved_gray),
            ):
                target.clear()
                for key, value in saved:
                    target.set(key, value)


class TestLoginRoutes(UnitCase):
    """认证敏感路径的独立限流路由。"""

    def test_absent_when_identity_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))

        assert gw.render_login_routes().to_list() == []

    def test_generated_with_stricter_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(
            monkeypatch,
            ConcurrentStableList([_service(module_key="identity", table_prefix="identity_", service_key="identity")]),
        )

        routes = gw.render_login_routes()

        assert len(routes) == 1
        route = routes[0]
        assert route.get("id") == LOGIN_ROUTE_ID
        assert route.get("priority") == LOGIN_ROUTE_PRIORITY
        assert route.get("upstream_id") == "identity"
        uris: Any = route.get("uris")
        assert "/api/identity/v1/auth/login" in uris
        plugins: Any = route.get("plugins")
        assert plugins.get("limit-count").get("count") == LOGIN_RATE_LIMIT_COUNT


class TestGlobalRulesAndMetadata(UnitCase):
    """全局规则与插件元数据。"""

    def test_global_rules_strip_headers_and_restore_real_ip(self) -> None:
        rules = gw.render_global_rules()

        assert [rule.get("id") for rule in rules] == ["edge-sanitize", "edge-real-ip"]
        sanitize: Any = rules[0].get("plugins")
        remove: Any = sanitize.get("proxy-rewrite").get("headers").get("remove")
        assert remove
        real_ip_rule: Any = rules[1].get("plugins")
        real_ip: Any = real_ip_rule.get("real-ip")
        assert real_ip.get("source") == "http_x_real_ip"
        assert real_ip.get("trusted_addresses") == ["${{GATEWAY_TRUSTED_CIDR:=172.16.0.0/12}}"]

    def test_plugin_metadata_rate_limit_headers(self) -> None:
        metadata = gw.render_plugin_metadata()

        assert metadata[0].get("id") == "limit-count"
        assert metadata[0].get("limit_header") == "X-RateLimit-Limit"


class TestProductRoutes(UnitCase):
    """产品级路由与拓扑校验。"""

    def test_product_route_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList([_route()])
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)

        rendered = gw.render_product_routes(routes, _topology(dept="merged"))

        assert len(rendered) == 1
        route = rendered[0]
        assert route.get("id") == "route-biz-dept"
        assert route.get("uris") == ["/api/biz/v1/dept", "/api/biz/v1/dept/*"]
        assert route.get("upstream_id") == "merged"

    def test_product_route_skips_disabled_or_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(
            [_route(domain="off"), _route(domain="dept", service_key="not-enabled")]
        )
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)
        topology: ConcurrentStableFrozenDict[str, RouteTarget] = ConcurrentStableFrozenDict(
            {
                "off": RouteTarget(unit_key="merged", status=gw.ROUTE_TARGET_DISABLED),
                "dept": RouteTarget(unit_key="merged"),
            }
        )

        assert gw.render_product_routes(routes, topology).to_list() == []

    def test_missing_topology_row_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList([_route(domain="dept")])
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)

        with pytest.raises(CatalogError) as caught:
            gw.render_product_routes(routes, _topology())

        assert "业务域未在部署拓扑登记" in str(caught.value)

    def test_empty_unit_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList([_route(domain="dept")])
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)

        with pytest.raises(CatalogError) as caught:
            gw.render_product_routes(routes, _topology(dept=""))

        assert "未指定部署单元" in str(caught.value)

    def test_overlapping_platform_prefix_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(
            [_route(product_key="svc", domain="dept")]
        )
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)

        with pytest.raises(CatalogError) as caught:
            gw.render_product_routes(routes, _topology(dept="svc"))

        assert "重叠" in str(caught.value)

    def test_default_topology_derived_from_domain_view(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))

        upstreams = gw.render_upstreams()

        assert [item.get("id") for item in upstreams] == ["svc"]

    def test_route_targets_from_rows(self) -> None:
        topology = gw.route_targets_from_rows(
            [("dept", "merged", ""), ("", "ignored", "enabled"), ("dept", "svc", "disabled")]
        )

        dept: Any = topology.get("dept")
        assert dept.unit_key == "svc"
        assert dept.enabled is False
        assert topology.get("ignored") is None

    def test_validate_route_topology_reports_all(self, monkeypatch: pytest.MonkeyPatch) -> None:
        routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(
            [_route(domain="missing"), _route(domain="empty")]
        )
        _patch_catalog(monkeypatch, ConcurrentStableList([_service(), _product_service()]), routes)

        errors = validate_route_topology(routes, _topology(empty=""))

        assert any("业务域未在部署拓扑登记" in item for item in errors)
        assert any("未指定部署单元" in item for item in errors)


class TestConfigAssembly(UnitCase):
    """完整配置与确定性 YAML。"""

    def test_config_sections_and_yaml_trailer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))

        config = gw.render_apisix_config(ConcurrentStableList(), _topology())
        text = gw.render_apisix_yaml(ConcurrentStableList(), _topology())

        assert set(config.keys()) == {"upstreams", "routes", "global_rules", "plugin_metadata"}
        assert text.endswith("#END\n")
        assert text == gw.render_apisix_yaml(ConcurrentStableList(), _topology())
        assert text.startswith("# 本文件由 backend/ops/gateway_config.py render 生成")

    def test_yaml_scalars_and_containers(self) -> None:
        value: Any = ConcurrentStableDict(
            {
                "plain": "abc",
                "dotted": "a.b-c",
                "quoted": "含空格 值",
                "apostrophe": "it's",
                "none": None,
                "yes": True,
                "no": False,
                "int": 7,
                "float": 1.5,
                "empty_map": ConcurrentStableDict(),
                "empty_seq": ConcurrentStableList(),
                "nested": ConcurrentStableDict({"inner": ConcurrentStableList([1, "two"])}),
                "list_of_maps": ConcurrentStableList([ConcurrentStableDict({"k": "v"}), ConcurrentStableDict()]),
                "list_of_lists": ConcurrentStableList([ConcurrentStableList(), ConcurrentStableList([1])]),
                "bad key": "ok",
            }
        )

        text = gw.dump_yaml(value)

        assert "plain: abc" in text
        assert "dotted: a.b-c" in text
        assert "quoted: '含空格 值'" in text
        assert "apostrophe: 'it''s'" in text
        assert "none: null" in text
        assert "yes: true" in text
        assert "no: false" in text
        assert "int: 7" in text
        assert "float: 1.5" in text
        assert "empty_map: {}" in text
        assert "empty_seq: []" in text
        assert "  - 1" in text
        assert "  - two" in text
        assert "- k: v" in text
        assert "- {}" in text
        assert "- []" in text
        assert "'bad key': ok" in text

    def test_yaml_sequence_at_top_level(self) -> None:
        assert gw.dump_yaml(ConcurrentStableList([1, "a"])) == "- 1\n- a"

    def test_yaml_rejects_unsupported_value(self) -> None:
        with pytest.raises(TypeError):
            gw.dump_yaml(object())

    def test_yaml_stringifies_unknown_nested_scalar(self) -> None:
        text = gw.dump_yaml(ConcurrentStableDict({"bad": object()}))

        assert text.startswith("bad: '")


class TestServiceDiscoveryGuard(UnitCase):
    """服务发现护栏：上游节点与限流 redis_host 不得为 IP 字面量。"""

    def test_clean_config_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_catalog(monkeypatch, ConcurrentStableList([_service()]))

        assert gw.validate_service_discovery(gw.render_apisix_config(ConcurrentStableList(), _topology())) == []

    def test_ip_node_reported(self) -> None:
        config: Any = ConcurrentStableDict(
            {"upstreams": ConcurrentStableList([ConcurrentStableDict({"id": "bad", "nodes": {"10.0.0.1:8000": 1}})])}
        )

        violations = gw.validate_service_discovery(config)

        assert violations.to_list() == ["上游 bad 节点为硬编码 IP：10.0.0.1:8000"]

    def test_ip_redis_host_reported(self) -> None:
        config: Any = ConcurrentStableDict(
            {
                "routes": ConcurrentStableList(
                    [
                        ConcurrentStableDict(
                            {
                                "id": "route-bad",
                                "plugins": ConcurrentStableDict(
                                    {"limit-count": ConcurrentStableDict({"redis_host": "192.168.0.1"})}
                                ),
                            }
                        )
                    ]
                )
            }
        )

        violations = gw.validate_service_discovery(config)

        assert violations.to_list() == ["路由 route-bad 限流 redis_host 为硬编码 IP：192.168.0.1"]

    def test_route_without_limit_count_is_skipped(self) -> None:
        config: Any = ConcurrentStableDict(
            {
                "routes": ConcurrentStableList(
                    [ConcurrentStableDict({"id": "route-plain", "plugins": ConcurrentStableDict({"prometheus": {}})})]
                )
            }
        )

        assert gw.validate_service_discovery(config).to_list() == []

    def test_non_mapping_entries_are_skipped(self) -> None:
        config: Any = ConcurrentStableDict(
            {
                "upstreams": ConcurrentStableList(["坏值", ConcurrentStableDict({"id": "no-nodes"})]),
                "routes": ConcurrentStableList(["坏值", ConcurrentStableDict({"id": "no-plugins"})]),
            }
        )

        assert gw.validate_service_discovery(config).to_list() == []
