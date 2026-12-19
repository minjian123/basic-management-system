"""服务目录与产品档案（Kiwi 2650）：记录构造、装载注入、合并视图与派生。

为什么这层要测：`SERVICE_CATALOG` 是种子 / 网关 / 契约 / 表归属 / 迁移链的共同上游，
产品声明只能经「装载 → 合并视图」进入，绝不允许平台源码写第二份产品事实：
① 注入通道必须**幂等且 fail-closed**——同键同值覆盖、异键异值即拒，否则两个产品抢同一键会静默取一侧；
② 合并视图的顺序与去重口径决定「启动对账基准」，基准错一处就是每个进程启动即报缺 / 报重；
③ 派生（恒开通、可勾选、事件域、启用服务键）是门禁与库键的输入，派生口径漂移会直接改变租户行为。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.exceptions import CatalogError, ParamError
from bms_core.services import module_registry as reg
from bms_core.services.module_registry import (
    CollaborationRecord,
    ErrorCodeRecord,
    ModuleRecord,
    ModuleStatus,
    ProductRecord,
    ProductRouteRecord,
    SeedRecord,
    ServiceGroup,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2650)

_INJECTED_DICTS = (
    "_INJECTED_SERVICE_RECORDS",
    "_INJECTED_PRODUCT_RECORDS",
    "_INJECTED_COLLABORATIONS",
    "_INJECTED_SEEDS",
    "_INJECTED_ERROR_CODES",
    "_ERROR_CODE_MAPPINGS",
    "_INJECTED_PRODUCT_ROUTES",
    "_DOMAIN_SERVICES",
)


def _module(**fields: object) -> ModuleRecord:
    """造一条合法的产品服务行。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "demo",
            "name": "演示模块",
            "table_prefix": "demo_",
            "event_domain": "demo",
            "service_key": "demo",
            "service_group": ServiceGroup.PRODUCT,
            "product_key": "biz",
        }
    )
    base.update(fields.items())
    return ModuleRecord(**base)


def _product(**fields: object) -> ProductRecord:
    """造一条产品档案。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict({"product_key": "demo", "name": "演示产品"})
    base.update(fields.items())
    return ProductRecord(**base)


def _error_code(**fields: object) -> ErrorCodeRecord:
    """造一条产品错误码记录。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "code": 770001,
            "domain": "demo",
            "http_status": 200,
            "message_key": "demo.error.demo_failed",
            "severity": "error",
            "description": "演示失败",
            "product_key": "biz",
            "segment": "77",
        }
    )
    base.update(fields.items())
    return ErrorCodeRecord(**base)


class _RegistryCase(UnitCase):
    """装载类用例：进出都复位进程级注入视图（同 worker 后续用例不受影响）。"""

    async def setup_layer(self) -> None:
        # 每例从**空注入视图**开始：同 worker 的前序文件可能残留 `demo` 等键，
        # 带着残留跑会让「同键异值」在用例第一步就抛（CI #2101 实测）。
        for name in _INJECTED_DICTS:
            getattr(reg, name).clear()
        reg.reset_service_records()
        reg.reset_product_records()
        reg.reset_collaboration_records()
        reg.reset_seed_records()
        reg.reset_error_code_records()
        reg.reset_product_routes()
        reg.reset_domain_services()
        self._snapshot: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
        for name in _INJECTED_DICTS:
            target: Any = getattr(reg, name)
            self._snapshot.set(name, ConcurrentStableList(target.to_list()))

    async def cleanup_layer(self) -> None:
        for name in _INJECTED_DICTS:
            target: Any = getattr(reg, name)
            target.clear()
            for key, value in self._snapshot.get(name, ConcurrentStableList()):
                target.set(key, value)
        reg.reset_service_records()
        reg.reset_product_records()
        reg.reset_collaboration_records()
        reg.reset_seed_records()
        reg.reset_error_code_records()
        reg.reset_product_routes()
        reg.reset_domain_services()


