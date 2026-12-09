"""平台自身声明的注册装配（07B `02_06`）：启动钩子。

- **何时执行**：platform 服务启动钩子——早于「能力使用声明校验」与「授权基线同步」，
  因为声明是它们的前置（视图与授权都从注册表派生）；
- **注册内容**：本仓 `deploy/registry/*.toml` 全量——平台自身 `platform.toml`（并入
  `SERVICE_CATALOG` 服务行常量）+ 同仓内建服务清单（如 `notification.toml`），各以**自身产品键
  身份**走同一套校验与对账；**不读别的产品仓文件**；
- **为什么同仓清单也要上报**：`deploy/registry/*.toml` 是**注册输入**，装配期先注入进程视图，
  随后 `project_registry()` 按注册表快照整表重建——未上报的清单会从视图里消失（能力目录丢条目、
  授权基线被误判「声明已移除」并置 disabled，第 77 批实测每会话复现）；
- **落库 + 投影**：走与产品上报同一条 `DeclarationRegistryService.register()`，落库后按注册表快照
  重建进程内视图；
- **失败语义**：校验 / 冲突 / 撞键一律**拒启**；库不可用（未初始化）降级放行并打标记——
  与 `02_04` 的授权同步同口径（取用路径仍 fail-closed）。
"""

from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import CatalogError
from bms_core.core.logging import get_logger
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.registry.declarations import DeclarationPayload, RegistrySnapshot, from_manifest
from bms_core.registry.products import load_product_manifest, local_manifest_paths
from bms_core.registry.projection import project_registry, refresh_module_registry
from bms_core.services.module_registry import SERVICE_CATALOG, ModuleRecord
from bms_platform.domains.platform_registry.services.declaration_registry import DeclarationRegistryService

__all__ = ["bootstrap_platform_declarations", "local_declaration_payloads", "with_platform_services"]

_LOGGER = get_logger("bms.platform.declaration")


def _platform_manifest_path(service_key: str) -> Path:
    """定位平台自身清单（本仓 `deploy/registry/<服务键>.toml`）。

    Args:
        service_key: 本服务标识（`[app].service`）。

    Returns:
        Path: 平台清单路径。

    Raises:
        CatalogError: 本仓清单缺失（平台自身声明无处可读，拒绝启动）。
    """
    for path in local_manifest_paths():
        if path.name == f"{service_key}.toml":
            return path
    raise CatalogError(f"平台自身声明缺失：deploy/registry/{service_key}.toml（本仓清单未发现）")


def local_declaration_payloads(service_key: str) -> ConcurrentStableList[DeclarationPayload]:
    """启动期需上报的声明载荷（平台自身在前、同仓内建服务清单在后）。

    口径：**只读本仓** `deploy/registry/*.toml`（与装配期清单注入同一发现规则），不读别的产品仓。
    每份清单以自身 `product_key` 作为声明方，跨产品撞键由注册通道按现状拦下。

    Args:
        service_key: 本服务标识（决定哪份清单是「平台自身」）。

    Returns:
        ConcurrentStableList[DeclarationPayload]: 载荷序列（平台自身载荷已并入服务行常量）。

    Raises:
        CatalogError: 平台自身清单缺失或 TOML 非法。
    """
    own_path = _platform_manifest_path(service_key)
    payloads: ConcurrentStableList[DeclarationPayload] = ConcurrentStableList(
        (with_platform_services(from_manifest(load_product_manifest(own_path))),)
    )
    for path in local_manifest_paths():
        if path.name == own_path.name:
            continue
        payloads.add(from_manifest(load_product_manifest(path)))
    return payloads


async def bootstrap_platform_declarations(app: FastAPI) -> None:
    """启动钩子：注册本仓全部自持声明并重建权威视图。

    Args:
        app: 应用实例（取配置 / 引擎注册表 / 会话工厂）。

    Raises:
        CatalogError: 声明校验不过、跨产品撞键或落库失败（拒启）。
    """
    settings = app.state.settings
    if not settings.registry.register_on_startup:
        # 单测 / 单仓自检：由用例显式调注册端点，避免启动期按「声明即全量」退役夹具行
        _LOGGER.info("declaration_register_skipped", reason="registry.register_on_startup=false")
        return
    service_key = str(settings.app.service or "platform")
    payloads = local_declaration_payloads(service_key)
    own = payloads[0]
    if own.product_key != service_key:
        raise CatalogError(f"平台清单归属与服务标识不一致：清单 {own.product_key}，服务 {service_key}")
    engine_registry: EngineRegistry = app.state.engine_registry
    session_factory: SessionFactory = app.state.session_factory
    registered = False
    snapshot: RegistrySnapshot | None = None
    try:
        for payload in payloads:
            changed, current = await _register_payload(
                engine_registry=engine_registry,
                session_factory=session_factory,
                payload=payload,
            )
            # 只要有一份真的写过库，视图已由 `register()` 按库内快照重建（含全部声明方），
            # 无需再投影一次；全部无差异时才用最后读到的现状重建（新进程启动时视图是空的）。
            registered = registered or changed
            snapshot = current
    except SQLAlchemyError as exc:
        # 库未初始化：数据库未就绪属部署错误，拒启（不再带病启动）
        _LOGGER.critical("declaration_register_unavailable", error=type(exc).__name__, detail=str(exc))
        raise CatalogError(f"平台声明注册失败：库未就绪（{type(exc).__name__}: {exc}）") from exc
    except CatalogError:
        raise
    except Exception as exc:
        raise CatalogError(f"平台声明注册失败：{type(exc).__name__}: {exc}") from exc
    if not registered and snapshot is not None:
        project_registry(snapshot)
        refresh_module_registry(app)
        _LOGGER.info("declaration_register_skipped", reason="no_change")


