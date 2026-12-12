"""产品声明注册的核心逻辑（07B `02_06`）：**内容指纹 + 整体对账 + 跨产品校验**。

本模块只做纯逻辑（无 IO、无进程级状态），供注册服务端与用例共用：

- `DeclarationPayload`：一个产品的**十类声明全集**（注册协议载荷）；
- `RegistrySnapshot`：注册表现状（十类，键 → 记录 + 指纹 + 状态）；
- `plan_declarations()`：整体对账 → `DeclarationPlan`（新增 / 覆盖 / 未变 / 退役）；
- `validate_declarations()`：跨产品一致性校验（对着注册表现状，而非「本次装载了哪些清单」）。

口径：

- **单次全量**：产品每次注册都提交自己十类声明的全集，未出现的记录退役（不删行）；
- **内容未变不写**：按 `content_hash` 判定，避免重启即写库；
- **跨产品撞键即拒**：同一业务键被其他产品占用属配置冲突，不静默覆盖。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, cast

from bms_core.boundary.domains import DomainEntry
from bms_core.collaboration.base import WRITE_KINDS
from bms_core.collaboration.usage import DEGRADE_NONE, DEGRADE_STALE, CapabilityUsage
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.core.objects import BaseValueObject
from bms_core.datasource.registry import DataSourceRecord
from bms_core.db.keys import PLATFORM_SERVICE_KEY
from bms_core.resource_scope import ScopeResourceTypeRecord, scope_resource_type_issues
from bms_core.services.module_registry import (
    CollaborationRecord,
    ErrorCodeRecord,
    ModuleRecord,
    ModuleStatus,
    ProductFormFieldRecord,
    ProductFormRecord,
    ProductRecord,
    ProductRouteRecord,
    SeedRecord,
    validate_module_record,
    validate_seed_record,
)

__all__ = [
    "DECLARATION_KINDS",
    "DeclarationPayload",
    "DeclarationPlan",
    "DeclarationReport",
    "RegistrySnapshot",
    "content_hash_of",
    "declaration_key",
    "from_manifest",
    "plan_declarations",
    "record_from_wire",
    "validate_declarations",
    "validate_declared_seeds",
    "validate_declared_services",
    "validate_scope_resource_types",
    "validate_seed_tables",
]

DECLARATION_KINDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "products",
        "services",
        "product_routes",
        "data_sources",
        "collaborations",
        "seeds",
        "errcodes",
        "usages",
        "domains",
        "resource_types",
        "product_forms",
    )
)
"""十一类声明（顺序即注册协议与视图投影口径；第九类 `domains` 为 07B `04_02` 重开新增，
第十类 `resource_types` 为 07D `01_01` 新增，第十一类 `product_forms` 为 07B `02_08` 新增：
产品表单与字段的声明渠道）。"""

_KIND_KEYS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "products": "product_key",
        "services": "module_key",
        "product_routes": "domain",
        "data_sources": "data_source_key",
        "collaborations": "name",
        "seeds": "name",
        "errcodes": "code",
        "usages": "name",
        "domains": "domain_key",
        "resource_types": "resource_type_key",
        "product_forms": "code",
    }
)
"""各类声明的业务键字段名（跨产品唯一性判定用）。"""

_SERVICE_UNIQUE_FIELDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("module_key", "table_prefix", "event_domain", "service_key", "errcode_segment")
)
"""服务行跨产品唯一性判定字段（`service_key` / `errcode_segment` 仅非空参与）。"""

_STATUS_RETIRED = "retired"
"""退役状态值（本次全量未声明）。"""


@dataclass(frozen=True)
class RegistrySnapshot(BaseValueObject):
    """注册表现状（按类别组织的记录全集，含指纹与状态）。"""

    records: ConcurrentStableDict[str, ConcurrentStableList[Any]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: 记录列表}`（插入序；记录为各声明模型的值对象）。"""

    hashes: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: {业务键: 内容指纹}}`。"""

    retired: ConcurrentStableDict[str, ConcurrentStableSet[str]] = field(default_factory=lambda: ConcurrentStableDict())
    """`{类别: {已退役业务键}}`（再次声明即恢复）。"""

    ids: ConcurrentStableDict[str, ConcurrentStableDict[str, int]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: {业务键: 行主键}}`（落库更新 / 退役定位用）。"""

    owners: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: {业务键: 声明方产品键}}`（共享表按声明方作用域对账用）。"""

    def owner_of(self, kind: str, key: str) -> str | None:
        """取某记录的声明方产品键。

        Args:
            kind: 声明类别。
            key: 业务键。

        Returns:
            str | None: 声明方产品键；不存在为 None。
        """
        return (self.owners.get(kind) or ConcurrentStableDict()).get(key)

    def of(self, kind: str) -> ConcurrentStableList[Any]:
        """取某类记录。

        Args:
            kind: 声明类别。

        Returns:
            ConcurrentStableList[Any]: 该类记录（未装载为空）。
        """
        return self.records.get(kind) or ConcurrentStableList()

    def hash_of(self, kind: str, key: str) -> str | None:
        """取某记录的内容指纹。

        Args:
            kind: 声明类别。
            key: 业务键。

        Returns:
            str | None: 指纹；不存在为 None。
        """
        return (self.hashes.get(kind) or ConcurrentStableDict()).get(key)

    def row_id(self, kind: str, key: str) -> int | None:
        """取某记录的行主键。

        Args:
            kind: 声明类别。
            key: 业务键。

        Returns:
            int | None: 行主键；不存在为 None。
        """
        return (self.ids.get(kind) or ConcurrentStableDict()).get(key)

    def is_retired(self, kind: str, key: str) -> bool:
        """某记录是否已退役。

        Args:
            kind: 声明类别。
            key: 业务键。

        Returns:
            bool: 已退役为 True。
        """
        return key in (self.retired.get(kind) or ConcurrentStableSet())


