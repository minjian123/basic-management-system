"""注册协议核心（Kiwi 2645）：清单解析、线上形态往返、业务键与指纹、对账计划、六类校验。

为什么这层要测：`plan_declarations` 与 `validate_declarations` 是**写库前的最后一道闸**。
这里错一处都是不可逆的数据事故：
① 对账把「别的产品的行」判成本产品退役 → 一家注册把别家声明全删；
② 跨产品撞键不拦 → 两个产品抢同一个能力名 / 域名 / 错误码；
③ 指纹把「运营态」也算进去 → 运营期停用被下次注册判成内容变更并冲掉；
④ 服务行形态不校验 → 非法行投影后污染同进程后续启动校验。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from enum import StrEnum
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.boundary.domains import DomainEntry
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.db.keys import PLATFORM_SERVICE_KEY
from bms_core.registry import declarations as decl
from bms_core.registry.declarations import (
    DECLARATION_KINDS,
    DeclarationPayload,
    DeclarationPlan,
    RegistrySnapshot,
    content_hash_of,
    declaration_key,
    declaration_wire,
    from_manifest,
    plan_declarations,
    record_from_wire,
    validate_declarations,
    validate_declared_seeds,
    validate_declared_services,
    validate_scope_resource_types,
    validate_seed_tables,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2645)


def _record(category: str, **fields: object) -> Any:
    """按线上形态构造一条声明记录（字段缺省取还原器的默认值）。

    Args:
        category: 声明类别（`kind` 本身也是某些记录的字段名，故此处不叫 `kind`）。
        **fields: 字段覆盖。

    Returns:
        Any: 声明记录。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in fields.items():
        data.set(key, value)
    return record_from_wire(category, data)


def _module(**fields: object) -> Any:
    """构造一条合法的服务行。

    Args:
        **fields: 字段覆盖。

    Returns:
        Any: 服务行记录。
    """
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "demo",
            "service_key": "demo",
            "name": "演示",
            "table_prefix": "demo_",
            "event_domain": "demo",
            "service_group": "product",
            "service_version": "1.0.0",
            "contract_version": "1.0.0",
            "product_key": "demo",
            "errcode_segment": "10",
        }
    )
    for key, value in fields.items():
        base.set(key, value)
    return record_from_wire("services", base)


