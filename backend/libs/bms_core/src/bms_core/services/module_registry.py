"""服务目录与契约登记：服务清单（单一来源）与注册要素唯一性 / 格式校验。

- `SERVICE_CATALOG` 是种子、启动 / CI 校验与只读接口的**单一来源**（服务与模块同源登记）。
- 离线校验：`ModuleRegistry.validate()`（清单四要素唯一与格式、分组 / 批次 / 版本 / 产品维度
  ——含**产品归属**：产品分组模块的 `product_key` 须在 `PRODUCT_CATALOG` 登记）。
- 接库校验：`validate_catalog()`（启动 / CI 共用）——库内查重与格式 + 与清单双向对账 +
  运行服务登记行与契约版本主版本兼容（需求 03-2）。
- `PRODUCT_CATALOG` 是**产品档案**（`sys_product`）的种子与产品级注册校验**单一来源**（需求 12-1）；
  离线校验 `ProductRegistry.validate()`，接库对账 `validate_products()`（CI `ops.check_modules`）。
- `PRODUCT_ROUTES` 是**产品级路由映射**（产品命名空间 `/api/{product_key}/v1/{domain}/...` 的
  「域段 → 服务」显式登记）**单一来源**（需求 12-2）；校验 `validate_product_routes()` 随
  `ModuleRegistry.validate()` 一并执行（离线对清单、接库对库中行，防映射与服务目录漂移）。
- **装配期本地清单注入**（需求 12-3）：`ModuleRegistry` 为**应用级视图**——应用工厂经
  `service_records()` 注入本服务补充记录（产品服务清单）与 `SERVICE_CATALOG` 拼接，构造入参
  进入注册表（**无进程级注册表、不改常量**）；`catalog_records()` / `event_domains()` 是启动校验
  （离线清单 / 接库对账 / 事件契约域）取清单的**单一入口**；产品维度经
  `validate_product_service_records()` fail-closed 校验（记录非空 / 均为产品分组 / 产品归属一致 /
  含运行服务登记行）。
- `known_event_domains()`：已登记事件域集合（事件契约命名校验的域来源，需求 05-4；**平台清单视图**，
  应用装配期请改取 `ModuleRegistry.event_domains()`）。
- **能力（第五类）、种子（第六类）与错误码（第七类）记录**（07B `02_01` / `02_05`）：同一装载通道
  （产品自持清单 `[[collaborations]]` / `[[seeds]]` / `[[errcodes]]`）、同一视图族
  （`collaboration_catalog_view()` / `seed_catalog_view()` / `error_code_view()`）、同一唯一性纪律
  （同键同值合并、异键异值即拒）；平台侧常量留空，声明权威只在产品仓，校验归
  `registry/products.py`（不新增第二套注册表）。错误码视图另含**平台枚举适配投影**
  （`PLATFORM_ERROR_CODE_RECORDS`，`ErrorCode` 保持代码常量、不迁不并）。
- **业务域 → 承载服务键**（07B `02_02`）：`domain_service_view()` / `service_key_for_domain()`——
  由各仓 `deploy/boundaries/domain_layout.json` 的 `service_key` 装载期派生，供能力寻址第二段的
  过渡默认实现使用（派生视图，不是第二份声明；07C `02_02` 落地后作为「域 → 服务标识」登记表）。
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from typing import Any, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.objects import BaseFrameworkObject, BaseRegistryRecordContract, BaseValueObject
from bms_core.core.version import CONTRACT_VERSION_RE, contract_major

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]*_$")
_SEGMENT_RE = re.compile(r"^\d{2}$")
_DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9]*$")
_SERVICE_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


class ModuleStatus(StrEnum):
    """登记状态（`sys_module.status`）。"""

    ENABLED = "enabled"
    DISABLED = "disabled"
    PLANNED = "planned"


class ServiceGroup(StrEnum):
    """服务归属分组（`sys_module.service_group`）。"""

    FOUNDATION = "foundation"
    CAPABILITY = "capability"
    PRODUCT = "product"


class ProductStatus(StrEnum):
    """产品状态（`sys_product.status`）。"""

    ENABLED = "enabled"
    DISABLED = "disabled"
    PLANNED = "planned"
    """已注册、尚未建代码 / 建表（先注册后建表的预登记态）。"""

    RETIRED = "retired"
    """下线保留登记（不物理删除、不回收注册段位，架构 11「模块契约与产品下线」节）。"""


@dataclass(frozen=True)
class ModuleRecord(BaseRegistryRecordContract):
    """服务 / 模块登记记录（字段与 `sys_module` 对齐）。"""

    module_key: str
    name: str
    table_prefix: str
    event_domain: str
    errcode_segment: str | None = None
    service_key: str | None = None
    business_code: str | None = None
    service_group: str = ServiceGroup.FOUNDATION
    build_batch: int = 0
    service_version: str = "0.1.0"
    contract_version: str = "0.1.0"
    product_key: str | None = None
    status: str = ModuleStatus.ENABLED
    tenant_base: bool = False
    """租户「恒开通」声明（**清单级属性、随服务行落库**）：产品服务行在自持清单声明，缺省 `False`。

    落库后经注册表权威视图贯通（平台侧 `tenant_base_module_keys()` 派生、租户侧读目录行标记），
    故跨进程语义一致；`sys_module.tenant_base` 为对应列，纳接库对账严格字段。
    """

    @classmethod
    def from_row(cls, row: object) -> ModuleRecord:
        """按目录字段从 ORM 行（或任意同构对象）构造记录（接库校验用）。

        Args:
            row: 具备目录字段的对象（如 `SysModule` 行）。

        Returns:
            ModuleRecord: 登记记录。
        """
        data = cast("Any", row)
        return cls(
            module_key=cast("str", data.module_key),
            name=cast("str", data.name),
            table_prefix=cast("str", data.table_prefix),
            event_domain=cast("str", data.event_domain),
            errcode_segment=cast("str | None", data.errcode_segment),
            service_key=cast("str | None", data.service_key),
            business_code=cast("str | None", data.business_code),
            service_group=cast("str", data.service_group),
            build_batch=cast("int", data.build_batch),
            service_version=cast("str", data.service_version),
            contract_version=cast("str", data.contract_version),
            product_key=cast("str | None", data.product_key),
            status=cast("str", data.status),
            tenant_base=bool(getattr(data, "tenant_base", False)),
        )


@dataclass(frozen=True)
class ProductRecord(BaseRegistryRecordContract):
    """产品档案登记记录（字段与 `sys_product` 对齐）。"""

    product_key: str
    name: str
    frontend_package_source: str | None = None
    status: str = ProductStatus.ENABLED

    @classmethod
    def from_row(cls, row: object) -> ProductRecord:
        """按档案字段从 ORM 行（或任意同构对象）构造记录（接库对账用）。

        Args:
            row: 具备档案字段的对象（如 `SysProduct` 行）。

        Returns:
            ProductRecord: 产品档案记录。
        """
        data = cast("Any", row)
        return cls(
            product_key=cast("str", data.product_key),
            name=cast("str", data.name),
            frontend_package_source=cast("str | None", data.frontend_package_source),
            status=cast("str", data.status),
        )


class CollaborationKind(StrEnum):
    """能力访问面类别（对应《跨产品协同登记清单》§5「访问面类别」）。"""

    READ = "read"
    WRITE = "write"
    TXN_BRANCH = "txn-branch"
    DATASET = "dataset"
    CODES = "codes"


class CollaborationStatus(StrEnum):
    """能力状态（弃用期仍下发，但须给出替代能力）。"""

    ENABLED = "enabled"
    DISABLED = "disabled"
    DEPRECATED = "deprecated"


_PATH_PARAMETER_RE = re.compile(r"\{([^{}]*)\}")
"""访问面路径参数占位符（`{user_id}` → `user_id`；`{}` 视为匿名占位）。"""


def normalize_capability_path(path: str) -> str:
    """归一化访问面路径（参数名统一为 `{}`，供契约定位比对）。

    Args:
        path: 访问面路径（可含 `{name}` 占位）。

    Returns:
        str: 归一化路径（参数名不参与比较，只比路径形态）。
    """
    return _PATH_PARAMETER_RE.sub("{}", path)


def render_capability_path(path: str, *, subject: str = "", **params: object) -> str:
    """按访问面模板填充路径参数（缺失 / 多余参数即拒，消费方不自行拼接）。

    Args:
        path: 访问面路径模板（可含 `{name}` 占位）。
        subject: 出错信息主语（通常为能力名，便于定位）。
        **params: 路径参数（键须与模板占位名一致）。

    Returns:
        str: 填充后的访问面路径。

    Raises:
        ParamError: 缺参数或多参数（10001）。
    """
    from bms_core.core.exceptions import ParamError

    label = f"能力 {subject}" if subject else "访问面"
    names = ConcurrentStableSet(match.group(1) for match in _PATH_PARAMETER_RE.finditer(path))
    provided = ConcurrentStableSet(str(key) for key in params)
    missing = ConcurrentStableList(name for name in names if name not in provided)
    extra = ConcurrentStableList(key for key in provided if key not in names)
    if missing:
        raise ParamError(f"{label}：访问面缺少路径参数（{', '.join(missing)}）")
    if extra:
        raise ParamError(f"{label}：访问面路径参数多余（{', '.join(extra)}）")
    return _PATH_PARAMETER_RE.sub(lambda match: str(params[match.group(1)]), path)


@dataclass(frozen=True)
class CollaborationRecord(BaseValueObject):
    """跨产品能力登记记录（**第五类记录**；唯一键 `name`；不落库，故不实现 `from_row`）。

    与产品档案 / 服务行 / 产品路由 / 数据源**同源、同装载入口、同合并视图族、同唯一性纪律**；
    声明权威在产品仓自持清单，平台侧只装载并投影为只读视图（不手写第二份源）。
    """

    name: str
    """能力名（全局唯一，`{product}.{domain}.{capability}`；与提供方实现标识解耦）。"""

    domain: str
    """提供方**业务域**标识（须在域布局登记；不是服务标识）。"""

    kind: str
    """访问面类别（取值见 `CollaborationKind`）。"""

    contract_version: str
    """随提供方服务契约版本（主版本须与清单 `services` 段一致）。"""

    path: str | None = None
    """访问面路径模板（`codes` 类为 None；参数占位用 `{name}`）。"""

    product_key: str | None = None
    """能力对外暴露的产品命名空间段；None 表示取清单 `product_key`。"""

    branch_id: str | None = None
    """XA 分支标识（`txn-branch` 必填；全局唯一、≤ 16 字符、一经确定不随版本漂移）。"""

    branch_op: str | None = None
    """分支动作名（`txn-branch` 必填）。"""

    data_source_key: str | None = None
    """关联数据源登记键（`dataset` 必填）。"""

    permission_codes: ConcurrentStableFrozenList[str] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """业务语义要素集合（`codes` 必填：业务码 / 权限码）。"""

    frontend_prefix: str | None = None
    """前端命名空间**域段**；None 表示按服务行的路由域段推导（产品段恒取 `product_key`）。"""

    default_consumers: ConcurrentStableFrozenList[str] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """默认分配消费方（服务键 / 产品键；**前端应用不入此列**，分配见 `02_04`）。"""

    status: str = CollaborationStatus.ENABLED
    """状态（`enabled` / `disabled` / `deprecated`）。"""

    replacement: str | None = None
    """替代能力名（`deprecated` 必填）。"""

    def normalized_path(self) -> str | None:
        """取归一化后的访问面路径（`codes` 类为 None）。

        Returns:
            str | None: 归一化路径（参数名统一为 `{}`）。
        """
        return None if self.path is None else normalize_capability_path(self.path)

    def render_path(self, **params: object) -> str:
        """按访问面模板填充路径参数（缺失 / 多余参数即拒，消费方不自行拼接）。

        Args:
            **params: 路径参数（键须与模板占位名一致）。

        Returns:
            str: 填充后的访问面路径。

        Raises:
            ParamError: 无访问面（`codes` 类）、缺参数或多参数。
        """
        from bms_core.core.exceptions import ParamError

        if self.path is None:
            raise ParamError(f"能力无访问面（kind={self.kind}）：{self.name}")
        return render_capability_path(self.path, subject=self.name, **params)


@dataclass(frozen=True)
class SeedRecord(BaseValueObject):
    """产品默认数据种子记录（**第六类记录**；唯一键 `name`；不落库，故不实现 `from_row`）。

    声明 = 「模块路径 + 入口名 + 依赖顺序」；执行归平台统一种子编排（`02_03`），
    平台侧不代写产品数据（红线三）。
    """

    name: str
    """种子名（全局唯一，与平台自身种子共用一个命名空间）。"""

    module: str
    """入口模块点分路径（如 `{产品键}.seeds.permissions`）。"""

    entry: str
    """入口函数名（装载期校验可导入且可调用）。"""

    service: str = ""
    """**执行服务键**（07B `02_03`）：该种子在哪个服务执行，决定 XA 分支的参与方。

    平台种子为 `platform`；产品种子为其服务键（取产品键）。空串表示未声明
    （仅 `02_01` 阶段的旧清单会如此，编排时按前置错误拒绝）。
    """

    db_key: str = ""
    """**分支目标库键**（07B `02_03`）：该种子写哪个库，XA 分支据此连接。

    形如 `platform_platform` / `tenant_platform_demo`；支持 `{tenant}` 占位由运行时展开。
    """

    op: str = ""
    """XA 分支操作名（缺省取 `name`；与 `SEED_CATALOG` 同键，全局唯一）。"""

    tables: ConcurrentStableFrozenDict[str, str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenDict())
    """目标表 → 自然键（如 `{"sys_business": "code"}`），供编排器执行前后对比生成逐项统计。"""

    after: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """依赖的其他种子名（可空；拓扑排序用）。"""

    description: str = ""
    """用途说明（中文）。"""

    kind: str = "code"
    """载体（16-1）：`data` = 数据文件；`code` = 执行入口（缺省，兼容既有产品声明）。"""

    data_file: str = ""
    """数据文件相对路径（`kind=data` 必填；相对 `deploy/initdata/`）。"""

    code_reason: str = ""
    """代码例外理由（`kind=code` 且声明方为平台时必填，进数据包清单）。"""

    declared_version: int = 1
    """声明版本戳（由维护者显式提升；不是乐观锁 `version`）。"""

    policy: str = ""
    """幂等口径（`kind=data` 必填）：`insert_only` / `correct` / `retirable`。"""

    preserve: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """`correct` 时不覆盖的运行期列（如 `status`）。"""

    environments: ConcurrentStableFrozenList[str] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """适用环境（空表示不限制）；演示资产为 `dev`。"""

    owner_level: str = ""
    """归属层级（`platform` / `service` / `product`；空表示未声明）。"""

    db_kind: str = ""
    """库类别（`platform` / `tenant`；空表示按 `db_key` 前缀派生）。"""

    status: str = CollaborationStatus.ENABLED
    """状态（`enabled` / `disabled` / `deprecated`）。"""

    source: str = ""
    """**声明来源**（07B `02_03`）：`platform` 或产品键，**装载期由清单 `product_key` 注入**。

    声明文件不写本字段（写了即与清单归属冲突）。编排报告「来源」列直接取本字段，
    不再按种子名首段推断——名字首段会把 `seed-module` 误判为 `seed`（详设 §3.3 / §8 #25）。
    """


class ErrorSeverity(StrEnum):
    """错误码严重级别（`info` / `warning` / `error`）。

    07B `02_05` 拍板：本期**仅登记与导出**，不改既有日志级别与告警行为。
    """

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


PLATFORM_ERROR_CODE_PROVIDER = "platform"
"""平台码在视图中的提供方标识（产品码取清单 `product_key`）。"""


@dataclass(frozen=True)
class ErrorCodeRecord(BaseValueObject):
    """错误码登记记录（**第七类记录**；唯一键 `code`；不落库，故不实现 `from_row`）。

    与产品档案 / 服务行 / 产品路由 / 数据源 / 能力 / 种子**同源、同装载入口、同合并视图族、
    同唯一性纪律**；声明权威在产品仓自持清单 `[[errcodes]]`，平台枚举保持代码常量（不迁不并），
    视图是两者合并的只读投影。

    `product_key` 与 `segment` 由装载期注入（段位单一事实源在服务行 `errcode_segment`，不手写）。
    """

    code: int
    """错误码（产品码 6 位 = 2 位段 + 4 位序号；平台码 5 位，万位为段）。"""

    domain: str
    """归属业务域（形态校验，不要求域布局登记）；平台码固定 `platform`。"""

    http_status: int
    """传输层状态（业务失败统一 200；平台码取 `ERROR_CODE_HTTP_STATUS`）。"""

    message_key: str
    """文案键（产品码 `<product>.error.<snake>`；平台码 `error.{code}`，与前端文案表同口径）。"""

    severity: str
    """严重级别（`ErrorSeverity`；本期仅登记与导出）。"""

    description: str
    """默认描述（文案缺失时兜底，并供手册导出）。"""

    product_key: str
    """提供方（产品键；平台码为 `platform`）。"""

    segment: str
    """段位（产品码取服务行 `errcode_segment`；平台码取码首位）。"""

    status: str = CollaborationStatus.ENABLED
    """状态（`enabled` / `disabled`）；`disabled` 仅影响手册口径，渲染仍参与（码位保留不复用）。"""

    maps_from: ConcurrentStableFrozenList[int] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList[int]()
    )
    """承接的基座码（07D `02_02`：`[[errcodes]].maps_from`；空 = 不做映射）。

    装载期校验：源码须为已登记平台码、状态语义一致（`M3`）、不得属系统性失败禁止表（`M4`）、
    同一源码全局唯一（`M5`）。运行期由 `error_code_mapping_view()` 汇总为 `源码 → 目标码` 视图。
    """


def _platform_error_code_records() -> ConcurrentStableFrozenDict[int, ErrorCodeRecord]:
    """平台错误码适配为登记记录（枚举为唯一事实源，只读投影）。

    Returns:
        ConcurrentStableFrozenDict[int, ErrorCodeRecord]: `code → 记录`（按枚举定义序）。
    """
    records: ConcurrentStableDict[int, ErrorCodeRecord] = ConcurrentStableDict()
    for member in ErrorCode:
        code = int(member)
        records.set(
            code,
            ErrorCodeRecord(
                code=code,
                domain=PLATFORM_ERROR_CODE_PROVIDER,
                http_status=ERROR_CODE_HTTP_STATUS.get(member, 200),
                message_key=f"error.{code}",
                severity=ErrorSeverity.ERROR,
                description=member.name,
                product_key=PLATFORM_ERROR_CODE_PROVIDER,
                segment=str(code)[0],
            ),
        )
    return ConcurrentStableFrozenDict(records)


PLATFORM_ERROR_CODE_RECORDS: ConcurrentStableFrozenDict[int, ErrorCodeRecord] = _platform_error_code_records()
"""平台错误码记录（枚举适配投影；与 `ErrorCode` 严格同量同序）。"""

_INJECTED_ERROR_CODES: ConcurrentStableDict[int, ErrorCodeRecord] = ConcurrentStableDict()
"""产品清单装载的错误码记录（`code` → 记录）。"""

_ERROR_CODE_MAPPINGS: ConcurrentStableDict[int, int] = ConcurrentStableDict()
"""声明式错误码映射视图（`源码（平台码）→ 目标码（产品码）`；07D `02_02`）。"""


def register_error_code_records(records: Iterable[ErrorCodeRecord]) -> None:
    """装载产品错误码记录（幂等：同 `code` 同值覆盖、异值即拒）。

    Args:
        records: 错误码登记记录（来自产品自持清单 `[[errcodes]]` 段）。

    Raises:
        CatalogError: 与已装载记录同码异值（fail-closed，不静默取一侧）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        existing = _INJECTED_ERROR_CODES.get(record.code)
        if existing is not None and existing != record:
            raise CatalogError(f"错误码记录同码异值：{record.code}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_ERROR_CODES.set(record.code, record)
        for source in record.maps_from:
            _ERROR_CODE_MAPPINGS.set(int(source), record.code)


def reset_error_code_records() -> None:
    """清空已装载的错误码记录与映射视图（测试隔离用；生产路径不调用）。"""
    _INJECTED_ERROR_CODES.clear()
    _ERROR_CODE_MAPPINGS.clear()


def error_code_mapping_view() -> ConcurrentStableDict[int, int]:
    """声明式映射视图（`源码 → 目标码`；每次返回新字典）。

    存储以源码为键（同源只可能有一个目标码），跨产品同源冲突由装载期校验拦截，
    因此此处不再做第二道判定（不留不可达分支）。

    Returns:
        ConcurrentStableDict[int, int]: 映射视图副本。
    """
    return ConcurrentStableDict(_ERROR_CODE_MAPPINGS)


def error_code_view() -> ConcurrentStableDict[int, ErrorCodeRecord]:
    """错误码**合并视图**（平台枚举 + 已装载产品码，`code → 定义`）。

    返回新字典（调用方不得写回）；同码重复由装载期校验拦截，此处再作一次防御性拒绝。

    Returns:
        ConcurrentStableDict[int, ErrorCodeRecord]: `code → 记录`（平台码在前、产品码在后）。

    Raises:
        CatalogError: 产品码与平台码撞码（装载期漏检的防御分支）。
    """
    from bms_core.core.exceptions import CatalogError

    view: ConcurrentStableDict[int, ErrorCodeRecord] = ConcurrentStableDict(PLATFORM_ERROR_CODE_RECORDS)
    for code, record in _INJECTED_ERROR_CODES.items():
        if code in view:
            raise CatalogError(f"错误码与平台码撞码：{code}（{record.product_key}）")
        view.set(code, record)
    return view


SERVICE_CATALOG: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
    (
        ModuleRecord(
            module_key="sys",
            service_key="platform",
            name="平台地基与配置服务",
            table_prefix="sys_",
            business_code=None,
            errcode_segment="01",
            event_domain="sys",
            service_group=ServiceGroup.FOUNDATION,
            build_batch=0,
            contract_version="0.3.0",
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="identity",
            service_key="identity",
            name="认证与身份服务",
            table_prefix="identity_",
            errcode_segment=None,
            event_domain="identity",
            service_group=ServiceGroup.FOUNDATION,
            build_batch=0,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="tenant",
            service_key="tenant",
            name="租户与配置服务",
            table_prefix="tenant_",
            errcode_segment=None,
            event_domain="tenant",
            service_group=ServiceGroup.FOUNDATION,
            build_batch=0,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        # 产品服务行（**产品键**）不写死在本常量：由产品仓自持清单（`deploy/registry/<产品>.toml`）
        # 经 `register_service_records()` 装载（运行期装配 / 离线网关生成），见 `registry/products.py`。
        ModuleRecord(
            module_key="file",
            service_key="file",
            name="文件服务",
            table_prefix="file_",
            errcode_segment=None,
            event_domain="file",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=1,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="notification",
            service_key="notification",
            name="通知服务",
            table_prefix="notification_",
            errcode_segment=None,
            event_domain="notification",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=1,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="search",
            service_key="search",
            name="全文检索服务",
            table_prefix="search_",
            errcode_segment=None,
            event_domain="search",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=1,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="ai",
            service_key="ai",
            name="AI 服务",
            table_prefix="ai_",
            errcode_segment="04",
            event_domain="ai",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=1,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="rpt",
            service_key="report",
            name="报表打印服务",
            table_prefix="rpt_",
            errcode_segment="03",
            event_domain="rpt",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=1,
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="wf",
            service_key="workflow",
            name="工作流服务",
            table_prefix="wf_",
            errcode_segment="02",
            event_domain="wf",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=2,
            contract_version="0.1.0",
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="open",
            service_key="open",
            name="开放接口服务",
            table_prefix="open_",
            errcode_segment=None,
            event_domain="open",
            service_group=ServiceGroup.CAPABILITY,
            build_batch=2,
            contract_version="0.1.0",
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
        ModuleRecord(
            module_key="pur",
            name="采购",
            table_prefix="pur_",
            business_code="pur",
            errcode_segment="10",
            event_domain="pur",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="biz",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="pay",
            name="收付款",
            table_prefix="pay_",
            business_code="pay",
            errcode_segment="11",
            event_domain="pay",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="biz",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="sale",
            name="销售",
            table_prefix="sale_",
            business_code="sale",
            errcode_segment="12",
            event_domain="sale",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="biz",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="wh",
            name="仓储",
            table_prefix="wh_",
            business_code="wh",
            errcode_segment="13",
            event_domain="wh",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="biz",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="sup",
            name="供应商",
            table_prefix="sup_",
            business_code="sup",
            errcode_segment="14",
            event_domain="sup",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="biz",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="cw",
            name="创作",
            table_prefix="cw_",
            business_code="cw",
            errcode_segment="15",
            event_domain="cw",
            service_group=ServiceGroup.PRODUCT,
            build_batch=3,
            product_key="cw",
            status=ModuleStatus.PLANNED,
        ),
        ModuleRecord(
            module_key="txn",
            service_key="txn",
            name="跨服务事务管理器服务",
            table_prefix="txn_",
            errcode_segment="05",
            event_domain="txn",
            service_group=ServiceGroup.FOUNDATION,
            build_batch=0,
            contract_version="0.1.0",
            tenant_base=True,
            status=ModuleStatus.ENABLED,
        ),
    )
)
"""服务目录与注册要素（**平台服务**单一来源，11 行）。

**产品服务行不写死在本常量**：由产品仓自持清单（`deploy/registry/<产品>.toml`）经
`register_service_records()` 装载（运行期装配 / 离线网关生成），见 `registry/products.py`。
本常量只保留平台地基 / 能力服务，避免产品名、表前缀、事件域等字面量进入基座源码。
"""

_INJECTED_SERVICE_RECORDS: ConcurrentStableDict[str, ModuleRecord] = ConcurrentStableDict()
"""产品清单装载的服务行（`module_key` → 记录；运行期 / 离线装载，非进程级业务注册表）。"""


def register_service_records(records: Iterable[ModuleRecord]) -> None:
    """装载产品服务行（幂等：同 `module_key` 同值覆盖、异值即拒）。

    Args:
        records: 产品服务登记记录（来自产品自持清单）。

    Raises:
        CatalogError: 与已装载记录同键异值（fail-closed）。
    """
    from bms_core.core.exceptions import CatalogError
    from bms_core.db.keys import clear_known_service_keys

    for record in records:
        existing = _INJECTED_SERVICE_RECORDS.get(record.module_key)
        if existing is not None and existing != record:
            raise CatalogError(f"产品服务行同键异值：{record.module_key!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_SERVICE_RECORDS.set(record.module_key, record)
    clear_known_service_keys()


def reset_service_records() -> None:
    """清空已装载的产品服务行（测试隔离用；生产路径不调用）。"""
    from bms_core.db.keys import clear_known_service_keys

    _INJECTED_SERVICE_RECORDS.clear()
    clear_known_service_keys()


def injected_service_records() -> ConcurrentStableList[ModuleRecord]:
    """已装载（应用装配期注入）的**产品**服务行（不含平台常量）。

    产品进程的接库对账基准只该是「平台自身行 + 本产品行」：常量里其他产品的规划行没有进程会注册，
    计入基准会让每个产品进程启动即报缺（07B `04_02` 重开补正）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 注入记录（插入序）。
    """
    return ConcurrentStableList(_INJECTED_SERVICE_RECORDS.values())


def service_catalog_view() -> ConcurrentStableList[ModuleRecord]:
    """服务目录**合并视图**（平台常量 + 已装载产品行，插入序）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 服务登记记录（平台在前、产品在后）。
    """
    return merge_service_records(SERVICE_CATALOG, ConcurrentStableList(_INJECTED_SERVICE_RECORDS.values()))


PRODUCT_CATALOG: ConcurrentStableList[ProductRecord] = ConcurrentStableList(
    (
        ProductRecord(product_key="biz", name="企业运营管理", status=ProductStatus.ENABLED),
        ProductRecord(product_key="cw", name="创作系统", status=ProductStatus.ENABLED),
    )
)
"""产品档案（**平台已知产品**的种子，2 行：`biz` / `cw`）。

- **先注册后建表**：产品可先于其模块登记，不要求产品必有模块；
- 其余产品由产品仓自持清单装载（`register_product_records()`），不再写死在本常量；
- `frontend_package_source` 取值＝**产品前端工程标识**（`{仓库名}#{前端根}`，如 `{产品仓}#frontend`）：
  只记「从哪里取」，主机 / 凭据 / 访问地址由部署环境配置注入、**不入库**；
- 注册要素（表前缀 / 业务码 / 错误码段 / 事件域）只在服务目录（平台常量 + 产品清单），本清单只承载产品级属性。
"""


TENANT_BASE_MODULE_KEYS: ConcurrentStableList[str] = ConcurrentStableList(
    record.module_key for record in SERVICE_CATALOG if record.tenant_base
)
"""租户「恒开通」的**平台**模块（foundation / capability 分组）：不参与开通勾选、不参与门禁拦截。

- **由 `SERVICE_CATALOG` 的服务行 `tenant_base` 派生**（2026-10-29 口径收口）：原先本清单是独立的
  键名清单，与 `SERVICE_CATALOG` 的 `tenant_base` 字段各写一份——平台模块在常量里写 `False`、
  在恒开通清单里又列出，导致「目录快照按恒开通清单派生 True、库列存 False」跨进程对账不一致。
  现改为单一来源：平台模块在 `SERVICE_CATALOG` 声明 `tenant_base = True`，本清单只做派生。
- 本清单只含平台自身模块，**不写产品模块标识**；产品模块是否恒开通由产品自持清单的服务行
  `tenant_base = true` 声明，装载后经 `tenant_base_module_keys()` 并入（见该函数）。
- 租户服务不装载产品清单，按目录快照的行标记判定（`bms_tenant` 的 `is_tenant_base_module()`）。
"""


def tenant_base_module_keys() -> ConcurrentStableList[str]:
    """租户「恒开通」模块键（**平台侧视图**）：平台常量 + 已装载且声明 `tenant_base` 的模块键。

    产品服务行经清单装载 / 注册通道投影进入注入视图（`tenant_base` 随行落库），仅在装载后可见；
    常量在 import 期求值、无法承载声明，故标记只可按需派生（目录出口据此下发 `tenant_base`）。

    Returns:
        ConcurrentStableList[str]: 恒开通模块键（平台在前、产品在后；插入序、同键去重）。
    """
    keys: ConcurrentStableList[str] = ConcurrentStableList(TENANT_BASE_MODULE_KEYS)
    for record in _INJECTED_SERVICE_RECORDS.values():
        if record.tenant_base and record.module_key not in keys:
            keys.add(record.module_key)
    return keys


TENANT_OPTIONAL_MODULE_KEYS: ConcurrentStableList[str] = ConcurrentStableList(("pur", "pay", "sale", "wh", "sup", "cw"))
"""租户「可勾选」产品模块：开通向导勾选、运营期可开关、接口按模块门禁拦截。

- 与 `SERVICE_CATALOG` 中 `service_group=product` 且具备业务域的模块一致；新增产品模块时同步登记。
- 恒开通模块（平台模块 + 声明 `tenant_base` 的产品模块）不在此列，两清单互斥。
"""

_BUSINESS_MODULE_INDEX: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        record.business_code: record.module_key
        for record in SERVICE_CATALOG
        if record.business_code and record.module_key in TENANT_OPTIONAL_MODULE_KEYS
    }
)
"""业务码 → 可勾选模块标识索引（模块门禁按权限码业务段判定用）。"""


def module_for_business(business_code: str) -> str | None:
    """取权限码业务段对应的可勾选模块（非产品业务返回 None）。

    Args:
        business_code: 权限码业务段（`code.split(":")[0]`，如 `pur` / `user`）。

    Returns:
        str | None: 模块标识；业务段不映射产品模块时为 None（门禁放行）。
    """
    return _BUSINESS_MODULE_INDEX.get(business_code)


def is_optional_module(module_key: str) -> bool:
    """是否为可勾选产品模块（门禁只拦此类模块）。

    Args:
        module_key: 模块标识。

    Returns:
        bool: 可勾选产品模块为 True。
    """
    return module_key in TENANT_OPTIONAL_MODULE_KEYS


_INJECTED_PRODUCT_RECORDS: ConcurrentStableDict[str, ProductRecord] = ConcurrentStableDict()
"""产品清单装载的产品档案（`product_key` → 记录）。"""


def register_product_records(records: Iterable[ProductRecord]) -> None:
    """装载产品档案（幂等：同 `product_key` 同值覆盖、异值即拒）。

    Args:
        records: 产品档案记录（来自产品自持清单）。

    Raises:
        CatalogError: 与已装载记录同键异值（fail-closed）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        existing = _INJECTED_PRODUCT_RECORDS.get(record.product_key)
        if existing is not None and existing != record:
            raise CatalogError(f"产品档案同键异值：{record.product_key!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_PRODUCT_RECORDS.set(record.product_key, record)


def reset_product_records() -> None:
    """清空已装载的产品档案（测试隔离用；生产路径不调用）。"""
    _INJECTED_PRODUCT_RECORDS.clear()


def product_catalog_view() -> ConcurrentStableList[ProductRecord]:
    """产品档案**合并视图**（平台种子 + 已装载产品行，插入序）。

    Returns:
        ConcurrentStableList[ProductRecord]: 产品档案记录（平台在前、产品在后）。
    """
    merged: ConcurrentStableList[ProductRecord] = ConcurrentStableList(PRODUCT_CATALOG)
    merged.update(_INJECTED_PRODUCT_RECORDS.values())
    return merged


def product_keys() -> ConcurrentStableSet[str]:
    """已登记产品标识集合（合并视图，插入序）。

    供模块产品归属校验使用（产品分组模块的 `product_key` 必须在本集合内）。

    Returns:
        ConcurrentStableSet[str]: 产品标识集合。
    """
    return ConcurrentStableSet(record.product_key for record in product_catalog_view())


COLLABORATION_CATALOG: ConcurrentStableList[CollaborationRecord] = ConcurrentStableList(())
"""平台内建能力（**留空**：跨产品能力的声明权威只在产品仓自持清单）。

与 `SERVICE_CATALOG` / `PRODUCT_ROUTES` 同口径——平台不写产品能力，只经
`register_collaboration_records()` 装载产品声明并投影为只读视图。
"""

_INJECTED_COLLABORATIONS: ConcurrentStableDict[str, CollaborationRecord] = ConcurrentStableDict()
"""产品清单装载的能力记录（`name` → 记录）。"""


def register_collaboration_records(records: Iterable[CollaborationRecord]) -> None:
    """装载能力记录（幂等：同 `name` 同值覆盖、异值即拒）。

    Args:
        records: 能力登记记录（来自产品自持清单 `[[collaborations]]` 段）。

    Raises:
        CatalogError: 与已装载记录同键异值（fail-closed，不静默取一侧）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        existing = _INJECTED_COLLABORATIONS.get(record.name)
        if existing is not None and existing != record:
            raise CatalogError(f"能力记录同键异值：{record.name!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_COLLABORATIONS.set(record.name, record)


def reset_collaboration_records() -> None:
    """清空已装载的能力记录（测试隔离用；生产路径不调用）。"""
    _INJECTED_COLLABORATIONS.clear()


def collaboration_catalog_view() -> ConcurrentStableList[CollaborationRecord]:
    """能力**合并视图**（平台内建 + 已装载记录，插入序）。

    视图是投影不是第二份源：能力声明权威只在产品仓自持清单。

    Returns:
        ConcurrentStableList[CollaborationRecord]: 能力登记记录（平台在前、产品在后）。
    """
    merged: ConcurrentStableList[CollaborationRecord] = ConcurrentStableList(COLLABORATION_CATALOG)
    merged.update(_INJECTED_COLLABORATIONS.values())
    return merged


_DOMAIN_SERVICES: ConcurrentStableDict[str, str] = ConcurrentStableDict()
"""业务域 → 承载服务键映射（由各仓 `deploy/boundaries/domain_layout.json` 装载期派生）。

口径：这是**派生视图**（不是第二份声明），供能力寻址第二段（`07B 02_02`）的过渡默认实现使用；
07C `02_02` 用租户拓扑替换解析实现后，本视图仍可作为「域 → 服务标识」登记表。
"""


def register_domain_services(mapping: ConcurrentStableFrozenDict[str, str]) -> None:
    """登记「业务域 → 承载服务键」映射（幂等：同域同值覆盖、异值即拒）。

    Args:
        mapping: `{domain: service_key}`（不可变映射，与装载视图同口径）。

    Raises:
        CatalogError: 同一业务域映射到不同服务（域布局冲突，fail-closed）。
    """
    from bms_core.core.exceptions import CatalogError

    for domain, service in mapping.items():
        existing = _DOMAIN_SERVICES.get(domain)
        if existing is not None and existing != service:
            raise CatalogError(f"业务域承载服务冲突：{domain!r}（已登记 {existing!r}，新 {service!r}）")
        _DOMAIN_SERVICES.set(domain, service)


def reset_domain_services() -> None:
    """清空已登记的业务域承载映射（测试隔离用；生产路径不调用）。"""
    _DOMAIN_SERVICES.clear()


def domain_service_view() -> ConcurrentStableDict[str, str]:
    """业务域承载服务视图（只读副本，插入序）。

    Returns:
        ConcurrentStableDict[str, str]: `{domain: service_key}`。
    """
    return ConcurrentStableDict(ConcurrentStableList(_DOMAIN_SERVICES.to_list()))


def service_key_for_domain(domain: str) -> str | None:
    """取业务域的承载服务键。

    Args:
        domain: 业务域标识。

    Returns:
        str | None: 承载服务键；未登记返回 None。
    """
    return _DOMAIN_SERVICES.get(domain)


SEED_CATALOG: ConcurrentStableList[SeedRecord] = ConcurrentStableList(())
"""平台内建种子记录（**留空**：平台自身种子是「可调用入口登记表」，归 `02_03`；本视图只承载清单声明）。"""

_INJECTED_SEEDS: ConcurrentStableDict[str, SeedRecord] = ConcurrentStableDict()
"""产品清单装载的种子记录（`name` → 记录）。"""


def register_seed_records(records: Iterable[SeedRecord]) -> None:
    """装载种子记录（幂等：同 `name` 同值覆盖、异值即拒）。

    Args:
        records: 种子登记记录（来自产品自持清单 `[[seeds]]` 段）。

    Raises:
        CatalogError: 与已装载记录同键异值（fail-closed，不静默取一侧）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        existing = _INJECTED_SEEDS.get(record.name)
        if existing is not None and existing != record:
            raise CatalogError(f"种子记录同键异值：{record.name!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_SEEDS.set(record.name, record)


def reset_seed_records() -> None:
    """清空已装载的种子记录（测试隔离用；生产路径不调用）。"""
    _INJECTED_SEEDS.clear()


def seed_catalog_view() -> ConcurrentStableList[SeedRecord]:
    """种子**合并视图**（平台内建 + 已装载记录，插入序）。

    Returns:
        ConcurrentStableList[SeedRecord]: 种子登记记录（平台在前、产品在后）。
    """
    merged: ConcurrentStableList[SeedRecord] = ConcurrentStableList(SEED_CATALOG)
    merged.update(_INJECTED_SEEDS.values())
    return merged


@dataclass(frozen=True)
class ProductRouteRecord(BaseValueObject):
    """产品级路由映射记录（产品命名空间「域段 → 服务」显式登记，需求 12-2）。

    **域段与上游服务解耦**：`domain` 为对外路径首段（`/api/{product_key}/v1/{domain}/...`），
    `service_key` 为上游服务标识；两者由本记录显式绑定，避免路径语义与工程命名强耦合。
    """

    product_key: str
    """归属产品标识（须在 `PRODUCT_CATALOG` 登记）。"""

    domain: str
    """外部域段（产品命名空间首段，如 `dept`；全局唯一、小写标识符）。"""

    service_key: str
    """上游服务标识（须在 `SERVICE_CATALOG` 登记为产品分组行且 `product_key` 一致）。"""

    description: str = ""
    """说明（中文用途）。"""


PRODUCT_ROUTES: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(())
"""平台内建产品级路由映射（**留空**：产品路由由产品仓自持清单装载）。

- **单一来源在产品仓**：`deploy/registry/<产品>.toml` 的 `product_routes` 段，经
  `register_product_routes()` 装载（运行期装配 / 离线网关生成），避免产品名与域段写进基座源码。
- **先注册后建表**：映射可先于服务接入登记——目标服务行 `status = planned` 放行
  （网关不生成路由，服务不可达不暴露）；`disabled` 即拒。
- **防漂移**：映射的 `product_key` 须与目标服务登记行的 `product_key` 一致（同一实现校验）。
"""

_INJECTED_PRODUCT_ROUTES: ConcurrentStableDict[tuple[str, str], ProductRouteRecord] = ConcurrentStableDict()
"""产品清单装载的产品级路由（`(product_key, domain)` → 记录）。"""


def register_product_routes(records: Iterable[ProductRouteRecord]) -> None:
    """装载产品级路由映射（幂等：同 `(product_key, domain)` 同值覆盖、异值即拒）。

    Args:
        records: 产品级路由记录（来自产品自持清单）。

    Raises:
        CatalogError: 与已装载记录同键异值（fail-closed）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        key = (record.product_key, record.domain)
        existing = _INJECTED_PRODUCT_ROUTES.get(key)
        if existing is not None and existing != record:
            raise CatalogError(f"产品路由同键异值：{key!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_PRODUCT_ROUTES.set(key, record)


def reset_product_routes() -> None:
    """清空已装载的产品级路由（测试隔离用；生产路径不调用）。"""
    _INJECTED_PRODUCT_ROUTES.clear()


def product_routes_view() -> ConcurrentStableList[ProductRouteRecord]:
    """产品级路由**合并视图**（平台内建 + 已装载，插入序）。

    Returns:
        ConcurrentStableList[ProductRouteRecord]: 产品级路由记录。
    """
    merged: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList(PRODUCT_ROUTES)
    merged.update(_INJECTED_PRODUCT_ROUTES.values())
    return merged


def validate_product_routes(
    routes: ConcurrentStableList[ProductRouteRecord],
    modules: ConcurrentStableList[ModuleRecord],
    products: ConcurrentStableList[ProductRecord],
) -> ConcurrentStableList[str]:
    """校验产品级路由映射（离线对清单 / 接库对库中行，同一实现）。

    规则：域段与服务键格式合法且**全局唯一**；`product_key` 已登记；目标服务在产品分组登记、
    且其 `product_key` 与本记录一致（防漂移）；目标服务状态不得为 `disabled`（模块级注销态尚未建模）。

    Args:
        routes: 产品级路由映射（插入序）。
        modules: 模块 / 服务登记记录（插入序；离线传 `SERVICE_CATALOG`，接库传库中未软删行）。
        products: 产品档案记录（插入序；`product_key` 登记基准）。

    Returns:
        ConcurrentStableList[str]: 冲突 / 非法明细；空列表表示通过。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    product_keys = ConcurrentStableSet(record.product_key for record in products)
    by_service_key = ConcurrentStableDict(
        (record.service_key, record) for record in modules if record.service_key is not None
    )
    for route in routes:
        label = f"{route.product_key}/{route.domain} → {route.service_key}"
        if not _KEY_RE.match(route.domain):
            errors.add(f"{label}：域段非法（{route.domain}）")
        if not _SERVICE_KEY_RE.match(route.service_key):
            errors.add(f"{label}：service_key 非法（{route.service_key}）")
        if route.product_key not in product_keys:
            errors.add(f"{label}：product_key 未登记（{route.product_key}）")
        module = by_service_key.get(route.service_key)
        if module is None:
            errors.add(f"{label}：目标服务未登记（{route.service_key}）")
            continue
        if module.service_group != ServiceGroup.PRODUCT:
            errors.add(f"{label}：目标服务非产品分组（{module.service_group}）")
        elif module.product_key != route.product_key:
            errors.add(f"{label}：目标服务产品归属不一致（{module.product_key}）")
        if module.status == ModuleStatus.DISABLED:
            errors.add(f"{label}：目标服务已停用（{module.status}）")
    for field in ("domain", "service_key"):
        values = ConcurrentStableList(str(getattr(route, field)) for route in routes)
        for duplicate in _duplicates(values):
            errors.add(f"产品级路由 {field} 重复：{duplicate}")
    return errors


def validate_product_service_records(
    records: ConcurrentStableList[ModuleRecord],
    *,
    service_key: str,
    product_key: str,
) -> ConcurrentStableList[str]:
    """校验产品服务装配注入的服务目录记录（产品维度，fail-closed；需求 12-3）。

    规则（应用工厂声明 `product_key` 时执行）：

    1. 注入记录非空——产品服务必须自报本产品服务清单（缺清单属配置级错误，不放行）；
    2. 每条记录为**产品分组**（`service_group = product`）；
    3. 每条记录的 `product_key` 与声明值一致（防串产品 / 误配）；
    4. 含**运行服务**（`service_key`）的登记行——运行服务须在自报清单内登记。

    记录格式 / 唯一性 / 产品归属已在 `PRODUCT_CATALOG` 登记等规则归 `ModuleRegistry.validate()`，
    本函数不重复；接入后与库中行的对账归 `validate_catalog()`。

    Args:
        records: 注入的服务目录记录（应用工厂 `service_records()` 返回值）。
        service_key: 运行服务标识（`ServiceIdentity.name`）。
        product_key: 声明的产品标识（应用工厂 `product_key`）。

    Returns:
        ConcurrentStableList[str]: 违规明细；空列表表示通过。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    if not records:
        errors.add(f"产品服务装配未声明服务目录记录：service_records() 返回空清单（产品 {product_key}）")
        return errors
    for record in records:
        if record.service_group != ServiceGroup.PRODUCT:
            errors.add(f"{record.module_key}：产品服务注入记录须为产品分组（现 {record.service_group}）")
        if record.product_key != product_key:
            errors.add(
                f"{record.module_key}：注入记录产品归属与声明不一致（记录 {record.product_key}，声明 {product_key}）"
            )
    if not any(record.service_key == service_key for record in records):
        errors.add(f"运行服务未在注入清单登记：{service_key}")
    return errors


def merge_service_records(
    platform_records: ConcurrentStableList[ModuleRecord] | ConcurrentStableList[ModuleRecord],
    injected_records: ConcurrentStableList[ModuleRecord],
) -> ConcurrentStableList[ModuleRecord]:
    """合并平台服务清单与服务注入记录（**同 `module_key` 同值去重、异值即拒**；12_03 扩展）。

    产品服务在**平台侧已登记**（如产品主数据域的服务行——供网关、迁移链、库键与表归属派生）**且产品侧
    自报同值清单**注入时，直接拼接会因 `module_key` 重复被唯一性校验拒绝；本函数对「与平台清单中同
    `module_key` 且**逐字段同值**」的注入记录去重，其余原样保留——异值记录仍以 `module_key` 重复被
    `ModuleRegistry.validate()` 拒绝（fail-closed，不静默取一侧，见《后端开发规范》产品服务装配条）。

    Args:
        platform_records: 平台服务清单（`SERVICE_CATALOG`）。
        injected_records: 本服务注入记录（应用工厂 `service_records()` 返回值）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 合并清单（平台清单顺序在前，未命中的注入记录顺延）。
    """
    platform_by_key = ConcurrentStableDict((record.module_key, record) for record in platform_records)
    merged: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(platform_records)
    for record in injected_records:
        existing = platform_by_key.get(record.module_key)
        if existing is not None and existing == record:
            continue
        merged.add(record)
    return merged


_PLATFORM_DOMAIN_KEYS: ConcurrentStableList[str] = ConcurrentStableList(("sys", "wf", "rpt", "ai"))
"""既有平台域模块标识（段位 01~04 的平台域）。"""

PLATFORM_MODULES: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
    module for key in _PLATFORM_DOMAIN_KEYS for module in SERVICE_CATALOG if module.module_key == key
)
"""平台域模块视图（`sys` / `wf` / `rpt` / `ai`，保持既有引用兼容）。"""


def known_event_domains() -> ConcurrentStableSet[str]:
    """取服务目录已登记事件域集合（事件契约命名校验的域来源）。

    事件名首段必须是本集合中的事件域（《命名规范》「事件总线/Webhook 事件」行口径）。

    Returns:
        ConcurrentStableSet[str]: 去重后的事件域集合（插入序）。
    """
    return ConcurrentStableSet(record.event_domain for record in service_catalog_view())


def enabled_service_keys() -> ConcurrentStableList[str]:
    """已启用**平台服务**标识集合（`service_key` 非空 + `status = enabled` + **非产品分组**，保持目录顺序）。

    用于「按服务×租户建库」的服务维度（06_01）与平台侧按服务扫描（契约快照 / 表归属 / 发布编排）：
    `planned` 服务、无 `service_key` 的产品模块**以及产品分组服务**（如跨产品域归产品）均不纳入——
    产品服务的库、契约与工程随产品仓库（网关侧其 upstream 由 `gateway_catalog.gateway_services()` 覆盖）。

    Returns:
        tuple[str, ...]: 平台服务标识元组。
    """
    return ConcurrentStableList(
        record.service_key
        for record in service_catalog_view()
        if record.service_key
        and record.status == ModuleStatus.ENABLED
        and (record.service_group != ServiceGroup.PRODUCT)
    )


def _duplicates(values: ConcurrentStableList[str]) -> ConcurrentStableList[str]:
    """取重复值（保持首次出现顺序）。

    Args:
        values: 待检查值列表（插入序）。

    Returns:
        ConcurrentStableList[str]: 重复出现的值（插入序）。
    """
    counter = Counter(values)
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    result: ConcurrentStableList[str] = ConcurrentStableList()
    for value in values:
        if counter[value] > 1 and value not in seen:
            seen.add(value)
            result.add(value)
    return result


def validate_module_record(module: ModuleRecord, product_keys: ConcurrentStableSet[str]) -> ConcurrentStableList[str]:
    """校验单条服务行的形态 / 分组 / 版本 / 产品归属（**单一实现**）。

    离线校验（`ModuleRegistry.validate()`）与注册期前置校验（07B `04_02`，
    `bms_core.registry.declarations.validate_declarations()`）共用本函数——注册期不再由
    「各服务启动时的离线校验」独担，非法行挡在写库之前（避免污染同进程后续启动校验）。

    Args:
        module: 服务行记录。
        product_keys: 已登记产品键集合（产品分组的归属基准）。

    Returns:
        ConcurrentStableList[str]: 非法明细（空表示通过）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    key = module.module_key
    if not _KEY_RE.match(key):
        errors.add(f"{key}：module_key 非法")
    if module.service_key is not None and not _SERVICE_KEY_RE.match(module.service_key):
        errors.add(f"{key}：service_key 非法（{module.service_key}）")
    if not _PREFIX_RE.match(module.table_prefix):
        errors.add(f"{key}：table_prefix 非法（{module.table_prefix}）")
    elif not module.table_prefix.startswith(f"{key}_"):
        errors.add(f"{key}：table_prefix 首段与 module_key 不一致（{module.table_prefix}）")
    if module.errcode_segment is not None and (
        not _SEGMENT_RE.match(module.errcode_segment) or int(module.errcode_segment) < 1
    ):
        errors.add(f"{key}：errcode_segment 非法（{module.errcode_segment}）")
    if not _DOMAIN_RE.match(module.event_domain):
        errors.add(f"{key}：event_domain 非法（{module.event_domain}）")
    if module.service_group not in tuple(ServiceGroup):
        errors.add(f"{key}：service_group 非法（{module.service_group}）")
    if not 0 <= module.build_batch <= 3:
        errors.add(f"{key}：build_batch 越界（{module.build_batch}）")
    for field, value in (
        ("service_version", module.service_version),
        ("contract_version", module.contract_version),
    ):
        if not CONTRACT_VERSION_RE.fullmatch(value):
            errors.add(f"{key}：{field} 非 semver（{value}）")
    if module.service_group == ServiceGroup.PRODUCT and not module.product_key:
        errors.add(f"{key}：产品分组缺 product_key")
    elif module.service_group == ServiceGroup.PRODUCT and module.product_key not in product_keys:
        errors.add(f"{key}：product_key 未登记（{module.product_key}）")
    elif module.service_group != ServiceGroup.PRODUCT and module.product_key:
        errors.add(f"{key}：非产品分组不应有 product_key（{module.product_key}）")
    return errors


def seed_target_unit(record: SeedRecord) -> str:
    """取种子声明目标库的**归属单元**（07B `02_07`）。

    口径：**写哪个库就归哪个单元执行**——全限定键取服务段（`platform_platform` → `platform`），
    相对键（`platform` / `tenant_{tenant}`）归属声明里的执行服务自身。库名与归属解析的统一入口是
    `bms_core/db/keys.py::parse_db_key`，本函数只回答「这个库键属于哪个单元」。

    Args:
        record: 种子记录（须已声明 `db_key`）。

    Returns:
        str: 归属单元标识（服务键）。

    Raises:
        ConfigError: 库键形态非法（非 `platform*` / `tenant*`）。
    """
    from bms_core.db.keys import parse_db_key

    key = parse_db_key(record.db_key)
    return key.service or record.service


def validate_seed_record(record: SeedRecord, *, label: str = "", product_key: str = "") -> ConcurrentStableList[str]:
    """校验单条种子声明的自持要素（**单一实现**，07B `02_07`）。

    离线装载（`registry/products.py::_check_seed_declaration`）与注册期前置校验
    （`registry/declarations.py::validate_declared_seeds`）共用本函数——与
    `validate_module_record` 同一纪律：判据只写一处，两个调用点不各写一套。

    判据（任一不满足即拒）：

    1. `service` 非空（执行服务键）；
    2. `db_key` 非空；
    3. `db_key` 形态合法（`bms_core/db/keys.py` 口径；允许 `{tenant}` 占位）；
    4. `db_key` 的归属单元 == `service`——**写平台库的种子由平台执行、写产品库的种子由产品执行**，
       错配在装载期即拒（否则产品进程既解析不到别单元库、也过不了单元守卫 10008）；
    5. 产品种子名须带产品前缀（`{product_key}-`）。

    Args:
        record: 种子记录。
        label: 声明方标识（错误定位用，如清单文件名 / 产品键）。
        product_key: 声明方产品键（空表示不判产品名前缀）。

    Returns:
        ConcurrentStableList[str]: 非法明细（空表示通过）。
    """
    from bms_core.core.exceptions import ConfigError
    from bms_core.db.keys import PLATFORM_SERVICE_KEY

    errors: ConcurrentStableList[str] = ConcurrentStableList()
    prefix = f"{label}｜种子 {record.name}" if label else f"种子 {record.name}"
    if not record.service:
        errors.add(f"{prefix}：缺少执行服务声明（service）")
    if not record.db_key:
        errors.add(f"{prefix}：缺少分支目标库声明（db_key）")
    elif record.service:
        try:
            unit = seed_target_unit(record)
        except ConfigError as exc:
            errors.add(f"{prefix}：分支目标库形态非法（{record.db_key}）：{exc}")
        else:
            if unit != record.service:
                errors.add(
                    f"{prefix}：分支目标库归属单元与执行服务不一致（库键 {record.db_key} 归单元 {unit}，"
                    f"执行服务 {record.service}）——写平台库的种子须由平台执行，写产品库的种子由产品执行"
                )
    if product_key and product_key != PLATFORM_SERVICE_KEY and not record.name.startswith(f"{product_key}-"):
        errors.add(f'{prefix}：产品种子名须以 "{product_key}-" 开头')
    errors.extend(_validate_seed_shape(record, prefix=prefix, product_key=product_key))
    return errors


_DATA_SEED_POLICIES = ("insert_only", "correct", "retirable")
"""数据种子的三类幂等口径（16-1）。"""

_SEED_ENVIRONMENTS = ("dev", "test", "prod")
"""允许的种子适用环境。"""

_SEED_OWNER_LEVELS = ("platform", "service", "product")
"""种子归属层级（按变更权划分）。"""

_SEED_DB_KINDS = ("platform", "tenant")
"""种子目标库类别。"""


def _validate_seed_shape(record: SeedRecord, *, prefix: str, product_key: str) -> ConcurrentStableList[str]:
    """校验 16-1 新增的声明要素（载体 / 版本 / 幂等 / 环境 / 归属 / 库类别）。

    判据只写一处：离线装载与注册期校验共用。

    Args:
        record: 种子记录。
        prefix: 错误定位前缀。
        product_key: 声明方产品键（空表示未指定）。

    Returns:
        ConcurrentStableList[str]: 非法明细（空表示通过）。
    """
    from bms_core.db.keys import PLATFORM_SERVICE_KEY

    errors: ConcurrentStableList[str] = ConcurrentStableList()
    if record.kind not in ("data", "code"):
        errors.add(f"{prefix}：载体 kind 非法（{record.kind}）")
    if record.declared_version < 1:
        errors.add(f"{prefix}：declared_version 须为正整数（{record.declared_version}）")
    if record.kind == "data":
        if not record.data_file:
            errors.add(f"{prefix}：kind=data 缺少数据文件（data）")
        if record.policy not in _DATA_SEED_POLICIES:
            errors.add(f"{prefix}：kind=data 的幂等口径非法或缺失（{record.policy or '空'}）")
        if not record.module or not record.entry:
            errors.add(f"{prefix}：kind=data 缺少通用执行器入口（module / entry）")
    elif product_key == PLATFORM_SERVICE_KEY and not record.code_reason:
        errors.add(f"{prefix}：kind=code 须填写代码例外理由（code_reason）")
    if record.owner_level and record.owner_level not in _SEED_OWNER_LEVELS:
        errors.add(f"{prefix}：归属层级 owner_level 非法（{record.owner_level}）")
    if record.db_kind:
        if record.db_kind not in _SEED_DB_KINDS:
            errors.add(f"{prefix}：库类别 db_kind 非法（{record.db_kind}）")
        elif record.db_key and not record.db_key.startswith(f"{record.db_kind}_"):
            errors.add(f"{prefix}：库类别与目标库键前缀不一致（{record.db_kind} / {record.db_key}）")
    for environment in record.environments:
        if environment not in _SEED_ENVIRONMENTS:
            errors.add(f"{prefix}：适用环境非法（{environment}）")
    return errors


class ModuleRegistry(BaseFrameworkObject):
    """服务目录与注册要素校验 / 清单查询（离线）。"""

    def __init__(
        self,
        modules: ConcurrentStableList[ModuleRecord] | None = None,
        products: ConcurrentStableList[ProductRecord] | None = None,
        routes: ConcurrentStableList[ProductRouteRecord] | None = None,
    ) -> None:
        """初始化。

        Args:
            modules: 注册清单（插入序）；默认**合并视图** `service_catalog_view()`（平台常量 + 已装载产品行）。
            products: 产品档案清单（插入序）；默认合并视图 `product_catalog_view()`（产品归属校验基准）。
            routes: 产品级路由映射清单（插入序）；默认合并视图 `product_routes_view()`（产品命名空间校验基准）。
        """
        self._modules: ConcurrentStableList[ModuleRecord] = (
            service_catalog_view() if modules is None else ConcurrentStableList(modules)
        )
        self._products: ConcurrentStableList[ProductRecord] = (
            product_catalog_view() if products is None else ConcurrentStableList(products)
        )
        self._product_keys: ConcurrentStableSet[str] = ConcurrentStableSet(
            record.product_key for record in self._products
        )
        self._routes: ConcurrentStableList[ProductRouteRecord] = (
            product_routes_view() if routes is None else ConcurrentStableList(routes)
        )

    def catalog_records(self) -> ConcurrentStableList[ModuleRecord]:
        """返回全量清单记录（**应用装配视图**：启动离线校验与接库对账取清单的单一入口）。

        平台服务视图等于 `SERVICE_CATALOG`；产品服务视图等于「平台清单 + 注入记录」（应用工厂
        `service_records()` 拼接）。

        Returns:
            ConcurrentStableList[ModuleRecord]: 注册记录副本（插入序）。
        """
        return ConcurrentStableList(self._modules)

    def event_domains(self) -> ConcurrentStableSet[str]:
        """返回清单已登记事件域集合（**应用装配视图**：事件契约命名校验的域来源）。

        Returns:
            ConcurrentStableSet[str]: 去重事件域集合（插入序）。
        """
        return ConcurrentStableSet(record.event_domain for record in self._modules)

    def list_modules(
        self, *, status: str | None = None, group: str | None = None
    ) -> ConcurrentStableList[ModuleRecord]:
        """返回注册清单（可按状态 / 归属分组筛选）。

        Args:
            status: 状态筛选（`enabled` / `disabled` / `planned`）；None 返回全部。
            group: 归属分组筛选（`foundation` / `capability` / `product`）；None 返回全部。

        Returns:
            ConcurrentStableList[ModuleRecord]: 注册记录列表（插入序）。
        """
        result = self._modules
        if status is not None:
            result = ConcurrentStableList(module for module in result if module.status == status)
        if group is not None:
            result = ConcurrentStableList(module for module in result if module.service_group == group)
        return ConcurrentStableList(result)

    def validate(self) -> ConcurrentStableList[str]:
        """校验注册清单：注册要素唯一 + 格式 + 分组 / 版本 / 产品维度一致 + 产品级路由映射。

        Returns:
            ConcurrentStableList[str]: 冲突 / 非法明细；空列表表示通过。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        for module in self._modules:
            errors.update(self._validate_record(module))
        errors.update(self._validate_duplicates())
        errors.update(validate_product_routes(self._routes, self._modules, self._products))
        return errors

    def _validate_record(self, module: ModuleRecord) -> ConcurrentStableList[str]:
        """校验单条记录（格式 / 分组 / 版本 / 产品维度）。

        规则本体在模块级 `validate_module_record()`——注册期（07B `04_02`）与离线校验共用同一实现。

        Args:
            module: 注册记录。

        Returns:
            ConcurrentStableList[str]: 非法明细。
        """
        return validate_module_record(module, self._product_keys)

    def _validate_duplicates(self) -> ConcurrentStableList[str]:
        """校验注册要素唯一性（服务键 / 段位仅非空去重）。

        Returns:
            ConcurrentStableList[str]: 重复明细。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        for field in ("module_key", "table_prefix", "event_domain"):
            values = ConcurrentStableList(str(getattr(module, field)) for module in self._modules)
            for duplicate in _duplicates(values):
                errors.add(f"{field} 重复：{duplicate}")
        for optional in ("service_key", "errcode_segment"):
            optional_values = ConcurrentStableList(
                value for module in self._modules if (value := getattr(module, optional)) is not None
            )
            for duplicate in _duplicates(optional_values):
                errors.add(f"{optional} 重复：{duplicate}")
        return errors


class ProductRegistry(BaseFrameworkObject):
    """产品档案校验 / 清单查询（离线，与服务目录校验同源模式）。"""

    def __init__(self, products: ConcurrentStableList[ProductRecord] | None = None) -> None:
        """初始化。

        Args:
            products: 产品档案清单（插入序）；默认合并视图 `product_catalog_view()`。
        """
        self._products: ConcurrentStableList[ProductRecord] = (
            product_catalog_view() if products is None else ConcurrentStableList(products)
        )

    def list_products(self, *, status: str | None = None) -> ConcurrentStableList[ProductRecord]:
        """返回产品档案清单（可按状态筛选）。

        Args:
            status: 状态筛选（`enabled` / `disabled` / `planned` / `retired`）；None 返回全部。

        Returns:
            ConcurrentStableList[ProductRecord]: 产品档案记录列表（插入序）。
        """
        if status is None:
            return ConcurrentStableList(self._products)
        return ConcurrentStableList(record for record in self._products if record.status == status)

    def validate(self) -> ConcurrentStableList[str]:
        """校验产品档案清单：标识 / 名称 / 来源 / 状态合法 + 产品标识唯一。

        Returns:
            ConcurrentStableList[str]: 非法明细；空列表表示通过。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        for record in self._products:
            errors.update(self._validate_record(record))
        keys = ConcurrentStableList(record.product_key for record in self._products)
        for duplicate in _duplicates(keys):
            errors.add(f"product_key 重复：{duplicate}")
        return errors

    def _validate_record(self, record: ProductRecord) -> ConcurrentStableList[str]:
        """校验单条产品档案（标识 / 名称 / 来源 / 状态）。

        Args:
            record: 产品档案记录。

        Returns:
            ConcurrentStableList[str]: 非法明细。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        key = record.product_key
        if not _KEY_RE.match(key):
            errors.add(f"{key}：product_key 非法")
        if not record.name.strip():
            errors.add(f"{key}：name 为空")
        if record.status not in tuple(ProductStatus):
            errors.add(f"{key}：status 非法（{record.status}）")
        source = record.frontend_package_source
        if source is not None and not source.strip():
            errors.add(f"{key}：frontend_package_source 为空串（须留空或填产品前端来源）")
        return errors


_PRODUCT_COMPARE_FIELDS: ConcurrentStableList[str] = ConcurrentStableList(("name", "frontend_package_source", "status"))
"""产品档案双向对账的严格一致字段。"""


def validate_products(
    products: ConcurrentStableList[ProductRecord],
    records: ConcurrentStableList[ProductRecord],
) -> ConcurrentStableList[str]:
    """接库产品档案校验（CI 共用）：库内查重与格式 + 与清单双向对账。

    Args:
        products: 产品档案清单（`PRODUCT_CATALOG`）。
        records: 库中未软删行转换结果（`ProductRecord.from_row`）。

    Returns:
        ConcurrentStableList[str]: 冲突 / 漂移明细；空列表表示通过。
    """
    errors = ProductRegistry(records).validate()
    errors.update(_diff_products(products, records))
    return errors


def _diff_products(
    products: ConcurrentStableList[ProductRecord], records: ConcurrentStableList[ProductRecord]
) -> ConcurrentStableList[str]:
    """产品清单与库记录双向对账（缺行 / 清单外行 / 字段不符）。

    Args:
        products: 产品档案清单（插入序）。
        records: 库中未软删行转换结果（插入序）。

    Returns:
        ConcurrentStableList[str]: 对账明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    expected_by_key = ConcurrentStableDict((record.product_key, record) for record in products)
    actual_by_key = ConcurrentStableDict((record.product_key, record) for record in records)
    for key in sorted(actual_by_key.keys() - expected_by_key.keys()):
        errors.add(f"产品档案库中登记行不在清单：{key}")
    for key in sorted(expected_by_key.keys() - actual_by_key.keys()):
        errors.add(f"产品档案库中缺登记行：{key}")
    for key in sorted(expected_by_key.keys() & actual_by_key.keys()):
        expected = expected_by_key[key]
        actual = actual_by_key[key]
        for field in _PRODUCT_COMPARE_FIELDS:
            expected_value = getattr(expected, field)
            actual_value = getattr(actual, field)
            if expected_value != actual_value:
                errors.add(f"产品档案 {key}：{field} 与清单不一致（库 {actual_value!r}，清单 {expected_value!r}）")
    return errors


_COMPARE_FIELDS: ConcurrentStableList[str] = ConcurrentStableList(
    (
        "service_key",
        "name",
        "table_prefix",
        "business_code",
        "errcode_segment",
        "event_domain",
        "service_group",
        "build_batch",
        "product_key",
        "status",
        "tenant_base",
    )
)
"""双向对账的严格一致字段（不含 `contract_version`：按主版本兼容；不含 `service_version`：归发布环节；
含 `tenant_base`：清单声明与库中行须一致，漏配即报）。"""


def validate_catalog(
    catalog: ConcurrentStableList[ModuleRecord],
    records: ConcurrentStableList[ModuleRecord],
    *,
    service_key: str | None = None,
    contract_version: str | None = None,
    products: ConcurrentStableList[ProductRecord] | None = None,
    routes: ConcurrentStableList[ProductRouteRecord] | None = None,
    own_keys: ConcurrentStableSet[str] | None = None,
) -> ConcurrentStableList[str]:
    """接库服务目录校验（启动 / CI 共用）：库内查重与格式 + 与清单双向对账 + 运行服务契约版本。

    Args:
        catalog: 服务目录清单（`SERVICE_CATALOG`）。
        records: 库中未软删行转换结果（`ModuleRecord.from_row`）。
        service_key: 运行服务标识（启动校验传入；CI 传 None 跳过运行服务项）。
        contract_version: 运行服务自报契约版本（`ServiceIdentity.contract_version`）。
        products: 产品档案基准（缺省取 `product_catalog_view()` 合并视图）。
        routes: 产品级路由基准（缺省取 `product_routes_view()`；传空清单即跳过路由映射校验——
            路由属声明方所有，`04_02` 的跨仓对账已按声明逐方比对，常量维度的目录对账不重复判）。
        own_keys: 本进程自有服务键（产品进程传注入记录键；见 `_diff_catalog`）。

    Returns:
        ConcurrentStableList[str]: 冲突 / 非法明细；空列表表示通过。
    """
    errors = ModuleRegistry(records, products, routes).validate()
    errors.update(_diff_catalog(catalog, records, own_keys=own_keys))
    if service_key is not None:
        errors.update(_check_running_service(records, service_key=service_key, contract_version=contract_version or ""))
    return errors


def _diff_catalog(
    catalog: ConcurrentStableList[ModuleRecord],
    records: ConcurrentStableList[ModuleRecord],
    *,
    own_keys: ConcurrentStableSet[str] | None = None,
) -> ConcurrentStableList[str]:
    """清单与库记录双向对账（缺行 / 清单外行 / 字段不符 / 契约主版本不兼容）。

    **对账基准口径**（07B `04_02`，2026-10-29 重开补正）：**平台侧计划态行**（`status=planned`
    且 `product_key` 为空，如 `wf`）**不参与「库中缺登记行」判定**——`planned` 语义就是「尚未建设」，
    没有进程会注册它；计入基准会让每个产品进程启动时的接库校验永久报缺（平台自身进程因先注册后校验
    而侥幸不报）。**产品行不适用本放宽**：产品自己声明的行必须由该产品进程注册（先注册后建表守门）。
    计划行**已登记时**仍参与字段比对（有行就要与清单一致），只是不再要求「必须有行」。

    Args:
        catalog: 服务目录清单（插入序）。
        records: 库中未软删行转换结果（插入序）。
        own_keys: 本进程自有服务键（产品进程传注入记录键）：传了就只对该键与平台自身行做
            「缺行」判定——常量里**其他产品**的行（如 `biz` 的 `pur` / `pay`）归各自的进程，
            本进程不该因它们未注册而拒启。None 表示按全量基准（平台自身即权威）。

    Returns:
        ConcurrentStableList[str]: 对账明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    expected_by_key = ConcurrentStableDict((module.module_key, module) for module in catalog)
    actual_by_key = ConcurrentStableDict((record.module_key, record) for record in records)
    for key in sorted(actual_by_key.keys() - expected_by_key.keys()):
        errors.add(f"库中登记行不在清单：{key}")
    for key in sorted(expected_by_key.keys() - actual_by_key.keys()):
        expected = expected_by_key[key]
        if expected.status == ModuleStatus.PLANNED and not expected.product_key:
            # 平台侧计划行（`planned` = 尚未建设，如 `wf`）：没有进程会注册它，不判缺行。
            continue
        if own_keys is not None and expected.product_key and key not in own_keys:
            # 别的产品声明的行：归该产品进程注册，本进程不判缺（先注册后建表守门只对本产品成立）
            continue
        errors.add(f"库中缺登记行：{key}")
    for key in sorted(expected_by_key.keys() & actual_by_key.keys()):
        expected = expected_by_key[key]
        actual = actual_by_key[key]
        for field in _COMPARE_FIELDS:
            expected_value = getattr(expected, field)
            actual_value = getattr(actual, field)
            if expected_value != actual_value:
                errors.add(f"{key}：{field} 与清单不一致（库 {actual_value!r}，清单 {expected_value!r}）")
        if not _contract_compatible(expected.contract_version, actual.contract_version):
            errors.add(f"{key}：契约版本主版本不兼容（库 {actual.contract_version}，清单 {expected.contract_version}）")
    return errors


def _check_running_service(
    records: ConcurrentStableList[ModuleRecord],
    *,
    service_key: str,
    contract_version: str,
) -> ConcurrentStableList[str]:
    """运行服务项：登记行存在 + 契约版本主版本兼容。

    Args:
        records: 库中未软删行转换结果（插入序）。
        service_key: 运行服务标识（微服务工程名）。
        contract_version: 运行服务自报契约版本。

    Returns:
        ConcurrentStableList[str]: 冲突 / 非法明细。
    """
    expected_major = contract_major(contract_version)
    if expected_major is None:
        return ConcurrentStableList([f"运行服务契约版本非法：{service_key} → {contract_version!r}（应为 X.Y.Z）"])
    actual = next((record for record in records if record.service_key == service_key), None)
    if actual is None:
        return ConcurrentStableList([f"运行服务未登记：{service_key}"])
    actual_major = contract_major(actual.contract_version)
    if actual_major is None:
        return ConcurrentStableList([f"{actual.module_key}：登记契约版本非法（{actual.contract_version!r}）"])
    if actual_major != expected_major:
        return ConcurrentStableList(
            [
                f"运行服务契约版本主版本不兼容：{service_key} 自报 {contract_version}（主版本 {expected_major}）"
                f" vs 登记 {actual.contract_version}（主版本 {actual_major}）"
            ]
        )
    return ConcurrentStableList()


def _contract_compatible(expected_version: str, actual_version: str) -> bool:
    """契约版本主版本兼容判定。

    Args:
        expected_version: 期望契约版本（清单登记值）。
        actual_version: 实际契约版本（库中登记值）。

    Returns:
        bool: 主版本一致且格式合法 True。
    """
    expected_major = contract_major(expected_version)
    return expected_major is not None and expected_major == contract_major(actual_version)


# ---- 产品表单声明（第十一类记录，07B `02_08`）----


@dataclass(frozen=True)
class ProductFormFieldRecord(BaseValueObject):
    """产品声明的表单字段（第十一类记录的明细，落 `sys_product_form_field`）。

    与主表 `sys_field` 的区别：本记录是**声明要素**（产品仓权威），主表是平台按声明落地的
    运行期数据；字段类型须在字段类型注册表内（装载期校验）。
    """

    field_key: str
    """字段键（同一表单内唯一）。"""

    name: str
    """字段名（默认文案）。"""

    type: str
    """字段类型语义键（须在字段类型注册表内）。"""

    sort: int = 0
    """展示顺序（升序；同值按声明顺序）。"""

    status: str = "enabled"
    """声明状态（enabled / disabled）。"""


@dataclass(frozen=True)
class ProductFormRecord(BaseValueObject):
    """产品表单声明（`sys_product_form`）：业务码 + 表单 + 字段（第十一类记录，07B `02_08`）。

    业务码与表单 1:1、表单与字段 1:N，关系收在一条记录内；写平台库的 `sys_business` /
    `sys_form` / `sys_field` 由平台通用种子按本记录落地（产品进程不执行）。
    """

    product_key: str
    """声明方产品键（注册只能写自己名下记录）。"""

    code: str
    """业务码（`sys_business.code`；跨产品唯一）。"""

    name: str
    """业务码显示名。"""

    form_key: str
    """业务码行的 `form_key`（平台业务码字典约定）。"""

    component: str | None = None
    """表单视图组件标识（空 = 只读投影无前端组件）。"""

    status: str = "enabled"
    """声明状态（enabled / disabled）。"""

    fields: ConcurrentStableFrozenList[ProductFormFieldRecord] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """字段声明（插入序即声明顺序）。"""


PRODUCT_FORMS: ConcurrentStableFrozenList[ProductFormRecord] = ConcurrentStableFrozenList(())
"""平台内建产品表单声明（**留空**：表单由产品仓自持清单装载）。

- **单一来源在产品仓**：`deploy/registry/<产品>.toml` 的 `[[product_forms]]` 段，经
  `register_product_form_records()` 装载（运行期装配 / 注册通道落库后投影），避免产品业务码
  与字段写进基座源码（红线三）。
- **为什么不留平台常量**：平台自身的表单由 `seed-menu` 按平台清单落地，与本段（产品声明）
  互不重叠。
"""

_INJECTED_PRODUCT_FORMS: ConcurrentStableDict[str, ProductFormRecord] = ConcurrentStableDict()
"""产品清单装载的表单声明（业务码 → 记录）。"""


def register_product_form_records(records: Iterable[ProductFormRecord]) -> None:
    """装载产品表单声明（幂等：同业务码同值覆盖、异值即拒）。

    Args:
        records: 表单声明记录（来自产品自持清单 / 注册表快照投影）。

    Raises:
        CatalogError: 与已装载记录同业务码异值（fail-closed）。
    """
    from bms_core.core.exceptions import CatalogError

    for record in records:
        existing = _INJECTED_PRODUCT_FORMS.get(record.code)
        if existing is not None and existing != record:
            raise CatalogError(f"产品表单同业务码异值：{record.code!r}（已装载 {existing!r}，新 {record!r}）")
        _INJECTED_PRODUCT_FORMS.set(record.code, record)


def reset_product_form_records() -> None:
    """清空已装载的产品表单声明（注册表投影重建与测试隔离用）。"""
    _INJECTED_PRODUCT_FORMS.clear()


def product_forms_view() -> ConcurrentStableList[ProductFormRecord]:
    """产品表单**合并视图**（平台内建 + 已装载，插入序）。

    Returns:
        ConcurrentStableList[ProductFormRecord]: 表单声明记录。
    """
    merged: ConcurrentStableList[ProductFormRecord] = ConcurrentStableList(PRODUCT_FORMS)
    merged.update(_INJECTED_PRODUCT_FORMS.values())
    return merged


def product_form_record(product_key: str, code: str) -> ProductFormRecord | None:
    """按（产品键, 业务码）取一条表单声明。

    Args:
        product_key: 产品键。
        code: 业务码。

    Returns:
        ProductFormRecord | None: 命中记录；未声明返回 None。
    """
    for record in product_forms_view():
        if record.product_key == product_key and record.code == code:
            return record
    return None
