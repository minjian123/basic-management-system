"""协作域进程级登记的保存-恢复（第 65 批 collaboration 用例共用）。

为什么需要：能力目录 / 域承载映射 / 产品档案 / 表归属注入 / 能力使用声明 / 授权视图来源与快照 /
拓扑快照与实例上下文都是**进程级可变全局**。装配态应用已按真实清单装过一次，用例改写后不恢复，
同 worker 的后继用例会看到被改过的能力与域集合（表现为「能力未声明」「业务域未在本实例启用」），
且与「本用例的库是否干净」无关。

口径与 `bms_core.testing.fixtures.isolated_topology` 一致：**用例前留存、用例后恢复**（留存而非
清空，使不经装配直调解析函数的用例仍看到与用例开始前一致的状态）。本模块只做保存-恢复，造数一律
由用例经生产同一套 `register_*` 入口完成。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from bms_core.collaboration import grant as grant_module
from bms_core.collaboration import topology as topology_module
from bms_core.collaboration.grant import (
    register_capability_grant_source,
    reset_capability_grants,
)
from bms_core.collaboration.topology import (
    reset_instance_context,
    reset_topology_resolver,
    reset_topology_snapshots,
    restore_topology_state,
    topology_state,
)
from bms_core.collaboration.usage import (
    capability_usage_view,
    register_capability_usages,
    reset_capability_usages,
)
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.services.module_registry import (
    collaboration_catalog_view,
    domain_service_view,
    product_catalog_view,
    register_collaboration_records,
    register_domain_services,
    register_product_records,
    reset_collaboration_records,
    reset_domain_services,
    reset_product_records,
)
from bms_core.services.table_registry import (
    injected_table_records,
    register_table_records,
    reset_table_records,
)

__all__ = ["clear_collaboration_catalogs", "isolated_collaboration_catalogs"]


def clear_collaboration_catalogs() -> None:
    """把协作域各进程级登记清空到基线（用例内造数前调用）。

    授权视图快照经 `prime_grant_views` 之外的路径写入，故清空走 `reset_capability_grants`
    （来源与快照一并清）；拓扑快照与实例上下文同理。
    """
    reset_collaboration_records()
    reset_domain_services()
    reset_product_records()
    reset_table_records()
    reset_capability_usages()
    reset_capability_grants()
    reset_topology_snapshots()
    reset_instance_context()
    reset_topology_resolver()


@contextmanager
def isolated_collaboration_catalogs() -> Generator[None]:
    """保存协作域进程级登记 → 清空为基线 → 用例结束恢复。

    Yields:
        None: 用例运行期（期间可自由经 `register_*` 造数）。
    """
    capabilities = collaboration_catalog_view()
    domains = domain_service_view()
    products = product_catalog_view()
    tables = injected_table_records()
    usages = capability_usage_view()
    source = grant_module._SOURCE_HOLDER.get(grant_module._SOURCE_KEY)
    snapshots = ConcurrentStableList(grant_module._SNAPSHOTS.to_list())
    resolver = topology_module._active_resolver
    state = topology_state()
    clear_collaboration_catalogs()
    try:
        yield
    finally:
        clear_collaboration_catalogs()
        if capabilities:
            register_collaboration_records(capabilities)
        if domains:
            register_domain_services(ConcurrentStableFrozenDict(domains.to_list()))
        if products:
            register_product_records(products)
        if tables:
            register_table_records(tables)
        for consumer, declared in usages.items():
            register_capability_usages(consumer, declared)
        if source is not None:
            register_capability_grant_source(source)
        for key, snapshot in snapshots:
            grant_module._SNAPSHOTS.set(key, snapshot)
        restore_topology_state(state)
        if resolver is not None:
            topology_module.register_topology_resolver(resolver)