def _payload(**fields: object) -> DeclarationPayload:
    """构造声明载荷（默认本产品自持服务行）。

    Args:
        **fields: 字段覆盖（列表类自动包成冻结列表）。

    Returns:
        DeclarationPayload: 载荷。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"product_key": "demo", "service_key": "demo", "services": [_module()]}
    )
    for key, value in fields.items():
        data.set(key, value)
    kwargs: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for key, value in data.items():
        kwargs.set(key, ConcurrentStableFrozenList(value) if isinstance(value, (list, tuple)) else value)
    return DeclarationPayload(**cast("Any", kwargs))


def _snapshot(
    *,
    records: ConcurrentStableDict[str, ConcurrentStableList[Any]] | None = None,
    hashes: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] | None = None,
    retired: ConcurrentStableDict[str, ConcurrentStableSet[str]] | None = None,
    owners: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] | None = None,
) -> RegistrySnapshot:
    """构造注册表现状。

    Args:
        records: 各类记录。
        hashes: 指纹。
        retired: 退役标记。
        owners: 声明方。

    Returns:
        RegistrySnapshot: 快照。
    """
    return RegistrySnapshot(
        records=records if records is not None else ConcurrentStableDict(),
        hashes=hashes if hashes is not None else ConcurrentStableDict(),
        retired=retired if retired is not None else ConcurrentStableDict(),
        owners=owners if owners is not None else ConcurrentStableDict(),
    )


def _kind(items: ConcurrentStableList[Any]) -> ConcurrentStableDict[str, ConcurrentStableList[Any]]:
    """把一条类记录包成 `{类别: 列表}` 表。

    Args:
        items: 记录列表。

    Returns:
        ConcurrentStableDict[str, ConcurrentStableList[Any]]: 记录表。
    """
    table: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
    table.set("services", items)
    return table


class TestSnapshotAndPlanTypes(UnitCase):
    """快照与对账计划的值对象口径。"""

    async def test_snapshot_accessors(self) -> None:
        """快照取值：缺段返回空、退役与声明方按键判定。"""
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([_module()])),
            hashes=ConcurrentStableDict({"services": ConcurrentStableDict({"demo": "h1"})}),
            retired=ConcurrentStableDict({"services": ConcurrentStableSet(["gone"])}),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"demo": "demo"})}),
        )
        assert len(snapshot.of("services")) == 1
        assert snapshot.of("unknown") == ConcurrentStableList()
        assert snapshot.hash_of("services", "demo") == "h1"
        assert snapshot.hash_of("services", "missing") is None
        assert snapshot.owner_of("services", "demo") == "demo"
        assert snapshot.owner_of("services", "missing") is None
        assert snapshot.row_id("services", "demo") is None
        assert snapshot.is_retired("services", "gone") is True
        assert snapshot.is_retired("services", "demo") is False

    async def test_payload_of(self) -> None:
        """载荷按类别取声明（返回可变副本）。"""
        payload = _payload()
        assert len(payload.of("services")) == 1
        copied = payload.of("services")
        copied.clear()
        assert len(payload.of("services")) == 1

    async def test_plan_counts_and_empty(self) -> None:
        """计划计数 = 新增 + 覆盖 + 退役；全未变即空。"""
        empty = DeclarationPlan()
        assert empty.is_empty() is True
        assert set(empty.counts()) == set(DECLARATION_KINDS)

        plan = DeclarationPlan(
            created=ConcurrentStableDict({"services": ConcurrentStableList([_module()])}),
            updated=ConcurrentStableDict({"products": ConcurrentStableList([object()])}),
            retired=ConcurrentStableDict({"seeds": ConcurrentStableList(["a", "b"])}),
        )
        counts = plan.counts()
        assert (counts["services"], counts["products"], counts["seeds"]) == (1, 1, 2)
        assert plan.is_empty() is False


class TestWireRoundTrip(UnitCase):
    """线上形态与记录对象往返、业务键与内容指纹。"""

    async def test_record_from_wire_defaults(self) -> None:
        """十类都能从空要素还原（缺省值兜底，不抛）。"""
        for kind in DECLARATION_KINDS:
            assert record_from_wire(kind, ConcurrentStableDict()) is not None

    async def test_record_from_wire_unknown_kind(self) -> None:
        """未知类别即拒（内部契约错误）。"""
        with pytest.raises(CatalogError, match="未知的声明类别"):
            record_from_wire("nope", ConcurrentStableDict())

    async def test_round_trip_keeps_fingerprint(self) -> None:
        """往返不改变内容指纹（下发与回收两侧一致）。"""
        for kind in DECLARATION_KINDS:
            record = _record(kind, **cast("Any", {}))
            wire = declaration_wire(kind, record)
            again = record_from_wire(kind, wire)
            assert content_hash_of(kind, again) == content_hash_of(kind, record)

    async def test_declaration_key_by_kind(self) -> None:
        """业务键按类别取对应字段；空值归一为 `""`。"""
        assert declaration_key("products", _record("products", product_key="p")) == "p"
        assert declaration_key("services", _module()) == "demo"
        assert declaration_key("errcodes", _record("errcodes", code=10010)) == "10010"
        assert declaration_key("domains", _record("domains", domain_key="messaging")) == "messaging"
        assert declaration_key("resource_types", _record("resource_types", resource_type_key="demo.doc")) == (
            "demo.doc"
        )
        assert declaration_key("products", _record("products")) == ""

    async def test_declaration_key_unknown_kind(self) -> None:
        """未知类别即拒。"""
        with pytest.raises(CatalogError, match="未知的声明类别"):
            declaration_key("nope", object())

    async def test_fingerprint_changes_with_content(self) -> None:
        """内容变则指纹变；同内容指纹稳定（64 位十六进制）。"""
        first = _record("products", product_key="p", name="甲")
        same = _record("products", product_key="p", name="甲")
        other = _record("products", product_key="p", name="乙")
        assert content_hash_of("products", first) == content_hash_of("products", same)
        assert content_hash_of("products", first) != content_hash_of("products", other)
        assert len(content_hash_of("products", first)) == 64

    async def test_resource_type_wire_carries_admin_state(self) -> None:
        """资源类型下发附带运营态与声明版本，且**不进指纹**（否则运营停用会被判内容变更）。"""
        record = _record(
            "resource_types",
            resource_type_key="demo.doc",
            name="文档",
            name_pattern="[a-z]{1,32}",
            max_length=32,
            status="enabled",
        )
        cast("Any", record).__dict__["admin_status"] = "disabled"
        wire = declaration_wire("resource_types", record)
        assert wire.get("admin_status") == "disabled"
        assert "admin_status" in wire
        baseline = _record(
            "resource_types",
            resource_type_key="demo.doc",
            name="文档",
            name_pattern="[a-z]{1,32}",
            max_length=32,
            status="enabled",
        )
        assert content_hash_of("resource_types", record) == content_hash_of("resource_types", baseline)

    async def test_jsonable_normalises_shapes(self) -> None:
        """要素序列化：枚举取值、映射、序列、带 `to_list` 的对象都归一，普通标量原样。"""

        class _Kind(StrEnum):
            """演示枚举。"""

            A = "a"

        class _Wrapper:
            """带 `to_list` 的集合包装。"""

            def to_list(self) -> Any:
                """返回列表。

                Returns:
                    Any: 元素（替身只验 `to_list` 分支）。
                """
                return [1, 2]

        assert decl._jsonable(_Kind.A) == "a"
        assert decl._jsonable({"k": _Kind.A}) == {"k": "a"}
        assert decl._jsonable((_Kind.A, 1)) == ["a", 1]
        assert decl._jsonable(_Wrapper()) == [1, 2]
        assert decl._jsonable(7) == 7

    async def test_from_manifest_maps_sections(self) -> None:
        """清单转载荷：服务键取首个非空、契约版本取首行、可选段缺省为空。"""
        manifest = SimpleNamespace(
            product_key="demo",
            services=ConcurrentStableList([_module(service_key="identity", contract_version="2.0.0")]),
            products=ConcurrentStableList([]),
            product_routes=ConcurrentStableList([]),
            data_sources=ConcurrentStableList([]),
            collaborations=ConcurrentStableList([]),
            seeds=ConcurrentStableList([]),
            error_codes=ConcurrentStableList([]),
            usages=ConcurrentStableList([]),
        )
        payload = from_manifest(manifest)
        assert (payload.product_key, payload.service_key, payload.contract_version) == ("demo", "identity", "2.0.0")
        assert payload.of("domains") == ConcurrentStableList()
        assert payload.of("resource_types") == ConcurrentStableList()

    async def test_from_manifest_falls_back_to_product_key(self) -> None:
        """没有服务行（或服务键全空）时回落产品键，契约版本取默认。"""
        manifest = SimpleNamespace(
            product_key="demo",
            services=ConcurrentStableList([_module(service_key=None)]),
            products=ConcurrentStableList([]),
            product_routes=ConcurrentStableList([]),
            data_sources=ConcurrentStableList([]),
            collaborations=ConcurrentStableList([]),
            seeds=ConcurrentStableList([]),
            error_codes=ConcurrentStableList([]),
            usages=ConcurrentStableList([]),
            domains=ConcurrentStableList(),
            resource_types=ConcurrentStableList(),
        )
        payload = from_manifest(manifest)
        # 服务键回落产品键；契约版本仍取首行（行存在即用其声明值）
        assert (payload.service_key, payload.contract_version) == ("demo", "1.0.0")

        empty = SimpleNamespace(**{**vars(manifest), "services": ConcurrentStableList()})
        assert from_manifest(empty).contract_version == "0.1.0"


class TestPlan(UnitCase):
    """对账计划：新增 / 覆盖 / 未变 / 退役与两类冲突。"""

    async def test_created_updated_unchanged(self) -> None:
        """无指纹即新增、指纹不同即覆盖、指纹相同即未变。"""
        record = _module()
        key = declaration_key("services", record)
        digest = content_hash_of("services", record)

        created, conflicts = plan_declarations(_payload(), _snapshot())
        assert len(cast("Any", created.created.get("services"))) == 1
        assert not len(conflicts)

        same = _snapshot(
            records=_kind(ConcurrentStableList([record])),
            hashes=ConcurrentStableDict({"services": ConcurrentStableDict({key: digest})}),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({key: "demo"})}),
        )
        unchanged, _ = plan_declarations(_payload(), same)
        assert len(cast("Any", unchanged.unchanged.get("services"))) == 1
        assert unchanged.is_empty() is True

        drifted = _snapshot(
            records=_kind(ConcurrentStableList([record])),
            hashes=ConcurrentStableDict({"services": ConcurrentStableDict({key: "stale"})}),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({key: "demo"})}),
        )
        updated, _ = plan_declarations(_payload(), drifted)
        assert len(cast("Any", updated.updated.get("services"))) == 1

    async def test_retired_restore_is_update(self) -> None:
        """已退役记录再次声明按覆盖处理（恢复）。"""
        record = _module()
        key = declaration_key("services", record)
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([record])),
            hashes=ConcurrentStableDict({"services": ConcurrentStableDict({key: content_hash_of("services", record)})}),
            retired=ConcurrentStableDict({"services": ConcurrentStableSet([key])}),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({key: "demo"})}),
        )
        plan, _ = plan_declarations(_payload(), snapshot)
        assert len(cast("Any", plan.updated.get("services"))) == 1

    async def test_retires_only_own_absent_rows(self) -> None:
        """只退役本产品名下、本次未声明的行；别的产品的行与已退役行都不动。"""
        mine = _module(module_key="demo")
        foreign = _module(module_key="other", table_prefix="other_", product_key="other", service_key="other")
        gone = _module(module_key="demo_gone", table_prefix="demo_gone_")
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([mine, foreign, gone])),
            owners=ConcurrentStableDict(
                {"services": ConcurrentStableDict({"demo": "demo", "other": "other", "demo_gone": "demo"})}
            ),
            retired=ConcurrentStableDict({"services": ConcurrentStableSet(["demo_gone"])}),
        )
        plan, _ = plan_declarations(_payload(), snapshot)
        # `demo` 在本次声明中；`other` 属别家；`demo_gone` 已退役 → 三者都不进退役清单
        assert not len(cast("Any", plan.retired.get("services")))

        trimmed = _snapshot(
            records=_kind(ConcurrentStableList([foreign, gone])),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"other": "other", "demo_gone": "demo"})}),
        )
        plan, _ = plan_declarations(_payload(), trimmed)
        assert cast("Any", plan.retired.get("services")) == ConcurrentStableList(["demo_gone"])

    async def test_duplicate_in_one_declaration_conflicts(self) -> None:
        """同一份声明重复业务键即冲突（不静默取后者）。"""
        payload = _payload(services=[_module(), _module()])
        _, conflicts = plan_declarations(payload, _snapshot())
        assert any("同一产品重复声明" in item for item in conflicts)

    async def test_cross_product_collision_conflicts(self) -> None:
        """同键已被别的产品注册即冲突（不抢别人的行）。"""
        record = _module()
        key = declaration_key("services", record)
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([record])),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({key: "other"})}),
        )
        _, conflicts = plan_declarations(_payload(), snapshot)
        assert any("跨产品撞键" in item for item in conflicts)

    async def test_same_domain_same_carrier_is_unchanged(self) -> None:
        """同域 + 同承载服务（跨产品）判未变：域归属以承载服务为准，不撞键。"""
        existing = _record("domains", domain_key="notification", service_key="notification")
        incoming = _record("domains", domain_key="notification", service_key="notification")
        snapshot = _snapshot(
            records=ConcurrentStableDict({"domains": ConcurrentStableList([existing])}),
            owners=ConcurrentStableDict({"domains": ConcurrentStableDict({"notification": "platform"})}),
        )
        payload = _payload(product_key="notification", service_key="notification", domains=[incoming])
        plan, conflicts = plan_declarations(payload, snapshot)
        assert not len(conflicts)
        assert [record.domain_key for record in plan.unchanged.get("domains") or ()] == ["notification"]
        assert not plan.created.get("domains")
        assert not plan.updated.get("domains")
        assert not plan.retired.get("domains")

    async def test_same_domain_other_carrier_conflicts(self) -> None:
        """同域但承载服务不同仍是撞键（两个服务抢同一域）。"""
        existing = _record("domains", domain_key="notification", service_key="platform")
        incoming = _record("domains", domain_key="notification", service_key="notification")
        snapshot = _snapshot(
            records=ConcurrentStableDict({"domains": ConcurrentStableList([existing])}),
            owners=ConcurrentStableDict({"domains": ConcurrentStableDict({"notification": "platform"})}),
        )
        payload = _payload(product_key="notification", service_key="notification", domains=[incoming])
        _, conflicts = plan_declarations(payload, snapshot)
        assert any("跨产品撞键" in item for item in conflicts)


class TestServiceAndSeedValidation(UnitCase):
    """服务行前置校验与种子目标表校验。"""

    async def test_valid_module_passes(self) -> None:
        """合法服务行无错误。"""
        assert not len(validate_declared_services(_payload(), _snapshot()))

    async def test_module_shape_errors(self) -> None:
        """形态问题逐项报：键 / 前缀 / 段位 / 事件域 / 分组 / 版本。"""
        bad = _module(
            module_key="Bad-Key",
            table_prefix="x",
            event_domain="BAD",
            service_group="weird",
            service_version="1.0",
            errcode_segment="0",
            build_batch=9,
        )
        payload = _payload(services=[bad])
        errors = validate_declared_services(payload, _snapshot())
        text = "\n".join(errors)
        assert "module_key 非法" in text
        assert "table_prefix" in text
        assert "event_domain 非法" in text
        assert "service_group 非法" in text
        assert "service_version 非 semver" in text
        assert "errcode_segment 非法" in text
        assert "build_batch 越界" in text

    async def test_unique_fields_across_products(self) -> None:
        """跨产品唯一字段（服务键 / 段位 / 表前缀 / 事件域）重复即报，且注明占用方。"""
        foreign = _module(module_key="other", table_prefix="other_", product_key="other", service_key="demo")
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([foreign])),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"other": "other"})}),
        )
        errors = validate_declared_services(_payload(), snapshot)
        assert any("service_key 与产品 other 的 other 重复" in item for item in errors)

    async def test_same_product_rows_do_not_self_collide(self) -> None:
        """同产品旧行不参与唯一性比较（改前改后不自撞）。"""
        old = _module(module_key="demo_old", table_prefix="demo_old_")
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([old])),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"demo_old": "demo"})}),
        )
        assert not len(validate_declared_services(_payload(), snapshot))

    async def test_retired_rows_do_not_occupy(self) -> None:
        """已退役的别家行不占位（退役即可被重新声明）。"""
        foreign = _module(module_key="other", table_prefix="other_", product_key="other", service_key="demo")
        snapshot = _snapshot(
            records=_kind(ConcurrentStableList([foreign])),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"other": "other"})}),
            retired=ConcurrentStableDict({"services": ConcurrentStableSet(["other"])}),
        )
        assert not len(validate_declared_services(_payload(), snapshot))

    async def test_seed_tables_skipped_for_product(self) -> None:
        """非平台产品不判种子目标表（模型元数据不在本进程）。"""
        payload = _payload(seeds=[_record("seeds", name="s", tables=ConcurrentStableFrozenDict({"nope": "x"}))])
        assert not len(validate_seed_tables(payload))

    async def test_seed_declaration_requires_own_db_key(self) -> None:
        """注册期种子自持校验：产品种子写平台库即拒（07B `02_07`，写哪个库由哪个单元执行）。"""
        payload = _payload(
            seeds=[
                _record(
                    "seeds",
                    name="demo-seed",
                    module="bms_core.tenant.seed.codes",
                    entry="seed_product_codes_entry",
                    service="demo",
                    db_key="platform_platform",
                )
            ]
        )
        errors = validate_declared_seeds(payload)
        assert any("归属单元与执行服务不一致" in item for item in errors)

    async def test_seed_declaration_requires_fields(self) -> None:
        """注册期缺执行服务 / 缺库键 / 名称无产品前缀逐项拒。"""
        payload = _payload(
            seeds=[
                _record(
                    "seeds",
                    name="demo-seed",
                    module="bms_core.tenant.seed.codes",
                    entry="seed_product_codes_entry",
                )
            ]
        )
        text = "\n".join(validate_declared_seeds(payload))
        assert "缺少执行服务声明" in text
        assert "缺少分支目标库声明" in text

        renamed = _payload(
            seeds=[
                _record(
                    "seeds",
                    name="other-seed",
                    module="bms_core.tenant.seed.codes",
                    entry="seed_product_codes_entry",
                    service="demo",
                    db_key="tenant_{tenant}",
                )
            ]
        )
        assert any("产品种子名须以" in item for item in validate_declared_seeds(renamed))

    async def test_seed_with_db_key_but_no_service(self) -> None:
        """有库键但缺执行服务：只报缺服务，不判库键归属（分支互斥）。"""
        payload = _payload(
            seeds=[
                _record(
                    "seeds",
                    name="demo-seed",
                    module="bms_core.tenant.seed.codes",
                    entry="seed_product_codes_entry",
                    db_key="platform_platform",
                )
            ]
        )
        text = "；".join(validate_declared_seeds(payload))
        assert "缺少执行服务声明" in text
        assert "归属单元与执行服务不一致" not in text

    async def test_seed_declaration_accepts_own_unit_keys(self) -> None:
        """相对键（本单元库）与全限定到本服务的键都合法。"""
        for db_key in ("platform", "tenant_{tenant}", "platform_demo", "tenant_demo_{tenant}"):
            payload = _payload(
                seeds=[
                    _record(
                        "seeds",
                        name="demo-seed",
                        module="bms_core.tenant.seed.codes",
                        entry="seed_product_codes_entry",
                        service="demo",
                        db_key=db_key,
                    )
                ]
            )
            assert not len(validate_declared_seeds(payload)), db_key

    async def test_seed_declaration_rejects_bad_db_key_form(self) -> None:
        """库键形态非法（非 platform / tenant 前缀）即拒。"""
        payload = _payload(
            seeds=[
                _record(
                    "seeds",
                    name="demo-seed",
                    module="bms_core.tenant.seed.codes",
                    entry="seed_product_codes_entry",
                    service="demo",
                    db_key="other_db",
                )
            ]
        )
        assert any("分支目标库形态非法" in item for item in validate_declared_seeds(payload))

    async def test_seed_tables_fall_back_on_bad_db_key(self) -> None:
        """库键非法时回落平台库键继续判定（不因脏库键直接失败）。"""
        self.monkeypatch.setattr(
            "bms_core.db.bootstrap.unit_metadata",
            lambda unit, datasource: SimpleNamespace(tables=ConcurrentStableDict({"sys_config": object()})),
        )
        calls = ConcurrentStableList[str]()

        def _parse(value: str) -> Any:
            """首次按脏值抛错，其后返回平台库键。

            Args:
                value: 库键。

            Returns:
                Any: 解析结果。

            Raises:
                ConfigError: 首次调用（脏库键）。
            """
            from bms_core.core.exceptions import ConfigError

            calls.add(value)
            if len(calls) == 1:
                raise ConfigError("库键非法")
            return SimpleNamespace(service="platform", kind="platform")

        self.monkeypatch.setattr("bms_core.db.keys.parse_db_key", _parse)
        payload = _payload(
            product_key=PLATFORM_SERVICE_KEY,
            service_key=PLATFORM_SERVICE_KEY,
            seeds=[_record("seeds", name="s", db_key="bad!!", tables=ConcurrentStableFrozenDict({"sys_config": "x"}))],
        )
        assert not len(validate_seed_tables(payload))
        assert calls == ConcurrentStableList(["bad!!", "platform"])

    async def test_seed_tables_checked_for_platform(self) -> None:
        """平台自身种子：已登记表通过、未登记表报错（元数据表集用替身，只验判定口径）。"""
        self.monkeypatch.setattr(
            "bms_core.db.bootstrap.unit_metadata",
            lambda unit, datasource: SimpleNamespace(tables=ConcurrentStableDict({"sys_config": object()})),
        )
        good = _record("seeds", name="s1", tables=ConcurrentStableFrozenDict({"sys_config": "platform"}))
        bad = _record("seeds", name="s2", tables=ConcurrentStableFrozenDict({"no_such_table": "platform"}))
        payload = _payload(
            product_key=PLATFORM_SERVICE_KEY,
            service_key=PLATFORM_SERVICE_KEY,
            services=[
                _module(module_key="platform", table_prefix="sys_", product_key="platform", service_key="platform")
            ],
            seeds=[good, bad],
        )
        errors = validate_seed_tables(payload)
        assert len(errors) == 1
        assert "no_such_table" in errors[0]


class TestDeclarationValidation(UnitCase):
    """整体校验：注册方一致性、能力要素、消费方与使用声明、错误码、域与资源类型。"""

    def _context(self) -> ConcurrentStableDict[str, Any]:
        """构造校验上下文（域映射 / 可作消费方集合 / 警示收集器）。

        Returns:
            ConcurrentStableDict[str, Any]: 上下文。
        """
        return ConcurrentStableDict(
            {
                "domain_services": ConcurrentStableDict({"demo": "demo"}),
                "consumer_keys": ConcurrentStableSet(["demo", "mdm"]),
                "warnings": ConcurrentStableList(),
            }
        )

    def _validate(self, payload: DeclarationPayload, current: RegistrySnapshot | None = None) -> tuple[Any, Any]:
        """跑整体校验。

        Args:
            payload: 载荷。
            current: 注册表现状。

        Returns:
            tuple[Any, Any]: （错误列表, 警示列表）。
        """
        context = self._context()
        errors = validate_declarations(
            payload,
            current if current is not None else _snapshot(),
            domain_services=cast("Any", context["domain_services"]),
            consumer_keys=cast("Any", context["consumer_keys"]),
            warnings=cast("Any", context["warnings"]),
        )
        return errors, context["warnings"]

    async def test_service_row_without_service_key(self) -> None:
        """服务行未填服务键：跳过唯一性基准收集（不写空串），整体校验仍通过。"""
        payload = _payload(services=[_module(service_key=None)])
        errors, _ = self._validate(payload)
        assert not len(errors)

    async def test_registrant_service_must_be_declared(self) -> None:
        """注册方服务键与产品键不同时，服务行必须存在。"""
        payload = _payload(service_key="ghost", services=[_module()])
        errors, _ = self._validate(payload)
        assert any("注册方服务" in item for item in errors)

    async def test_registrant_service_found_in_registry(self) -> None:
        """注册方服务键已登记在注册表也放行（产品键与服务键不同的常见形态）。"""
        payload = _payload(service_key="identity", services=[_module()])
        snapshot = _snapshot(
            records=_kind(
                ConcurrentStableList([_module(module_key="identity", table_prefix="identity_", service_key="identity")])
            )
        )
        errors, _ = self._validate(payload, snapshot)
        assert not any("注册方服务" in item for item in errors)

    async def test_collaboration_domain_missing(self) -> None:
        """能力声明的业务域未登记即拒。"""
        payload = _payload(
            collaborations=[_record("collaborations", name="demo.send", domain="ghost", kind="read", path="/x")]
        )
        errors, _ = self._validate(payload)
        assert any("提供方业务域未登记" in item for item in errors)

    async def test_collaboration_missing_elements(self) -> None:
        """四类访问面要素缺失分别报：codes 无码 / 无路径 / 事务分支缺字段 / 数据集缺数据源。"""
        cases = [
            (_record("collaborations", name="c1", domain="demo", kind="codes"), "codes 类须声明业务码"),
            (
                _record("collaborations", name="c2", domain="demo", kind="read", path=None),
                "访问面路径缺失",
            ),
            (
                _record("collaborations", name="c3", domain="demo", kind="txn-branch", path="/x"),
                "txn-branch 类须声明",
            ),
            (
                _record("collaborations", name="c4", domain="demo", kind="dataset", path="/x"),
                "dataset 类须声明 data_source_key",
            ),
        ]
        for record, expected in cases:
            errors, _ = self._validate(_payload(collaborations=[record]))
            assert any(expected in item for item in errors), expected

    async def test_unknown_consumer_warns_only(self) -> None:
        """默认消费方尚未注册只告警（平台先起、产品后起是常态）。"""
        record = _record(
            "collaborations",
            name="demo.send",
            domain="demo",
            kind="read",
            path="/x",
            default_consumers=["ghost"],
        )
        errors, warnings = self._validate(_payload(collaborations=[record]))
        assert not any("默认消费方" in item for item in errors)
        assert any("默认消费方尚未注册" in item for item in warnings)

    async def test_usage_unknown_capability_warns(self) -> None:
        """被消费能力尚未注册只告警（运行期按降级策略处理）。"""
        payload = _payload(usages=[_record("usages", name="ghost.cap")])
        errors, warnings = self._validate(payload)
        assert not len(errors)
        assert any("被消费能力尚未注册" in item for item in warnings)

    async def test_usage_degrade_rules(self) -> None:
        """降级三规则：stale 不支持、须给理由、写能力不得降级。"""
        collaboration = _record("collaborations", name="demo.send", domain="demo", kind="read", path="/x")
        stale = _record("usages", name="demo.send", degrade="stale", reason="r")
        errors, _ = self._validate(_payload(collaborations=[collaboration], usages=[stale]))
        assert any("暂不支持" in item for item in errors)

        no_reason = _record("usages", name="demo.send", degrade="empty", reason="  ")
        errors, _ = self._validate(_payload(collaborations=[collaboration], usages=[no_reason]))
        assert any("须给出理由" in item for item in errors)

        write_cap = _record("collaborations", name="demo.write", domain="demo", kind="write", path="/x")
        on_write = _record("usages", name="demo.write", degrade="empty", reason="r")
        errors, _ = self._validate(_payload(collaborations=[collaboration, write_cap], usages=[on_write]))
        assert any("写 / 强一致能力不得声明降级" in item for item in errors)

    async def test_usage_only_declaration_warns(self) -> None:
        """只声明使用项、不声明本产品能力时提示。"""
        payload = _payload(usages=[_record("usages", name="mdm.cap")])
        snapshot = _snapshot(
            records=ConcurrentStableDict(
                {"collaborations": ConcurrentStableList([_record("collaborations", name="mdm.cap", kind="read")])}
            )
        )
        errors, warnings = self._validate(payload, snapshot)
        assert not len(errors)
        assert any("未声明本产品能力" in item for item in warnings)

    async def test_errcode_rules(self) -> None:
        """错误码：段位非两位数字、码与段不一致、跨产品撞码。"""
        bad_segment = _record("errcodes", code=100001, segment="1")
        errors, _ = self._validate(_payload(errcodes=[bad_segment]))
        assert any("段位非法" in item for item in errors)

        mismatched = _record("errcodes", code=200001, segment="10")
        errors, _ = self._validate(_payload(errcodes=[mismatched]))
        assert any("码与段位不一致" in item for item in errors)

        taken = _record("errcodes", code=100001, segment="10", product_key="demo")
        snapshot = _snapshot(
            records=ConcurrentStableDict(
                {"errcodes": ConcurrentStableList([_record("errcodes", code=100001, product_key="other")])}
            )
        )
        errors, _ = self._validate(_payload(errcodes=[taken]), snapshot)
        assert any("跨产品撞码" in item for item in errors)

    async def test_domain_declaration_rules(self) -> None:
        """业务域：承载服务未登记、同份重复、跨产品撞键、同服务共用放行。"""
        unknown = _payload(domains=[_record("domains", domain_key="messaging", service_key="ghost")])
        errors, _ = self._validate(unknown)
        assert any("承载服务未登记" in item for item in errors)

        duplicated = _payload(
            domains=[
                _record("domains", domain_key="messaging", service_key="demo"),
                _record("domains", domain_key="messaging", service_key="demo"),
            ]
        )
        errors, _ = self._validate(duplicated)
        assert any("业务域重复" in item for item in errors)

        collision = _payload(domains=[_record("domains", domain_key="messaging", service_key="demo")])
        snapshot = _snapshot(
            records=ConcurrentStableDict(
                {"domains": ConcurrentStableList([DomainEntry(domain_key="messaging", service_key="msg")])}
            ),
            owners=ConcurrentStableDict({"domains": ConcurrentStableDict({"messaging": "msg"})}),
        )
        errors, _ = self._validate(collision, snapshot)
        assert any("业务域跨产品撞键" in item for item in errors)

        shared = _payload(domains=[_record("domains", domain_key="messaging", service_key="msg")])
        errors, warnings = self._validate(shared, snapshot)
        assert not any("撞键" in item for item in errors)
        assert any("多产品共用" in item for item in warnings)

    async def test_scope_resource_type_rules(self) -> None:
        """资源类型：同份重复、模块键不属于本产品、未启用、跨产品撞键、形态问题。"""
        good = _record(
            "resource_types",
            resource_type_key="demo.doc",
            name="文档",
            name_pattern="[a-z]{1,32}",
            max_length=32,
            retention_days=30,
            status="enabled",
            product_key="demo",
        )
        payload = _payload(resource_types=[good])
        assert not len(validate_scope_resource_types(payload, _snapshot(), label="产品 demo"))

        duplicated = _payload(resource_types=[good, good])
        assert any(
            "同一份声明内类型标识重复" in item
            for item in validate_scope_resource_types(duplicated, _snapshot(), label="产品 demo")
        )

        foreign = _record(
            "resource_types",
            resource_type_key="other.doc",
            name="文档",
            name_pattern="[a-z]{1,32}",
            max_length=32,
            retention_days=30,
            status="enabled",
        )
        assert any(
            "不属于本产品" in item
            for item in validate_scope_resource_types(
                _payload(resource_types=[foreign]), _snapshot(), label="产品 demo"
            )
        )

        disabled_module = _payload(services=[_module(status="disabled")], resource_types=[good])
        assert any(
            "所属模块键未启用" in item
            for item in validate_scope_resource_types(disabled_module, _snapshot(), label="产品 demo")
        )

        existing_disabled = _snapshot(
            records=ConcurrentStableDict(
                {
                    "services": ConcurrentStableList(
                        [_module(service_key="legacy", module_key="legacy", status="disabled")]
                    )
                }
            ),
            owners=ConcurrentStableDict({"services": ConcurrentStableDict({"legacy": "demo"})}),
        )
        assert not len(
            validate_scope_resource_types(_payload(resource_types=[good]), existing_disabled, label="产品 demo")
        )

        snapshot = _snapshot(owners=ConcurrentStableDict({"resource_types": ConcurrentStableDict({"demo.doc": "x"})}))
        assert any(
            "已被产品 x 注册" in item
            for item in validate_scope_resource_types(_payload(resource_types=[good]), snapshot, label="产品 demo")
        )

        malformed = _record(
            "resource_types",
            resource_type_key="demo.doc",
            name="",
            name_pattern="",
            max_length=0,
            retention_days=-1,
            removal_policy="weird",
            status="retired",
        )
        issues = validate_scope_resource_types(_payload(resource_types=[malformed]), _snapshot(), label="产品 demo")
        text = "\n".join(issues)
        assert "显示名为空或超长" in text
        assert "max_length 越界" in text
        assert "保留期非法" in text
        assert "到期处置非法" in text
        assert "声明态非法" in text

    async def test_domain_baseline_includes_current_declaration(self) -> None:
        """能力引用的业务域可来自**本次声明**（首次注册时域尚未投影）。"""
        payload = _payload(
            domains=[_record("domains", domain_key="newdomain", service_key="demo")],
            collaborations=[_record("collaborations", name="demo.send", domain="newdomain", kind="read", path="/x")],
        )
        context = self._context()
        cast("Any", context["domain_services"]).clear()
        errors = validate_declarations(
            payload,
            _snapshot(),
            domain_services=cast("Any", context["domain_services"]),
            consumer_keys=cast("Any", context["consumer_keys"]),
            warnings=cast("Any", context["warnings"]),
        )
        assert not any("提供方业务域未登记" in item for item in errors)


class TestFingerprintStability(UnitCase):
    """指纹稳定性：键序无关、集合形态无关。"""

    async def test_mapping_order_does_not_matter(self) -> None:
        """要素映射顺序不影响指纹（`sort_keys`）。"""
        left = _record("seeds", name="s", tables=ConcurrentStableFrozenDict({"a": "1", "b": "2"}))
        right = _record("seeds", name="s", tables=ConcurrentStableFrozenDict({"b": "2", "a": "1"}))
        assert content_hash_of("seeds", left) == content_hash_of("seeds", right)

    async def test_hash_is_json_stable(self) -> None:
        """指纹基于稳定序列化（同一记录两次计算一致，且为十六进制）。"""
        record = _record("collaborations", name="demo.send", permission_codes=["a", "b"])
        first = content_hash_of("collaborations", record)
        assert first == content_hash_of("collaborations", record)
        int(first, 16)
        assert json.loads(json.dumps({"h": first}))["h"] == first

    async def test_seed_op_omitted_matches_filled_name(self) -> None:
        """种子省略 op 与按 name 补齐的同一记录指纹一致。

        写库按 `op or name` 补齐、读回拿到补齐后的字面值——指纹若按原值比，「省略 op 的声明」
        与「读回的同一行」永远不相等，对账每轮判「内容已变」并反复覆盖（第 77 批实测）。
        """
        omitted = _record("seeds", name="seed-module", module="ops.seed_module", entry="seed_modules_entry")
        filled = _record(
            "seeds",
            name="seed-module",
            module="ops.seed_module",
            entry="seed_modules_entry",
            op="seed-module",
        )

        assert omitted.op == ""
        assert content_hash_of("seeds", omitted) == content_hash_of("seeds", filled)

    async def test_seed_wire_fills_omitted_op(self) -> None:
        """对外下发时 op 按补齐值给出（消费方拿到的是可直接执行的操作名）。"""
        record = _record("seeds", name="seed-module")

        assert declaration_wire("seeds", record)["op"] == "seed-module"

    async def test_plan_converges_when_seed_op_omitted(self) -> None:
        """库内按 name 补齐写回后，省略 op 的声明对账为「未变」（收敛，不再每轮覆盖）。"""
        incoming = _record("seeds", name="s1", module="m", entry="e")
        restored = _record("seeds", name="s1", module="m", entry="e", op="s1")
        payload = _payload(seeds=[incoming])
        current = _snapshot(
            records=ConcurrentStableDict({"seeds": ConcurrentStableList((restored,))}),
            hashes=ConcurrentStableDict({"seeds": ConcurrentStableDict({"s1": content_hash_of("seeds", restored)})}),
            owners=ConcurrentStableDict({"seeds": ConcurrentStableDict({"s1": "demo"})}),
        )

        plan, conflicts = plan_declarations(payload, current)

        assert not conflicts
        assert not plan.created.get("seeds")
        assert not plan.updated.get("seeds")
        assert [record.name for record in plan.unchanged.get("seeds") or ()] == ["s1"]
