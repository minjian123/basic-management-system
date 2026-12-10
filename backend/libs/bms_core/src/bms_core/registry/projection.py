"""注册表投影（07B `02_06`）：把**注册表快照**整体投影进进程内视图族。

投影采用「先复位、再登记」的整表重建而不是逐条增量，原因是声明会**演进**（同键换内容）与**退役**：

- 逐条增量在内容变化时会被「同键异值即拒」拦下（视图层的安全口径，不能为了投影而放宽）；
- 整表重建让进程内视图始终等于「注册表里 status=enabled 的行」，不残留旧值与退役项。

调用时机：平台进程在每次注册落库后、产品进程在启动期拉到快照后（同一函数、同一结果）。

> 视图层仍是**只读权威副本**：谁都不直接改视图，只从注册表重建。
"""

from collections.abc import Iterable
from typing import Any, cast

from bms_core.collaboration.usage import (
    CapabilityUsage,
    register_capability_usages,
    reset_capability_usages,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.datasource.registry import (
    DataSourceRecord,
    register_data_source_records,
    reset_data_source_records,
)
from bms_core.registry.declarations import RegistrySnapshot, declaration_key
from bms_core.resource_scope import (
    ScopeResourceTypeRecord,
    register_scope_resource_types,
    reset_scope_resource_types,
)
from bms_core.services.module_registry import (
    PRODUCT_CATALOG,
    SEED_CATALOG,
    SERVICE_CATALOG,
    CollaborationRecord,
    ErrorCodeRecord,
    ModuleRecord,
    ProductFormRecord,
    ProductRecord,
    ProductRouteRecord,
    SeedRecord,
    register_collaboration_records,
    register_error_code_records,
    register_product_form_records,
    register_product_records,
    register_product_routes,
    register_seed_records,
    register_service_records,
    reset_collaboration_records,
    reset_error_code_records,
    reset_product_form_records,
    reset_product_records,
    reset_product_routes,
    reset_seed_records,
    reset_service_records,
)

__all__ = ["project_registry"]


def project_registry(view: RegistrySnapshot) -> None:
    """把注册表快照整体投影进进程内视图族（未退役记录）。

    Args:
        view: 注册表快照（十类记录 + 退役标记 + 声明方）。

    说明：`_enabled()` 的语义是「未退役」——`status = disabled` 的记录仍会进入视图，
    由各视图自行判定（如作用域资源类型要区分「未注册」与「已停用」）。
    """
    reset_product_records()
    reset_service_records()
    reset_product_routes()
    reset_data_source_records()
    reset_collaboration_records()
    reset_seed_records()
    reset_error_code_records()
    reset_capability_usages()
    reset_scope_resource_types()
    reset_product_form_records()
    register_product_records(
        cast("Iterable[ProductRecord]", _without_constants(view, "products", _constant_product_keys()))
    )
    register_service_records(
        cast("Iterable[ModuleRecord]", _without_constants(view, "services", _constant_service_keys()))
    )
    register_product_routes(cast("Iterable[ProductRouteRecord]", _enabled(view, "product_routes")))
    register_data_source_records(cast("Iterable[DataSourceRecord]", _enabled(view, "data_sources")))
    register_collaboration_records(cast("Iterable[CollaborationRecord]", _enabled(view, "collaborations")))
    register_seed_records(cast("Iterable[SeedRecord]", _without_constants(view, "seeds", _constant_seed_names())))
    register_error_code_records(cast("Iterable[ErrorCodeRecord]", _enabled(view, "errcodes")))
    _project_usages(view)
    _project_domains(view)
    _project_scope_resource_types(view)
    register_product_form_records(cast("Iterable[ProductFormRecord]", _enabled(view, "product_forms")))


def _project_domains(view: RegistrySnapshot) -> None:
    """按注册表快照重建「业务域 → 承载服务」视图（第九类，07B `04_02` 重开）。

    域视图原由各仓 `deploy/boundaries/domain_layout.json` 文件派生；改为声明后**只从注册表重建**，
    平台不再读取任何产品仓文件（这也是跨仓装载与 CI 单仓环境能成立的前提）。

    整表重建语义与其它类一致：先复位、再按未退役记录登记。

    Args:
        view: 注册表快照。
    """
    from bms_core.boundary.domains import DomainEntry
    from bms_core.services.module_registry import register_domain_services, reset_domain_services

    reset_domain_services()
    mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    # 直接遍历、不走 `_enabled`：后者按 `declaration_key` 取退役标记，而脏数据（非域对象）没有
    # `domain_key`，会在取键处抛 AttributeError——防御性跳过必须发生在取键之前。
    for record in view.of("domains"):
        if not isinstance(record, DomainEntry):
            continue
        if view.is_retired("domains", record.domain_key):
            continue
        mapping.set(record.domain_key, record.service_key)
    if mapping:
        from bms_core.core.concurrent import ConcurrentStableFrozenDict

        register_domain_services(ConcurrentStableFrozenDict(mapping))


def _constant_product_keys() -> ConcurrentStableSet[str]:
    """平台内建产品档案常量（`PRODUCT_CATALOG`）的产品键集合。

    Returns:
        ConcurrentStableSet[str]: 产品键集合（常量已承载，投影不重复登记）。
    """
    return ConcurrentStableSet(record.product_key for record in PRODUCT_CATALOG)


def _constant_service_keys() -> ConcurrentStableSet[str]:
    """平台自身服务行常量（`SERVICE_CATALOG`）的模块键集合。

    Returns:
        ConcurrentStableSet[str]: 模块键集合（这些行由代码常量承载，投影时不重复登记）。
    """
    return ConcurrentStableSet(record.module_key for record in SERVICE_CATALOG)


def _constant_seed_names() -> ConcurrentStableSet[str]:
    """平台自身种子常量（`SEED_CATALOG`）的种子名集合。

    Returns:
        ConcurrentStableSet[str]: 种子名集合（同上，代码常量优先）。
    """
    return ConcurrentStableSet(record.name for record in SEED_CATALOG)


def _without_constants(
    view: RegistrySnapshot, kind: str, constant_keys: ConcurrentStableSet[str]
) -> ConcurrentStableList[object]:
    """取某类未退役、且不由代码常量承载的记录。

    Args:
        view: 注册表快照。
        kind: 声明类别。
        constant_keys: 平台常量已承载的业务键。

    Returns:
        ConcurrentStableList[object]: 记录（插入序）。
    """
    return ConcurrentStableList(
        record for record in _enabled(view, kind) if declaration_key(kind, record) not in constant_keys
    )


def _enabled(view: RegistrySnapshot, kind: str) -> ConcurrentStableList[object]:
    """取某类「未退役」记录。

    Args:
        view: 注册表快照。
        kind: 声明类别。

    Returns:
        ConcurrentStableList[object]: 未退役记录（插入序）。
    """
    return ConcurrentStableList(
        record for record in view.of(kind) if not view.is_retired(kind, declaration_key(kind, record))
    )


def _project_usages(view: RegistrySnapshot) -> None:
    """按声明方分组投影使用声明（声明方即消费方，键取 `owners`）。

    Args:
        view: 注册表快照。
    """
    grouped: ConcurrentStableDict[str, ConcurrentStableList[CapabilityUsage]] = ConcurrentStableDict()
    for record in _enabled(view, "usages"):
        usage = record if isinstance(record, CapabilityUsage) else None
        if usage is None:
            continue
        owner = view.owner_of("usages", usage.name) or ""
        if not owner:
            continue
        if owner not in grouped:
            grouped.set(owner, ConcurrentStableList())
        cast("ConcurrentStableList[CapabilityUsage]", grouped.get(owner)).add(usage)
    for declarer, usages in grouped.items():
        # 消费者视图（`capability_usage_view()`）是「声明方 → 声明列表」的登记位；
        # 注册表是权威来源，这里按声明方覆盖登记（退役项已在 `_enabled` 过滤）
        register_capability_usages(declarer, usages)


def _project_scope_resource_types(view: RegistrySnapshot) -> None:
    """按注册表快照重建作用域资源类型视图（第十类，07D `01_01`）。

    与其它类同样整表重建；差别只在于视图**保留 `disabled`**（作用域校验要区分「未注册」与
    「已停用」，两类失败码不同），仅排除 `retired`——`_enabled()` 即该语义。

    Args:
        view: 注册表快照。
    """
    register_scope_resource_types(cast("Iterable[ScopeResourceTypeRecord]", _enabled(view, "resource_types")))


def refresh_module_registry(app: Any) -> None:
    """装载动作完成后刷新**应用级服务目录快照**（产品自持、装载注册口径）。

    投影（`project_registry`）只重建进程内的装载载体；应用级视图以 `app.state.module_registry`
    为准，必须在每次装载后重新构造一次，避免「快照过期」——但不提供「查询时实时计算」的入口
    （12_03：应用级快照，非进程级可变注册表）。

    Args:
        app: 应用实例（`state.module_registry` / `state.service_client` 由本函数维护）。
    """
    from bms_core.services.module_registry import ModuleRegistry, service_catalog_view

    registry = ModuleRegistry(service_catalog_view())
    app.state.module_registry = registry
    service_client = getattr(app.state, "service_client", None)
    if service_client is not None and hasattr(service_client, "catalog_provider"):
        service_client.catalog_provider = registry.catalog_records
