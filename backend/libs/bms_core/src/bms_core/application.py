"""服务应用装配基座：把每服务都需要的应用构造与生命周期收敛到共享库。

- `service_lifespan`：共享应用生命周期——启动校验（离线清单校验 + 开发库自动建表 + 接库服务目录校验）
  + 工厂 / 插件装配（完成后标记就绪），关闭时先取消就绪再统一释放异步资源；与 02_02 平台服务语义一致。
- `BaseServiceApplicationFactory`：服务应用工厂基座（继承 `BaseApplicationFactory`）——承载通用装配
  编排（服务身份 / 中间件 / 异常处理 / 状态与前缀工厂 / 引擎注册表 / 租户源 / 插件装配 / 探针），
  各服务只声明身份、业务路由与可选钩子，装配行为不改。
- **产品服务装配（12_03）**：服务目录为**应用级视图**——工厂经 `service_records()` 注入本服务补充记录
  （产品服务清单）与 `SERVICE_CATALOG` 拼接，落 `app.state.module_registry`；启动校验（离线清单 /
  接库对账 / 事件契约域）一律以该视图为准，产品服务不再隐式依赖平台固定服务集；声明 `product_key`
  的产品服务另做产品维度 fail-closed 校验（`validate_product_service_records()`）。平台服务不覆写钩子
  / 不声明 `product_key`，视图与校验口径与既有完全一致。

服务侧用法：声明 `service_name` / `service_title` / `version` / `contract_version`，覆写 `service_routers()`
返回业务路由；服务专属 state 覆写 `configure_service()`，创建前调整配置覆写 `prepare_settings()`；
产品服务另声明 `product_key` 并覆写 `service_records()` 返回本产品服务清单。

- **产品 `form_key` 清单注入**：表单标识清单同为**应用级视图**——工厂经 `form_records()` 注入本产品登记项
  （`FormRecord`），基座经 `merge_form_records()` 与 `FORM_CATALOG` 拼接后落 `app.state.form_registry`
  （无进程级注册表、不改常量）；`GET /api/v1/form-keys` 一律取该视图。平台服务不覆写钩子，视图严格等于
  `FORM_CATALOG`，行为不变。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import cast

from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy import select

from bms_core.api import health
from bms_core.api.audit_middleware import OperationAuditMiddleware
from bms_core.api.base import API_PREFIX
from bms_core.api.errors import register_exception_handlers
from bms_core.api.metrics import router as metrics_router
from bms_core.api.middleware import (
    AppContextMiddleware,
    EdgeGuardMiddleware,
    ReadOnlyMiddleware,
    RequestLoggingMiddleware,
    TenantMiddleware,
    TraceIdMiddleware,
)
from bms_core.api.plugins import router as plugins_router
from bms_core.audit.classes import AuditClass, merge_audit_classes
from bms_core.audit.field_capture import install_field_audit
from bms_core.cache.base import CacheRegion
from bms_core.catalog.loader import is_catalog_authority, load_catalog_snapshot
from bms_core.collaboration.bootstrap import bootstrap_remote_topologies
from bms_core.collaboration.usage import (
    CapabilityUsage,
    register_capability_usages,
    validate_capability_usages,
)
from bms_core.collaboration.usage import (
    capability_usages as registered_capability_usages,
)
from bms_core.core.assembly import assemble_base_plugins, assemble_plugins, register_platform_plugins
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings, get_settings, validate_startup
from bms_core.core.exceptions import CatalogError, EventContractError
from bms_core.core.factory import BaseApplicationFactory, register_factory, resolve_factory
from bms_core.core.id import IdGeneratorFactory
from bms_core.core.logging import configure_logging, get_logger
from bms_core.core.plugin import build_plugin_registry, resolve_plugin
from bms_core.core.resources import ResourceManager
from bms_core.core.service import ServiceIdentity, attach_service
from bms_core.core.service_endpoints import (
    register_service_endpoints,
    register_service_instances,
    reset_service_endpoints,
)
from bms_core.datasource.registry import DATA_SOURCE_CATALOG, DataSourceOrigin, DataSourceRegistry
from bms_core.db.bootstrap import ensure_unit_schema
from bms_core.db.engine import EngineFactory
from bms_core.db.health import PrimaryHealth
from bms_core.db.keys import PLATFORM_DB_KEY, PLATFORM_SERVICE_KEY
from bms_core.db.registry import EngineRegistry, pool_budget_warnings, tenant_pool_budget_warnings
from bms_core.db.session import DbSession, SessionFactory, session_scope
from bms_core.db.tenant_remote import register_remote_tenant_source
from bms_core.db.tenant_source import build_tenant_lookup
from bms_core.events.base import BaseEventConsumerGroup
from bms_core.events.consumer_records import (
    EventConsumerRecord,
    merge_event_consumer_records,
    validate_event_consumer_records,
)
from bms_core.events.contracts import default_event_contract_registry, validate_event_registry
from bms_core.extension.base import ExtensionRequirement, verify_extension_requirements
from bms_core.lock.base import BaseDistributedLock
from bms_core.masking.base import get_masker
from bms_core.metrics.base import BaseMetrics
from bms_core.models.ownership import SysTableOwnership
from bms_core.optionset.base import BaseOptionSet
from bms_core.optionset.contract import apply_option_set_contracts
from bms_core.optionset.manifest import ManifestOptionSet
from bms_core.registry.boot import bootstrap_declarations
from bms_core.registry.forms import FormRecord, FormRegistry, merge_form_records
from bms_core.registry.products import load_product_manifests
from bms_core.registry.projection import refresh_module_registry
from bms_core.schemas.common import ApiResponse
from bms_core.servicecall.base import BaseServiceClient
from bms_core.services.module_registry import (
    ModuleRecord,
    ModuleRegistry,
    ProductRouteRecord,
    enabled_service_keys,
    injected_service_records,
    product_routes_view,
    register_service_records,
    validate_catalog,
    validate_product_service_records,
)
from bms_core.services.table_registry import (
    TableOwnershipRegistry,
    TableRecord,
    register_table_records,
    table_ownership_view,
    validate_table_ownership,
)
from bms_core.tenant.db import register_db_tenant_self_service
from bms_core.tenant.membership import build_tenant_membership_store
from bms_core.tenant.membership_remote import register_remote_tenant_membership_store
from bms_core.tenant.seed.handlers import register_service_seed_handlers
from bms_core.tracing.setup import setup_observability
from bms_core.transaction.base import BranchHandlerRegistry
from bms_core.workerid.base import BaseWorkerIdRegistry
from bms_core.workerid.lease import ensure_worker_id_ready

__all__ = ["BaseServiceApplicationFactory", "service_lifespan"]

_LOGGER = "bms_core.application"


def _validate_data_sources(settings: Settings, app: FastAPI | None = None) -> None:
    """数据源登记启动期校验（02_01，fail-closed）。

    1. 清单自校验：标识格式 `^[a-z][a-z0-9_]*$`、全局唯一、名称 / 出口非空、`kind` / `origin` / 策略合法、
       白名单字段名合法、`origin=product` 必带 `product_key`（规则实现只有 `DataSourceRegistry.validate()` 一处）。
    2. 覆盖校验（仅 `[data_source].provider=routed` **且本进程已登记提供者**时）：`origin=platform` 的登记项
       必须能解析到本地提供者；产品来源豁免（前端直取产品命名空间），`http` 出口的其他服务也豁免
       （它们本就没有本地提供者，无条件校验会让除 platform 外的服务全部启动失败）。

    校验对象是**本仓内建清单** `DATA_SOURCE_CATALOG`，不含产品清单注入项：产品条目由装载入口
    （`register_data_source_records` 同键异值即拒）与跨仓对账保证，其出口指向产品命名空间，本进程本就不该
    有提供者。若把注入项一并校验，任何产品的清单笔误（如策略值拼错）都会让**所有服务**起不来，且
    校验结果随「本进程装载了哪些产品」漂移（实测：tenant 服务因产品示例条目而拒启）。

    Args:
        settings: 应用配置。
        app: 应用实例（取装载清单注册的选项集值域）；缺省按仓内清单装载（离线 / 单测口径）。

    Raises:
        CatalogError: 存在违规（标识格式 / 重复 / 覆盖缺失等）。
    """
    from bms_core.dict.outlet import registered_data_sources

    registry = DataSourceRegistry(DATA_SOURCE_CATALOG)
    option_sets: ConcurrentStableList[BaseOptionSet] = ConcurrentStableList()
    if app is not None:
        option_sets.update(cast("ConcurrentStableList[BaseOptionSet]", getattr(app.state, "platform_option_sets", ())))
    else:
        manifests = load_product_manifests(ConcurrentStableList())
        option_sets.update(
            ManifestOptionSet(record)
            for manifest in manifests
            if manifest.product_key == "platform"
            for record in manifest.option_sets
        )
    valid_kinds: ConcurrentStableList[str] = ConcurrentStableList()
    for option_set in option_sets:
        if option_set.key == "bms.datasource.kind":
            valid_kinds.update(item.value for item in option_set.items())
    errors = ConcurrentStableList(registry.validate(valid_kinds=valid_kinds or None))
    providers = registered_data_sources()
    # 只在本进程确实承担字典取数（已登记提供者）且出口为统一出口时才做覆盖校验：
    # 非平台服务用 `http` 出口、也不注册本地提供者，无条件校验会让它们启动失败。
    if settings.data_source.provider == "routed" and providers:
        for record in registry.catalog_records():
            if record.origin != DataSourceOrigin.PLATFORM.value:
                continue
            if record.data_source not in providers:
                errors.add(
                    f"数据源无提供者覆盖：{record.data_source_key!r}（出口 {record.data_source!r} 未登记；"
                    "新增字典须同时登记清单与取数实现）"
                )
    if errors:
        get_logger("bms").critical("data_source_catalog_invalid", errors=errors)
        raise CatalogError("数据源登记校验失败：" + "；".join(errors))


async def _validate_service_catalog(app: FastAPI) -> None:
    """接库服务目录校验：取目录快照校验并拒启（失败一律拒启，不放行）。

    取数路径（见 `bms_core/catalog/loader.py`）：

    - `platform`（目录单一权威）：本地读**本服务平台库** `sys_module`，读失败即拒启（`CatalogError`）；
    - 其余服务：经 `service_client` 调 `GET /api/v1/modules/snapshot`；**不可达 / 响应非法 / 目录为空
      一律拒启**（部署错误当场暴露，不带病启动）。

    对账清单取**应用级视图**（`app.state.module_registry.catalog_records()`；平台服务等于
    `SERVICE_CATALOG`，产品服务为「平台清单 + `service_records()` 注入记录」）——产品行随注入进入
    对账，产品服务不因平台固定清单产生隐式依赖（12_03）。

    Args:
        app: 应用实例（取引擎注册表 / 会话工厂 / 服务身份 / 服务目录视图）。

    Raises:
        CatalogError: 权威服务目录不可读（表缺失 / 连接失败）或校验冲突（唯一 / 对账 / 契约版本）。
    """
    logger = get_logger("bms")
    identity = cast("ServiceIdentity", app.state.service_identity)
    try:
        records = await load_catalog_snapshot(app)
    except CatalogError:
        raise
    except Exception as exc:  # 契约不可达 / 未装配 / 响应非法：部署或装配错误，拒启
        logger.critical("service_catalog_snapshot_unavailable", detail=f"{type(exc).__name__}: {exc}")
        raise CatalogError(f"服务目录快照取数失败（{type(exc).__name__}: {exc}）") from exc
    if not records:
        logger.critical("service_catalog_empty", hint="服务目录无登记行")
        raise CatalogError("服务目录为空：本服务库未播种服务目录行（先执行服务目录种子）")
    # 常量维度对账的取数面：**平台行 + 本产品行**（其余产品行归各自进程 / 注册通道）
    product_key = cast("str | None", app.state.service_product_key)
    catalog = _scope_catalog(cast("ModuleRegistry", app.state.module_registry).catalog_records(), product_key)
    records = _scope_catalog(records, product_key)
    own_keys: ConcurrentStableSet[str] | None = None
    if not is_catalog_authority(identity.name):
        # 产品进程：对账基准只含「平台自身行 + 本产品行」。常量里其他产品的行归各自进程注册，
        # 计入会让每个产品进程启动即报「库中缺登记行」（07B `04_02` 重开补正）。
        own_keys = ConcurrentStableSet(record.module_key for record in injected_service_records())
    errors = validate_catalog(
        catalog,
        records,
        service_key=identity.name,
        contract_version=identity.contract_version,
        routes=_scope_product_routes(records),
        own_keys=own_keys,
    )
    if errors:
        logger.critical("service_catalog_invalid", scope="database", errors=errors)
        raise CatalogError("服务目录校验失败：" + "；".join(errors))


def _scope_catalog(
    records: ConcurrentStableList[ModuleRecord], product_key: str | None
) -> ConcurrentStableList[ModuleRecord]:
    """取常量维度对账的取数面：平台自身行 + 本产品行（其余产品行不在本进程责任内）。

    口径（07B `04_02` 重开补正）：平台常量只承载**平台自身行**，产品行经注册通道按**声明方作用域**
    对账（`02_06`）。不划这一刀的话，任一产品注册后**平台重启**即报「库中登记行不在清单：<产品>」，
    产品进程也会因别的产品的行不在本进程视图里而误报——两者都属「拿别人的责任范围判自己」。

    Args:
        records: 目录行（库快照或应用级视图）。
        product_key: 本进程产品标识（平台进程为 None，只保留平台行）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 取数面内的行（插入序）。
    """
    return ConcurrentStableList(
        record for record in records if not record.product_key or record.product_key == product_key
    )


def _scope_product_routes(
    records: ConcurrentStableList[ModuleRecord],
) -> ConcurrentStableList[ProductRouteRecord]:
    """取数面内的产品级路由：只保留目标服务在当前作用域目录内的记录。

    口径同 `_scope_catalog`（07B `04_02`）：路由属声明方所有。平台进程的作用域目录只含平台自身行，
    别的产品的路由不该拿本进程的目录去判「目标服务未登记」；产品进程只判本产品路由——否则任一产品
    注册产品级路由后，平台重启即报 `X → x：目标服务未登记`（2026-12-08 mjbk 实测：msg 注册
    `msg/msg → msg` 后平台启动进入崩溃重启循环）。

    Args:
        records: 已按作用域过滤的目录行（`_scope_catalog` 的结果）。

    Returns:
        ConcurrentStableList[ProductRouteRecord]: 作用域内的路由（插入序）。
    """
    scope: ConcurrentStableSet[str] = ConcurrentStableSet(
        record.service_key for record in records if record.service_key is not None
    )
    return ConcurrentStableList(route for route in product_routes_view() if route.service_key in scope)


async def _validate_capability_usages(app: FastAPI) -> None:
    """能力使用登记校验（07B `02_02`）：消费方声明的能力必须已登记，降级声明须合规，否则拒启。

    三档失败语义中的**第一档**（装载 / 启动）：`02_01` 六类校验管「提供方声明是否自洽」，
    本步管「消费方声明是否可兑现」——声明了未登记能力（拼错 / 未装载）、无理由降级、`stale`
    无投影来源、写 / 强一致能力声明降级，一律 `CatalogError` 拒启并定位到能力名。

    Args:
        app: 应用实例（取配置中的服务标识与装配期登记的声明视图）。

    Raises:
        CatalogError: 使用声明不满足（信息含消费方与能力名）。
    """
    settings = cast("Settings", app.state.settings)
    service = settings.app.service
    usages = registered_capability_usages(service)
    if not usages:
        return
    try:
        validate_capability_usages(service, usages)
    except CatalogError as exc:
        get_logger("bms").critical("capability_usage_invalid", scope="startup", consumer=service, detail=str(exc))
        raise


async def _bootstrap_table_ownership(settings: Settings, app: FastAPI) -> None:
    """表归属引导：离线清单校验 → （dev 平台）只读探测 → 缺行才播种 → 只读对账。

    读操作按操作取放（共享读门），只有首启播种是写事务；已播种的启动不再占写门。
    单把门下不存在「读-写两把锁互等」，探测与写入之间以只读视图为准、写前门内复核即可。

    Args:
        settings: 应用配置（取 `app.env`）。
        app: 应用实例（取服务身份 / 引擎注册表 / 会话工厂）。

    Raises:
        CatalogError: 离线清单非法、库不可读（未迁移）、登记为空或接库对账不一致。
    """
    logger = get_logger("bms")
    errors = TableOwnershipRegistry().validate()
    if errors:
        logger.critical("table_ownership_invalid", scope="offline", errors=errors)
        raise CatalogError("表归属登记校验失败（清单）：" + "；".join(errors))
    identity = cast("ServiceIdentity", app.state.service_identity)
    if identity.name != PLATFORM_SERVICE_KEY:
        # 表归属登记归平台服务库（产品服务不读不写），产品进程到此为止
        return
    seeded = False
    registry = cast("EngineRegistry", app.state.engine_registry)
    factory = cast("SessionFactory", app.state.session_factory)
    try:
        # 读操作按操作取放：先只读探测是否已播种；已播种（生产 / 已 prepare 的测试库）不再进写门。
        if settings.app.env == "dev":
            async with session_scope(registry, db_key=PLATFORM_DB_KEY, read_only=True, factory=factory) as session:
                seeded_already = await _table_ownership_seeded(session)
            if not seeded_already:
                async with session_scope(
                    registry,
                    db_key=PLATFORM_DB_KEY,
                    # 首启播种是唯一的写事务：门内复核后一次写完
                    factory=factory,
                ) as session:
                    if not await _table_ownership_seeded(session):
                        for record in table_ownership_view():
                            session.add(
                                SysTableOwnership(
                                    table_name=record.table_name,
                                    owner=record.owner,
                                    domain=record.domain,
                                    datasource=record.datasource,
                                    status=record.status,
                                    note=record.note,
                                )
                            )
                        await session.commit()
                        seeded = True
        # 对账只读：播种后 / 已播种的启动都走读操作，不占写门。
        async with session_scope(registry, db_key=PLATFORM_DB_KEY, read_only=True, factory=factory) as session:
            statement = select(SysTableOwnership).where(SysTableOwnership.deleted_at.is_(None))
            records = [TableRecord.from_row(row) for row in (await session.execute(statement)).scalars().all()]
    except Exception as exc:  # 库不可读（未迁移）：数据库未就绪，拒启
        logger.critical("table_ownership_unavailable", detail=f"{type(exc).__name__}: {exc}")
        raise CatalogError(f"表归属登记库不可读（{type(exc).__name__}: {exc}）") from exc
    if seeded:
        logger.info("table_ownership_seeded_dev")
    if not records:
        logger.critical("table_ownership_empty", hint="表归属登记无登记行（先执行 ops.seed_tables）")
        raise CatalogError("表归属登记为空：本服务平台服务库未播种登记行（先执行 ops.seed_tables）")
    errors = validate_table_ownership(table_ownership_view(), ConcurrentStableList(records))
    if errors:
        logger.critical("table_ownership_invalid", scope="database", errors=errors)
        raise CatalogError("表归属登记校验失败（接库）：" + "；".join(errors))


async def _table_ownership_seeded(session: DbSession) -> bool:
    """表归属登记是否已有行（播种前的只读探测）。

    Args:
        session: 平台库会话。

    Returns:
        bool: 已有任意一行返回 True。
    """
    existing = (await session.execute(select(SysTableOwnership.table_name))).scalars().first()
    return existing is not None


async def _record_db_inventory(app: FastAPI, settings: Settings) -> None:
    """记录库数量指标（`bms_db_count`）：启动期记预期平台服务库数与归档库数，并刷新活跃库数。

    口径见 `bms_core/db/inventory.py`：`kind = platform`（预期平台服务库数 = 启用服务数）、
    `kind = archive`（恒 1）、`kind = tenant`（**活跃**租户库数，由引擎注册表随新建 / 回收刷新）；
    Prometheus 暴露端点与看板归阶段八（08_01）。

    Args:
        app: 应用实例（取指标器 / 引擎注册表）。
        settings: 应用配置。
    """
    metrics = cast("BaseMetrics | None", getattr(app.state, "metrics", None))
    if metrics is None:
        return
    service = settings.app.service
    await metrics.gauge(
        "bms_db_count", value=float(len(enabled_service_keys())), labels={"kind": "platform", "service": service}
    )
    await metrics.gauge("bms_db_count", value=1.0, labels={"kind": "archive", "service": service})
    await cast("EngineRegistry", app.state.engine_registry).record_db_counts()


def _injected_service_records(app: FastAPI) -> ConcurrentStableList[ModuleRecord]:
    """取本服务注入的服务目录记录（应用工厂 `service_records()` 产物；未注入返回空清单）。

    Args:
        app: 应用实例。

    Returns:
        ConcurrentStableList[ModuleRecord]: 注入记录（插入序）。
    """
    return cast("ConcurrentStableList[ModuleRecord]", app.state.service_injected_records)


def _validate_event_contracts(app: FastAPI) -> None:
    """离线事件契约校验：登记契约与订阅（命名 / 事件域 / 版本 / 字段）违规即拒启。

    事件域取**应用级视图**（`app.state.module_registry.event_domains()`）——产品服务注入记录的
    自有事件域随之生效，不再受平台固定清单限制（12_03）。

    Args:
        app: 应用实例（取服务目录视图）。

    Raises:
        EventContractError: 契约或订阅校验失败（含事件域未登记、订阅未覆盖当前主版本）。
    """
    errors = validate_event_registry(
        default_event_contract_registry(),
        domains=cast("ModuleRegistry", app.state.module_registry).event_domains(),
    )
    if errors:
        get_logger("bms").critical("event_contract_invalid", errors=errors)
        raise EventContractError("事件契约校验失败：" + "；".join(errors))


def load_event_consumer_records(app: FastAPI, settings: Settings) -> None:
    """装载本服务自持的事件消费组声明（必须先于插件 `setup()`，组在 setup 内启动消费）。

    合并（同值去重、异值即拒）→ 校验（组名 / 事件名 / 契约登记 / 有序与并发）→ 装载进组运行时，
    并把 `(组名, 事件类型)` 登记为 `EventSubscription`（订阅覆盖面由真实声明驱动）。

    Args:
        app: 应用实例（构造期已写入 `event_consumer_records`）。
        settings: 应用配置（`[event_consumer]` 前缀与实现选择）。

    Raises:
        EventContractError: 声明冲突（同组同事件不同处理器）或校验不通过。
    """
    declared = cast("ConcurrentStableList[EventConsumerRecord]", getattr(app.state, "event_consumer_records", ()))
    records = merge_event_consumer_records(declared, group_prefix=settings.event_consumer.group_prefix)
    errors = validate_event_consumer_records(records)
    if errors:
        get_logger("bms").critical("event_consumer_invalid", errors=errors)
        raise EventContractError("事件消费组声明校验失败：" + "；".join(errors))
    group = cast(
        "BaseEventConsumerGroup",
        resolve_plugin(
            "event_consumer",
            settings.event_consumer.provider,
            expected_version=BaseEventConsumerGroup.contract_version,
        ),
    )
    group.load(records)
    if records:
        get_logger("bms").info(
            "event_consumers_loaded",
            count=len(records),
            subscriptions=[f"{record.consumer}←{record.event_type}" for record in records],
        )


@asynccontextmanager
async def service_lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """服务生命周期：启动校验（离线 + 接库）+ 工厂 / 插件装配（完成后标记就绪），关闭时统一释放异步资源。

    启动顺序：离线清单校验 → **基础能力先行装配**（Redis 统一客户端先登记——开库引导与接库校验
    都要取数据库引擎，而引擎注册表的跨实例创建锁经分布式锁基座取共享客户端）→ 开发库自动建表 →
    接库服务目录校验 → 表归属引导（播种 + 对账同一临界区）→ 其余能力装配 → 库数量上报 → 就绪标记。

    离线阶段另执行**产品维度校验**（应用工厂声明 `product_key` 时）：注入的服务目录记录须非空、
    均为产品分组、产品归属与声明一致、且含运行服务登记行（不通过即拒启；12_03）。

    Args:
        app: 应用实例。

    Yields:
        None: 应用运行期。

    Raises:
        CatalogError: 服务目录校验失败（离线清单冲突 / 产品维度不合规 / 接库冲突 / 库不可读）。
        EventContractError: 事件契约或订阅校验失败。
        PluginError: 工厂 / 插件装配失败（非法 provider / 重名 / 契约版本不符 / 依赖不可用）。
    """
    settings = get_settings()
    validate_startup(settings)
    _validate_data_sources(settings, app)
    # 服务端点覆盖（本机裸跑寻址补充）：装配前登记，服务间调用与能力寻址同口径取用
    # （容器部署 endpoints 为空表，行为与未引入覆盖时一致）；收尾复位，避免同进程多次装配互相污染。
    register_service_endpoints(settings.service_client.endpoints)
    register_service_instances(settings.service_client.instances)
    for message in pool_budget_warnings(settings):
        get_logger("bms_core.db").warning("pool_budget_exceeded", detail=message)
    for message in tenant_pool_budget_warnings(settings, settings.tenant.engine_max_active):
        get_logger("bms_core.db").warning("tenant_pool_budget_exceeded", detail=message)
    try:
        registry = cast("ModuleRegistry", app.state.module_registry)
        identity = cast("ServiceIdentity", app.state.service_identity)
        errors = registry.validate()
        product_key = cast("str | None", app.state.service_product_key)
        if product_key is not None:
            errors.update(
                validate_product_service_records(
                    _injected_service_records(app), service_key=identity.name, product_key=product_key
                )
            )
        if errors:
            get_logger("bms").critical("service_catalog_invalid", scope="offline", errors=errors)
            raise CatalogError("服务目录校验失败（清单）：" + "；".join(errors))
        _validate_event_contracts(app)
        # 事件消费组声明装载（01_01）：必须先于插件 `setup()`——组在 setup 内启动消费，声明未装则空启动
        load_event_consumer_records(app, settings)
        # 基础能力先行（03_04）：开库引导与接库校验都会取数据库引擎，而引擎注册表的跨实例创建锁
        # 经分布式锁基座取共享 Redis 客户端；该客户端由插件装配期登记，故此处先装配基础能力。
        await assemble_base_plugins(app, settings, cast("ResourceManager", app.state.resources))
        # WorkerId 就绪（03_06）：租约已取号并生效；生产未取到号（仍为 0）即拒启——须在建表与任何
        # 引导写入之前判定，否则「先用 0 生成 ID、再换号」会留下撞号隐患。
        ensure_worker_id_ready(cast("BaseWorkerIdRegistry", app.state.worker_id_registry))
        created: ConcurrentStableList[str] = ConcurrentStableList()
        if settings.app.skip_db_init:
            # 接库初始化只做一次（测试体系）：测试的共享库由准备集建好结构、播好归属登记，
            # 每个用例再重做一遍只会把跨进程写门排队时间翻倍。生产缺省不跳过。
            get_logger(_LOGGER).info("db_init_skipped", reason="app.skip_db_init")
        else:
            created = await ensure_unit_schema(
                settings,
                factory=cast("EngineFactory", app.state.engine_factory),
            )
            if created:
                get_logger(_LOGGER).info("schema_auto_create_done", targets=",".join(created))
        # 注册表启动装配（07B `02_06`）：产品进程上报自身声明并拉取权威快照投影；
        # 平台进程跳过（本库即权威，由平台自身启动钩子注册）。
        # **顺序**：必须先于接库服务目录校验——平台自注册写入 `sys_module` 是目录校验的基准，
        # 放到 `startup_hooks`（更晚）会让重启后的校验对着空库跑，误报「库中缺登记行」全表。
        # 注册表启动装配（07B `02_06`）：产品进程上报自身声明并拉取权威快照投影；
        # 平台进程跳过（本库即权威，由平台自身启动钩子注册）。
        # **顺序**：必须先于接库服务目录校验——平台自注册写入 `sys_module` 是目录校验的基准，
        # 放到 `startup_hooks`（更晚）会让重启后的校验对着空库跑，误报「库中缺登记行」全表。
        await bootstrap_declarations(app)
        # 部署拓扑分发（07C `02_02`）：非平台进程经内部出口拉取全量快照并登记第二段解析与
        # 本实例承载集合；平台进程内部跳过（本库即权威，由启动钩子装载）。
        # **顺序**：必须在声明装载之后——承载集合校验与单元判定依赖域登记视图与承载服务映射。
        await bootstrap_remote_topologies(app)
        await _validate_capability_usages(app)
        # 校验前引导（平台自身声明注册）：目录校验以它写下的 `sys_module` 行为基准，放在
        # `startup_hooks` 里会「对着空库校验 → 首次启动必拒启」（2026-11-16 批 0 修正）。
        # 顺序必须在能力使用校验**之后**：注册落库会按注册表快照整体重建进程内视图，
        # 产品未上报时重建结果不含产品能力，先跑会让平台自身的产品消费声明误报「未登记」。
        for hook in cast("tuple[StartupHook, ...]", getattr(app.state, "pre_validation_hooks", ())):
            await hook(app)
        if settings.app.validate_catalog_on_startup:
            await _validate_service_catalog(app)
        if not settings.app.skip_db_init:
            await _bootstrap_table_ownership(settings, app)
        await assemble_plugins(app, settings, cast("ResourceManager", app.state.resources))
        if not settings.app.skip_db_init:
            await _record_db_inventory(app, settings)
        for hook in cast("tuple[StartupHook, ...]", getattr(app.state, "startup_hooks", ())):
            await hook(app)
    except Exception:
        # 启动失败前释放已装配资源（含引擎连接池），避免失败路径残留资源
        await cast("ResourceManager", app.state.resources).aclose()
        reset_service_endpoints()
        raise
    app.state.startup_complete = True
    try:
        yield
    finally:
        app.state.startup_complete = False
        await cast("ResourceManager", app.state.resources).aclose()
        reset_service_endpoints()


StartupHook = Callable[[FastAPI], Awaitable[None]]
"""启动钩子（生命周期内、装配完成后执行；用于幂等引导类任务）。"""


class BaseServiceApplicationFactory(BaseApplicationFactory):
    """服务应用工厂基座：承载通用装配，各服务只声明身份与路由。"""

    key: str = "application_factory"
    service_name: str = ""
    """服务名（`[app].service` 为空时取本声明；用于日志 `service`、探针响应与按服务配置）。"""
    service_title: str = ""
    """服务中文名（用于应用 title 与根路由）。"""
    version: str = "0.1.0"
    """服务版本（取服务包 `__version__`）。"""
    contract_version: str = "0.1.0"
    """公开契约（OpenAPI）版本（取服务包 `CONTRACT_VERSION`；启动接库校验主版本兼容）。"""
    product_key: str | None = None
    """产品标识（**产品服务**声明；平台服务保持 `None`）。

    声明后进入产品维度 fail-closed 校验（`service_records()` 注入记录非空 / 均为产品分组 / 产品归属
    与本值一致 / 含本服务登记行），应用级清单视图为「平台清单 + 注入记录」（12_03）。
    """

    def service_records(self) -> ConcurrentStableList[ModuleRecord]:
        """本服务补充的服务目录记录（子类覆写；缺省空元组）。

        **产品服务**在此返回本产品服务清单（与 `bms_core` 同口径 `ModuleRecord`；跨仓库直接
        `import` 自身清单返回）：基座把它与 `SERVICE_CATALOG` 拼接为应用级视图
        （`app.state.module_registry`），启动离线校验 / 接库对账 / 事件契约域一律以该视图为准。
        平台服务不覆写——视图严格等于 `SERVICE_CATALOG`，装配与校验行为不变。

        Returns:
            tuple[ModuleRecord, ...]: 补充的服务目录记录（插入序）。
        """
        return ConcurrentStableList(())

    def table_records(self) -> ConcurrentStableList[TableRecord]:
        """本服务补充的表归属记录（子类覆写；缺省空元组）。

        **产品服务**在此返回本产品表归属清单（`bms_core.services.table_registry.TableRecord`；跨仓库
        直接 `import` 自身清单返回）：基座在装配期**登记**这些记录并把「平台清单 + 注入记录」的
        **合并视图**置为 `app.state.table_ownership`，派生（`chain_tables` / 自动建表）与归属校验
        一律以该视图为准；合并按「同 `table_name` 同值去重、异值即拒」（12_04）。
        平台服务不覆写——合并视图严格等于 `TABLE_OWNERSHIP`，装配与校验行为不变。

        Returns:
            tuple[TableRecord, ...]: 补充的表归属记录（插入序）。
        """
        return ConcurrentStableList(())

    def form_records(self) -> ConcurrentStableList[FormRecord]:
        """本服务补充的 `form_key` 登记记录（子类覆写；缺省空清单）。

        **产品服务**在此返回本产品表单标识清单（`bms_core.registry.forms.FormRecord`；跨仓库直接
        `import` 自身清单返回）：基座在装配期把它与 `FORM_CATALOG` 经 `merge_form_records()` 拼接为
        **应用级视图**并置为 `app.state.form_registry`（`GET /api/v1/form-keys` 取该视图）。
        产品侧清单为**唯一出处**（如某产品的 `services/form_registry.py`），基座不改常量、无进程级注册表。
        平台服务不覆写——视图严格等于 `FORM_CATALOG`，装配与校验行为不变。

        Returns:
            ConcurrentStableList[FormRecord]: 补充的表单标识登记记录（插入序）。
        """
        return ConcurrentStableList(())

    def event_consumer_records(self) -> ConcurrentStableList[EventConsumerRecord]:
        """本服务自持的事件消费组声明（子类覆写；缺省空清单）。

        与 `form_records()` / `table_records()` 同范式：**清单归提供方**，基座不改常量、不设进程级
        注册表。基座在装配期合并（同值去重、异值即拒）后装载进消费组运行时，并把 `(组名, 事件类型)`
        登记为 `EventSubscription`（使契约覆盖校验真正有约束力）。

        未覆写 = 本服务不消费任何事件，行为与引入消费组之前一致。

        Returns:
            ConcurrentStableList[EventConsumerRecord]: 消费组声明（插入序）。
        """
        return ConcurrentStableList(())

    def capability_usages(self) -> ConcurrentStableList[CapabilityUsage]:
        """本服务（作为消费方）的跨产品能力使用声明（子类覆写；缺省空清单）。

        声明含**降级策略**（`CapabilityUsage.degrade` / `reason`）：降级是消费方策略，提供方无权替
        消费者决定能否接受空集。基座在装配期登记该清单，并在启动校验步骤 fail-closed——声明了未登记
        能力（拼错 / 未装载）、无理由降级、`stale`（无投影来源）、写 / 强一致能力声明降级，一律拒启。

        未覆写 = 该服务不声明任何能力使用，行为与改造前一致（无进程级注册表、无空登记）。

        Returns:
            ConcurrentStableList[CapabilityUsage]: 能力使用声明（插入序）。
        """
        return ConcurrentStableList(())

    def service_routers(self) -> ConcurrentStableList[APIRouter]:
        """业务路由清单（子类覆写；探针路由由基座统一挂载，无需返回）。

        Returns:
            ConcurrentStableList[APIRouter]: 业务路由（挂 `/api/v1` 前缀）。
        """
        return ConcurrentStableList()

    def pre_validation_hooks(self) -> ConcurrentStableList[StartupHook]:
        """接库校验**之前**执行的引导钩子（子类覆写；缺省空）。

        用途：平台自身声明注册——目录校验拿它写下的 `sys_module` 行作基准，放在 `startup_hooks`
        里会「对着空库校验 → 首次启动必拒启」。缺省空，产品服务不依赖。

        Returns:
            ConcurrentStableList[StartupHook]: 校验前引导钩子（执行序）。
        """
        return ConcurrentStableList(())

    def startup_hooks(self) -> ConcurrentStableList[StartupHook]:
        """启动钩子清单（子类覆写；缺省空元组）。

        钩子在生命周期装配完成后、`startup_complete` 标记前逐个执行；失败按启动失败处理（释放资源并拒启）。
        用于幂等引导类任务（如租户服务引导默认平台租户）。

        Returns:
            tuple[StartupHook, ...]: 启动钩子（执行序）。
        """
        return ConcurrentStableList(())

    def prepare_settings(self, settings: Settings) -> None:
        """创建前配置调整钩子（默认空实现；如最小服务置空健康 provider）。

        Args:
            settings: 应用配置（可变）。
        """

    def extension_requirements(self) -> ConcurrentStableList[ExtensionRequirement]:
        """本服务声明的扩展点需求（子类覆写；缺省空 = 不声明任何扩展点）。

        **声明即契约**：`required=True` 的实现必须在 `configure_plugins()` 内登记，否则启动拒启
        （`verify_extension_requirements()` 在注册表冻结后核对）；可选项缺失按声明跳过并记 `INFO`。
        声明顺序即同 `order` 下的执行序（如 `scope_rule` 规则链）。

        Returns:
            ConcurrentStableList[ExtensionRequirement]: 有序需求清单。
        """
        return ConcurrentStableList(())

    def audit_classes(self) -> ConcurrentStableDict[str, AuditClass]:
        """本服务的留痕类别（子类覆写；缺省空 = 全用基座缺省类别）。

        合并结果写 `app.state.audit_classes`，供业务按 `audit_class_for(action, classes)` 取值。

        Returns:
            ConcurrentStableDict[str, AuditClass]: 覆盖 / 追加的类别（同名覆盖）。
        """
        return ConcurrentStableDict()

    def configure_plugins(self, app: FastAPI, settings: Settings) -> None:
        """服务侧**插件登记**钩子（默认空实现；须在建注册表之前）。

        调用点＝`register_platform_plugins` 之后、`build_plugin_registry()` 之前：服务的**依赖应用
        状态**的插件实现（如 `txn` 恢复器：取 `engine_registry` / `branch_driver` / 分布式锁 / 指标）
        只可在此登记——`prepare_settings()` 早于应用构造、`configure_service()` 晚于注册表冻结
        （`PluginError: 运行期只读`）。缺省实现下行为与改前一致。

        Args:
            app: 应用实例（取应用级状态）。
            settings: 应用配置（可变；可在此置能力分区缺省 provider）。
        """

    def configure_service(self, app: FastAPI, settings: Settings) -> None:
        """服务专属 state 注入钩子（默认空实现；如平台服务注入 demo 服务）。

        Args:
            app: 应用实例。
            settings: 应用配置。
        """

    def create(self, options: None = None) -> FastAPI:
        """创建服务 FastAPI 应用（通用装配编排）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            FastAPI: 已注册基线配置与端点的应用实例。
        """
        settings = get_settings()
        self.prepare_settings(settings)
        configure_logging(settings)
        # 字段级变更审计（06_02）：挂 ORM 会话事件（幂等；[audit_capture].enabled 控制）
        install_field_audit(settings)

        # 全局标注依赖 `get_masker`：请求期把掩码器写入 `current_masker`（`BaseSchema` 序列化期取用），
        # 请求结束复位；一处生效即覆盖全部服务全部路由，无需逐路由挂载（产品路由重复挂载由依赖缓存去重）。
        # 文档端点按 `[app].docs_enabled`（基线开、生产关）注册：关闭时三端点 404，契约走 CI 快照。
        docs_enabled = settings.app.docs_enabled
        app = FastAPI(
            title=self.service_title,
            version=self.contract_version,
            lifespan=service_lifespan,
            dependencies=[Depends(get_masker)],
            docs_url="/docs" if docs_enabled else None,
            redoc_url="/redoc" if docs_enabled else None,
            openapi_url="/openapi.json" if docs_enabled else None,
        )
        # 权限数据来源工厂按应用固化（计划表 #50）：注册表是进程级「最后登记者生效」，多服务同进程
        # 装配（全系统装配 / 用例自建应用壳）会被后来者覆盖，导致 A 服务的请求走 B 服务的取数实现。
        # `prepare_settings()` 刚在本应用创建前完成登记，此处取到的即本服务自己的工厂；请求期只认它。
        from bms_core.permission.sources import current_permission_data_source_factory

        app.state.permission_data_source_factory = current_permission_data_source_factory()

        # 服务运行时：解析服务身份（包声明 + 配置覆盖）→ 绑定日志上下文 → 落 app.state（含停机摘流）
        attach_service(
            app,
            declared_name=self.service_name,
            version=self.version,
            title=self.service_title,
            contract_version=self.contract_version,
            settings=settings,
        )

        # 中间件先于路由注册（后注册者在外层）：只读标记 → 请求日志 → 链路 id → 边缘净化 → 租户解析（全局，最内层）；
        # 租户解析位于链路 id 之内，未知 / 停用租户的拒绝响应仍带请求 id 与链路 id；
        # 边缘净化先于租户解析，使信任模式下租户身份只采信网关注入值（见 bms_core/edge/）。
        app.add_middleware(TenantMiddleware)
        app.add_middleware(EdgeGuardMiddleware)
        app.add_middleware(TraceIdMiddleware)
        app.add_middleware(RequestLoggingMiddleware, slow_request_ms=settings.log.slow_request_ms)
        app.add_middleware(ReadOnlyMiddleware)
        # 操作审计（06_01）：最外层——响应结束后统一捕获上下文并写发件箱（失败只告警）
        app.add_middleware(
            OperationAuditMiddleware,
            settings=settings.audit_log,
            app_settings=settings,
        )
        # 当前应用绑定（最外层）：请求期 `resolve_plugin` 优先取本应用已装配实例，避免多服务
        # 同进程时拿到别家应用的工厂（其 `self._app` 指向别家，读槽位即 AttributeError）。
        app.add_middleware(AppContextMiddleware, bound_app=app)

        register_exception_handlers(app)

        app.state.resources = ResourceManager()
        # 服务目录为**应用级视图**：平台清单 + 本服务注入记录（产品服务经 `service_records()` 提供）；
        # 合并按「同 module_key 同值去重、异值即拒」（平台侧已登记 + 产品侧自报同值时并存不冲突；12_03 扩展）
        # 产品登记清单（产品仓自持）：服务行 / 产品路由 / 数据源条目在装配期装载进合并视图；
        # 07B `04_02`：只装载**本仓** `deploy/registry/*.toml`（`product_manifests` 配置键已退役）——
        # 跨仓声明由注册通道（`02_06`）在下游启动钩子里上报 / 拉取，装配期不再挂别家清单路径。
        loads = load_product_manifests(ConcurrentStableList())
        if loads:
            get_logger("bms").info("product_manifests_loaded", count=len(loads))
        # 静态选项集：平台清单（`platform.toml`）+ 产品自持清单（各仓 `deploy/registry/<产品>.toml`）；
        # 装载时注册，契约导出按 `contract_name` 派生组件，运行期校验 / 表单元数据共用同一注册表。
        platform_option_sets = ConcurrentStableList(
            ManifestOptionSet(record)
            for manifest in loads
            if manifest.product_key == "platform"
            for record in manifest.option_sets
        )
        product_option_sets = ConcurrentStableList(
            ManifestOptionSet(record)
            for manifest in loads
            if manifest.product_key != "platform"
            for record in manifest.option_sets
        )
        app.state.platform_option_sets = platform_option_sets
        app.state.product_option_sets = product_option_sets
        app.state.option_sets = ConcurrentStableList((*platform_option_sets, *product_option_sets))
        # 能力使用登记（07B `02_02`）：消费方声明须在装配期登记，生命周期内由校验步骤 fail-closed；
        # 空声明不登记（未声明降级的服务与既有一致，不产生进程级状态）
        declared_usages = ConcurrentStableList(self.capability_usages())
        if declared_usages:
            register_capability_usages(settings.app.service, declared_usages)
        app.state.capability_usages = declared_usages
        injected = ConcurrentStableList(self.service_records())
        register_service_records(injected)
        refresh_module_registry(app)
        app.state.service_product_key = self.product_key
        app.state.service_injected_records = injected
        # 表归属为**合并视图**：平台清单 + 本服务注入记录（产品服务经 `table_records()` 提供）；
        # 装配期登记（`register_table_records`）后，开发库自动建表与迁移等**装载期派生**即可见产品表；
        # 合并按「同 table_name 同值去重、异值即拒」（12_04）
        injected_tables = ConcurrentStableList(self.table_records())
        register_table_records(injected_tables)
        app.state.table_ownership = TableOwnershipRegistry(table_ownership_view())
        app.state.table_injected_records = injected_tables
        # `form_key` 清单为**应用级视图**：平台构建期清单 + 本服务注入记录（产品服务经 `form_records()` 提供）；
        # 无进程级注册表、不改 `FORM_CATALOG` 常量，`GET /api/v1/form-keys` 一律取该视图
        injected_forms = ConcurrentStableList(self.form_records())
        app.state.form_registry = FormRegistry(merge_form_records(injected=injected_forms))
        app.state.form_injected_records = injected_forms
        # 事件消费组声明（01_01）：各服务自持、基座装配期统一合并装载（无进程级注册表）；
        # 空声明不产生任何副作用，未覆写钩子的服务行为与改造前一致
        app.state.event_consumer_records = ConcurrentStableList(self.event_consumer_records())
        app.state.settings = settings
        app.state.startup_complete = False

        # 扩展点声明（07D 02）：产品声明「需要哪些扩展点」→ 供规则链构造与装配期核对
        extension_requirements = self.extension_requirements()
        app.state.extension_requirements = extension_requirements
        app.state.audit_classes = merge_audit_classes(self.audit_classes())

        # 工厂 / 插件装配前置：平台实现登记 → 服务侧插件登记 → 注册表构建 → 关键工厂解析（可替换，配置选择）
        register_platform_plugins(settings, app, app.state.resources)
        self.configure_plugins(app, settings)
        register_db_tenant_self_service(app)  # 登记 / 按应用刷新租户自助真实实现工厂（11_01）
        build_plugin_registry()
        # 扩展点核对（07D 02-1）：必需项缺失即拒启，可选项缺失按声明跳过（注册表须已冻结）
        verify_extension_requirements(extension_requirements, product_label=self.service_name)
        register_factory("engine_factory", "default", EngineFactory)
        register_factory("session_factory", "default", SessionFactory)
        register_factory("id_generator", "default", IdGeneratorFactory)
        engine_factory = cast(
            "EngineFactory",
            resolve_factory("engine_factory", settings.engine_factory.provider),
        )
        cross_instance_lock = cast(
            "BaseDistributedLock",
            resolve_plugin(
                "distributed_lock",
                settings.distributed_lock.provider,
                expected_version=BaseDistributedLock.contract_version,
            ),
        )
        metrics = cast(
            "BaseMetrics",
            resolve_plugin("metrics", settings.metrics.provider, expected_version=BaseMetrics.contract_version),
        )
        engine_factory.set_slow_sql_metrics(metrics)
        engine_registry = EngineRegistry(
            engine_factory,
            max_active=settings.tenant.engine_max_active,
            idle_timeout=settings.tenant.engine_idle_timeout,
            lock=cross_instance_lock,
            metrics=metrics,
            metrics_service=settings.app.service,
        )
        session_factory = cast(
            "SessionFactory",
            resolve_factory("session_factory", settings.session_factory.provider),
        )
        primary_health = PrimaryHealth(engine_factory)
        register_remote_tenant_source()  # 登记 `remote` 租户源实现（配置可切 `local`）
        tenant_source = build_tenant_lookup(
            settings.tenant.source,
            settings=settings,
            registry=engine_registry,
            cache=cast(
                "CacheRegion",
                resolve_plugin("cache", settings.cache.provider, expected_version=CacheRegion.contract_version),
            ),
            session_factory=session_factory,
            metrics=metrics,
        )
        register_remote_tenant_membership_store()  # 登记 `remote` 关系数据源实现（配置可切 `local`）
        # 服务间调用客户端在装配期解析**一次**并登记到 `app.state`：启动期引导（声明上报 / 授权视图
        # 预热）取不到 FastAPI 请求作用域，只能从这里取（与 `get_service_client` 同源同实例）。
        service_client = cast(
            "BaseServiceClient",
            resolve_plugin(
                "service_client",
                settings.service_client.provider,
                expected_version=BaseServiceClient.contract_version,
            ),
        )
        tenant_membership = build_tenant_membership_store(
            settings.tenant_membership.source,
            settings=settings,
            registry=engine_registry,
            session_factory=session_factory,
            service_client=service_client,
        )
        app.state.engine_factory = engine_factory
        app.state.engine_registry = engine_registry
        app.state.session_factory = session_factory
        app.state.primary_health = primary_health
        app.state.tenant_source = tenant_source
        app.state.tenant_membership = tenant_membership
        app.state.service_client = service_client
        # 进程内直调登记（07C `02_02`）：`mode=local` 的能力调用复用本应用 ASGI 栈（不经网络）。
        # 客户端插件未实现直调时为空实现（照旧走网络自调用），不改变既有行为。
        service_client.bind_local_app(app)
        app.state.metrics = metrics
        app.state.resources.register(engine_registry)
        app.state.resources.register(primary_health)

        self.configure_service(app, settings)
        # XA 分支处理器（07B `02_03`）：放在 `configure_service` **之后**——服务可能在该钩子里
        # 覆盖 `app.state.branch_handlers`（如 platform 的用户 / 角色编排），提前登记会被覆盖丢失，
        # 导致本服务种子 op 缺失、分支执行 `rejected`（2026-12-08 mjbk 实测：seed-archive-policies 被拒）。
        # 已自建注册表则复用，随后统一登记**本服务声明的种子**——拆分部署下跨服务种子由编排转发到
        # 声明方进程执行（platform 进程不能替 tenant 写 platform_tenant 库，单元守卫 10008 拒）。
        branch_handlers = getattr(app.state, "branch_handlers", None)
        if not isinstance(branch_handlers, BranchHandlerRegistry):
            branch_handlers = BranchHandlerRegistry()
            app.state.branch_handlers = branch_handlers
        register_service_seed_handlers(branch_handlers, service_key=settings.app.service)
        app.state.startup_hooks = self.startup_hooks()
        app.state.pre_validation_hooks = self.pre_validation_hooks()

        @app.get("/", openapi_extra={"x-error-codes": []})
        def root() -> ApiResponse:  # pyright: ignore[reportUnusedFunction]
            """应用信息。

            显式声明 `x-error-codes: []`：本端点不触达业务判定，没有产品码可声明
            （与探针同性质，区别于「漏声明」）。

            Returns:
                ApiResponse: {code, message, data:{name, version}}。
            """
            return ApiResponse.ok({"name": self.service_title, "version": self.version})

        app.include_router(health.router)
        app.include_router(metrics_router)
        for router in self.service_routers():
            app.include_router(router)
        # 共享插件清单只读路由（所有服务自动具备 `GET /api/v1/plugins` 与 `/api/v1/plugins/{plugin_key}`）：
        # 挂在服务自有路由之后，保证服务静态子路径（如 platform `/plugins/aggregate`）先于明细动态路由匹配。
        app.include_router(plugins_router, prefix=API_PREFIX)

        # 可观测接入（指标 / 链路真实实现）：最后装配——OTel ASGI 中间件位于最外层，
        # 使我方中间件进入时服务端 span 已激活（`resolve_trace_id` 取到真实 trace id）。
        setup_observability(app, settings)

        # 静态值域的契约表达由选项集派生（运行时 `/openapi.json` 与契约快照同源）：
        # 字段以 `optionSetKey` 引用，选项集来自装载清单；加值只改 TOML。
        base_openapi = app.openapi

        def openapi_with_option_sets() -> ConcurrentStableDict[str, object]:
            """取应用 OpenAPI 并按选项集改写静态值域组件。

            Returns:
                ConcurrentStableDict[str, object]: 已派生的公开契约（运行时为 FastAPI 的 JSON 映射）。
            """
            schema = cast("ConcurrentStableDict[str, object]", base_openapi())
            apply_option_set_contracts(schema, app.state.option_sets)
            return schema

        app.openapi = openapi_with_option_sets  # pyright: ignore[reportAttributeAccessIssue]

        return app