@dataclass(frozen=True)
class DeclarationPayload(BaseValueObject):
    """一个产品的十类声明全集（注册协议载荷）。"""

    product_key: str
    """声明方产品键（注册只能写自己名下记录）。"""

    service_key: str
    """注册方服务键（服务 JWT 的 `sub`；用于校验「声明与服务行归属一致」）。"""

    contract_version: str = "0.1.0"
    """声明随附的服务契约版本。"""

    products: ConcurrentStableFrozenList[ProductRecord] = field(default_factory=lambda: ConcurrentStableFrozenList())
    services: ConcurrentStableFrozenList[ModuleRecord] = field(default_factory=lambda: ConcurrentStableFrozenList())
    product_routes: ConcurrentStableFrozenList[ProductRouteRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    data_sources: ConcurrentStableFrozenList[DataSourceRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    collaborations: ConcurrentStableFrozenList[CollaborationRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    seeds: ConcurrentStableFrozenList[SeedRecord] = field(default_factory=lambda: ConcurrentStableFrozenList())
    errcodes: ConcurrentStableFrozenList[ErrorCodeRecord] = field(default_factory=lambda: ConcurrentStableFrozenList())
    usages: ConcurrentStableFrozenList[CapabilityUsage] = field(default_factory=lambda: ConcurrentStableFrozenList())
    domains: ConcurrentStableFrozenList[DomainEntry] = field(default_factory=lambda: ConcurrentStableFrozenList())
    resource_types: ConcurrentStableFrozenList[ScopeResourceTypeRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """作用域资源类型声明（第十类记录；07D `01_01`）。"""

    product_forms: ConcurrentStableFrozenList[ProductFormRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """产品表单声明（第十一类记录；07B `02_08`）。"""

    def of(self, kind: str) -> ConcurrentStableList[Any]:
        """取某类声明。

        Args:
            kind: 声明类别。

        Returns:
            ConcurrentStableList[Any]: 该类记录（插入序）。
        """
        return ConcurrentStableList(cast("ConcurrentStableFrozenList[Any]", getattr(self, kind)))


@dataclass(frozen=True)
class DeclarationPlan(BaseValueObject):
    """整体对账结果（注册服务端据此落库）。"""

    created: ConcurrentStableDict[str, ConcurrentStableList[Any]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: [待新增记录]}`。"""

    updated: ConcurrentStableDict[str, ConcurrentStableList[Any]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: [待覆盖记录]}`（内容指纹变化）。"""

    unchanged: ConcurrentStableDict[str, ConcurrentStableList[Any]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: [内容未变记录]}`（不写库）。"""

    retired: ConcurrentStableDict[str, ConcurrentStableList[str]] = field(
        default_factory=lambda: ConcurrentStableDict()
    )
    """`{类别: [待退役业务键]}`。"""

    def counts(self) -> ConcurrentStableDict[str, int]:
        """按类别汇总计数（响应体用）。

        Returns:
            ConcurrentStableDict[str, int]: `{类别: 变更条数}`（新增 + 覆盖 + 退役）。
        """
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for kind in DECLARATION_KINDS:
            total = (
                len(self.created.get(kind) or ())
                + len(self.updated.get(kind) or ())
                + len(self.retired.get(kind) or ())
            )
            counts.set(kind, total)
        return counts

    def is_empty(self) -> bool:
        """是否无需写库（全 `unchanged`）。

        Returns:
            bool: 无新增 / 覆盖 / 退役为 True。
        """
        return not any(self.counts().values())


@dataclass(frozen=True)
class DeclarationReport(BaseValueObject):
    """注册 / 拉取的对外报告。"""

    product_key: str
    """声明方产品键。"""

    created: ConcurrentStableDict[str, int] = field(default_factory=lambda: ConcurrentStableDict())
    """`{类别: 新增条数}`。"""

    updated: ConcurrentStableDict[str, int] = field(default_factory=lambda: ConcurrentStableDict())
    """`{类别: 覆盖条数}`。"""

    unchanged: ConcurrentStableDict[str, int] = field(default_factory=lambda: ConcurrentStableDict())
    """`{类别: 未变条数}`。"""

    retired: ConcurrentStableDict[str, int] = field(default_factory=lambda: ConcurrentStableDict())
    """`{类别: 退役条数}`。"""

    warnings: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList())
    """装载期警示（不阻断，但必须可见）。"""

    snapshot_version: str = "0"
    """注册表版本（每次落库成功递增；消费方据此判定是否需刷新）。"""


def from_manifest(manifest: object) -> DeclarationPayload:
    """把产品清单（注册输入）转成注册载荷（八段一一对应）。

    清单自此只作**注册输入**：产品启动时读自己的清单 → 转载荷 → 上报平台；平台自身清单同样走这条路径。

    Args:
        manifest: `bms_core.registry.products.ProductManifest`（`02_01` 解析产物）。

    Returns:
        DeclarationPayload: 注册载荷（服务键取清单服务行，缺省回落产品键）。
    """
    data = cast("Any", manifest)
    services: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(data.services)
    service_key = next(
        (record.service_key for record in services if record.service_key),
        str(data.product_key),
    )
    contract_version = str(services[0].contract_version) if services else "0.1.0"
    return DeclarationPayload(
        product_key=str(data.product_key),
        service_key=service_key,
        contract_version=contract_version,
        products=ConcurrentStableFrozenList(data.products),
        services=ConcurrentStableFrozenList(services),
        product_routes=ConcurrentStableFrozenList(data.product_routes),
        data_sources=ConcurrentStableFrozenList(data.data_sources),
        collaborations=ConcurrentStableFrozenList(data.collaborations),
        seeds=ConcurrentStableFrozenList(data.seeds),
        errcodes=ConcurrentStableFrozenList(data.error_codes),
        usages=ConcurrentStableFrozenList(data.usages),
        domains=ConcurrentStableFrozenList(getattr(data, "domains", ()) or ()),
        resource_types=ConcurrentStableFrozenList(getattr(data, "resource_types", ()) or ()),
        product_forms=ConcurrentStableFrozenList(getattr(data, "product_forms", ()) or ()),
    )


def record_from_wire(kind: str, data: ConcurrentStableDict[str, object]) -> object:
    """把**对外传输形态**的要素还原为声明记录（消费方拉取快照后重建视图用）。

    Args:
        kind: 声明类别。
        data: 要素映射（`declaration_wire()` 的输出）。

    Returns:
        object: 声明记录（各记录值对象）。

    Raises:
        CatalogError: 类别未知。
    """
    if kind == "products":
        return ProductRecord(
            product_key=str(data.get("product_key") or ""),
            name=str(data.get("name") or ""),
            frontend_package_source=_opt_str(data.get("frontend_package_source")),
            status=str(data.get("status") or "enabled"),
        )
    if kind == "services":
        return ModuleRecord(
            module_key=str(data.get("module_key") or ""),
            service_key=_opt_str(data.get("service_key")),
            name=str(data.get("name") or ""),
            table_prefix=str(data.get("table_prefix") or ""),
            business_code=_opt_str(data.get("business_code")),
            errcode_segment=_opt_str(data.get("errcode_segment")),
            event_domain=str(data.get("event_domain") or ""),
            service_group=str(data.get("service_group") or "product"),
            build_batch=int(cast("Any", data.get("build_batch") or 0)),
            service_version=str(data.get("service_version") or "0.1.0"),
            contract_version=str(data.get("contract_version") or "0.1.0"),
            product_key=_opt_str(data.get("product_key")),
            status=str(data.get("status") or "enabled"),
        )
    if kind == "product_routes":
        return ProductRouteRecord(
            product_key=str(data.get("product_key") or ""),
            domain=str(data.get("domain") or ""),
            service_key=str(data.get("service_key") or ""),
            description=str(data.get("description") or ""),
        )
    if kind == "data_sources":
        return DataSourceRecord(
            data_source_key=str(data.get("data_source_key") or ""),
            name=str(data.get("name") or ""),
            data_source=str(data.get("data_source") or ""),
            kind=str(data.get("kind") or "dict"),
            origin=str(data.get("origin") or "product"),
            product_key=str(data.get("product_key") or ""),
            path=_opt_str(data.get("path")),
            allowlist=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("allowlist") or ())),
            cascade=bool(data.get("cascade")),
            strategies=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("strategies") or ())),
            status=str(data.get("status") or "enabled"),
        )
    if kind == "collaborations":
        return CollaborationRecord(
            name=str(data.get("name") or ""),
            domain=str(data.get("domain") or ""),
            kind=str(data.get("kind") or "read"),
            contract_version=str(data.get("contract_version") or "0.1.0"),
            path=_opt_str(data.get("path")),
            product_key=_opt_str(data.get("product_key")),
            branch_id=_opt_str(data.get("branch_id")),
            branch_op=_opt_str(data.get("branch_op")),
            data_source_key=_opt_str(data.get("data_source_key")),
            permission_codes=ConcurrentStableFrozenList(
                str(item) for item in cast("Any", data.get("permission_codes") or ())
            ),
            frontend_prefix=_opt_str(data.get("frontend_prefix")),
            default_consumers=ConcurrentStableFrozenList(
                str(item) for item in cast("Any", data.get("default_consumers") or ())
            ),
            status=str(data.get("status") or "enabled"),
            replacement=_opt_str(data.get("replacement")),
        )
    if kind == "seeds":
        return SeedRecord(
            name=str(data.get("name") or ""),
            module=str(data.get("module") or ""),
            entry=str(data.get("entry") or ""),
            service=str(data.get("service") or ""),
            db_key=str(data.get("db_key") or ""),
            op=str(data.get("op") or ""),
            tables=ConcurrentStableFrozenDict(
                (str(key), str(value))
                for key, value in cast("Mapping[object, object]", data.get("tables") or {}).items()
            ),
            after=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("after") or ())),
            description=str(data.get("description") or ""),
            kind=str(data.get("kind") or "code"),
            data_file=str(data.get("data_file") or ""),
            code_reason=str(data.get("code_reason") or ""),
            declared_version=int(cast("Any", data.get("declared_version") or 1)),
            policy=str(data.get("policy") or ""),
            preserve=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("preserve") or ())),
            environments=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("environments") or ())),
            owner_level=str(data.get("owner_level") or ""),
            db_kind=str(data.get("db_kind") or ""),
        )
    if kind == "errcodes":
        return ErrorCodeRecord(
            code=int(cast("Any", data.get("code") or 0)),
            domain=str(data.get("domain") or ""),
            http_status=int(cast("Any", data.get("http_status") or 500)),
            message_key=str(data.get("message_key") or ""),
            severity=str(data.get("severity") or "error"),
            description=str(data.get("description") or ""),
            product_key=str(data.get("product_key") or ""),
            segment=str(data.get("segment") or ""),
            status=str(data.get("status") or "enabled"),
            maps_from=ConcurrentStableFrozenList(int(item) for item in cast("Any", data.get("maps_from") or ())),
        )
    if kind == "usages":
        return CapabilityUsage(
            name=str(data.get("name") or ""),
            degrade=str(data.get("degrade") or DEGRADE_NONE),
            reason=str(data.get("reason") or ""),
        )
    if kind == "domains":
        return DomainEntry(
            domain_key=str(data.get("domain_key") or ""),
            service_key=str(data.get("service_key") or ""),
            status=str(data.get("status") or "placement"),
            paths=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("paths") or ())),
            public_api=ConcurrentStableFrozenList(str(item) for item in cast("Any", data.get("public_api") or ())),
        )
    if kind == "resource_types":
        return ScopeResourceTypeRecord(
            resource_type_key=str(data.get("resource_type_key") or ""),
            name=str(data.get("name") or ""),
            name_pattern=str(data.get("name_pattern") or ""),
            max_length=int(cast("Any", data.get("max_length") or 0)),
            retention_days=int(cast("Any", data.get("retention_days") or 0)),
            removal_policy=str(data.get("removal_policy") or "archive"),
            product_key=str(data.get("product_key") or ""),
            status=str(data.get("status") or "enabled"),
            admin_status=str(data.get("admin_status") or "enabled"),
            declaration_version=int(cast("Any", data.get("declaration_version") or 1)),
        )
    if kind == "product_forms":
        return _product_form_from_wire(data)
    raise CatalogError(f"未知的声明类别：{kind}（取值 {'/'.join(DECLARATION_KINDS)}）")


