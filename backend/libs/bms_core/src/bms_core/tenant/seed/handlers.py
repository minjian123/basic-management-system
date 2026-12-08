"""各服务种子分支处理器注册（07B `02_03`）：把**本服务声明的种子**挂进 XA 分支注册表。

为什么放在基座：种子声明带 `service`（执行服务键），拆分部署下每条种子只能在**声明方进程**里
执行——platform 进程不能替 `tenant` 服务写 `platform_tenant` 库（单元守卫 10008 拒）。
本模块按 `service == 本服务` 过滤声明、按 `module:entry` 动态导入入口，各服务一行调用即可具备
「本服务种子可被编排远程驱动」的能力，不必逐个手写 op 映射（原 `platform` 的 11 条写死映射由本
模块统一取代，见 2026-12-08 mjbk 全量重建实测）。

口径：

- **声明是唯一来源**：可注册项 = `deploy/registry/*.toml` 中 `service` 等于本服务的种子；
  未声明的不注册（执行方拿不到即 `rejected`，不静默成功）；
- **幂等**：同一 `op` 已登记即跳过（多服务同进程 / 重复装配不报错）；
- **入口签名统一**：`async def entry(session, args) -> None`，与 `BranchHandler` 同构。
"""

from importlib import import_module
from typing import cast

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.registry.products import load_product_manifests
from bms_core.services.module_registry import SeedRecord, seed_catalog_view
from bms_core.transaction.base import BranchHandler, BranchHandlerRegistry

__all__ = ["register_service_seed_handlers", "service_seed_records"]


def service_seed_records(service_key: str) -> ConcurrentStableList[SeedRecord]:
    """取本服务声明的种子记录（装载清单后按 `service` 过滤）。

    Args:
        service_key: 本服务标识（与种子声明的 `service` 同口径）。

    Returns:
        ConcurrentStableList[SeedRecord]: 本服务种子声明（插入序）。
    """
    load_product_manifests(ConcurrentStableList())
    return ConcurrentStableList(record for record in seed_catalog_view() if record.service == service_key)


def register_service_seed_handlers(registry: BranchHandlerRegistry, *, service_key: str) -> BranchHandlerRegistry:
    """把本服务声明的种子入口登记进分支处理器注册表（幂等：已登记即跳过）。

    Args:
        registry: 分支处理器注册表（由服务 `build_branch_handlers` 传入并复用）。
        service_key: 本服务标识（只注册 `service` 等于它的种子）。

    Returns:
        BranchHandlerRegistry: 同一个注册表（便于链式调用）。

    Raises:
        ImportError: 声明模块不可导入（清单装载期已校验可导入，此处属运行时环境错误）。
        AttributeError: 声明入口在模块内不存在。
    """
    for record in service_seed_records(service_key):
        op = record.op or record.name
        if registry.resolve(op) is not None:
            continue
        module = import_module(record.module)
        registry.register(op, cast("BranchHandler", getattr(module, record.entry)))
    return registry