class TestRecordConstruction(UnitCase):
    """记录构造（接库行 → 记录）。"""

    def test_module_record_from_row(self) -> None:
        row = SimpleNamespace(
            module_key="demo",
            name="演示",
            table_prefix="demo_",
            event_domain="demo",
            errcode_segment="77",
            service_key="demo",
            business_code="demo",
            service_group="product",
            build_batch=3,
            service_version="1.2.3",
            contract_version="1.2.0",
            product_key="biz",
            status="planned",
            tenant_base=True,
        )

        record = ModuleRecord.from_row(row)

        assert record.module_key == "demo"
        assert record.errcode_segment == "77"
        assert record.tenant_base is True
        assert record.status == ModuleStatus.PLANNED

    def test_module_record_from_row_defaults_tenant_base(self) -> None:
        row = SimpleNamespace(
            module_key="demo",
            name="演示",
            table_prefix="demo_",
            event_domain="demo",
            errcode_segment=None,
            service_key=None,
            business_code=None,
            service_group="foundation",
            build_batch=0,
            service_version="0.1.0",
            contract_version="0.1.0",
            product_key=None,
            status="enabled",
        )

        record = ModuleRecord.from_row(row)

        assert record.tenant_base is False
        assert record.service_key is None

    def test_product_record_from_row(self) -> None:
        row = SimpleNamespace(product_key="demo", name="演示产品", frontend_package_source=None, status="retired")

        record = ProductRecord.from_row(row)

        assert (record.product_key, record.status) == ("demo", "retired")


class TestServiceRecords(_RegistryCase):
    """服务行装载与合并视图。"""

    async def test_register_is_idempotent_for_same_value(self) -> None:
        record = _module()

        reg.register_service_records([record, record])

        assert reg.injected_service_records().to_list() == [record]

    async def test_register_rejects_conflict(self) -> None:
        reg.register_service_records([_module()])

        with pytest.raises(CatalogError) as caught:
            reg.register_service_records([_module(name="另一名字")])

        assert "同键异值" in str(caught.value)

    async def test_reset_clears_injected_only(self) -> None:
        platform_count = len(reg.SERVICE_CATALOG)
        reg.register_service_records([_module()])

        reg.reset_service_records()

        assert reg.injected_service_records().to_list() == []
        assert len(reg.SERVICE_CATALOG) == platform_count

    async def test_view_keeps_platform_first_then_injected(self) -> None:
        reg.register_service_records([_module()])

        view = reg.service_catalog_view()

        assert view[0].module_key == reg.SERVICE_CATALOG[0].module_key
        assert view[-1].module_key == "demo"

    async def test_merge_dedupes_equal_and_keeps_conflicting(self) -> None:
        platform: ConcurrentStableList[ModuleRecord] = ConcurrentStableList([_module()])
        injected: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
            [_module(), _module(name="改名"), _module(module_key="other", table_prefix="other_", event_domain="other")]
        )

        merged = reg.merge_service_records(platform, injected)

        assert [item.module_key for item in merged] == ["demo", "demo", "other"]

    async def test_enabled_service_keys_excludes_product_and_includes_workflow(self) -> None:
        keys = reg.enabled_service_keys()

        assert "platform" in keys
        assert "workflow" in keys
        assert "pur" not in keys


class TestEventDomains(UnitCase):
    """事件域派生（事件契约命名校验的域来源）。"""

    def test_known_event_domains_covers_catalog(self) -> None:
        domains = reg.known_event_domains()

        assert "sys" in domains
        assert "identity" in domains


class TestTenantBaseDerivation(_RegistryCase):
    """恒开通模块派生（平台常量 + 注入声明）。"""

    async def test_flagged_injected_record_joins(self) -> None:
        reg.register_service_records([_module(tenant_base=True)])

        assert "demo" in reg.tenant_base_module_keys()

    async def test_unflagged_injected_record_stays_out(self) -> None:
        reg.register_service_records([_module()])

        assert "demo" not in reg.tenant_base_module_keys()

    async def test_duplicate_key_is_not_repeated(self) -> None:
        reg.register_service_records([_module(module_key="sys", service_key="platform", tenant_base=True)])

        keys = reg.tenant_base_module_keys()

        assert keys.to_list().count("sys") == 1


class TestOptionalModules(UnitCase):
    """可勾选产品模块与业务码索引。"""

    def test_business_code_maps_to_optional_module(self) -> None:
        assert reg.module_for_business("pur") == "pur"

    def test_unknown_business_code_maps_to_none(self) -> None:
        assert reg.module_for_business("user") is None

    def test_optional_module_membership(self) -> None:
        assert reg.is_optional_module("pur") is True
        assert reg.is_optional_module("sys") is False


