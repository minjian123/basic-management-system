"""服务目录校验与接库对账（Kiwi 2651）：形态、唯一性、产品路由、产品档案与契约版本。

为什么这层要测：这是「声明 → 库 → 各进程」链上唯一的双向闸门，判错的方向只有两种，
两种都是事故：
① 判宽：非法行写进库，随后每个进程启动校验都拒启（一次污染全站）；
② 判严：把「别的产品的规划行」算进本进程的缺行基准，产品进程永远起不来。
另外契约版本只按**主版本**兼容（次版本可独立演进），写成全等会让任一服务的次版本升级卡住全站发布。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any

import pytest

from bms_core.application import _scope_product_routes
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.services import module_registry as reg
from bms_core.services.module_registry import (
    ModuleRecord,
    ModuleRegistry,
    ModuleStatus,
    ProductRecord,
    ProductRegistry,
    ProductRouteRecord,
    ProductStatus,
    ServiceGroup,
    validate_catalog,
    validate_module_record,
    validate_product_routes,
    validate_product_service_records,
    validate_products,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2651)


def _module(**fields: object) -> ModuleRecord:
    """造一条默认合法的产品服务行（归属 biz）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "demo",
            "name": "演示模块",
            "table_prefix": "demo_",
            "event_domain": "demo",
            "service_key": "demo",
            "service_group": ServiceGroup.PRODUCT,
            "product_key": "biz",
            "build_batch": 3,
            "service_version": "1.0.0",
            "contract_version": "1.0.0",
        }
    )
    base.update(fields.items())
    return ModuleRecord(**base)


def _product(**fields: object) -> ProductRecord:
    """造一条默认合法的产品档案。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict({"product_key": "biz", "name": "企业运营管理"})
    base.update(fields.items())
    return ProductRecord(**base)


def _route(**fields: object) -> ProductRouteRecord:
    """造一条默认合法的产品级路由。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"product_key": "biz", "domain": "dept", "service_key": "demo"}
    )
    base.update(fields.items())
    return ProductRouteRecord(**base)


class TestModuleRecordValidation(UnitCase):
    """单条服务行的形态 / 分组 / 版本 / 产品归属。"""

    def _errors(self, **fields: object) -> ConcurrentStableList[str]:
        return validate_module_record(_module(**fields), ConcurrentStableSet({"biz"}))

    def test_valid_record_passes(self) -> None:
        assert self._errors() == []

    def test_invalid_module_key(self) -> None:
        assert any("module_key 非法" in item for item in self._errors(module_key="Demo"))

    def test_invalid_service_key(self) -> None:
        assert any("service_key 非法" in item for item in self._errors(service_key="Demo"))

    def test_missing_service_key_is_allowed(self) -> None:
        assert self._errors(service_key=None) == []

    def test_invalid_table_prefix(self) -> None:
        assert any("table_prefix 非法" in item for item in self._errors(table_prefix="demo"))

    def test_table_prefix_must_start_with_module_key(self) -> None:
        assert any("首段与 module_key 不一致" in item for item in self._errors(table_prefix="other_"))

    def test_errcode_segment_must_be_two_digits(self) -> None:
        assert any("errcode_segment 非法" in item for item in self._errors(errcode_segment="7"))

    def test_errcode_segment_must_be_positive(self) -> None:
        assert any("errcode_segment 非法" in item for item in self._errors(errcode_segment="00"))

    def test_errcode_segment_none_is_allowed(self) -> None:
        assert self._errors(errcode_segment=None) == []

    def test_invalid_event_domain(self) -> None:
        assert any("event_domain 非法" in item for item in self._errors(event_domain="Demo"))

    def test_invalid_service_group(self) -> None:
        assert any("service_group 非法" in item for item in self._errors(service_group="bad"))

    def test_build_batch_out_of_range(self) -> None:
        assert any("build_batch 越界" in item for item in self._errors(build_batch=4))
        assert any("build_batch 越界" in item for item in self._errors(build_batch=-1))

    def test_invalid_service_version(self) -> None:
        assert any("service_version 非 semver" in item for item in self._errors(service_version="1.0"))

    def test_invalid_contract_version(self) -> None:
        assert any("contract_version 非 semver" in item for item in self._errors(contract_version="x"))

    def test_product_group_requires_product_key(self) -> None:
        assert any("产品分组缺 product_key" in item for item in self._errors(product_key=None))

    def test_product_key_must_be_registered(self) -> None:
        assert any("product_key 未登记" in item for item in self._errors(product_key="nope"))

    def test_non_product_group_must_not_declare_product_key(self) -> None:
        errors = self._errors(service_group=ServiceGroup.CAPABILITY, module_key="demo")

        assert any("非产品分组不应有 product_key" in item for item in errors)