def _product_form_from_wire(data: ConcurrentStableDict[str, object]) -> ProductFormRecord:
    """把传输形态的表单声明还原为记录（含字段数组）。

    Args:
        data: 要素映射（`declaration_wire()` 输出）。

    Returns:
        ProductFormRecord: 表单声明记录。
    """
    fields: ConcurrentStableList[ProductFormFieldRecord] = ConcurrentStableList()
    for raw in cast("Iterable[object]", data.get("fields") or ()):
        if not isinstance(raw, Mapping):
            continue
        source = cast("Mapping[object, object]", raw)
        item: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            (str(key), value) for key, value in source.items()
        )
        fields.add(
            ProductFormFieldRecord(
                field_key=str(item.get("field_key") or ""),
                name=str(item.get("name") or ""),
                type=str(item.get("type") or ""),
                sort=int(cast("Any", item.get("sort") or 0)),
                status=str(item.get("status") or "enabled"),
            )
        )
    return ProductFormRecord(
        product_key=str(data.get("product_key") or ""),
        code=str(data.get("code") or ""),
        name=str(data.get("name") or ""),
        form_key=str(data.get("form_key") or ""),
        component=_opt_str(data.get("component")),
        status=str(data.get("status") or "enabled"),
        fields=ConcurrentStableFrozenList(fields),
    )