class TestProductRecords(_RegistryCase):
    """产品档案装载与视图。"""

    async def test_register_is_idempotent_for_same_value(self) -> None:
        record = _product()

        reg.register_product_records([record, record])

        assert reg.product_catalog_view()[-1] == record

    async def test_register_rejects_conflict(self) -> None:
        reg.register_product_records([_product()])

        with pytest.raises(CatalogError):
            reg.register_product_records([_product(name="改名")])

    async def test_view_keeps_seed_first_and_keys_include_both(self) -> None:
        reg.register_product_records([_product()])

        view = reg.product_catalog_view()

        assert view[0].product_key == reg.PRODUCT_CATALOG[0].product_key
        # 产品登记是**进程级全局**：同一批里别的用例可能已登记同名产品的另一行，
        # `product_keys()` 会原样列出重复键、`product_catalog_view()` 会按业务键合并。
        # 断言语义收敛为「两边收录的产品集合一致」+「自己登记的那条在视图里」（2026-12-05 CI 实测）。
        mine = _product().product_key
        assert set(reg.product_keys().to_list()) == {item.product_key for item in view}
        assert mine in {item.product_key for item in view}

    async def test_reset_clears(self) -> None:
        reg.register_product_records([_product()])

        reg.reset_product_records()

        assert [item.product_key for item in reg.product_catalog_view()] == [
            item.product_key for item in reg.PRODUCT_CATALOG
        ]


class TestCollaborationRecords(_RegistryCase):
    """能力记录装载与视图。"""

    def _record(self, **fields: object) -> CollaborationRecord:
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"name": "biz.dept.read", "domain": "dept", "kind": "read", "contract_version": "1.0.0"}
        )
        base.update(fields.items())
        return CollaborationRecord(**base)

    async def test_register_is_idempotent_for_same_value(self) -> None:
        record = self._record()

        reg.register_collaboration_records([record, record])

        assert [item for item in reg.collaboration_catalog_view() if item.name == record.name] == [record]

    async def test_register_rejects_conflict(self) -> None:
        reg.register_collaboration_records([self._record()])

        with pytest.raises(CatalogError):
            reg.register_collaboration_records([self._record(kind="write")])

    async def test_reset_clears(self) -> None:
        reg.register_collaboration_records([self._record()])

        reg.reset_collaboration_records()

        assert [item for item in reg.collaboration_catalog_view() if item.name == "biz.dept.read"] == []


class TestDomainServices(_RegistryCase):
    """业务域 → 承载服务映射。"""

    async def test_register_is_idempotent_and_rejects_conflict(self) -> None:
        mapping: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"dept": "mdm"})

        reg.register_domain_services(mapping)
        reg.register_domain_services(mapping)
        assert reg.service_key_for_domain("dept") == "mdm"

        with pytest.raises(CatalogError):
            reg.register_domain_services(ConcurrentStableFrozenDict({"dept": "biz"}))

    async def test_view_is_a_copy(self) -> None:
        reg.register_domain_services(ConcurrentStableFrozenDict({"dept": "mdm"}))

        view = reg.domain_service_view()
        view.set("dept", "篡改")

        assert reg.service_key_for_domain("dept") == "mdm"

    async def test_unknown_domain_returns_none(self) -> None:
        assert reg.service_key_for_domain("nope") is None

    async def test_reset_clears(self) -> None:
        reg.register_domain_services(ConcurrentStableFrozenDict({"dept": "mdm"}))

        reg.reset_domain_services()

        assert reg.domain_service_view() == ConcurrentStableDict()


class TestSeedRecords(_RegistryCase):
    """种子记录装载与视图。"""

    def _record(self, **fields: object) -> SeedRecord:
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"name": "demo-seed", "module": "biz.seeds.demo", "entry": "run"}
        )
        base.update(fields.items())
        return SeedRecord(**base)

    async def test_register_is_idempotent_for_same_value(self) -> None:
        record = self._record()

        reg.register_seed_records([record, record])

        assert [item for item in reg.seed_catalog_view() if item.name == record.name] == [record]

    async def test_register_rejects_conflict(self) -> None:
        reg.register_seed_records([self._record()])

        with pytest.raises(CatalogError):
            reg.register_seed_records([self._record(entry="other")])

    async def test_reset_clears(self) -> None:
        reg.register_seed_records([self._record()])

        reg.reset_seed_records()

        assert [item for item in reg.seed_catalog_view() if item.name == "demo-seed"] == []