async def _register_payload(
    *,
    engine_registry: EngineRegistry,
    session_factory: SessionFactory,
    payload: DeclarationPayload,
) -> tuple[bool, RegistrySnapshot]:
    """对账并落库单份声明（无差异不写库）。

    **读门预检**：只读会话里算一次对账计划（读门共享、可并发），计划为空直接返回，
    完全不进写门。写门是整库独占，几十路并发启动时每个 worker 都要在这段排 5~7s
    （13_08 实测：减掉十几段其它写门后，等写仍由这一段锁死）——把比对挪到读门后，
    「无差异」的多数启动不再付这笔排队，只有真差异（首启 / 清单变更）才进写门。
    与「读门内等写门」的互等场景不同：这里读门内不做任何升级或等待，算完即释放。

    Args:
        engine_registry: 引擎注册表。
        session_factory: 会话工厂。
        payload: 单份声明载荷。

    Returns:
        tuple[bool, RegistrySnapshot]: （是否真的写过库, 写前读到的注册表现状）。
    """
    async with session_scope(
        engine_registry,
        db_key=PLATFORM_DB_KEY,
        read_only=True,
        factory=session_factory,
    ) as session:
        plan, _, current = await DeclarationRegistryService(session).plan(payload)
    if plan.is_empty():
        return False, current
    async with session_scope(
        engine_registry,
        db_key=PLATFORM_DB_KEY,
        # 首次全量注册是「整段临界区」：库刚建好时要写八类声明全量，合法地要跑若干秒，
        # 用单次写的短上限会把正常首启打死（实测首次 5s+ 直接超时拒启）。
        factory=session_factory,
    ) as session:
        service = DeclarationRegistryService(session)
        # 读门判断与落库之间，别的 worker 可能已经把同样的声明写完：门内以现状为准重算，
        # 计划转空就不再重复写（并发启动收敛，不会「读到有差异、进门发现已被写」而重写一遍）。
        plan, _, current = await service.plan(payload)
        if plan.is_empty():
            return False, current
        report = await service.register(payload)
        # 事务边界归调用方（`session_scope` 只建会话）：不 commit 则本次注册随会话释放回滚，
        # 表现为「日志显示注册成功、库里查不到行」，并让后续产品进程经 HTTP 拉取时对账全红。
        await session.commit()
    _LOGGER.info(
        "declaration_registered",
        product_key=report.product_key,
        created=dict(report.created),
        updated=dict(report.updated),
        retired=dict(report.retired),
    )
    for message in report.warnings:
        _LOGGER.warning("declaration_register_warning", detail=message)
    return True, current


def with_platform_services(payload: DeclarationPayload) -> DeclarationPayload:
    """把平台自身服务行（`SERVICE_CATALOG` 常量）并入注册载荷。

    平台各模块在 `SERVICE_CATALOG` 中是代码常量（`sys` / `identity` / …），不走清单；
    注册把它们作为「平台自身声明」的一部分提交，`sys_module` 的行由此单一入口写入。

    Args:
        payload: 清单解析出的载荷。

    Returns:
        DeclarationPayload: 补入服务行后的载荷（服务行排在清单服务行之前）。
    """
    # 只并入**平台自身**的服务行（`product_key` 为空）：`SERVICE_CATALOG` 里还含产品模块
    # （`pur` / `pay` / …），那些行归各自产品声明，平台代声明会与产品注册撞键
    services: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
        record for record in SERVICE_CATALOG if not record.product_key
    )
    for record in payload.services:
        if record.module_key not in {item.module_key for item in services}:
            services.add(record)
    return DeclarationPayload(
        product_key=payload.product_key,
        service_key=payload.service_key,
        contract_version=payload.contract_version,
        products=payload.products,
        services=ConcurrentStableFrozenList(services),
        product_routes=payload.product_routes,
        data_sources=payload.data_sources,
        collaborations=payload.collaborations,
        seeds=payload.seeds,
        errcodes=payload.errcodes,
        usages=payload.usages,
        domains=payload.domains,
        # 第十类声明必须原样带过去：漏传等于在启动链上静默丢掉整段资源类型声明
        resource_types=payload.resource_types,
    )