def _opt_str(value: object) -> str | None:
    """取可选字符串（空串归一为 None）。

    Args:
        value: 原始值。

    Returns:
        str | None: 字符串或 None。
    """
    if value is None:
        return None
    text = str(value)
    return text or None


def declaration_wire(kind: str, record: object) -> ConcurrentStableDict[str, object]:
    """把声明记录转成**对外传输形态**（服务身份出口下发用）。

    Args:
        kind: 声明类别。
        record: 声明记录。

    Returns:
        ConcurrentStableDict[str, object]: 要素映射（只含声明要素，不含行主键与审计字段）。
    """
    payload = _record_payload(kind, record)
    if kind == "resource_types":
        # 运营态与声明版本随快照下发（产品进程据此判定有效态与新旧的必要条件），
        # 但**不进内容指纹**：否则运营期停用会被下次注册判成「内容已变」并冲掉。
        payload["admin_status"] = str(getattr(record, "admin_status", "enabled"))
        payload["declaration_version"] = int(getattr(record, "declaration_version", 1))
    return payload


def declaration_key(kind: str, record: object) -> str:
    """取某条声明的业务键。

    Args:
        kind: 声明类别。
        record: 声明记录。

    Returns:
        str: 业务键（字符串化；用于对账与唯一性判定）。

    Raises:
        CatalogError: 类别未知（内部契约错误）。
    """
    name = _KIND_KEYS.get(kind)
    if name is None:
        raise CatalogError(f"未知的声明类别：{kind}（取值 {'/'.join(DECLARATION_KINDS)}）")
    value = getattr(record, name)
    return "" if value is None else str(value)


def content_hash_of(kind: str, record: object) -> str:
    """计算声明记录的内容指纹（要素稳定序列化后取 SHA-256）。

    Args:
        kind: 声明类别。
        record: 声明记录。

    Returns:
        str: 64 位十六进制指纹。
    """
    payload = {"kind": kind, **_record_payload(kind, record)}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_ELEMENT_FIELDS: ConcurrentStableDict[str, ConcurrentStableFrozenList[str]] = ConcurrentStableDict(
    {
        "products": ConcurrentStableFrozenList(("product_key", "name", "frontend_package_source", "status")),
        "services": ConcurrentStableFrozenList(
            (
                "module_key",
                "service_key",
                "name",
                "table_prefix",
                "business_code",
                "errcode_segment",
                "event_domain",
                "service_group",
                "build_batch",
                "service_version",
                "contract_version",
                "product_key",
                "status",
                "tenant_base",
            )
        ),
        "product_routes": ConcurrentStableFrozenList(("product_key", "domain", "service_key", "description")),
        "data_sources": ConcurrentStableFrozenList(
            (
                "data_source_key",
                "name",
                "kind",
                "data_source",
                "origin",
                "product_key",
                "path",
                "allowlist",
                "cascade",
                "strategies",
                "status",
            )
        ),
        "collaborations": ConcurrentStableFrozenList(
            (
                "name",
                "domain",
                "kind",
                "contract_version",
                "path",
                "product_key",
                "branch_id",
                "branch_op",
                "data_source_key",
                "permission_codes",
                "frontend_prefix",
                "default_consumers",
                "status",
                "replacement",
            )
        ),
        "seeds": ConcurrentStableFrozenList(
            (
                "name",
                "module",
                "entry",
                "service",
                "db_key",
                "op",
                "product_key",
                "after",
                "tables",
                "description",
                "kind",
                "data_file",
                "code_reason",
                "declared_version",
                "policy",
                "preserve",
                "environments",
                "owner_level",
                "db_kind",
                "status",
            )
        ),
        "errcodes": ConcurrentStableFrozenList(
            (
                "code",
                "domain",
                "http_status",
                "message_key",
                "severity",
                "description",
                "product_key",
                "segment",
                "status",
                "maps_from",
            )
        ),
        "usages": ConcurrentStableFrozenList(("name", "degrade", "reason")),
        "domains": ConcurrentStableFrozenList(("domain_key", "service_key", "status", "paths", "public_api")),
        "resource_types": ConcurrentStableFrozenList(
            (
                "resource_type_key",
                "name",
                "name_pattern",
                "max_length",
                "retention_days",
                "removal_policy",
                "product_key",
                "status",
            )
        ),
        "product_forms": ConcurrentStableFrozenList(("product_key", "code", "name", "form_key", "component", "status")),
    }
)
"""各类声明的**指纹要素**（顺序稳定；只含声明要素，不含运行期派生字段）。

`resource_types` 刻意**不含** `admin_status` / `declaration_version`：前者是运营态（由停用接口写），
后者随内容变更派生——两者入指纹会让「运营期停用」被下次注册判成内容变化而回写。
"""