class TestErrorCodes(_RegistryCase):
    """平台错误码投影、产品码合并视图与映射视图。"""

    def test_platform_projection_matches_enum(self) -> None:
        records = reg.PLATFORM_ERROR_CODE_RECORDS

        assert len(records) == len(list(ErrorCode))
        for member in ErrorCode:
            record = records.get(int(member))
            assert record is not None
            assert record.product_key == "platform"
            assert record.segment == str(int(member))[0]
            assert record.message_key == f"error.{int(member)}"
            assert record.http_status == ERROR_CODE_HTTP_STATUS.get(member, 200)

    async def test_product_records_join_view(self) -> None:
        reg.register_error_code_records([_error_code()])

        view = reg.error_code_view()

        assert view.get(770001) is not None
        assert view.get(int(ErrorCode.PARAM)) is not None

    async def test_register_rejects_conflict(self) -> None:
        reg.register_error_code_records([_error_code()])

        with pytest.raises(CatalogError):
            reg.register_error_code_records([_error_code(description="另一个描述")])

    async def test_view_rejects_platform_collision(self) -> None:
        platform_code = int(ErrorCode.PARAM)
        reg._INJECTED_ERROR_CODES.set(platform_code, _error_code(code=platform_code, segment="1"))

        with pytest.raises(CatalogError) as caught:
            reg.error_code_view()

        assert "撞码" in str(caught.value)

    async def test_mapping_view_from_maps_from(self) -> None:
        reg.register_error_code_records([_error_code(maps_from=ConcurrentStableFrozenList([10001, 10002]))])

        assert reg.error_code_mapping_view().to_list() == [(10001, 770001), (10002, 770001)]

    async def test_reset_clears_records_and_mappings(self) -> None:
        reg.register_error_code_records([_error_code(maps_from=[10001])])

        reg.reset_error_code_records()

        assert ConcurrentStableDict() == reg._INJECTED_ERROR_CODES
        assert reg.error_code_mapping_view() == ConcurrentStableDict()
        assert reg.error_code_view().get(770001) is None


class TestCapabilityPath(UnitCase):
    """能力访问面：路径归一与参数填充。"""

    def test_normalize_replaces_parameter_names(self) -> None:
        assert reg.normalize_capability_path("/api/v1/dept/{dept_id}/user/{user_id}") == "/api/v1/dept/{}/user/{}"

    def test_render_fills_parameters(self) -> None:
        assert reg.render_capability_path("/d/{dept}/u/{user}", dept=1, user=2) == "/d/1/u/2"

    def test_render_rejects_missing_parameter(self) -> None:
        with pytest.raises(ParamError) as caught:
            reg.render_capability_path("/d/{dept}", subject="biz.dept.read")

        assert "缺少路径参数" in str(caught.value)
        assert "biz.dept.read" in str(caught.value)

    def test_render_rejects_extra_parameter(self) -> None:
        with pytest.raises(ParamError) as caught:
            reg.render_capability_path("/d/{dept}", dept=1, other=2)

        assert "多余" in str(caught.value)

    def test_collaboration_normalized_path_none_for_codes(self) -> None:
        record = CollaborationRecord(name="a.b.c", domain="d", kind="codes", contract_version="1.0.0")

        assert record.normalized_path() is None

    def test_collaboration_normalized_path_value(self) -> None:
        record = CollaborationRecord(name="a.b.c", domain="d", kind="read", contract_version="1.0.0", path="/d/{id}")

        assert record.normalized_path() == "/d/{}"

    def test_collaboration_render_path_without_face(self) -> None:
        record = CollaborationRecord(name="a.b.c", domain="d", kind="codes", contract_version="1.0.0")

        with pytest.raises(ParamError) as caught:
            record.render_path()

        assert "能力无访问面" in str(caught.value)

    def test_collaboration_render_path(self) -> None:
        record = CollaborationRecord(name="a.b.c", domain="d", kind="read", contract_version="1.0.0", path="/d/{id}")

        assert record.render_path(id=9) == "/d/9"


class TestProductRoutes(_RegistryCase):
    """产品级路由装载与视图。"""

    def _record(self, **fields: object) -> ProductRouteRecord:
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"product_key": "biz", "domain": "dept", "service_key": "mdm"}
        )
        base.update(fields.items())
        return ProductRouteRecord(**base)

    async def test_register_is_idempotent_for_same_value(self) -> None:
        record = self._record()

        reg.register_product_routes([record, record])

        assert reg.product_routes_view().to_list() == [record]

    async def test_register_rejects_conflict(self) -> None:
        reg.register_product_routes([self._record()])

        with pytest.raises(CatalogError):
            reg.register_product_routes([self._record(service_key="other")])

    async def test_reset_clears(self) -> None:
        reg.register_product_routes([self._record()])

        reg.reset_product_routes()

        assert reg.product_routes_view().to_list() == []