class TestModuleRegistry(UnitCase):
    """清单视图、筛选与唯一性校验。"""

    def test_default_init_uses_merged_view(self) -> None:
        registry = ModuleRegistry()

        assert len(registry.catalog_records()) == len(reg.service_catalog_view())

    def test_custom_init_and_returns_copy(self) -> None:
        source: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])
        registry = ModuleRegistry(source, [_product()], ConcurrentStableList())

        records = registry.catalog_records()
        records.add(_module(module_key="extra"))

        assert [item.module_key for item in registry.catalog_records()] == ["demo"]
        assert len(source) == 1

    def test_event_domains_dedupes(self) -> None:
        registry = ModuleRegistry(
            ConcurrentStableList([_module(), _module(module_key="demo2", table_prefix="demo2_", service_key="demo2")]),
            [_product()],
            ConcurrentStableList(),
        )

        assert registry.event_domains().to_list() == ["demo"]

    def test_list_modules_filters(self) -> None:
        registry = ModuleRegistry(
            ConcurrentStableList(
                [
                    _module(),
                    _module(
                        module_key="plan",
                        table_prefix="plan_",
                        event_domain="plan",
                        service_key="plan",
                        status=ModuleStatus.PLANNED,
                    ),
                    _module(
                        module_key="cap",
                        table_prefix="cap_",
                        event_domain="cap",
                        service_key="cap",
                        service_group=ServiceGroup.CAPABILITY,
                        product_key=None,
                    ),
                ]
            ),
            [_product()],
            ConcurrentStableList(),
        )

        assert [item.module_key for item in registry.list_modules()] == ["demo", "plan", "cap"]
        assert [item.module_key for item in registry.list_modules(status="planned")] == ["plan"]
        assert [item.module_key for item in registry.list_modules(group="capability")] == ["cap"]
        assert [item.module_key for item in registry.list_modules(status="enabled", group="product")] == ["demo"]

    def test_validate_passes_for_clean_catalog(self) -> None:
        registry = ModuleRegistry(ConcurrentStableList([_module()]), [_product()], ConcurrentStableList())

        assert registry.validate() == []

    def test_validate_reports_duplicate_elements(self) -> None:
        registry = ModuleRegistry(
            ConcurrentStableList(
                [
                    _module(errcode_segment="77"),
                    _module(module_key="demo", table_prefix="demo_", errcode_segment="77"),
                ]
            ),
            [_product()],
            ConcurrentStableList(),
        )

        errors = registry.validate()

        assert any("module_key 重复" in item for item in errors)
        assert any("table_prefix 重复" in item for item in errors)
        assert any("event_domain 重复" in item for item in errors)
        assert any("service_key 重复" in item for item in errors)
        assert any("errcode_segment 重复" in item for item in errors)

    def test_validate_includes_product_route_errors(self) -> None:
        registry = ModuleRegistry(
            ConcurrentStableList([_module()]),
            [_product()],
            ConcurrentStableList([_route(domain="Bad")]),
        )

        assert any("域段非法" in item for item in registry.validate())


class TestProductRegistry(UnitCase):
    """产品档案校验与筛选。"""

    def test_list_products_filters(self) -> None:
        registry = ProductRegistry(
            ConcurrentStableList([_product(), _product(product_key="cw", status=ProductStatus.RETIRED)])
        )

        assert [item.product_key for item in registry.list_products()] == ["biz", "cw"]
        assert [item.product_key for item in registry.list_products(status="retired")] == ["cw"]

    def test_validate_passes(self) -> None:
        assert ProductRegistry(ConcurrentStableList([_product()])).validate() == []

    def test_invalid_product_key(self) -> None:
        errors = ProductRegistry(ConcurrentStableList([_product(product_key="Biz")])).validate()

        assert any("product_key 非法" in item for item in errors)

    def test_blank_name(self) -> None:
        assert any(
            "name 为空" in item for item in ProductRegistry(ConcurrentStableList([_product(name="  ")])).validate()
        )

    def test_invalid_status(self) -> None:
        errors = ProductRegistry(ConcurrentStableList([_product(status="gone")])).validate()

        assert any("status 非法" in item for item in errors)

    def test_empty_frontend_source(self) -> None:
        errors = ProductRegistry(ConcurrentStableList([_product(frontend_package_source="")])).validate()

        assert any("frontend_package_source 为空串" in item for item in errors)

    def test_duplicate_product_key(self) -> None:
        errors = ProductRegistry(ConcurrentStableList([_product(), _product()])).validate()

        assert any("product_key 重复" in item for item in errors)