def _record_payload(kind: str, record: object) -> ConcurrentStableDict[str, object]:
    """把声明记录转成可序列化要素（按 `_ELEMENT_FIELDS` 逐字段取值）。

    Args:
        kind: 声明类别。
        record: 声明记录。

    Returns:
        ConcurrentStableDict[str, object]: 要素映射（供稳定序列化取指纹）。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for name in _ELEMENT_FIELDS.get(kind) or ConcurrentStableFrozenList():
        fields.set(name, _jsonable(cast("Any", getattr(record, name, None))))
    if kind == "product_forms":
        # 字段是**嵌套明细**：随表单整体入指纹与下发（字段增删改都要被判成内容变化）。
        # 顺序即声明顺序，保证两侧指纹一致。
        fields.set(
            "fields",
            [
                {
                    "field_key": item.field_key,
                    "name": item.name,
                    "type": item.type,
                    "sort": item.sort,
                    "status": item.status,
                }
                for item in cast("Any", record).fields
            ],
        )
    if kind == "seeds":
        # 种子的 `op` 语义是「缺省取 `name`」——清单解析（`products._seed_record`）与写库
        # （`DeclarationRepository._assign`）都按此补齐，但**读回**拿的是补齐后的字面值。
        # 若指纹按原值比，「省略 op 的声明」与「读回的同一行」会算出不同指纹，对账每轮判
        # 「内容已变」并反复覆盖，永不收敛（第 77 批实测：省略侧 fa5a9174… vs 读回侧 5a3345be…）。
        # 这里按同一语义归一：指纹与对外下发（`declaration_wire`）都用补齐值。
        fields.set("op", str(fields.get("op") or fields.get("name") or ""))
    return fields


def _jsonable(value: object) -> object:
    """把声明要素转成可 JSON 序列化的值（集合类转列表 / 映射）。

    Args:
        value: 原始要素值。

    Returns:
        object: 可序列化值。
    """
    if isinstance(value, Enum):
        # 枚举取 `value`：同一语义在「清单解析（枚举）」与「库回读（字符串）」两侧指纹一致
        return _jsonable(value.value)
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(key): _jsonable(item) for key, item in mapping.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in cast("Iterable[object]", value)]
    if hasattr(value, "to_list"):
        listed = cast("Any", value).to_list()
        return [_jsonable(item) for item in cast("Iterable[object]", listed)]
    return value


def _carrier_of(current: RegistrySnapshot, key: str) -> str:
    """取某业务域在现状里的承载服务标识（缺失返回空串）。

    域归属以承载服务为准：`platform.toml` 的域布局已把每个域登记到其承载服务名下，
    承载服务再在自己清单里声明同一域属同一件事（与 `products._validate_domains`、
    `validate_declarations` 同一口径），不算跨产品撞键；承载服务不同才是真冲突。

    Args:
        current: 注册表现状。
        key: 域业务键（`domain_key`）。

    Returns:
        str: 承载服务标识；域未登记返回空串。
    """
    return next(
        (
            str(getattr(record, "service_key", "") or "")
            for record in current.of("domains")
            if declaration_key("domains", record) == key
        ),
        "",
    )


def plan_declarations(
    payload: DeclarationPayload, current: RegistrySnapshot
) -> tuple[DeclarationPlan, ConcurrentStableList[str]]:
    """整体对账：算出新增 / 覆盖 / 未变 / 退役（纯函数）。

    Args:
        payload: 本次全量声明。
        current: 注册表现状。

    Returns:
        tuple[DeclarationPlan, ConcurrentStableList[str]]: （对账计划, 冲突明细）。
            冲突明细非空表示跨产品撞键（调用方应拒绝本次注册）。
    """
    plan_created: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
    plan_updated: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
    plan_unchanged: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
    plan_retired: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    conflicts: ConcurrentStableList[str] = ConcurrentStableList()
    for kind in DECLARATION_KINDS:
        created: ConcurrentStableList[Any] = ConcurrentStableList()
        updated: ConcurrentStableList[Any] = ConcurrentStableList()
        unchanged: ConcurrentStableList[Any] = ConcurrentStableList()
        retired: ConcurrentStableList[str] = ConcurrentStableList()
        incoming: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
        for record in payload.of(kind):
            key = declaration_key(kind, record)
            if key in incoming:
                conflicts.add(f"{kind}｜{key}：同一产品重复声明")
                continue
            incoming.set(key, record)
            existing_owner = current.owner_of(kind, key)
            if existing_owner is not None and existing_owner != payload.product_key:
                carrier = _carrier_of(current, key) if kind == "domains" else ""
                if carrier and carrier == str(getattr(record, "service_key", "") or ""):
                    # 域归属以**承载服务**为准（与 `products._validate_domains`、
                    # `validate_declarations` 同一口径）：同域 + 同承载服务 = 同一件事，
                    # 允许承载服务在自己清单里重复声明，判未变、不改别人产品名下的行。
                    unchanged.add(record)
                    continue
                conflicts.add(f"{kind}｜{key}：已被产品 {existing_owner} 注册（跨产品撞键）")
                continue
            existing_hash = current.hash_of(kind, key)
            if existing_hash is None:
                created.add(record)
            elif current.is_retired(kind, key) or existing_hash != content_hash_of(kind, record):
                updated.add(record)
            else:
                unchanged.add(record)
        for record in current.of(kind):
            key = declaration_key(kind, record)
            if key in incoming or current.is_retired(kind, key):
                continue
            if current.owner_of(kind, key) != payload.product_key:
                # 声明方作用域：别的产品名下的行不属本次全量，不退役
                continue
            retired.add(key)
        plan_created.set(kind, created)
        plan_updated.set(kind, updated)
        plan_unchanged.set(kind, unchanged)
        plan_retired.set(kind, retired)
    return (
        DeclarationPlan(created=plan_created, updated=plan_updated, unchanged=plan_unchanged, retired=plan_retired),
        conflicts,
    )


def validate_declared_services(payload: DeclarationPayload, current: RegistrySnapshot) -> ConcurrentStableList[str]:
    """注册期服务行前置校验（07B `04_02`）：形态复用离线规则 + 跨产品唯一性。

    背景：服务行形态（模块键 / 表前缀与键一致 / 段位 / 事件域 / 分组 / semver）此前只由各服务
    启动时的离线校验兜底，非法行一旦投影会污染**同进程后续**的启动校验。这里把判定前移到注册期。

    口径：

    - 形态 / 分组 / 版本 / 产品归属 → `validate_module_record()`（与 `ModuleRegistry.validate()`
      同一实现，不复制规则）；
    - 产品归属基准 = 本次声明的产品 + 注册表已登记产品（产品自己声明自己，不依赖平台常量）；
    - 唯一性只与**别的产品**的行比（同产品旧行不参与，避免「本产品改前改后自撞」）。

    Args:
        payload: 本次全量声明。
        current: 注册表现状。

    Returns:
        ConcurrentStableList[str]: 错误明细（非空即拒绝本次注册）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    label = f"产品 {payload.product_key}"
    product_keys: ConcurrentStableSet[str] = ConcurrentStableSet()
    # 声明方自身即一个已登记产品（它的服务行归属自己），再并本仓声明的产品档案与注册表已登记产品
    product_keys.add(payload.product_key)
    product_keys.update(record.product_key for record in payload.products)
    for record in current.of("products"):
        product_keys.add(record.product_key)
    for record in payload.services:
        errors.update(validate_module_record(record, product_keys))
    others: ConcurrentStableList[tuple[ModuleRecord, str]] = ConcurrentStableList()
    for record in current.of("services"):
        owner = current.owner_of("services", record.module_key)
        if owner is None or owner == payload.product_key or current.is_retired("services", record.module_key):
            continue
        others.add((record, owner))
    for unique_field in _SERVICE_UNIQUE_FIELDS:
        occupancy: ConcurrentStableDict[str, tuple[str, str]] = ConcurrentStableDict()
        for record, owner in others:
            value = getattr(record, unique_field)
            if value is None or value == "":
                continue
            occupancy.set(str(value), (record.module_key, owner))
        for record in payload.services:
            value = getattr(record, unique_field)
            if value is None or value == "":
                continue
            holder = occupancy.get(str(value))
            if holder is None:
                continue
            holder_key, holder_owner = holder
            errors.add(
                f"{label}｜服务行 {record.module_key}：{unique_field} 与产品 {holder_owner} 的 {holder_key} 重复"
                f"（{unique_field} 跨产品唯一）"
            )
    return errors


