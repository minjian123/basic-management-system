"""服务公开契约（Kiwi 2649）：启用视图、确定性渲染、契约校验与三类路由 / schema 断言。

为什么这层要测：`deploy/contracts/*.json` 是前后端与 K8s 网关的共同事实源，
这里的判定就是 CI 的零漂移门禁——判宽了漏掉契约塌陷（前端类型退化成 `unknown`），
判严了每次生成都「有差异」从而被人为忽略：
① 渲染必须**确定性**（同输入同文本），否则 Git 比对天天误报；
② 版本校验必须是「与登记值一致」，不是「像 semver 就算过」；
③ 路由覆盖与不可见白名单是「业务端点不得偷偷移出公开契约」的唯一机器约束。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.services import service_contract as contract
from bms_core.services.module_registry import ModuleRecord, ModuleStatus, ServiceGroup
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2649)


def _record(**fields: object) -> ModuleRecord:
    """造一条服务登记行（默认合法：平台地基服务）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "demo",
            "name": "演示服务",
            "table_prefix": "demo_",
            "event_domain": "demo",
            "service_key": "demo",
            "service_group": ServiceGroup.FOUNDATION,
            "contract_version": "1.0.0",
        }
    )
    base.update(fields.items())
    return ModuleRecord(**base)


def _openapi(**fields: object) -> Any:
    """造一份最小 OpenAPI 映射。"""
    base: Any = ConcurrentStableDict(
        {
            "openapi": "3.1.0",
            "info": ConcurrentStableDict({"title": "演示服务", "version": "1.0.0"}),
            "paths": ConcurrentStableDict({"/api/v1/demo": ConcurrentStableDict()}),
        }
    )
    base.update(fields.items())
    return base