class TestValidateProducts(UnitCase):
    """产品档案接库对账（库内校验 + 双向对账）。"""

    def test_clean_pair_passes(self) -> None:
        catalog: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product()])

        assert validate_products(catalog, ConcurrentStableList([_product()])) == []

    def test_missing_row_in_db(self) -> None:
        catalog: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product()])

        errors = validate_products(catalog, ConcurrentStableList())

        assert any("库中缺登记行：biz" in item for item in errors)

    def test_row_outside_catalog(self) -> None:
        catalog: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product()])
        records: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product(), _product(product_key="extra")])

        errors = validate_products(catalog, records)

        assert any("库中登记行不在清单：extra" in item for item in errors)

    def test_field_drift(self) -> None:
        catalog: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product()])
        records: ConcurrentStableList[ProductRecord] = ConcurrentStableList([_product(name="改名")])

        errors = validate_products(catalog, records)

        assert any("name 与清单不一致" in item for item in errors)


class TestProductRouteValidation(UnitCase):
    """产品级路由映射校验。"""

    def _errors(
        self, *routes: ProductRouteRecord, modules: ConcurrentStableList[ModuleRecord] | None = None
    ) -> ConcurrentStableList[str]:
        catalog: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([modules[0]] if modules else [_module()])
        return validate_product_routes(ConcurrentStableList(routes), catalog, ConcurrentStableList([_product()]))

    def test_valid_route_passes(self) -> None:
        assert self._errors(_route()) == []

    def test_invalid_domain(self) -> None:
        assert any("域段非法" in item for item in self._errors(_route(domain="Dept")))

    def test_invalid_service_key(self) -> None:
        assert any("service_key 非法" in item for item in self._errors(_route(service_key="Demo")))

    def test_product_not_registered(self) -> None:
        assert any("product_key 未登记" in item for item in self._errors(_route(product_key="nope")))

    def test_target_service_not_registered(self) -> None:
        errors = self._errors(_route(service_key="ghost"))

        assert any("目标服务未登记" in item for item in errors)
        assert len(errors) == 1

    def test_target_service_not_product_group(self) -> None:
        module = _module(service_group=ServiceGroup.CAPABILITY, product_key=None)

        assert any(
            "目标服务非产品分组" in item for item in self._errors(_route(), modules=ConcurrentStableList([module]))
        )

    def test_product_ownership_drift(self) -> None:
        module = _module(product_key="cw")

        assert any(
            "目标服务产品归属不一致" in item for item in self._errors(_route(), modules=ConcurrentStableList([module]))
        )

    def test_target_service_disabled(self) -> None:
        module = _module(status=ModuleStatus.DISABLED)

        assert any("目标服务已停用" in item for item in self._errors(_route(), modules=ConcurrentStableList([module])))

    def test_duplicate_domain_and_service_key(self) -> None:
        errors = self._errors(_route(), _route(service_key="demo"))

        assert any("产品级路由 domain 重复：dept" in item for item in errors)
        assert any("产品级路由 service_key 重复：demo" in item for item in errors)


class TestProductServiceRecords(UnitCase):
    """产品服务装配注入清单校验（fail-closed）。"""

    def test_empty_records_rejected(self) -> None:
        errors = validate_product_service_records(ConcurrentStableList(), service_key="demo", product_key="biz")

        assert len(errors) == 1
        assert "返回空清单" in errors[0]

    def test_non_product_group_rejected(self) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [_module(service_group=ServiceGroup.CAPABILITY, product_key=None)]
        )

        errors = validate_product_service_records(records, service_key="demo", product_key="biz")

        assert any("须为产品分组" in item for item in errors)

    def test_product_mismatch_rejected(self) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module(product_key="cw")])

        errors = validate_product_service_records(records, service_key="demo", product_key="biz")

        assert any("产品归属与声明不一致" in item for item in errors)

    def test_running_service_must_be_declared(self) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])

        errors = validate_product_service_records(records, service_key="other", product_key="biz")

        assert any("运行服务未在注入清单登记：other" in item for item in errors)

    def test_clean_records_pass(self) -> None:
        records: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])

        assert validate_product_service_records(records, service_key="demo", product_key="biz") == []