def validate_declared_seeds(payload: DeclarationPayload) -> ConcurrentStableList[str]:
    """注册期种子声明前置校验（07B `02_07`）：与离线装载同一判据。

    为什么要在注册通道再判一次：产品进程的离线装载**只校验本仓清单**，平台无从知道产品侧是否
    真跑了装载校验；声明非法却落进 `sys_seed` 后，后续每次编排都会带着一条不可执行的种子
    （缺 `db_key` / 归属单元与执行服务错配），只能在运行期失败。故入库前用同一实现再判一次。

    Args:
        payload: 本次全量声明。

    Returns:
        ConcurrentStableList[str]: 错误明细（空表示通过）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    label = f"产品 {payload.product_key}"
    for record in payload.seeds:
        errors.update(validate_seed_record(record, label=label, product_key=payload.product_key))
    return errors


def validate_seed_tables(payload: DeclarationPayload) -> ConcurrentStableList[str]:
    """平台自身种子的 `[seeds.tables]` 表名存在性（07B `04_02`）。

    范围口径（`03_03` 遗留评估结论）：**只判平台自身**——只有平台的模型元数据在本进程内；
    产品种子（如其它产品的权限码种子）的表在其自身库与工程，bms 侧判不了，归产品仓自测（当前仍有告警）。

    表集来源与建表 / 迁移同源：`unit_metadata(unit, datasource)`（平台单元 × 平台库 + 租户库），
    不直接读 `Base.metadata`——后者在未导入模型模块时为空集（实测），会把合法表名全判成缺失。

    Args:
        payload: 本次全量声明。

    Returns:
        ConcurrentStableList[str]: 错误明细（表名未登记即报，非空拒绝注册）。
    """
    if payload.product_key != PLATFORM_SERVICE_KEY:
        return ConcurrentStableList()
    # 惰性导入：本模块是纯逻辑（无 IO / 无进程状态），模型元数据只在需要时取（与 seed 编排同一做法）
    from bms_core.core.exceptions import ConfigError
    from bms_core.db.bootstrap import unit_metadata
    from bms_core.db.keys import parse_db_key
    from bms_core.db.migration import DATASOURCE_PLATFORM, DATASOURCE_TENANT

    caches: ConcurrentStableDict[tuple[str, str], ConcurrentStableSet[str]] = ConcurrentStableDict()

    def known_tables(db_key: str) -> ConcurrentStableSet[str]:
        """解析库键 → (单元, 库类别)，取该库类别的表集（缓存）。"""
        try:
            key = parse_db_key(db_key) if db_key else parse_db_key(PLATFORM_SERVICE_KEY)
        except ConfigError:
            key = parse_db_key(PLATFORM_SERVICE_KEY)
        unit = key.service or payload.product_key
        datasource = DATASOURCE_TENANT if key.kind == "tenant" else DATASOURCE_PLATFORM
        cache_key = (unit, datasource)
        cached = caches.get(cache_key)
        if cached is None:
            cached = ConcurrentStableSet(unit_metadata(unit, datasource).tables.keys())
            caches.set(cache_key, cached)
        return cached

    errors: ConcurrentStableList[str] = ConcurrentStableList()
    label = f"产品 {payload.product_key}"
    for record in payload.seeds:
        tables = known_tables(record.db_key)
        for table in record.tables:
            if table not in tables:
                errors.add(
                    f"{label}｜种子 {record.name}：目标表未登记模型元数据"
                    f"（{table}；库键 {record.db_key or PLATFORM_SERVICE_KEY}）"
                )
    return errors


def validate_declarations(
    payload: DeclarationPayload,
    current: RegistrySnapshot,
    *,
    domain_services: ConcurrentStableDict[str, str],
    consumer_keys: ConcurrentStableSet[str],
    warnings: ConcurrentStableList[str],
) -> ConcurrentStableList[str]:
    """跨产品一致性校验（对着注册表现状）。

    Args:
        payload: 本次全量声明。
        current: 注册表现状（含本产品上一版）。
        domain_services: 业务域 → 承载服务键（域布局登记）。
        consumer_keys: 可作默认消费方 / 使用声明方的标识集合（服务键 + 产品键）。
        warnings: 警示收集器。

    Returns:
        ConcurrentStableList[str]: 错误明细（非空即拒绝本次注册）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    label = f"产品 {payload.product_key}"
    # 域基准 = 注册表现状 ∪ **本次声明的域**（第九类，07B `04_02` 重开）。
    # 必须并入本次声明：产品在同一份清单里同时声明「域」与「用该域的能力」，
    # 若只取注册表现状，首次注册时域尚未投影，能力会被误判「提供方业务域未登记」。
    domain_services = ConcurrentStableDict(domain_services)
    for entry in payload.domains:
        existing = domain_services.get(entry.domain_key)
        if not existing:
            domain_services.set(entry.domain_key, entry.service_key)
    registered_capabilities = _capability_kinds(payload, current)
    if (
        payload.service_key
        and payload.product_key != payload.service_key
        # 产品键与服务键允许不同（单服务产品通常相同），但服务行必须存在
        and not any(record.service_key == payload.service_key for record in payload.services)
        and not any(record.service_key == payload.service_key for record in current.of("services"))
    ):
        errors.add(f"{label}｜注册方服务 {payload.service_key} 未在服务行声明（注册方与服务行须一致）")
    # 服务行前置校验（07B `04_02`）：形态复用离线规则，跨产品唯一性对着注册表现状判
    errors.update(validate_declared_services(payload, current))
    errors.update(validate_declared_seeds(payload))
    errors.update(validate_seed_tables(payload))
    # 业务域声明（第九类，07B `04_02` 重开）：承载服务须在本次声明或注册表中；跨产品不得撞键
    errors.update(_validate_declared_domains(payload, current, label=label, warnings=warnings))
    # 作用域资源类型（第十类，07D `01_01`）：模块键归属与启用、形态、跨产品唯一
    errors.update(validate_scope_resource_types(payload, current, label=label))
    # 产品表单（第十一类，07B `02_08`）：跨产品业务码唯一、字段非空与键唯一
    errors.update(_validate_declared_product_forms(payload, current, label=label))
    for record in payload.collaborations:
        prefix = f"{label}｜能力 {record.name}"
        owner_domain = domain_services.get(record.domain)
        if owner_domain is None:
            errors.add(f"{prefix}：提供方业务域未登记（{record.domain}）")
        missing = _collaboration_missing(record)
        if missing:
            errors.add(f"{prefix}：{missing}")
        for consumer in record.default_consumers:
            if consumer not in consumer_keys:
                # 07B `03_01` 决策（§9 偏差 4，方案 A）：注册期只告警，不因「对端尚未注册」拒收。
                # 平台先起、产品后起是常态（平台自身清单就声明了产品消费方），硬校验会让基座无法启动；
                # 可兑现性由运行期判定（取不到即按能力调用语义失败 / 降级）与 `04_02` 跨仓对账兜底。
                warnings.add(f"{prefix}：默认消费方尚未注册（{consumer}；注册期放行，运行期按授权记录判定）")
    for usage in payload.usages:
        prefix = f"{label}｜使用声明 {usage.name}"
        if usage.name not in registered_capabilities:
            # 同上（方案 A）：提供方可能尚未启动，注册期只记警示；降级策略本身仍照常登记，
            # 运行期取不到能力按该策略处理（未声明降级即失败上抛）。
            warnings.add(f"{prefix}：被消费能力尚未注册（提供方未注册；运行期取不到按降级策略处理）")
            continue
        if usage.degrade == DEGRADE_STALE:
            errors.add(f"{prefix}：降级模式暂不支持（stale 需本地投影来源，当前未落地）")
        if usage.degrade != "none" and not usage.reason.strip():
            errors.add(f"{prefix}：声明降级须给出理由（reason 不得为空）")
        if usage.degrade != "none" and registered_capabilities.get(usage.name) in WRITE_KINDS:
            errors.add(f"{prefix}：写 / 强一致能力不得声明降级（kind={registered_capabilities.get(usage.name)}）")
    _validate_errcodes(payload, current, warnings=warnings, errors=errors, label=label)
    return errors