class TestEnabledServiceView(UnitCase):
    """启用服务视图（有服务键 + enabled + 非产品分组）。"""

    def test_enabled_records_exclude_product_group(self) -> None:
        keys = [record.service_key for record in contract.enabled_service_records()]

        assert keys
        assert "pur" not in keys
        groups = {
            item.service_group
            for item in contract.SERVICE_CATALOG
            if item.service_key is not None and item.service_key in keys
        }
        assert ServiceGroup.PRODUCT not in groups

    def test_enabled_records_skip_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [
                _record(module_key="on", service_key="on", table_prefix="on_", event_domain="on"),
                _record(
                    module_key="off",
                    service_key="off",
                    table_prefix="off_",
                    event_domain="off",
                    status=ModuleStatus.DISABLED,
                ),
                _record(module_key="nokey", service_key=None, table_prefix="nokey_", event_domain="nokey"),
            ]
        )
        monkeypatch.setattr(contract, "SERVICE_CATALOG", records)

        assert [item.service_key for item in contract.enabled_service_records()] == ["on"]

    def test_service_enabled_true_for_enabled_key(self) -> None:
        assert contract.service_enabled("platform") is True

    def test_service_enabled_false_for_unknown_key(self) -> None:
        assert contract.service_enabled("no-such-service") is False

    def test_service_enabled_false_for_disabled_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [
                _record(
                    module_key="off",
                    service_key="off",
                    table_prefix="off_",
                    event_domain="off",
                    status=ModuleStatus.DISABLED,
                )
            ]
        )
        monkeypatch.setattr(contract, "service_catalog_view", lambda: records)

        assert contract.service_enabled("off") is False
        assert contract.service_state("off") == "disabled"

    def test_service_enabled_accepts_registered_product_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """产品分组服务行进入合并视图即可寻址（07B `02_07`：不再只认平台静态常量）。"""
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            (
                _record(
                    module_key="demo",
                    service_key="demo",
                    table_prefix="demo_",
                    event_domain="demo",
                    service_group=ServiceGroup.PRODUCT,
                    product_key="demo",
                    status=ModuleStatus.ENABLED,
                ),
            )
        )
        monkeypatch.setattr(contract, "service_catalog_view", lambda: records)

        assert contract.service_enabled("demo") is True
        assert contract.service_state("demo") == "enabled"
        # 公开契约快照仍只含平台服务：产品契约由产品仓自持
        assert "demo" not in [item.service_key for item in contract.enabled_service_records()]

    def test_service_state_unregistered(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """目录无该服务键 → `unregistered`（编排据此报「未登记」档）。"""
        monkeypatch.setattr(contract, "service_catalog_view", lambda: ConcurrentStableList())

        assert contract.service_state("ghost") == "unregistered"
        assert contract.service_enabled("ghost") is False


class TestContractRendering(UnitCase):
    """契约文件名与确定性渲染。"""

    def test_contract_file_name(self) -> None:
        assert contract.contract_file_name("identity") == "identity.json"

    def test_render_is_deterministic_and_sorted(self) -> None:
        openapi = _openapi(zeta=1, alpha=2)

        first = contract.render_contract_json(openapi)
        second = contract.render_contract_json(openapi)

        assert first == second
        assert first.endswith("\n")
        assert first.index('"alpha"') < first.index('"zeta"')
        assert "  " in first

    def test_render_keeps_non_ascii(self) -> None:
        text = contract.render_contract_json(_openapi(description="中文说明"))

        assert "中文说明" in text


class TestContractValidation(UnitCase):
    """契约结构与版本校验。"""

    def test_valid_contract_has_no_errors(self) -> None:
        assert contract.validate_contract("demo", _openapi(), _record()) == []

    def test_missing_openapi_version(self) -> None:
        openapi = _openapi()
        openapi.pop("openapi")

        errors = contract.validate_contract("demo", openapi, _record())

        assert any("缺少 openapi 版本字段" in item for item in errors)

    def test_missing_info_section(self) -> None:
        openapi = _openapi()
        openapi.pop("info")

        errors = contract.validate_contract("demo", openapi, _record())

        assert any("缺少 info 段" in item for item in errors)

    def test_info_is_not_mapping(self) -> None:
        errors = contract.validate_contract("demo", _openapi(info="坏值"), _record())

        assert any("缺少 info 段" in item for item in errors)

    def test_empty_title(self) -> None:
        openapi = _openapi(info=ConcurrentStableDict({"title": "", "version": "1.0.0"}))

        errors = contract.validate_contract("demo", openapi, _record())

        assert any("info.title 为空" in item for item in errors)

    def test_version_mismatch(self) -> None:
        openapi = _openapi(info=ConcurrentStableDict({"title": "演示服务", "version": "2.0.0"}))

        errors = contract.validate_contract("demo", openapi, _record())

        assert any("契约版本不一致" in item for item in errors)

    def test_missing_paths(self) -> None:
        openapi = _openapi()
        openapi.pop("paths")

        errors = contract.validate_contract("demo", openapi, _record())

        assert any("paths 为空" in item for item in errors)

    def test_empty_paths(self) -> None:
        errors = contract.validate_contract("demo", _openapi(paths=ConcurrentStableDict()), _record())

        assert any("paths 为空" in item for item in errors)


class TestSchemaAssertions(UnitCase):
    """空 schema 与成功响应引用型 schema 缺口。"""

    def test_empty_component_schema_reported_sorted(self) -> None:
        openapi = _openapi(
            components=ConcurrentStableDict(
                {
                    "schemas": ConcurrentStableDict(
                        {
                            "Zeta": ConcurrentStableDict(),
                            "Alpha": ConcurrentStableDict(),
                            "Filled": ConcurrentStableDict({"type": "object"}),
                        }
                    )
                }
            )
        )

        assert contract.empty_schema_entries(openapi).to_list() == ["Alpha", "Zeta"]

    def test_component_schemas_missing_or_not_mapping(self) -> None:
        assert contract.empty_schema_entries(_openapi()) == []
        assert contract.empty_schema_entries(_openapi(components="坏值")) == []
        assert contract.empty_schema_entries(_openapi(components=ConcurrentStableDict({"schemas": "坏值"}))) == []

    def test_response_schema_resolved(self) -> None:
        openapi = _openapi(
            components=ConcurrentStableDict({"schemas": ConcurrentStableDict({"Demo": {"type": "object"}})}),
            paths=ConcurrentStableDict(
                {
                    "/x": ConcurrentStableDict(
                        {
                            "get": ConcurrentStableDict(
                                {
                                    "responses": ConcurrentStableDict(
                                        {
                                            "200": ConcurrentStableDict(
                                                {
                                                    "content": ConcurrentStableDict(
                                                        {
                                                            "application/json": ConcurrentStableDict(
                                                                {"schema": ConcurrentStableDict({"$ref": "#/c/Demo"})}
                                                            )
                                                        }
                                                    )
                                                }
                                            )
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            ),
        )

        assert contract.response_schema_gaps(openapi) == []

    def test_response_schema_unresolved(self) -> None:
        openapi = _openapi(
            paths=ConcurrentStableDict(
                {
                    "/x": ConcurrentStableDict(
                        {
                            "post": ConcurrentStableDict(
                                {
                                    "responses": ConcurrentStableDict(
                                        {
                                            "201": ConcurrentStableDict(
                                                {
                                                    "content": ConcurrentStableDict(
                                                        {
                                                            "application/json": ConcurrentStableDict(
                                                                {
                                                                    "schema": ConcurrentStableDict(
                                                                        {"$ref": "#/c/Missing"}
                                                                    )
                                                                }
                                                            )
                                                        }
                                                    )
                                                }
                                            )
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            )
        )

        gaps = contract.response_schema_gaps(openapi)

        assert gaps.to_list() == ["POST /x [201]：响应 schema 引用未解析（#/c/Missing）"]

    def test_response_schema_empty_target(self) -> None:
        openapi = _openapi(
            components=ConcurrentStableDict({"schemas": ConcurrentStableDict({"Empty": ConcurrentStableDict()})}),
            paths=ConcurrentStableDict(
                {
                    "/x": ConcurrentStableDict(
                        {
                            "get": ConcurrentStableDict(
                                {
                                    "responses": ConcurrentStableDict(
                                        {
                                            "2XX": ConcurrentStableDict(
                                                {
                                                    "content": ConcurrentStableDict(
                                                        {
                                                            "application/json": ConcurrentStableDict(
                                                                {"schema": ConcurrentStableDict({"$ref": "#/c/Empty"})}
                                                            )
                                                        }
                                                    )
                                                }
                                            )
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            ),
        )

        assert contract.response_schema_gaps(openapi).to_list() == ["GET /x [2XX]：响应 schema 引用目标为空（Empty）"]

    def test_response_schema_inline_is_not_judged(self) -> None:
        openapi = _openapi(
            paths=ConcurrentStableDict(
                {
                    "/x": ConcurrentStableDict(
                        {
                            "get": ConcurrentStableDict(
                                {
                                    "responses": ConcurrentStableDict(
                                        {
                                            "200": ConcurrentStableDict(
                                                {
                                                    "content": ConcurrentStableDict(
                                                        {
                                                            "application/json": ConcurrentStableDict(
                                                                {"schema": ConcurrentStableDict({"type": "object"})}
                                                            )
                                                        }
                                                    )
                                                }
                                            )
                                        }
                                    )
                                }
                            )
                        }
                    )
                }
            )
        )

        assert contract.response_schema_gaps(openapi) == []

    def test_non_success_and_non_mapping_responses_skipped(self) -> None:
        openapi = _openapi(
            paths=ConcurrentStableDict(
                {
                    "/x": ConcurrentStableDict(
                        {
                            "get": ConcurrentStableDict(
                                {
                                    "responses": ConcurrentStableDict(
                                        {
                                            "400": ConcurrentStableDict(
                                                {
                                                    "content": ConcurrentStableDict(
                                                        {
                                                            "application/json": ConcurrentStableDict(
                                                                {
                                                                    "schema": ConcurrentStableDict(
                                                                        {"$ref": "#/c/Missing"}
                                                                    )
                                                                }
                                                            )
                                                        }
                                                    )
                                                }
                                            ),
                                            "200": "坏值",
                                        }
                                    )
                                }
                            ),
                            "post": "坏值",
                        }
                    )
                }
            )
        )

        assert contract.response_schema_gaps(openapi) == []


class TestRouteAssertions(UnitCase):
    """路由树展开、覆盖缺口与不可见路由白名单。"""

    def test_route_entries_follow_lazy_candidates_and_nested_routes(self) -> None:
        lazy = SimpleNamespace(
            effective_candidates=lambda: ConcurrentStableList([SimpleNamespace(path="/lazy", include_in_schema=True)])
        )
        nested = SimpleNamespace(routes=[SimpleNamespace(path="/nested", include_in_schema=False)])
        leaf = SimpleNamespace(path="/leaf", include_in_schema=True)
        ignored = SimpleNamespace(path="/ignored", include_in_schema="yes")
        no_path = SimpleNamespace(include_in_schema=True)
        app = SimpleNamespace(routes=[lazy, nested, leaf, ignored, no_path])

        visible, invisible = contract.service_route_sets(app)

        assert visible.to_list() == ["/lazy", "/leaf"]
        assert invisible.to_list() == ["/nested"]

    def test_service_route_sets_without_routes_attribute(self) -> None:
        visible, invisible = contract.service_route_sets(SimpleNamespace())

        assert visible.to_list() == [] and invisible.to_list() == []

    def test_route_coverage_gaps_sorted(self) -> None:
        gaps = contract.route_coverage_gaps(
            ConcurrentStableSet({"/b", "/a", "/ok"}),
            ConcurrentStableSet({"/ok"}),
        )

        assert gaps.to_list() == ["/a", "/b"]

    def test_hidden_route_violations_default_whitelist(self) -> None:
        violations = contract.hidden_route_violations(ConcurrentStableSet({"/docs", "/api/v1/business", "/metrics"}))

        assert violations.to_list() == ["/api/v1/business"]

    def test_hidden_route_violations_custom_whitelist(self) -> None:
        violations = contract.hidden_route_violations(
            ConcurrentStableSet({"/docs", "/internal"}),
            whitelist=ConcurrentStableSet({"/internal"}),
        )

        assert violations.to_list() == ["/docs"]