class TestValidateCatalog(UnitCase):
    """接库服务目录校验：双向对账与运行服务契约版本。"""

    def _validate(
        self,
        catalog: ConcurrentStableList[ModuleRecord],
        records: ConcurrentStableList[ModuleRecord],
        **kwargs: Any,
    ) -> ConcurrentStableList[str]:
        options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"products": ConcurrentStableList([_product()]), "routes": ConcurrentStableList()}
        )
        options.update(kwargs.items())
        return validate_catalog(catalog, records, **options)

    def test_clean_pair_passes(self) -> None:
        rows: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])

        assert self._validate(rows, ConcurrentStableList([_module()])) == []

    def test_row_outside_catalog(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module(), _module(module_key="extra", table_prefix="extra_", service_key="extra")]),
        )

        assert any("库中登记行不在清单：extra" in item for item in errors)

    def test_missing_row(self) -> None:
        errors = self._validate(ConcurrentStableList([_module()]), ConcurrentStableList())

        assert any("库中缺登记行：demo" in item for item in errors)

    def test_planned_platform_row_is_not_required(self) -> None:
        catalog: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [
                _module(
                    module_key="wf",
                    table_prefix="wf_",
                    event_domain="wf",
                    service_key="workflow",
                    service_group=ServiceGroup.CAPABILITY,
                    product_key=None,
                    status=ModuleStatus.PLANNED,
                )
            ]
        )

        assert self._validate(catalog, ConcurrentStableList()) == []

    def test_planned_product_row_is_still_required(self) -> None:
        catalog: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module(status=ModuleStatus.PLANNED)])

        errors = self._validate(catalog, ConcurrentStableList())

        assert any("库中缺登记行：demo" in item for item in errors)

    def test_own_keys_skip_other_products(self) -> None:
        catalog: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [
                _module(),
                _module(module_key="other", table_prefix="other_", event_domain="other", service_key="other"),
            ]
        )

        errors = self._validate(catalog, ConcurrentStableList([_module()]), own_keys=ConcurrentStableSet({"demo"}))

        assert errors == []

    def test_own_keys_still_require_own_row(self) -> None:
        catalog: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])

        errors = self._validate(catalog, ConcurrentStableList(), own_keys=ConcurrentStableSet({"demo"}))

        assert any("库中缺登记行：demo" in item for item in errors)

    def test_field_drift_reported(self) -> None:
        errors = self._validate(ConcurrentStableList([_module()]), ConcurrentStableList([_module(name="改名")]))

        assert any("name 与清单不一致" in item for item in errors)

    def test_contract_major_incompatible(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module(contract_version="2.0.0")]),
        )

        assert any("契约版本主版本不兼容" in item for item in errors)

    def test_contract_version_must_be_parseable(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module(contract_version="bad")]),
        )

        assert any("契约版本主版本不兼容" in item for item in errors)

    def test_running_service_ok(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module()]),
            service_key="demo",
            contract_version="1.4.0",
        )

        assert errors == []

    def test_running_service_invalid_self_version(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module()]),
            service_key="demo",
            contract_version="1.0",
        )

        assert any("运行服务契约版本非法" in item for item in errors)

    def test_running_service_not_registered(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module()]),
            service_key="ghost",
            contract_version="1.0.0",
        )

        assert any("运行服务未登记：ghost" in item for item in errors)

    def test_running_service_registered_version_invalid(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module(contract_version="bad")]),
            ConcurrentStableList([_module(contract_version="bad")]),
            service_key="demo",
            contract_version="1.0.0",
        )

        assert any("登记契约版本非法" in item for item in errors)

    def test_running_service_major_mismatch(self) -> None:
        errors = self._validate(
            ConcurrentStableList([_module()]),
            ConcurrentStableList([_module()]),
            service_key="demo",
            contract_version="2.0.0",
        )

        assert any("主版本不兼容" in item for item in errors)


class TestScopeProductRoutes(UnitCase):
    """产品级路由取数面过滤（2026-12-08 回归：msg 注册后平台启动崩溃重启）。

    `_scope_catalog` 把别的产品的服务行划出平台进程的对账面，路由若不跟着划，平台就会拿
    「不在目录里的目标服务」报「目标服务未登记」而拒启——目录与路由必须同一把尺子。
    """

    def test_platform_scope_drops_other_product_routes(self) -> None:
        """平台作用域（只含平台行）看不到别的产品路由；本产品作用域内保留。"""
        platform_row = _module(
            module_key="sys",
            service_key="platform",
            product_key=None,
            service_group=ServiceGroup.FOUNDATION,
            table_prefix="sys_",
            event_domain="sys",
        )
        msg_row = _module(module_key="msg", service_key="msg", product_key="msg")
        route = _route(product_key="msg", domain="msg", service_key="msg")
        reg.register_product_routes(ConcurrentStableList([route]))
        try:
            platform_only: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([platform_row])
            assert _scope_product_routes(platform_only).to_list() == []
            both: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([platform_row, msg_row])
            assert _scope_product_routes(both).to_list() == [route]
        finally:
            reg.reset_product_routes()

    def test_record_without_service_key_not_in_scope(self) -> None:
        """目录行没有服务键时不进入作用域集合（空键不与路由误匹配）。"""
        route = _route()
        reg.register_product_routes(ConcurrentStableList([route]))
        try:
            no_key: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module(service_key=None)])
            assert _scope_product_routes(no_key).to_list() == []
        finally:
            reg.reset_product_routes()