def _validate_declared_product_forms(
    payload: DeclarationPayload,
    current: RegistrySnapshot,
    *,
    label: str,
) -> ConcurrentStableList[str]:
    """注册期产品表单校验（第十一类记录，07B `02_08`）。

    校验项：

    1. **跨产品业务码唯一**：同业务码已被别的产品注册即拒（同产品覆盖放行）；
    2. **同一产品内不重复**：一份声明里同一业务码出现两次即拒；
    3. **字段非空且键唯一**：空表单无意义，字段键重复会让主表 `(mid, field_key)` 唯一约束报错。

    Args:
        payload: 本次全量声明。
        current: 注册表现状。
        label: 错误信息前缀。

    Returns:
        ConcurrentStableList[str]: 错误明细（空 = 通过）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    owners: ConcurrentStableDict[str, str] = ConcurrentStableDict(
        (record.code, record.product_key) for record in current.of("product_forms") if record.code
    )
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for record in payload.product_forms:
        prefix = f"{label}｜表单 {record.code}"
        if not record.code:
            errors.add(f"{prefix}：业务码为空")
            continue
        if record.code in seen:
            errors.add(f"{prefix}：同一产品内业务码重复声明")
            continue
        seen.add(record.code)
        owner = owners.get(record.code)
        if owner and owner != payload.product_key:
            errors.add(f"{prefix}：业务码已被产品 {owner} 声明（跨产品撞键，目录拒绝择一）")
        if not record.fields:
            errors.add(f"{prefix}：未声明任何字段")
            continue
        keys: ConcurrentStableSet[str] = ConcurrentStableSet()
        for item in record.fields:
            if item.field_key in keys:
                errors.add(f"{prefix}：字段键重复（{item.field_key}）")
            keys.add(item.field_key)
    return errors


def validate_scope_resource_types(
    payload: DeclarationPayload,
    current: RegistrySnapshot,
    *,
    label: str,
) -> ConcurrentStableList[str]:
    """注册期作用域资源类型校验（第十类记录，07D `01_01`）。

    校验项：

    1. **模块键归属本产品**：类型标识第一段须在「本次声明的服务行 ∪ 注册表已登记本产品服务行」中
       （机制自带的归属约束，防挂到别的产品的模块键上）；
    2. **模块键已登记且启用**：命中注册表但 `status != enabled` 即拒（**登记态**，租户开关不在此判）；
    3. **形态与命名规则**：委托 `scope_resource_type_issues()`（V1 / V5 / V6 / V7，唯一实现）；
    4. **跨产品唯一**：同键已被别的产品注册即拒；同一份声明内重复同样拒。

    Args:
        payload: 本次全量声明。
        current: 注册表现状。
        label: 错误信息前缀。

    Returns:
        ConcurrentStableList[str]: 错误明细（空 = 通过）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    allowed: ConcurrentStableSet[str] = ConcurrentStableSet(record.module_key for record in payload.services)
    enabled: ConcurrentStableSet[str] = ConcurrentStableSet(
        record.module_key for record in payload.services if record.status == ModuleStatus.ENABLED
    )
    for record in current.of("services"):
        if current.owner_of("services", record.module_key) != payload.product_key:
            continue
        allowed.add(record.module_key)
        if record.status == ModuleStatus.ENABLED:
            enabled.add(record.module_key)
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for resource_type in payload.resource_types:
        prefix = f"{label}｜资源类型 {resource_type.resource_type_key}"
        if resource_type.resource_type_key in seen:
            errors.add(f"{prefix}：同一份声明内类型标识重复")
            continue
        seen.add(resource_type.resource_type_key)
        errors.update(f"{label}｜{issue}" for issue in scope_resource_type_issues(resource_type, module_keys=allowed))
        if resource_type.module_key in allowed and resource_type.module_key not in enabled:
            errors.add(f"{prefix}：所属模块键未启用（{resource_type.module_key}；须已登记且 enabled）")
        owner = current.owner_of("resource_types", resource_type.resource_type_key)
        if owner is not None and owner != payload.product_key:
            errors.add(f"{prefix}：类型标识已被产品 {owner} 注册（全局唯一，不得跨产品复用）")
    return errors


def _validate_declared_domains(
    payload: DeclarationPayload,
    current: RegistrySnapshot,
    *,
    label: str,
    warnings: ConcurrentStableList[str],
) -> ConcurrentStableList[str]:
    """注册期业务域声明校验（第九类记录，07B `04_02` 重开）。

    校验项：
    1. 承载服务键须在**本次声明的服务行**或**注册表已登记服务行**中存在（防笔误）；
    2. 跨产品不得撞键：同 `domain_key` 且承载服务不同即拒；同键同服务（多产品共用承载服务）放行并记警示。

    口径与能力重名一致（`_validate_collaboration_names` 的跨清单版）：声明方只对自己名下的行负责，
    但域标识是**全局唯一**的资源（能力寻址第二段据此解析），故跨产品冲突必须在注册期拦下。

    Args:
        payload: 本次全量声明。
        current: 注册表现状。
        label: 错误信息前缀。
        warnings: 警示收集器。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    known_services: ConcurrentStableSet[str] = ConcurrentStableSet()
    for record in payload.services:
        if record.service_key:
            known_services.add(record.service_key)
    for record in current.of("services"):
        if record.service_key:
            known_services.add(record.service_key)
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for entry in payload.domains:
        prefix = f"{label}｜域 {entry.domain_key}"
        if entry.domain_key in seen:
            errors.add(f"{prefix}：同一份声明内业务域重复")
            continue
        seen.add(entry.domain_key)
        if known_services and entry.service_key not in known_services:
            errors.add(f"{prefix}：承载服务未登记（{entry.service_key}；须在服务行中声明）")
        owner = current.owner_of("domains", entry.domain_key)
        existing = next((record for record in current.of("domains") if record.domain_key == entry.domain_key), None)
        if existing is None or owner is None or owner == payload.product_key:
            continue
        if existing.service_key != entry.service_key:
            errors.add(
                f"{prefix}：业务域跨产品撞键（已被产品 {owner} 声明为承载服务 "
                f"{existing.service_key!r}，本次声明 {entry.service_key!r}）"
            )
        else:
            warnings.add(f"{prefix}：业务域已由产品 {owner} 声明为同一承载服务（多产品共用，放行）")
    return errors


def _collaboration_missing(record: CollaborationRecord) -> str | None:
    """按访问面类别检查必需要素。

    Args:
        record: 能力记录。

    Returns:
        str | None: 缺失说明；要素齐备为 None。
    """
    if record.kind == "codes":
        return None if record.permission_codes else "codes 类须声明业务码 / 权限码"
    if record.path is None:
        return f"访问面路径缺失（kind={record.kind}）"
    if record.kind == "txn-branch" and (record.branch_id is None or record.branch_op is None):
        return "txn-branch 类须声明 branch_id 与 branch_op"
    if record.kind == "dataset" and record.data_source_key is None:
        return "dataset 类须声明 data_source_key"
    return None


def _capability_kinds(payload: DeclarationPayload, current: RegistrySnapshot) -> ConcurrentStableDict[str, str]:
    """取「本次声明 + 注册表现状」的能力名 → 访问面类别。

    Args:
        payload: 本次声明。
        current: 注册表现状。

    Returns:
        ConcurrentStableDict[str, str]: 能力名 → 类别。
    """
    kinds: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for record in current.of("collaborations"):
        kinds.set(record.name, record.kind)
    for record in payload.collaborations:
        kinds.set(record.name, record.kind)
    return kinds


def _validate_errcodes(
    payload: DeclarationPayload,
    current: RegistrySnapshot,
    *,
    warnings: ConcurrentStableList[str],
    errors: ConcurrentStableList[str],
    label: str,
) -> None:
    """校验错误码段位与撞码。

    Args:
        payload: 本次声明。
        current: 注册表现状。
        warnings: 警示收集器。
        errors: 错误收集器。
        label: 错误定位前缀。
    """
    segments: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for record in payload.services:
        if record.errcode_segment:
            segments.set(record.module_key, record.errcode_segment)
    for record in current.of("services"):
        if record.errcode_segment:
            segments.setdefault(record.module_key, record.errcode_segment)
    platform_segments: ConcurrentStableSet[str] = ConcurrentStableSet(
        record.errcode_segment for record in current.of("services") if record.errcode_segment
    )
    taken: ConcurrentStableDict[int, str] = ConcurrentStableDict()
    for record in current.of("errcodes"):
        taken.set(int(record.code), str(record.product_key))
    for record in payload.errcodes:
        prefix = f"{label}｜错误码 {record.code}"
        segment = record.segment or ""
        if len(segment) != 2 or not segment.isdigit():
            errors.add(f"{prefix}：段位非法（{record.segment}）")
        elif not str(record.code).startswith(segment):
            errors.add(f"{prefix}：码与段位不一致（段 {segment}；平台段 {sorted(platform_segments)} 不得占用）")
        owner = taken.get(int(record.code))
        if owner is not None and owner != payload.product_key:
            errors.add(f"{prefix}：跨产品撞码（已被 {owner} 注册）")
    if payload.usages and not payload.collaborations:
        warnings.add(f"{label}：本次仅声明使用（消费）项，未声明本产品能力")
