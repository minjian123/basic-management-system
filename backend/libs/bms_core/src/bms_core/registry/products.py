"""产品登记清单（**产品仓自持 + 装载时注册**）。

口径（2026-10-23 拍板；2026-10-26 07B `02_01` 修订）：产品的服务行 / 产品路由 / 数据源 /
能力 / 种子条目**不再写进基座常量**，改由产品仓自持清单 `deploy/registry/<product_key>.toml` 声明，
基座读入后注册进运行期视图。**机制与选项集注册同构**（`bms_core/optionset/base.py`）：装载时注册、
运行期只读、不落库、同键同值合并 / 同键异值即拒（产品不得覆盖基座）：

- **运行期**：产品服务装配时经应用工厂钩子注入本产品记录（与 `form_records()` 同口径）；
- **离线**：网关配置生成（`ops.gateway_config`）按 `[registry].product_manifests` 装载后合并；
- **缺省降级**：未配置清单 / 文件不存在时为空清单（平台路由照常生成），不静默使用旧值。

清单格式为 **toml**（直接切换，**不留 json 兼容分支**），**十三段并列**（除 `product_key` 外均可缺省）：

```toml
product_key = "demo"

[[products]]          # 产品档案
[[services]]          # 服务行
[[product_routes]]    # 产品级路由
[[data_sources]]      # 数据源
[[collaborations]]    # 能力（第五类记录）
[[seeds]]             # 默认数据种子（第六类记录）
[[errcodes]]          # 错误码（第七类记录，07B `02_05`）
[[usages]]            # 消费方使用声明（第八类记录，07B `02_06`）
[[domains]]           # 业务域（第九类记录，07B `04_02`）
[[resource_types]]    # 作用域资源类型（第十类记录，07D `01_01`）
[[option_sets]]       # 静态选项集（第十一段，09-03-1）：装载时注册、运行期只读
[[jobs]]              # 作业类型（01_03）：装载进 `sys_job_type` 目录
[[product_forms]]     # 产品表单与字段（第十一类声明记录，07B `02_08`）
```

**装载期校验**（载体 `inspect_product_manifests()`，任一不满足即拒启）：能力重名 / 提供方业务域
未登记 / 归属不符 / 访问面不在对端契约 / 契约版本不兼容 / 种子入口不可解析 / 错误码段位与撞码 /
产品表单业务码撞键与字段类型越界；另有 `kind` 要素匹配、`branch_id` 长度与业务域一致性、
`default_consumers` 登记、错误码契约反向对账（两档）等补充校验。校验实现唯一——装配期
（`load_product_manifests()`）与离线门禁（`ops.check_modules`）复用同一函数，不新增并行校验入口。
"""

from __future__ import annotations

import importlib
import json
import os
import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from bms_core.boundary.domains import (
    DOMAIN_KEY_RE,
    DOMAIN_STATUSES,
    STATUS_PLACEMENT,
    STATUS_PLANNED,
    DomainEntry,
)
from bms_core.collaboration.usage import DEGRADE_MODES, DEGRADE_NONE, CapabilityUsage
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.exceptions import CatalogError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.core.paths import resolve_backend_root
from bms_core.core.version import CONTRACT_VERSION_RE, contract_major
from bms_core.datasource.registry import DataSourceRecord, register_data_source_records
from bms_core.optionset.base import OptionItem
from bms_core.optionset.manifest import OptionSetRecord
from bms_core.resource_scope import (
    DEFAULT_RESOURCE_KEY_MAX_LENGTH,
    RESOURCE_KEY_PATTERN_DEFAULT,
    ScopeResourceTypeRecord,
    scope_resource_type_issues,
)
from bms_core.services.module_registry import (
    PRODUCT_CATALOG,
    SERVICE_CATALOG,
    CollaborationKind,
    CollaborationRecord,
    CollaborationStatus,
    ErrorCodeRecord,
    ModuleRecord,
    ModuleStatus,
    ProductFormFieldRecord,
    ProductFormRecord,
    ProductRecord,
    ProductRouteRecord,
    SeedRecord,
    ServiceGroup,
    normalize_capability_path,
    register_collaboration_records,
    register_domain_services,
    register_error_code_records,
    register_product_form_records,
    register_product_records,
    register_product_routes,
    register_seed_records,
    register_service_records,
    validate_seed_record,
)
from bms_core.transaction.base import MAX_BRANCH_ID_LENGTH

__all__ = [
    "JOB_STATUSES",
    "JOB_TYPE_RE",
    "SKIP_CONTRACT_ENV",
    "JobDeclaration",
    "ManifestInspection",
    "ProductManifest",
    "inspect_product_manifests",
    "load_product_manifest",
    "load_product_manifests",
    "parse_seed_record",
    "register_manifest",
]

_MANIFEST_BASE = resolve_backend_root("alembic.ini", anchor=Path(__file__))
"""清单相对路径的解析基准（**后端工程根**，与 `[registry].product_manifests` 注释及
`ops.gateway_config` 的解析口径一致；不随进程工作目录变化）。"""

DATA_SEED_MODULE = "bms_core.seed.executor"
"""数据种子通用执行器模块（`kind=data` 时由装载器填入 `module` / `entry`）。"""

DATA_SEED_ENTRY = "run_data_seed"
"""数据种子通用执行器入口名。"""

_SERVICE_STRING_FIELDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("module_key", "name", "table_prefix", "event_domain")
)
_DATA_SOURCE_STRING_FIELDS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("data_source_key", "name", "data_source")
)
_ERROR_CODE_DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]*$")
"""错误码业务域形态（仅形态校验，不要求域布局登记，07B `02_05` 拍板）。"""
_ERROR_CODE_SEVERITIES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(("info", "warning", "error"))
"""错误码严重级别取值（本期仅登记与导出）。"""
_ERROR_CODE_STATUSES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(("enabled", "disabled"))
"""错误码状态取值（`disabled` 仅影响手册口径，渲染仍参与）。"""
_ERROR_CODE_HTTP_RANGE = (100, 599)
_PLATFORM_STATUS_BY_CODE: ConcurrentStableFrozenDict[int, int] = ConcurrentStableFrozenDict(
    {int(member): status for member, status in ERROR_CODE_HTTP_STATUS.items()}
)
"""平台码 → HTTP 状态（`ERROR_CODE_HTTP_STATUS` 的整数键投影；映射校验用）。"""

_ERROR_MAPPING_FORBIDDEN_SOURCES: ConcurrentStableFrozenSet[int] = ConcurrentStableFrozenSet(
    (
        int(ErrorCode.INTERNAL),
        int(ErrorCode.DATABASE_UNAVAILABLE),
        int(ErrorCode.SERVICE_UNAVAILABLE),
        int(ErrorCode.REDIS_UNAVAILABLE),
        int(ErrorCode.TRANSACTION_UNAVAILABLE),
    )
)
"""禁止被产品码承接的基座码（系统性失败：不得改写成业务成功 / 参数错误，架构 41 §5.2 边界）。"""
"""传输层状态允许区间（含端点）。"""
CONTRACT_ERROR_CODES_KEY = "x-error-codes"
"""契约扩展键：端点可能返回的错误码（整数数组，operation 级；07B `02_05`）。"""

CONTRACTS_DIR_NAME = "contracts"
"""研发仓契约目录名（`deploy/contracts/<product_key>.json`）。"""

REGISTRY_DIR_NAME = "registry"
"""研发仓清单目录名（`deploy/registry/<product_key>.toml`）。"""

DOMAIN_LAYOUT_RELATIVE = Path("boundaries/domain_layout.json")
"""域布局相对 `deploy/` 的路径（域基准来源，与 07C 域布局同口径）。"""

SKIP_CONTRACT_ENV = "BMS_REGISTRY__SKIP_CONTRACT_CHECK"
"""显式跳过「访问面 ↔ 对端契约」定位校验的开关（非空且非 `0/false/no` 即跳过并警示）。"""

_FALSY_ENV = ConcurrentStableFrozenSet(("", "0", "false", "no", "off"))


@dataclass(frozen=True)
class JobDeclaration(BaseValueObject):
    """作业类型声明（`[[jobs]]`，01_03）：平台装载进 `sys_job_type` 目录。

    Attributes:
        job_type: 作业类型（全局唯一，`{服务/业务域}.{作业名}`）。
        service: 提供方服务键（执行者所在服务）。
        domain: 提供方业务域（域布局登记）。
        handler: 执行者点分路径（`module:attr`；装载期只校验格式）。
        description: 说明。
        timeout_seconds: 单次执行超时。
        max_attempts: 最大执行次数。
        backoff_seconds: 退避基数（秒）。
        concurrency: 单租户该类型并发上限。
        payload_version: 负载版本。
        status: 目录状态（enabled / deprecated / retired）。
    """

    job_type: str
    service: str
    domain: str
    handler: str
    description: str
    timeout_seconds: int = 1800
    max_attempts: int = 3
    backoff_seconds: int = 30
    concurrency: int = 4
    payload_version: str = "1.0.0"
    status: str = "enabled"


JOB_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
"""作业类型形态（至少两段，小写点分）。"""

JOB_STATUSES = ("enabled", "deprecated", "retired")
"""作业类型目录状态取值。"""


@dataclass(frozen=True)
class ProductManifest(BaseValueObject):
    """产品登记清单（十一段记录 + 产品档案）。

    Attributes:
        product_key: 清单归属产品标识（文件中所有记录须与之一致）。
        products: 产品档案记录。
        services: 服务目录记录（产品服务行）。
        product_routes: 产品级路由映射记录。
        data_sources: 数据源登记记录。
        collaborations: 能力记录（第五类）。
        seeds: 默认数据种子记录（第六类）。
        error_codes: 错误码记录（第七类；`product_key` / `segment` 装载期注入）。
    """

    product_key: str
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
    error_codes: ConcurrentStableFrozenList[ErrorCodeRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    usages: ConcurrentStableFrozenList[CapabilityUsage] = field(default_factory=lambda: ConcurrentStableFrozenList())
    """消费方使用声明（第八类记录；声明方即消费方，07B `02_06` 起为注册输入的一段）。"""

    domains: ConcurrentStableFrozenList[DomainEntry] = field(default_factory=lambda: ConcurrentStableFrozenList())
    """业务域声明（第九类记录；07B `04_02` 重开）。

    域布局从「独立 `deploy/boundaries/domain_layout.json` 文件」改为「产品自持声明」后，
    域信息随注册通道到达平台——平台不再需要读取产品仓文件。字段口径见 07C `03_01` 详设 §3.1.1。
    """

    domain_shared_paths: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList())
    """域外路径（装配面 / 基座横切面 / 基础设施与不归域文件；渲染 `domain_layout.json` 用）。"""

    jobs: ConcurrentStableFrozenList[JobDeclaration] = field(default_factory=lambda: ConcurrentStableFrozenList())
    """作业类型声明（`[[jobs]]`，01_03）：平台装载进 `sys_job_type` 目录。"""

    resource_types: ConcurrentStableFrozenList[ScopeResourceTypeRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """作用域资源类型声明（`[[resource_types]]`，07D `01_01`）：第十类记录，三级作用域第三级约束。"""

    option_sets: ConcurrentStableFrozenList[OptionSetRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """选项集声明（`[[option_sets]]`，09-03-1）：静态值域，装载时注册、运行期只读；加值只改本段。"""

    product_forms: ConcurrentStableFrozenList[ProductFormRecord] = field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """产品表单声明（`[[product_forms]]`，07B `02_08`）：第十一类声明记录，业务码 + 表单 + 字段。"""


@dataclass(frozen=True)
class ManifestInspection(BaseValueObject):
    """清单装载检查结果（离线门禁与装配期共用；不注册、不抛错）。

    Attributes:
        manifests: 解析成功的清单（插入序）。
        sources: 与 `manifests` 逐一对应的清单绝对路径。
        errors: 阻断性问题（拒启 / 门禁失败）。
        warnings: 跳过项与降级提示（不得静默，须输出）。
        domain_services: 业务域 → 承载服务键（域布局派生，供能力寻址第二段）。
    """

    manifests: ConcurrentStableFrozenList[ProductManifest] = field(default_factory=lambda: ConcurrentStableFrozenList())
    sources: ConcurrentStableFrozenList[Path] = field(default_factory=lambda: ConcurrentStableFrozenList())
    errors: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList())
    warnings: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList())
    domain_services: ConcurrentStableFrozenDict[str, str] = field(
        default_factory=lambda: ConcurrentStableFrozenDict[str, str]()
    )


def _as_mapping(value: object) -> ConcurrentStableDict[str, object]:
    """把清单对象规整为基座键值映射（非对象即拒）。

    Args:
        value: 原始值。

    Returns:
        ConcurrentStableDict[str, object]: 键值映射。

    Raises:
        CatalogError: 非对象结构。
    """
    if not isinstance(value, Mapping):
        raise CatalogError("产品清单结构非法（记录须为对象）")
    source = cast("Mapping[object, object]", value)
    return ConcurrentStableDict((str(key), item) for key, item in source.items())


def _require(mapping: object, key: str, *, scope: str) -> object:
    """取必填字段。

    Args:
        mapping: 记录映射。
        key: 字段名。
        scope: 错误信息作用域（文件 / 记录标识）。

    Returns:
        object: 字段值。

    Raises:
        CatalogError: 字段缺失。
    """
    data = _as_mapping(mapping)
    if key not in data or data[key] in (None, ""):
        raise CatalogError(f"产品清单缺少必填字段：{scope} → {key}")
    return data[key]


def _strings(value: object, *, scope: str, key: str) -> ConcurrentStableFrozenList[str]:
    """把字符串数组规整为冻结列表（非数组视为空；**数组内含非字符串即拒**）。

    Args:
        value: 原始值。
        scope: 错误信息作用域。
        key: 字段名。

    Returns:
        ConcurrentStableFrozenList[str]: 字符串序列。

    Raises:
        CatalogError: 数组内含非字符串项（`02_01` 类型收紧：不静默转换）。
    """
    if value is None:
        return ConcurrentStableFrozenList()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ConcurrentStableFrozenList()
    items: ConcurrentStableList[str] = ConcurrentStableList()
    for item in cast("Sequence[object]", value):
        if not isinstance(item, str):
            raise CatalogError(f"产品清单结构非法：{scope} → {key} 须为字符串数组（含 {type(item).__name__}）")
        items.add(item)
    return ConcurrentStableFrozenList(items)


def _int_value(data: object, key: str, *, scope: str) -> int:
    """取整数字段（缺省 0；非整数即拒，`bool` 不算整数）。

    Args:
        data: 记录映射。
        key: 字段名。
        scope: 错误信息作用域。

    Returns:
        int: 字段值。

    Raises:
        CatalogError: 非整数（toml / json 类型差异不再静默转换）。
    """
    value = _as_mapping(data).get(key)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise CatalogError(f"产品清单结构非法：{scope} → {key} 须为整数（现 {type(value).__name__}）")
    return value


def _bool_value(data: object, key: str, *, scope: str) -> bool:
    """取布尔字段（缺省 False；非布尔即拒）。

    Args:
        data: 记录映射。
        key: 字段名。
        scope: 错误信息作用域。

    Returns:
        bool: 字段值。

    Raises:
        CatalogError: 非布尔。
    """
    value = _as_mapping(data).get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise CatalogError(f"产品清单结构非法：{scope} → {key} 须为布尔（现 {type(value).__name__}）")
    return value


def _optional_str(data: object, key: str) -> str | None:
    """取可选字符串字段（空串与缺省同义）。

    Args:
        data: 记录映射。
        key: 字段名。

    Returns:
        str | None: 字段值；未声明返回 None。
    """
    value = _as_mapping(data).get(key)
    return str(value) if value else None


def _service_record(raw: object, *, product_key: str, scope: str) -> ModuleRecord:
    """构造服务目录记录。

    Args:
        raw: 原始映射。
        product_key: 清单归属产品。
        scope: 错误信息作用域。

    Returns:
        ModuleRecord: 服务登记记录。

    Raises:
        CatalogError: 必填缺失 / 类型非法 / 产品归属不符 / 恒开通声明与分组不匹配。
    """
    data = _as_mapping(raw)
    for name in _SERVICE_STRING_FIELDS:
        _require(data, name, scope=scope)
    record = ModuleRecord(
        module_key=str(data["module_key"]),
        service_key=_optional_str(data, "service_key"),
        name=str(data["name"]),
        table_prefix=str(data["table_prefix"]),
        business_code=_optional_str(data, "business_code"),
        errcode_segment=_optional_str(data, "errcode_segment"),
        event_domain=str(data["event_domain"]),
        service_group=str(data.get("service_group") or "product"),
        build_batch=_int_value(data, "build_batch", scope=scope),
        service_version=str(data.get("service_version") or "0.1.0"),
        contract_version=str(data.get("contract_version") or "0.1.0"),
        product_key=str(data.get("product_key") or product_key),
        status=str(data.get("status") or "enabled"),
        tenant_base=_bool_value(data, "tenant_base", scope=scope),
    )
    if record.product_key != product_key:
        raise CatalogError(f"产品清单服务行产品归属不符：{scope} → {record.product_key!r}（应为 {product_key!r}）")
    if record.tenant_base and record.service_group != ServiceGroup.PRODUCT:
        raise CatalogError(
            f"产品清单服务行恒开通声明与分组不符：{scope} → tenant_base 仅适用于 product 分组的服务行"
            f"（现 {record.service_group}）"
        )
    return record


def _data_source_record(raw: object, *, product_key: str, scope: str) -> DataSourceRecord:
    """构造数据源登记记录。

    Args:
        raw: 原始映射。
        product_key: 清单归属产品。
        scope: 错误信息作用域。

    Returns:
        DataSourceRecord: 数据源登记记录。

    Raises:
        CatalogError: 必填缺失 / 类型非法 / 产品归属不符。
    """
    data = _as_mapping(raw)
    for name in _DATA_SOURCE_STRING_FIELDS:
        _require(data, name, scope=scope)
    record = DataSourceRecord(
        data_source_key=str(data["data_source_key"]),
        name=str(data["name"]),
        data_source=str(data["data_source"]),
        kind=str(data.get("kind") or "dict"),
        origin=str(data.get("origin") or "product"),
        product_key=str(data.get("product_key") or product_key),
        path=_optional_str(data, "path"),
        allowlist=_strings(data.get("allowlist"), scope=scope, key="allowlist"),
        cascade=_bool_value(data, "cascade", scope=scope),
        strategies=_strings(data.get("strategies"), scope=scope, key="strategies")
        or ConcurrentStableFrozenList(("select",)),
        status=str(data.get("status") or "enabled"),
        quota_dimensions=_strings(data.get("quota_dimensions"), scope=scope, key="quota_dimensions"),
        quota_unit=_optional_str(data, "quota_unit"),
        quota_period=_optional_str(data, "quota_period"),
        quota_soft_limit=_optional_int(data, "quota_soft_limit", scope=scope),
        quota_hard_limit=_optional_int(data, "quota_hard_limit", scope=scope),
    )
    if record.product_key != product_key:
        raise CatalogError(f"产品清单数据源产品归属不符：{scope} → {record.product_key!r}（应为 {product_key!r}）")
    return record


def _optional_int(  # bare-collections:allow（清单原始映射入参）
    data: Mapping[str, object], key: str, *, scope: str
) -> int | None:
    """读取可选整数字段（缺省 / 空串为 `None`）。

    Args:
        data: 原始映射。
        key: 字段名。
        scope: 错误信息作用域。

    Returns:
        int | None: 整数值；未提供为 `None`。

    Raises:
        CatalogError: 值非整数。
    """
    raw = data.get(key)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise CatalogError(f"产品清单结构非法：{scope} → {key} 须为整数（现 {type(raw).__name__}）")
    return int(raw)


def _require_collaboration_elements(
    *,
    kind: str,
    path: str | None,
    branch_id: str | None,
    branch_op: str | None,
    data_source_key: str | None,
    permission_codes: ConcurrentStableFrozenList[str],
    status: str,
    replacement: str | None,
    scope: str,
) -> None:
    """校验访问面类别与业务语义要素的匹配（`kind` 条件必填）。

    Args:
        kind: 访问面类别。
        path: 访问面路径模板。
        branch_id: XA 分支标识。
        branch_op: 分支动作名。
        data_source_key: 关联数据源键。
        permission_codes: 业务码 / 权限码集合。
        status: 能力状态。
        replacement: 替代能力名。
        scope: 错误信息作用域。

    Raises:
        CatalogError: 要素与类别不匹配。
    """
    if kind == CollaborationKind.CODES:
        if not permission_codes:
            raise CatalogError(f"产品清单能力要素缺失：{scope} → codes 类须声明 permission_codes")
        if path is not None:
            raise CatalogError(f"产品清单能力要素冲突：{scope} → codes 类不得声明访问面 path")
    else:
        if path is None:
            raise CatalogError(f"产品清单能力要素缺失：{scope} → {kind} 类须声明访问面 path")
        if kind == CollaborationKind.TXN_BRANCH and branch_id is None:
            raise CatalogError(f"产品清单能力要素缺失：{scope} → txn-branch 类须声明 branch_id")
        if kind == CollaborationKind.TXN_BRANCH and branch_op is None:
            raise CatalogError(f"产品清单能力要素缺失：{scope} → txn-branch 类须声明 branch_op")
        if kind == CollaborationKind.DATASET and data_source_key is None:
            raise CatalogError(f"产品清单能力要素缺失：{scope} → dataset 类须声明 data_source_key")
    if status == CollaborationStatus.DEPRECATED and replacement is None:
        raise CatalogError(f"产品清单能力要素缺失：{scope} → deprecated 状态须声明 replacement")


def _collaboration_record(raw: object, *, product_key: str, scope: str) -> CollaborationRecord:
    """构造能力登记记录（第五类记录）。

    Args:
        raw: 原始映射。
        product_key: 清单归属产品。
        scope: 错误信息作用域。

    Returns:
        CollaborationRecord: 能力登记记录。

    Raises:
        CatalogError: 必填缺失 / 类别与要素不匹配 / 归属不符 / branch_id 超长。
    """
    data = _as_mapping(raw)
    name = str(_require(data, "name", scope=scope))
    record_scope = f"{scope}｜能力 {name}"
    domain = str(_require(data, "domain", scope=record_scope))
    kind = str(_require(data, "kind", scope=record_scope))
    if kind not in tuple(CollaborationKind):
        raise CatalogError(f"产品清单结构非法：{record_scope} → kind 非法（{kind}）")
    contract_version = str(_require(data, "contract_version", scope=record_scope))
    if not CONTRACT_VERSION_RE.fullmatch(contract_version):
        raise CatalogError(f"产品清单结构非法：{record_scope} → contract_version 非 semver（{contract_version}）")
    owner = str(data.get("product_key") or product_key)
    if owner != product_key:
        raise CatalogError(f"产品清单能力产品归属不符：{record_scope} → {owner!r}（应为 {product_key!r}）")
    status = str(data.get("status") or CollaborationStatus.ENABLED)
    if status not in tuple(CollaborationStatus):
        raise CatalogError(f"产品清单结构非法：{record_scope} → status 非法（{status}）")
    branch_id = _optional_str(data, "branch_id")
    if branch_id is not None and len(branch_id) > MAX_BRANCH_ID_LENGTH:
        raise CatalogError(
            f"产品清单结构非法：{record_scope} → branch_id 超过 {MAX_BRANCH_ID_LENGTH} 字符（{branch_id}）"
        )
    path = _optional_str(data, "path")
    branch_op = _optional_str(data, "branch_op")
    data_source_key = _optional_str(data, "data_source_key")
    permission_codes = _strings(data.get("permission_codes"), scope=record_scope, key="permission_codes")
    replacement = _optional_str(data, "replacement")
    _require_collaboration_elements(
        kind=kind,
        path=path,
        branch_id=branch_id,
        branch_op=branch_op,
        data_source_key=data_source_key,
        permission_codes=permission_codes,
        status=status,
        replacement=replacement,
        scope=record_scope,
    )
    return CollaborationRecord(
        name=name,
        domain=domain,
        kind=kind,
        contract_version=contract_version,
        path=path,
        product_key=owner,
        branch_id=branch_id,
        branch_op=branch_op,
        data_source_key=data_source_key,
        permission_codes=permission_codes,
        frontend_prefix=_optional_str(data, "frontend_prefix"),
        default_consumers=_strings(data.get("default_consumers"), scope=record_scope, key="default_consumers"),
        status=status,
        replacement=replacement,
    )


def _fill_frontend_prefix(
    records: ConcurrentStableList[CollaborationRecord], routes: ConcurrentStableList[ProductRouteRecord]
) -> ConcurrentStableList[CollaborationRecord]:
    """装载期补齐前端命名空间域段（清单未声明时按本清单**唯一**的路由域段填实）。

    推导规则与装载校验同源（`_validate_manifest_entries`「路由域段须唯一」）：路由域段不唯一时不补齐
    （保留 None），由校验报「前端命名空间不可推导」；`codes` 类无前端面，不补齐。

    Args:
        records: 能力记录（插入序）。
        routes: 本清单的产品路由记录。

    Returns:
        ConcurrentStableList[CollaborationRecord]: 补齐后的记录（插入序）。
    """
    domains = ConcurrentStableSet(route.domain for route in routes)
    if len(domains) != 1:
        return records
    prefix = next(iter(domains))
    filled: ConcurrentStableList[CollaborationRecord] = ConcurrentStableList()
    for record in records:
        needs_fill = record.frontend_prefix is None and record.kind != CollaborationKind.CODES
        filled.add(replace(record, frontend_prefix=prefix) if needs_fill else record)
    return filled


def parse_seed_record(raw: object, *, scope: str, product_key: str = "") -> SeedRecord:
    """解析一条种子声明（装载与测试共用的公开入口）。"""
    return _seed_record(raw, scope=scope, product_key=product_key)


def _seed_record(raw: object, *, scope: str, product_key: str = "") -> SeedRecord:
    """构造种子登记记录（第六类记录）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域。
        product_key: 该清单归属的产品键（**注入为 `source`**，声明文件不写本字段）。

    Returns:
        SeedRecord: 种子登记记录。

    Raises:
        CatalogError: 必填缺失 / 状态非法。
    """
    data = _as_mapping(raw)
    name = str(_require(data, "name", scope=scope))
    record_scope = f"{scope}｜种子 {name}"
    kind = str(data.get("kind") or "code").strip()
    if kind not in ("data", "code"):
        raise CatalogError(f"产品清单结构非法：{record_scope} → kind 非法（{kind}）")
    module = str(data.get("module") or (DATA_SEED_MODULE if kind == "data" else ""))
    entry = str(data.get("entry") or (DATA_SEED_ENTRY if kind == "data" else ""))
    if kind == "code":
        module = str(_require(data, "module", scope=record_scope))
        entry = str(_require(data, "entry", scope=record_scope))
    data_file = str(data.get("data") or "").strip()
    if kind == "data" and not data_file:
        raise CatalogError(f"产品清单结构非法：{record_scope} → kind=data 缺少数据文件（data）")
    status = str(data.get("status") or CollaborationStatus.ENABLED)
    if status not in tuple(CollaborationStatus):
        raise CatalogError(f"产品清单结构非法：{record_scope} → status 非法（{status}）")
    declared_version = data.get("declared_version", 1)
    if not isinstance(declared_version, int) or declared_version < 1:
        raise CatalogError(f"产品清单结构非法：{record_scope} → declared_version 须为正整数（{declared_version}）")
    return SeedRecord(
        name=name,
        module=module,
        entry=entry,
        service=str(data.get("service") or ""),
        db_key=str(data.get("db_key") or ""),
        op=str(data.get("op") or name),
        tables=_seed_tables(data.get("tables"), scope=record_scope),
        after=_strings(data.get("after"), scope=record_scope, key="after"),
        description=str(data.get("description") or ""),
        status=status,
        source=product_key,
        kind=kind,
        data_file=data_file,
        code_reason=str(data.get("code_reason") or "").strip(),
        declared_version=declared_version,
        policy=str(data.get("policy") or "").strip(),
        preserve=_strings(data.get("preserve"), scope=record_scope, key="preserve"),
        environments=_seed_environments(data.get("environments"), scope=record_scope),
        owner_level=str(data.get("owner_level") or "").strip(),
        db_kind=str(data.get("db_kind") or "").strip(),
    )


def _seed_environments(raw: object, *, scope: str) -> ConcurrentStableFrozenList[str]:
    """解析种子的适用环境（字符串逗号分隔或数组；空表示不限制）。"""
    if raw is None or raw == "":
        return ConcurrentStableFrozenList()
    if isinstance(raw, str):
        return ConcurrentStableFrozenList(item.strip() for item in raw.split(",") if item.strip())
    return _strings(raw, scope=scope, key="environments")


def _seed_tables(raw: object, *, scope: str) -> ConcurrentStableFrozenDict[str, str]:
    """解析种子目标表声明（`[seeds.tables]` 段：表名 → 自然键）。

    Args:
        raw: 原始映射（可为 None，表示未声明）。
        scope: 错误信息作用域。

    Returns:
        ConcurrentStableFrozenDict[str, str]: 表名 → 自然键。

    Raises:
        CatalogError: 结构非法（非映射 / 值非字符串）。
    """
    if raw is None:
        return ConcurrentStableFrozenDict()
    data = _as_mapping(raw)
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for table, key in data.items():
        if not isinstance(key, str) or not key:
            raise CatalogError(f"产品清单结构非法：{scope} → tables 项须为「表名: 自然键」字符串对（{table!r}）")
        result.set(table, key)
    return ConcurrentStableFrozenDict(result)


def _manifest_segment(services: ConcurrentStableList[ModuleRecord], *, product_key: str) -> str | None:
    """取本清单服务行声明的错误码段位（唯一非空段；多段视为非法）。

    Args:
        services: 本清单服务行。
        product_key: 清单归属产品（错误定位用）。

    Returns:
        str | None: 段位；服务行均未声明返回 None。

    Raises:
        CatalogError: 多个不同段位无法确定错误码归属段。
    """
    segments = {service.errcode_segment for service in services if service.errcode_segment}
    if len(segments) > 1:
        raise CatalogError(
            f"产品清单 {product_key}：声明 `[[errcodes]]` 时服务行段位须唯一（现 {'、'.join(sorted(segments))}）"
        )
    return next(iter(segments), None)


def _error_code_record(raw: object, *, product_key: str, segment: str, scope: str) -> ErrorCodeRecord:
    """构造错误码登记记录（第七类记录；结构级校验，跨清单校验见 `_validate_error_codes`）。

    Args:
        raw: 原始映射。
        product_key: 清单归属产品（注入为提供方）。
        segment: 本清单服务行段位（注入）。
        scope: 错误信息作用域。

    Returns:
        ErrorCodeRecord: 错误码登记记录。

    Raises:
        CatalogError: 必填缺失 / 类型非法 / 形态非法 / 码位形态不符。
    """
    data = _as_mapping(raw)
    raw_code = _require(data, "code", scope=scope)
    if isinstance(raw_code, bool) or not isinstance(raw_code, int):
        raise CatalogError(f"产品清单结构非法：{scope} → code 须为整数（现 {type(raw_code).__name__}）")
    code = int(raw_code)
    record_scope = f"{scope}｜错误码 {code}"
    segment_text = str(code)
    if len(segment_text) != 6:
        raise CatalogError(f"{record_scope}：产品码须为 6 位（2 位段 + 4 位序号；5 位属平台码区，产品不得声明）")
    if segment_text[:2] != segment:
        raise CatalogError(f"{record_scope}：段位不符（码前两位 {segment_text[:2]}，声明段 {segment}）")
    domain = str(_require(data, "domain", scope=record_scope))
    if not _ERROR_CODE_DOMAIN_RE.match(domain):
        raise CatalogError(f"{record_scope}：domain 形态非法（{domain}；须为小写标识符）")
    raw_status = _require(data, "http_status", scope=record_scope)
    if isinstance(raw_status, bool) or not isinstance(raw_status, int):
        raise CatalogError(f"{record_scope}：http_status 须为整数（现 {type(raw_status).__name__}）")
    low, high = _ERROR_CODE_HTTP_RANGE
    if not low <= int(raw_status) <= high:
        raise CatalogError(f"{record_scope}：http_status 越界（{raw_status}；须在 {low}~{high}）")
    message_key = str(_require(data, "message_key", scope=record_scope))
    expected_prefix = f"{product_key}.error."
    if not message_key.startswith(expected_prefix) or not re.fullmatch(
        r"[a-z][a-z0-9_]*", message_key[len(expected_prefix) :]
    ):
        raise CatalogError(
            f"{record_scope}：message_key 须为 `<product>.error.<snake_case>`（{message_key}；产品段 {product_key}）"
        )
    severity = str(_require(data, "severity", scope=record_scope))
    if severity not in _ERROR_CODE_SEVERITIES:
        raise CatalogError(f"{record_scope}：severity 非法（{severity}；须为 info / warning / error）")
    status = str(data.get("status") or CollaborationStatus.ENABLED)
    if status not in _ERROR_CODE_STATUSES:
        raise CatalogError(f"{record_scope}：status 非法（{status}；须为 enabled / disabled）")
    return ErrorCodeRecord(
        code=code,
        domain=domain,
        http_status=int(raw_status),
        message_key=message_key,
        severity=severity,
        description=str(_require(data, "description", scope=record_scope)),
        product_key=product_key,
        segment=segment,
        status=status,
        maps_from=_maps_from(
            data.get("maps_from"),
            scope=record_scope,
            target_code=code,
            target_status=int(raw_status),
        ),
    )


def _maps_from(
    raw: object,
    *,
    scope: str,
    target_code: int,
    target_status: int,
) -> ConcurrentStableFrozenList[int]:
    """解析并校验 `maps_from`（07D `02_02` 校验 M1 ~ M4）。

    Args:
        raw: 原始值（`None` / 数组）。
        scope: 错误信息作用域。
        target_code: 承接方产品码（本记录自身）。
        target_status: 承接方 HTTP 状态（本记录声明值）。

    Returns:
        ConcurrentStableFrozenList[int]: 基座码清单（去重保序）。

    Raises:
        CatalogError: 源码形态非法 / 未登记 / 与目标同码 / 状态语义不一致 / 属系统性失败禁止表。
    """
    if raw is None:
        return ConcurrentStableFrozenList[int]()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise CatalogError(f"{scope}：maps_from 须为整数数组")
    collected: ConcurrentStableList[int] = ConcurrentStableList()
    for item in cast("Sequence[object]", raw):
        if isinstance(item, bool) or not isinstance(item, int):
            raise CatalogError(f"{scope}：maps_from 元素须为整数（现 {type(item).__name__}）")
        source = int(item)
        if not 10000 <= source <= 99999:
            raise CatalogError(f"{scope}：maps_from 源须为 5 位平台码（{source}）")
        if source not in _PLATFORM_STATUS_BY_CODE:
            raise CatalogError(f"{scope}：maps_from 源未在平台错误码登记（{source}）")
        declared = _PLATFORM_STATUS_BY_CODE[source]
        if declared != target_status:
            raise CatalogError(f"{scope}：映射不得改变状态语义（{source}→{declared}，本码 {target_status}）")
        if source in _ERROR_MAPPING_FORBIDDEN_SOURCES:
            raise CatalogError(f"{scope}：maps_from 不得承接系统性失败码（{source}）")
        if source in collected:
            raise CatalogError(f"{scope}：maps_from 重复声明同一源码（{source}）")
        collected.add(source)
    return ConcurrentStableFrozenList[int](collected)


def _records(raw: object, *, scope: str) -> ConcurrentStableList[object]:
    """把清单数组规整为对象序列（非数组 / 元素非对象即拒）。

    Args:
        raw: 原始值。
        scope: 错误信息作用域。

    Returns:
        ConcurrentStableList[object]: 记录映射。

    Raises:
        CatalogError: 结构非法。
    """
    if raw is None:
        return ConcurrentStableList()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise CatalogError(f"产品清单结构非法（{scope} 须为数组）")
    items: ConcurrentStableList[object] = ConcurrentStableList()
    for item in cast("Sequence[object]", raw):
        items.add(_as_mapping(item))
    return items


def load_product_manifest(path: Path) -> ProductManifest:
    """读取并解析单个产品登记清单（**结构级校验**，不含跨清单 / 契约等外部校验）。

    Args:
        path: 清单文件路径（**只接受 `.toml`**）。

    Returns:
        ProductManifest: 解析结果（已做产品归属与必填字段校验）。

    Raises:
        CatalogError: 扩展名非 toml、文件不可读、TOML 非法或字段不合法。
    """
    if path.suffix != ".toml":
        raise CatalogError(f"产品清单须为 toml 自持声明：{path}（请改用 .toml，不再支持 json 兼容分支）")
    try:
        payload: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"产品清单不可读：{path}（{exc}）") from exc
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"产品清单 TOML 非法：{path}（{exc}）") from exc
    return _build_manifest(_as_mapping(payload), path=path)


def parse_manifest_text(text: str, *, source: str = "<remote>") -> ProductManifest:
    """解析**清单文本**为产品声明（注册通道的输入解析，与文件装载同一实现）。

    Args:
        text: 清单 TOML 文本（产品启动上报时携带自身清单内容）。
        source: 来源标识（错误定位用）。

    Returns:
        ProductManifest: 清单记录（八段）。

    Raises:
        CatalogError: TOML 非法或结构不合法。
    """
    try:
        payload: object = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"产品清单 TOML 非法：{source}（{exc}）") from exc
    return _build_manifest(_as_mapping(payload), path=Path(source))


def _option_set_record(raw: object, *, scope: str) -> OptionSetRecord:
    """解析单条选项集声明（`[[option_sets]]`）。

    Args:
        raw: 原始记录。
        scope: 错误信息作用域。

    Returns:
        OptionSetRecord: 选项集声明。

    Raises:
        CatalogError: 字段结构非法。
    """
    data = _as_mapping(raw)
    key = str(_require(data, "key", scope=scope))
    items_raw = data.get("items")
    if not isinstance(items_raw, list):
        raise CatalogError(f"选项集缺少 items 数组：{scope} → {key}")
    items: ConcurrentStableList[OptionItem] = ConcurrentStableList()
    for index, item_raw in enumerate(cast("list[object]", items_raw)):
        item = _as_mapping(item_raw)
        item_scope = f"{scope}[{index}]"
        items.add(
            OptionItem(
                value=str(_require(item, "value", scope=item_scope)),
                label=str(item.get("label") or ""),
                label_key=_optional_str(item, "label_key"),
                color=_optional_str(item, "color"),
                disabled=bool(item.get("disabled", False)),
                sort=_optional_int(item, "sort", scope=item_scope) or 0,
            )
        )
    return OptionSetRecord(
        option_set_key=key,
        name=str(data.get("name") or key),
        contract_name=_optional_str(data, "contract_name"),
        extensible=bool(data.get("extensible", False)),
        items=ConcurrentStableFrozenList(items),
    )


def _build_manifest(root: ConcurrentStableDict[str, object], *, path: Path) -> ProductManifest:
    """由已解析的清单映射构造产品声明（文件装载与文本解析共用）。

    Args:
        root: 清单映射。
        path: 来源路径（错误定位与契约定位用）。

    Returns:
        ProductManifest: 清单记录（八段）。

    Raises:
        CatalogError: 结构不合法。
    """
    product_key = str(_require(root, "product_key", scope=str(path)))

    products: ConcurrentStableList[ProductRecord] = ConcurrentStableList()
    for raw in _records(root.get("products"), scope="products"):
        data = _as_mapping(raw)
        key = str(_require(data, "product_key", scope="products"))
        if key != product_key:
            raise CatalogError(f"产品清单产品档案归属不符：{key!r}（应为 {product_key!r}）")
        products.add(
            ProductRecord(
                product_key=key,
                name=str(_require(data, "name", scope="products")),
                frontend_package_source=_optional_str(data, "frontend_package_source"),
                status=str(data.get("status") or "enabled"),
            )
        )

    services: ConcurrentStableList[ModuleRecord] = ConcurrentStableList(
        _service_record(raw, product_key=product_key, scope="services")
        for raw in _records(root.get("services"), scope="services")
    )
    routes: ConcurrentStableList[ProductRouteRecord] = ConcurrentStableList()
    for raw in _records(root.get("product_routes"), scope="product_routes"):
        data = _as_mapping(raw)
        route_product = str(_require(data, "product_key", scope="product_routes"))
        if route_product != product_key:
            raise CatalogError(f"产品清单路由归属不符：{route_product!r}（应为 {product_key!r}）")
        routes.add(
            ProductRouteRecord(
                product_key=route_product,
                domain=str(_require(data, "domain", scope="product_routes")),
                service_key=str(_require(data, "service_key", scope="product_routes")),
                description=str(data.get("description") or ""),
            )
        )
    data_sources: ConcurrentStableList[DataSourceRecord] = ConcurrentStableList(
        _data_source_record(raw, product_key=product_key, scope="data_sources")
        for raw in _records(root.get("data_sources"), scope="data_sources")
    )
    collaborations: ConcurrentStableList[CollaborationRecord] = _fill_frontend_prefix(
        ConcurrentStableList(
            _collaboration_record(raw, product_key=product_key, scope="collaborations")
            for raw in _records(root.get("collaborations"), scope="collaborations")
        ),
        routes,
    )
    seeds: ConcurrentStableList[SeedRecord] = ConcurrentStableList(
        _seed_record(raw, scope="seeds", product_key=product_key) for raw in _records(root.get("seeds"), scope="seeds")
    )
    error_codes: ConcurrentStableList[ErrorCodeRecord] = _error_code_records(
        root.get("errcodes"), product_key=product_key, services=services, path=path
    )
    usages: ConcurrentStableList[CapabilityUsage] = ConcurrentStableList(
        _usage_record(raw, scope="usages") for raw in _records(root.get("usages"), scope="usages")
    )
    domains: ConcurrentStableList[DomainEntry] = ConcurrentStableList(
        _domain_record(raw, scope="domains") for raw in _records(root.get("domains"), scope="domains")
    )
    jobs: ConcurrentStableList[JobDeclaration] = ConcurrentStableList(
        _job_record(raw, scope="jobs") for raw in _records(root.get("jobs"), scope="jobs")
    )
    resource_types: ConcurrentStableList[ScopeResourceTypeRecord] = ConcurrentStableList(
        _resource_type_record(raw, scope="resource_types", product_key=product_key)
        for raw in _records(root.get("resource_types"), scope="resource_types")
    )
    option_sets: ConcurrentStableList[OptionSetRecord] = ConcurrentStableList(
        _option_set_record(raw, scope="option_sets") for raw in _records(root.get("option_sets"), scope="option_sets")
    )
    product_forms: ConcurrentStableList[ProductFormRecord] = ConcurrentStableList(
        _product_form_record(raw, scope="product_forms", product_key=product_key)
        for raw in _records(root.get("product_forms"), scope="product_forms")
    )
    return ProductManifest(
        product_key=product_key,
        products=ConcurrentStableFrozenList(products),
        services=ConcurrentStableFrozenList(services),
        product_routes=ConcurrentStableFrozenList(routes),
        data_sources=ConcurrentStableFrozenList(data_sources),
        collaborations=ConcurrentStableFrozenList(collaborations),
        seeds=ConcurrentStableFrozenList(seeds),
        error_codes=ConcurrentStableFrozenList(error_codes),
        usages=ConcurrentStableFrozenList(usages),
        domains=ConcurrentStableFrozenList(domains),
        domain_shared_paths=ConcurrentStableFrozenList(
            _str_list(root.get("domain_shared_paths"), scope="domain_shared_paths")
        ),
        jobs=ConcurrentStableFrozenList(jobs),
        resource_types=ConcurrentStableFrozenList(resource_types),
        option_sets=ConcurrentStableFrozenList(option_sets),
        product_forms=ConcurrentStableFrozenList(product_forms),
    )


def _str_list(raw: object, *, scope: str) -> ConcurrentStableList[str]:
    """取字符串数组字段（缺省 / None → 空列表；非数组或元素非字符串即拒）。

    Args:
        raw: 原始值。
        scope: 错误信息作用域。

    Returns:
        ConcurrentStableList[str]: 字符串列表（保序）。

    Raises:
        CatalogError: 非数组或元素非字符串。
    """
    if raw is None:
        return ConcurrentStableList()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise CatalogError(f"产品清单 {scope} 须为字符串数组")
    items: ConcurrentStableList[str] = ConcurrentStableList()
    for item in cast("Sequence[object]", raw):
        if not isinstance(item, str):
            raise CatalogError(f"产品清单 {scope} 元素须为字符串（现 {type(item).__name__}）")
        items.add(item)
    return items


def _domain_record(raw: object, *, scope: str) -> DomainEntry:
    """构造业务域声明（第九类记录）。

    与 `DomainEntry.from_row` 同口径，但错误信息按清单作用域（`scope`）定位，
    且校验失败一律抛 `CatalogError`（装载期拒绝口径）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域（`domains`）。

    Returns:
        DomainEntry: 业务域条目（承载服务 / 状态 / 路径 / 公共出口）。

    Raises:
        CatalogError: 必填缺失或字段非法。
    """
    data = _as_mapping(raw)
    domain_key = str(_require(data, "domain_key", scope=scope))
    if not DOMAIN_KEY_RE.match(domain_key):
        raise CatalogError(f"产品清单 {scope}｜域 {domain_key}：标识须匹配 ^[a-z][a-z0-9_]*$")
    service_key = str(_require(data, "service_key", scope=scope))
    status = str(data.get("status") or STATUS_PLACEMENT)
    if status not in DOMAIN_STATUSES:
        allowed = "、".join(DOMAIN_STATUSES)
        raise CatalogError(f"产品清单 {scope}｜域 {domain_key}：状态非法（{status!r}；允许 {allowed}）")
    paths = _str_list(data.get("paths"), scope=f"{scope}.paths")
    if status != STATUS_PLANNED and not paths:
        raise CatalogError(f"产品清单 {scope}｜域 {domain_key}：状态 {status} 须声明代码路径（paths 非空）")
    public_api = _str_list(data.get("public_api"), scope=f"{scope}.public_api")
    if len(public_api) > 1:
        raise CatalogError(f"产品清单 {scope}｜域 {domain_key}：public_api 至多 1 个（现 {len(public_api)}）")
    # `DomainEntry` 是纯数据类（不校验），字段合法性全部在上面的显式判定里把关；
    # 此处不再包 try/except ValueError——那会是不执行任何判定的死分支。
    return DomainEntry(
        domain_key=domain_key,
        service_key=service_key,
        status=status,
        paths=ConcurrentStableFrozenList(paths),
        public_api=ConcurrentStableFrozenList(public_api),
        name=str(data.get("name") or ""),
    )


_FORM_STATUSES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(("enabled", "disabled"))
"""表单 / 字段声明状态取值（与主表 `status` 同集）。"""

_FORM_CODE_MAX = 64
"""业务码 / 字段键最大长度（与 `sys_product_form` / `sys_product_form_field` 列宽一致）。"""

_FORM_NAME_MAX = 128
"""显示名最大长度。"""


def _product_form_record(raw: object, *, scope: str, product_key: str) -> ProductFormRecord:
    """构造产品表单声明（第十一类记录，07B `02_08`）。

    业务码与表单 1:1、表单与字段 1:N；校验（必填 / 形态 / 状态 / 字段类型 / 字段键唯一）在解析期
    逐条把关，跨产品业务码撞键归 `_validate_product_forms()`（需多清单视野）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域（`product_forms`）。
        product_key: 声明方产品键。

    Returns:
        ProductFormRecord: 表单声明（业务码 + 表单 + 字段）。

    Raises:
        CatalogError: 必填缺失、标识形态或长度非法、状态越界、字段为空 / 重复、字段类型不在注册表。
    """
    data = _as_mapping(raw)
    code = str(_require(data, "code", scope=scope))
    if not DOMAIN_KEY_RE.match(code) or len(code) > _FORM_CODE_MAX:
        raise CatalogError(
            f"产品清单 {scope}｜业务码 {code}：标识须匹配 ^[a-z][a-z0-9_]*$ 且不超过 {_FORM_CODE_MAX} 字符"
        )
    name = str(_require(data, "name", scope=scope))
    if len(name) > _FORM_NAME_MAX:
        raise CatalogError(f"产品清单 {scope}｜业务码 {code}：显示名超过 {_FORM_NAME_MAX} 字符")
    form_key = str(_require(data, "form_key", scope=scope))
    if len(form_key) > _FORM_CODE_MAX:
        raise CatalogError(f"产品清单 {scope}｜业务码 {code}：form_key 超过 {_FORM_CODE_MAX} 字符")
    component = str(data.get("component") or "") or None
    status = str(data.get("status") or "enabled")
    if status not in _FORM_STATUSES:
        raise CatalogError(f"产品清单 {scope}｜业务码 {code}：状态非法（{status!r}；允许 {'、'.join(_FORM_STATUSES)}）")
    fields: ConcurrentStableList[ProductFormFieldRecord] = ConcurrentStableList(
        _product_form_field_record(item, scope=f"{scope}.fields", code=code)
        for item in _records(data.get("fields"), scope=f"{scope}.fields")
    )
    if not fields:
        raise CatalogError(f"产品清单 {scope}｜业务码 {code}：未声明任何字段（fields 不得为空）")
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for item in fields:
        if item.field_key in seen:
            raise CatalogError(f"产品清单 {scope}｜表单 {code} 字段键重复：{item.field_key}")
        seen.add(item.field_key)
    return ProductFormRecord(
        product_key=product_key,
        code=code,
        name=name,
        form_key=form_key,
        component=component,
        status=status,
        fields=ConcurrentStableFrozenList(fields),
    )


def _product_form_field_record(raw: object, *, scope: str, code: str) -> ProductFormFieldRecord:
    """构造表单字段声明（`[[product_forms.fields]]`）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域（`product_forms.fields`）。
        code: 所属业务码（错误定位用）。

    Returns:
        ProductFormFieldRecord: 字段声明。

    Raises:
        CatalogError: 必填缺失、标识形态非法、类型不在字段类型注册表、sort 非法。
    """
    data = _as_mapping(raw)
    field_key = str(_require(data, "field_key", scope=scope))
    if not DOMAIN_KEY_RE.match(field_key) or len(field_key) > _FORM_CODE_MAX:
        raise CatalogError(
            f"产品清单 {scope}｜表单 {code} 字段 {field_key}：字段键须匹配 ^[a-z][a-z0-9_]*$ 且不超过 "
            f"{_FORM_CODE_MAX} 字符"
        )
    name = str(_require(data, "name", scope=scope))
    if len(name) > _FORM_NAME_MAX:
        raise CatalogError(f"产品清单 {scope}｜表单 {code} 字段 {field_key}：字段名超过 {_FORM_NAME_MAX} 字符")
    field_type = str(_require(data, "type", scope=scope))
    allowed = _field_type_keys()
    if field_type not in allowed:
        raise CatalogError(
            f"产品清单 {scope}｜表单 {code} 字段 {field_key}：类型非法（{field_type!r}；可选 {'、'.join(allowed)}）"
        )
    raw_sort = data.get("sort")
    sort = 0 if raw_sort is None else raw_sort
    if not isinstance(sort, int) or isinstance(sort, bool) or sort < 0:
        raise CatalogError(f"产品清单 {scope}｜表单 {code} 字段 {field_key}：sort 须为非负整数（现 {raw_sort!r}）")
    status = str(data.get("status") or "enabled")
    if status not in _FORM_STATUSES:
        raise CatalogError(
            f"产品清单 {scope}｜表单 {code} 字段 {field_key}：状态非法（{status!r}；允许 {'、'.join(_FORM_STATUSES)}）"
        )
    return ProductFormFieldRecord(field_key=field_key, name=name, type=field_type, sort=sort, status=status)


def _field_type_keys() -> ConcurrentStableList[str]:
    """取字段类型注册表的类型键集合（装载校验的合法集）。

    Returns:
        ConcurrentStableList[str]: 类型键（插入序，即注册顺序）。
    """
    from bms_core.fieldtype.local import builtin_field_types

    return ConcurrentStableList(provider.key for provider in builtin_field_types())


def _resource_type_record(raw: object, *, scope: str, product_key: str) -> ScopeResourceTypeRecord:
    """构造作用域资源类型记录（第十类记录，07D `01_01`）。

    清单字段：`key`（类型标识 `{module_key}.{kind}`）/ `name` / `name_pattern` / `max_length` /
    `retention_days` / `removal_policy` / `status`；`product_key` 取清单归属（声明方不手写）。
    形态、模块键归属与命名规则由装载期校验判定（`_check_resource_types`）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域。
        product_key: 清单归属产品键。

    Returns:
        ScopeResourceTypeRecord: 类型记录。

    Raises:
        CatalogError: 缺必填字段或数值字段类型非法。
    """
    data = _as_mapping(raw)
    return ScopeResourceTypeRecord(
        resource_type_key=str(_require(data, "key", scope=scope)),
        name=str(_require(data, "name", scope=scope)),
        name_pattern=str(data.get("name_pattern") or RESOURCE_KEY_PATTERN_DEFAULT),
        max_length=_positive_int(data, "max_length", DEFAULT_RESOURCE_KEY_MAX_LENGTH, scope=scope),
        retention_days=_non_negative_int(data, "retention_days", 0, scope=scope),
        removal_policy=str(data.get("removal_policy") or "archive"),
        product_key=product_key,
        status=str(data.get("status") or "enabled"),
    )


def _job_record(raw: object, *, scope: str) -> JobDeclaration:
    """构造作业类型声明（`[[jobs]]`，01_03）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域（`jobs`）。

    Returns:
        JobDeclaration: 作业类型声明。

    Raises:
        CatalogError: 必填缺失 / 形态非法 / 数值越界。
    """
    data = _as_mapping(raw)
    job_type = str(_require(data, "job_type", scope=scope))
    if not JOB_TYPE_RE.match(job_type):
        raise CatalogError(f"产品清单 {scope}｜作业 {job_type}：类型须为小写点分（如 file.cleanup_orphans）")
    service = str(_require(data, "service", scope=scope))
    domain = str(_require(data, "domain", scope=scope))
    handler = str(_require(data, "handler", scope=scope))
    module, _, attr = handler.partition(":")
    if not module or not attr or ":" in attr:
        raise CatalogError(f"产品清单 {scope}｜作业 {job_type}：handler 须为 `module:attr` 形式")
    description = str(_require(data, "description", scope=scope))
    if not description.strip():
        raise CatalogError(f"产品清单 {scope}｜作业 {job_type}：description 不得为空")
    status = str(data.get("status") or "enabled")
    if status not in JOB_STATUSES:
        raise CatalogError(f"产品清单 {scope}｜作业 {job_type}：状态非法（{status!r}；允许 {JOB_STATUSES}）")
    payload_version = str(data.get("payload_version") or "1.0.0")
    if not CONTRACT_VERSION_RE.match(payload_version):
        raise CatalogError(f"产品清单 {scope}｜作业 {job_type}：payload_version 须为 X.Y.Z（现 {payload_version!r}）")
    return JobDeclaration(
        job_type=job_type,
        service=service,
        domain=domain,
        handler=handler,
        description=description,
        timeout_seconds=_positive_int(data, "timeout_seconds", 1800, scope=f"{scope}｜{job_type}"),
        max_attempts=_positive_int(data, "max_attempts", 3, scope=f"{scope}｜{job_type}"),
        backoff_seconds=_non_negative_int(data, "backoff_seconds", 30, scope=f"{scope}｜{job_type}"),
        concurrency=_positive_int(data, "concurrency", 4, scope=f"{scope}｜{job_type}"),
        payload_version=payload_version,
        status=status,
    )


def _positive_int(data: ConcurrentStableDict[str, object], key: str, default: int, *, scope: str) -> int:
    """取正整数配置（缺省用默认；非 int / 非正即拒）。

    Args:
        data: 原始映射。
        key: 字段名。
        default: 缺省值。
        scope: 错误作用域。

    Returns:
        int: 取值。

    Raises:
        CatalogError: 非正整数。
    """
    raw = data.get(key)
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise CatalogError(f"产品清单 {scope}：{key} 须为正整数（现 {raw!r}）")
    return raw


def _non_negative_int(data: ConcurrentStableDict[str, object], key: str, default: int, *, scope: str) -> int:
    """取非负整数配置（缺省用默认；非 int / 负数即拒）。

    Args:
        data: 原始映射。
        key: 字段名。
        default: 缺省值。
        scope: 错误作用域。

    Returns:
        int: 取值。

    Raises:
        CatalogError: 非负整数。
    """
    raw = data.get(key)
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise CatalogError(f"产品清单 {scope}：{key} 须为非负整数（现 {raw!r}）")
    return raw


def _usage_record(raw: object, *, scope: str) -> CapabilityUsage:
    """构造消费方使用声明（第八类记录）。

    Args:
        raw: 原始映射。
        scope: 错误信息作用域。

    Returns:
        CapabilityUsage: 使用声明（`degrade` / `reason` 的可兑现性由注册校验判定）。

    Raises:
        CatalogError: 必填缺失或降级模式非法。
    """
    data = _as_mapping(raw)
    name = str(_require(data, "name", scope=scope))
    degrade = str(data.get("degrade") or DEGRADE_NONE)
    if degrade not in DEGRADE_MODES:
        raise CatalogError(
            f"产品清单结构非法：{scope}｜使用声明 {name} → degrade 非法（{degrade}；取值 {'/'.join(DEGRADE_MODES)}）"
        )
    return CapabilityUsage(name=name, degrade=degrade, reason=str(data.get("reason") or ""))


def _error_code_records(
    raw: object,
    *,
    product_key: str,
    services: ConcurrentStableList[ModuleRecord],
    path: Path,
) -> ConcurrentStableList[ErrorCodeRecord]:
    """解析 `[[errcodes]]` 段（段位取自本清单服务行；重复声明即拒）。

    Args:
        raw: `errcodes` 数组原值。
        product_key: 清单归属产品。
        services: 本清单服务行（段位来源）。
        path: 清单路径（错误定位用）。

    Returns:
        ConcurrentStableList[ErrorCodeRecord]: 错误码记录（插入序）。

    Raises:
        CatalogError: 有错误码但服务行无段位 / 同清单重复声明 / 字段非法。
    """
    entries = _records(raw, scope="errcodes")
    records: ConcurrentStableList[ErrorCodeRecord] = ConcurrentStableList()
    if not entries:
        return records
    segment = _manifest_segment(services, product_key=product_key)
    if segment is None:
        raise CatalogError(
            f"产品清单 {path}：声明 `[[errcodes]]` 时服务行须声明 `errcode_segment`（错误码段位取自服务行）"
        )
    seen: ConcurrentStableSet[int] = ConcurrentStableSet()
    for entry in entries:
        record = _error_code_record(entry, product_key=product_key, segment=segment, scope="errcodes")
        if record.code in seen:
            raise CatalogError(f"产品清单 {path}：错误码重复声明（{record.code}）")
        seen.add(record.code)
        records.add(record)
    return records


def _skip_contract_check() -> bool:
    """是否显式跳过「访问面 ↔ 对端契约」定位校验。

    Returns:
        bool: 环境变量非空且不在假值集合内为 True。
    """
    raw = os.environ.get(SKIP_CONTRACT_ENV, "").strip().lower()
    return raw not in _FALSY_ENV


def _contract_path(source: Path, product_key: str) -> Path | None:
    """定位对端公开契约文件（清单同仓优先，回退本仓后端工程根）。

    Args:
        source: 清单文件绝对路径（`<仓根>/deploy/registry/<产品>.toml`）。
        product_key: 清单归属产品标识（契约文件名取其 `<product_key>.json`）。

    Returns:
        Path | None: 契约文件路径；两处都不存在返回 None。
    """
    same_repo = source.parent.parent / CONTRACTS_DIR_NAME / f"{product_key}.json"
    if same_repo.is_file():
        return same_repo
    fallback = _MANIFEST_BASE.parent / "deploy" / CONTRACTS_DIR_NAME / f"{product_key}.json"
    return fallback if fallback.is_file() else None


def _contract_spec(
    path: Path,
) -> tuple[ConcurrentStableFrozenSet[str], ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[int]]]:
    """读取契约文件：归一化路径集合 + 端点声明的错误码（`x-error-codes`，operation 级）。

    Args:
        path: 契约文件路径。

    Returns:
        tuple: `(归一化路径集合, {归一化路径: 声明的错误码})`；键缺失的路径不入映射，
        显式空数组（`x-error-codes: []`，确认无产品码可达）入映射且值为空列表。

    Raises:
        CatalogError: 契约不可读 / JSON 非法 / 错误码声明形态非法。
    """
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CatalogError(f"对端契约不可读：{path}（{exc}）") from exc
    except json.JSONDecodeError as exc:
        raise CatalogError(f"对端契约 JSON 非法：{path}（{exc}）") from exc
    root = _as_mapping(payload)
    raw = root.get("paths")
    paths: ConcurrentStableSet[str] = ConcurrentStableSet()
    declared: ConcurrentStableDict[str, ConcurrentStableFrozenList[int]] = ConcurrentStableDict()
    if isinstance(raw, Mapping):
        for key, operations in cast("Mapping[object, object]", raw).items():
            normalized = normalize_capability_path(str(key))
            paths.add(normalized)
            codes = _declared_error_codes(operations, path=normalized)
            if codes is not None:
                declared.set(normalized, codes)
    return ConcurrentStableFrozenSet(paths), ConcurrentStableFrozenDict(declared)


def _declared_error_codes(operations: object, *, path: str) -> ConcurrentStableFrozenList[int] | None:
    """取单个端点各方法声明的 `x-error-codes`（去重，插入序）。

    Args:
        operations: 契约 `paths.<path>` 下的方法映射。
        path: 归一化路径（错误定位用）。

    Returns:
        ConcurrentStableFrozenList[int] | None: 声明的错误码（去重，插入序）；`None` 表示
        **未声明**（operation 级键缺失），空列表表示**显式声明无产品码可达**
        （探针 / 排障自报等端点；区别于「漏声明」）。

    Raises:
        CatalogError: 声明非整数数组（不静默转换）。
    """
    codes: ConcurrentStableList[int] = ConcurrentStableList()
    declared = False
    for method, operation in _as_mapping(operations).items():
        raw = _as_mapping(operation).get(CONTRACT_ERROR_CODES_KEY)
        if raw is None:
            continue
        declared = True
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            raise CatalogError(
                f"对端契约错误码声明非法（{method.upper()} {path}：{CONTRACT_ERROR_CODES_KEY} 须为整数数组）"
            )
        for item in cast("Sequence[object]", raw):
            if isinstance(item, bool) or not isinstance(item, int):
                raise CatalogError(
                    f"对端契约错误码声明非法（{method.upper()} {path}：元素须为整数，现 {type(item).__name__}）"
                )
            if int(item) not in codes:
                codes.add(int(item))
    return ConcurrentStableFrozenList(codes) if declared else None


def _layout_registry_map(
    manifests: ConcurrentStableList[ProductManifest], warnings: ConcurrentStableList[str]
) -> ConcurrentStableDict[str, str]:
    """取域布局登记映射（**由各清单第九类 `[[domains]]` 派生**；同域取先出现的非空承载服务）。

    07B `04_02` 重开：域布局从「独立 `domain_layout.json` 文件」改为「产品自持声明」后，
    本函数**不再读取任何文件**——域信息随清单到达，跨仓装载与 CI 单仓环境同样成立
    （原实现读 `deploy/boundaries/domain_layout.json`，平台侧拿不到产品仓的那份，
    导致产品声明的业务域在平台侧无登记）。

    Args:
        manifests: 已解析的清单（插入序）。
        warnings: 警示收集器（有清单但无任何域声明时记录，不得静默）。

    Returns:
        ConcurrentStableDict[str, str]: `{domain: service_key}`（未声明承载服务时值为空串）。
    """
    merged: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    declared = False
    for manifest in manifests:
        for entry in manifest.domains:
            declared = True
            existing = merged.get(entry.domain_key)
            if existing is not None:
                if existing != entry.service_key:
                    warnings.add(
                        f"[能力] 业务域跨清单承载服务冲突：{entry.domain_key}"
                        f"（已登记 {existing!r}，清单 {manifest.product_key} 声明 {entry.service_key!r}）"
                    )
                continue
            merged.set(entry.domain_key, entry.service_key)
    if not declared:
        warnings.add("[能力] 域布局不可用：清单未声明任何业务域（[[domains]] 为空，业务域只做标识形态校验）")
    return merged


def _consumer_keys(manifests: ConcurrentStableList[ProductManifest]) -> ConcurrentStableSet[str]:
    """取可作默认消费方的标识集合（已登记服务键 + 产品键；前端应用不入此列）。

    Args:
        manifests: 本次装载的清单（插入序）。

    Returns:
        ConcurrentStableSet[str]: 服务键与产品键集合。
    """
    keys: ConcurrentStableSet[str] = ConcurrentStableSet()
    for module in SERVICE_CATALOG:
        if module.service_key:
            keys.add(module.service_key)
        if module.product_key:
            keys.add(module.product_key)
    for product in PRODUCT_CATALOG:
        keys.add(product.product_key)
    for manifest in manifests:
        keys.add(manifest.product_key)
        for product in manifest.products:
            keys.add(product.product_key)
        for service in manifest.services:
            if service.service_key:
                keys.add(service.service_key)
    return keys


def _check_seed_entry(
    record: SeedRecord, *, label: str, warnings: ConcurrentStableList[str]
) -> ConcurrentStableList[str]:
    """校验种子入口可解析（提供方包不可导入时跳过并警示）。

    Args:
        record: 种子记录。
        label: 清单标识（错误定位用）。
        warnings: 警示收集器。

    Returns:
        ConcurrentStableList[str]: 错误明细（空列表表示可解析或已跳过）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    top_level = record.module.split(".")[0]
    try:
        importlib.import_module(top_level)
    except ImportError:
        warnings.add(f"[种子] 跳过入口校验（{top_level} 不可导入）：{record.name} → {record.module}:{record.entry}")
        return errors
    try:
        module = importlib.import_module(record.module)
    except ImportError as exc:
        # 带上原始异常文本：入口不可解析常见于**模块存在但内部导入失败**（真机 02_08 暴露），
        # 只报「不可解析」会让现场无法判断是缺模块还是循环导入，故把异常一并落进错误明细。
        errors.add(f"{label}｜种子 {record.name}：入口不可解析（{record.module}:{record.entry}；{exc}）")
        return errors
    if not callable(getattr(module, record.entry, None)):
        errors.add(f"{label}｜种子 {record.name}：入口不可解析（{record.module}:{record.entry}）")
    return errors


def _check_seed_declaration(record: SeedRecord, *, manifest: ProductManifest, label: str) -> ConcurrentStableList[str]:
    """校验种子声明的自持要素（07B `02_03` / `02_07`）：判据委托单一实现。

    Args:
        record: 种子记录。
        manifest: 该种子所属清单（取 `product_key` 判定前缀）。
        label: 清单标识（错误定位用）。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    return validate_seed_record(record, label=label, product_key=manifest.product_key)


def _validate_collaboration_names(
    manifests: ConcurrentStableList[ProductManifest], sources: ConcurrentStableList[Path]
) -> ConcurrentStableList[str]:
    """校验能力名全局唯一（同值合并放行、异值即拒）。

    Args:
        manifests: 本次装载的清单（插入序）。
        sources: 与 `manifests` 对应的清单路径。

    Returns:
        ConcurrentStableList[str]: 重名明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    seen: ConcurrentStableDict[str, tuple[CollaborationRecord, Path]] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        for record in manifest.collaborations:
            existing = seen.get(record.name)
            if existing is None:
                seen.set(record.name, (record, source))
                continue
            other, other_source = existing
            if other != record:
                errors.add(f"产品清单能力重名：{record.name}（清单 {other_source} 与 {source}）")
    return errors


def _validate_domain_declarations(
    manifests: ConcurrentStableList[ProductManifest], sources: ConcurrentStableList[Path]
) -> ConcurrentStableList[str]:
    """校验第九类业务域声明（形态 / 承载服务 / 跨清单撞键）。

    07B `04_02` 重开新增。校验项：
    1. `domain_key` 形态 —— 由 `_domain_record` 解析期拒；
    2. 同一清单内 `domain_key` 唯一；
    3. `service_key` 须出现在**本清单** `[[services]]` 的 `service_key` 集合（防笔误）；
    4. 跨清单 `domain_key` 不得撞键（同键不同承载服务即拒；同键同服务放行）。

    Args:
        manifests: 已解析清单（插入序）。
        sources: 与 `manifests` 逐一对应的清单路径。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    owners: ConcurrentStableDict[str, tuple[str, str]] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        label = str(source)
        declared_services = ConcurrentStableSet(
            service.service_key for service in manifest.services if service.service_key
        )
        seen: ConcurrentStableSet[str] = ConcurrentStableSet()
        for entry in manifest.domains:
            prefix = f"{label}｜域 {entry.domain_key}"
            if entry.domain_key in seen:
                errors.add(f"{prefix}：同一清单内业务域重复声明")
                continue
            seen.add(entry.domain_key)
            if declared_services and entry.service_key not in declared_services:
                errors.add(
                    f"{prefix}：承载服务未在本清单 [[services]] 声明（{entry.service_key}；"
                    f"已声明 {sorted(declared_services)}）"
                )
            owner = owners.get(entry.domain_key)
            if owner is None:
                owners.set(entry.domain_key, (entry.service_key, manifest.product_key))
                continue
            other_service, other_product = owner
            if other_service != entry.service_key:
                errors.add(
                    f"{prefix}：业务域跨产品撞键（{entry.domain_key} 已被产品 {other_product} "
                    f"声明为承载服务 {other_service!r}，本清单声明 {entry.service_key!r}）"
                )
    return errors


def _validate_product_forms(
    manifests: ConcurrentStableList[ProductManifest], sources: ConcurrentStableList[Path]
) -> ConcurrentStableList[str]:
    """校验第十一类产品表单声明（跨清单业务码撞键）。

    形态 / 必填 / 字段类型 / 字段键唯一已在 `_product_form_record()` 解析期拒；此处只判
    **需要多清单视野**的一条：同一业务码不得被两个产品声明（同产品重复由同清单内唯一性兜底）。

    Args:
        manifests: 已解析清单（插入序）。
        sources: 与 `manifests` 逐一对应的清单路径。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    owners: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        label = str(source)
        for record in manifest.product_forms:
            owner = owners.get(record.code)
            if owner is None:
                owners.set(record.code, manifest.product_key)
                continue
            if owner != manifest.product_key:
                errors.add(
                    f"{label}｜表单 {record.code}：业务码跨产品撞键（已被产品 {owner} 声明，"
                    f"本清单归属 {manifest.product_key}）"
                )
    return errors


def _validate_jobs(
    manifests: ConcurrentStableList[ProductManifest], sources: ConcurrentStableList[Path]
) -> ConcurrentStableList[str]:
    """校验作业类型声明（01_03）：同清单唯一 / 跨清单撞键 / 服务与域登记。

    Args:
        manifests: 已解析清单（插入序）。
        sources: 与 `manifests` 逐一对应的清单路径。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    owners: ConcurrentStableDict[str, tuple[str, str]] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        label = str(source)
        declared_services = ConcurrentStableSet(
            service.service_key for service in manifest.services if service.service_key
        )
        declared_domains = ConcurrentStableSet(entry.domain_key for entry in manifest.domains)
        seen: ConcurrentStableSet[str] = ConcurrentStableSet()
        for entry in manifest.jobs:
            prefix = f"{label}｜作业 {entry.job_type}"
            if entry.job_type in seen:
                errors.add(f"{prefix}：同一清单内作业类型重复声明")
                continue
            seen.add(entry.job_type)
            if declared_services and entry.service not in declared_services:
                errors.add(
                    f"{prefix}：提供方服务未在本清单 [[services]] 声明（{entry.service}；"
                    f"已声明 {sorted(declared_services)}）"
                )
            if declared_domains and entry.domain not in declared_domains:
                errors.add(f"{prefix}：提供方业务域未在本清单 [[domains]] 声明（{entry.domain}）")
            owner = owners.get(entry.job_type)
            if owner is None:
                owners.set(entry.job_type, (entry.service, manifest.product_key))
                continue
            other_service, other_product = owner
            if other_service != entry.service:
                errors.add(
                    f"{prefix}：作业类型跨产品撞键（已被产品 {other_product} 声明为服务 {other_service!r}，"
                    f"本清单声明 {entry.service!r}）"
                )
    return errors


def _validate_manifest_entries(
    manifest: ProductManifest,
    source: Path,
    *,
    domain_keys: ConcurrentStableSet[str],
    consumer_keys: ConcurrentStableSet[str],
    branch_domains: ConcurrentStableDict[str, str],
    warnings: ConcurrentStableList[str],
) -> ConcurrentStableList[str]:
    """校验单份清单的能力 / 种子 / 错误码段（域 / 契约 / 版本 / 分支 / 消费方 / 入口 / 码段）。

    Args:
        manifest: 清单。
        source: 清单文件绝对路径。
        domain_keys: 域基准（空集表示不可用，只做形态校验）。
        consumer_keys: 可作默认消费方的标识集合。
        branch_domains: 全局 `branch_id` → 业务域（跨清单一致性）。
        warnings: 警示收集器。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    label = str(source)
    route_domains = ConcurrentStableSet(route.domain for route in manifest.product_routes)
    service_versions = ConcurrentStableList(service.contract_version for service in manifest.services)
    service_majors: ConcurrentStableSet[int] = ConcurrentStableSet(
        major for version in service_versions if (major := contract_major(version)) is not None
    )
    contract_paths: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet()
    contract_error_codes: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[int]] = (
        ConcurrentStableFrozenDict()
    )
    contract_ready = False
    if manifest.collaborations or manifest.error_codes:
        contract_path = _contract_path(source, manifest.product_key)
        if contract_path is None:
            if _skip_contract_check():
                warnings.add(f"[清单] 跳过契约定位（契约缺失且已显式跳过）：{label} → {manifest.product_key}.json")
            else:
                errors.add(
                    f"{label}｜清单：对端契约文件缺失"
                    f"（deploy/contracts/{manifest.product_key}.json；如属极简环境请设 {SKIP_CONTRACT_ENV}）"
                )
        else:
            try:
                contract_paths, contract_error_codes = _contract_spec(contract_path)
                contract_ready = True
            except CatalogError as exc:
                errors.add(str(exc))
    for record in manifest.collaborations:
        prefix = f"{label}｜能力 {record.name}"
        if domain_keys and record.domain not in domain_keys:
            # 域布局不可用（空集）时只做形态校验；可用则域必须已声明（09 第九类）。
            # 承载服务恒非空（清单解析期 `service_key` 必填非空），故无需再判「域有但服务空」。
            errors.add(f"{prefix}：提供方业务域未登记（{record.domain}）")
        if record.branch_id is not None:
            owner_domain = branch_domains.get(record.branch_id)
            if owner_domain is None:
                branch_domains.set(record.branch_id, record.domain)
            elif owner_domain != record.domain:
                errors.add(f"{prefix}：分支标识跨业务域混用（{record.branch_id} 已被 {owner_domain} 使用）")
        if contract_ready and record.kind != CollaborationKind.CODES and record.normalized_path() not in contract_paths:
            errors.add(f"{prefix}：访问面不在对端契约（{record.path}）")
        capability_major = contract_major(record.contract_version)
        if service_majors and (capability_major is None or capability_major not in service_majors):
            errors.add(
                f"{prefix}：契约版本不兼容（能力 {record.contract_version} / 服务 {', '.join(service_versions)}）"
            )
        if record.kind != CollaborationKind.CODES and record.frontend_prefix is None and len(route_domains) != 1:
            errors.add(
                f"{prefix}：前端命名空间不可推导"
                f"（清单 product_routes 域段须唯一，现 {len(route_domains)} 个；或显式声明 frontend_prefix）"
            )
        for consumer in record.default_consumers:
            if consumer not in consumer_keys:
                # 07B `03_01` 决策（§9 偏差 4）：消费方是否已登记**不在装载期判错**——
                # 本地看不到别的产品是常态（平台 + 任一其他产品、单仓 CI 都属此类），
                # 判错会误伤部署；权威校验归注册通道（对着平台权威视图判）与 `04_02` 跨仓对账。
                warnings.add(f"{prefix}：默认消费方未随本次装载登记（{consumer}；由注册通道 / 跨仓对账兜底）")
    for record in manifest.seeds:
        errors.update(_check_seed_entry(record, label=label, warnings=warnings))
        errors.update(_check_seed_declaration(record, manifest=manifest, label=label))
    if manifest.error_codes:
        errors.update(
            _check_contract_error_codes(
                manifest,
                label=label,
                contract_codes=contract_error_codes,
                contract_ready=contract_ready,
                contract_paths=contract_paths,
                warnings=warnings,
            )
        )
    if manifest.resource_types:
        errors.update(_check_resource_types(manifest, label=label))
    return errors


def _check_resource_types(manifest: ProductManifest, *, label: str) -> ConcurrentStableList[str]:
    """作用域资源类型（第十类记录，07D `01_01`）的装载期形态与归属校验。

    离线口径只认**本清单**服务行（本地看不到别的产品）；「模块键已登记且启用」的完整判定
    （含注册表已登记行）归注册通道的 `validate_scope_resource_types()`。

    Args:
        manifest: 清单。
        label: 错误信息前缀。

    Returns:
        ConcurrentStableList[str]: 错误明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    module_keys: ConcurrentStableSet[str] = ConcurrentStableSet(service.module_key for service in manifest.services)
    enabled_keys: ConcurrentStableSet[str] = ConcurrentStableSet(
        service.module_key for service in manifest.services if service.status == ModuleStatus.ENABLED
    )
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for resource_type in manifest.resource_types:
        prefix = f"{label}｜资源类型 {resource_type.resource_type_key}"
        if resource_type.resource_type_key in seen:
            errors.add(f"{prefix}：同一份清单内类型标识重复")
            continue
        seen.add(resource_type.resource_type_key)
        issues = scope_resource_type_issues(resource_type, module_keys=module_keys)
        errors.update(f"{label}｜{issue}" for issue in issues)
        if resource_type.module_key in module_keys and resource_type.module_key not in enabled_keys:
            errors.add(f"{prefix}：所属模块键未启用（{resource_type.module_key}；清单服务行须 enabled）")
    return errors


def _check_contract_error_codes(
    manifest: ProductManifest,
    *,
    label: str,
    contract_codes: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[int]],
    contract_ready: bool,
    contract_paths: ConcurrentStableFrozenSet[str],
    warnings: ConcurrentStableList[str],
) -> ConcurrentStableList[str]:
    """契约反向对账（两档）：已声明强校验，未声明端点只统计（软提示）。

    Args:
        manifest: 清单（含已登记错误码）。
        label: 清单标识（错误定位用）。
        contract_codes: 契约中声明的 `路径 → 错误码`。
        contract_ready: 契约是否可用（缺失 / 跳过时为 False，此时不重复报错）。
        contract_paths: 契约归一化路径集合。
        warnings: 警示收集器。

    Returns:
        ConcurrentStableList[str]: 错误明细（已声明但未登记）。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    if not contract_ready:
        return errors
    registered = {record.code for record in manifest.error_codes}
    for path, codes in contract_codes.items():
        for code in codes:
            if code not in registered:
                errors.add(f"{label}｜错误码：契约声明的码未登记（{path} → {code}）")
    undeclared = sorted(path for path in contract_paths if path not in contract_codes)
    if undeclared:
        sample = "、".join(undeclared[:3])
        warnings.add(f"[错误码] {label}：{len(undeclared)} 个端点未声明 {CONTRACT_ERROR_CODES_KEY}（例：{sample}）")
    return errors


def _validate_error_codes(
    manifests: ConcurrentStableList[ProductManifest], sources: ConcurrentStableList[Path]
) -> ConcurrentStableList[str]:
    """跨清单校验错误码：与平台码撞码 / 跨产品撞码 / 段位跨产品复用。

    Args:
        manifests: 本次装载的清单（插入序）。
        sources: 与 `manifests` 对应的清单路径。

    Returns:
        ConcurrentStableList[str]: 冲突明细。
    """
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    platform_codes: ConcurrentStableSet[int] = ConcurrentStableSet(int(member) for member in ErrorCode)
    segments: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for module in SERVICE_CATALOG:
        if module.errcode_segment:
            segments.setdefault(module.errcode_segment, module.product_key or module.service_key or "platform")
    seen: ConcurrentStableDict[int, tuple[ErrorCodeRecord, Path]] = ConcurrentStableDict()
    mapping_owners: ConcurrentStableDict[int, tuple[int, str]] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        for record in manifest.error_codes:
            for mapped_source in record.maps_from:
                owner = mapping_owners.get(mapped_source)
                if owner is None:
                    mapping_owners.set(mapped_source, (record.code, record.product_key))
                elif owner[0] != record.code:
                    errors.add(
                        f"错误码映射同源撞码：{mapped_source} 被 {owner[1]}/{owner[0]} 与 "
                        f"{record.product_key}/{record.code} 同时承接（同源只允许一个目标码）"
                    )
            if record.code in platform_codes:
                errors.add(f"{source}｜错误码 {record.code}：与平台错误码撞码")
            existing = seen.get(record.code)
            if existing is None:
                seen.set(record.code, (record, source))
            else:
                other, other_source = existing
                if other != record:
                    errors.add(
                        f"产品清单错误码撞码：{record.code}"
                        f"（{other.product_key}@{other_source} 与 {record.product_key}@{source}）"
                    )
            owner = segments.get(record.segment)
            if owner is None:
                segments.set(record.segment, record.product_key)
            elif owner != record.product_key:
                errors.add(f"{source}｜错误码 {record.code}：段位跨产品复用（段 {record.segment} 已被 {owner} 使用）")
    return errors


def inspect_product_manifests(paths: Iterable[str | Path]) -> ManifestInspection:
    """按路径解析并**校验**产品清单（不注册、不抛错；装配期与离线门禁共用）。

    Args:
        paths: 清单文件路径序列（相对路径按后端工程根解析；不存在的路径跳过）。

    Returns:
        ManifestInspection: 解析结果 + 错误 + 警示。
    """
    manifests: ConcurrentStableList[ProductManifest] = ConcurrentStableList()
    sources: ConcurrentStableList[Path] = ConcurrentStableList()
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    warnings: ConcurrentStableList[str] = ConcurrentStableList()
    for raw_path in paths:
        path = _resolve_manifest_path(raw_path)
        if not path.is_file():
            continue
        try:
            manifests.add(load_product_manifest(path))
        except CatalogError as exc:
            errors.add(str(exc))
            continue
        sources.add(path)
    if errors:
        return ManifestInspection(
            manifests=ConcurrentStableFrozenList(manifests),
            sources=ConcurrentStableFrozenList(sources),
            errors=ConcurrentStableFrozenList(errors),
            warnings=ConcurrentStableFrozenList(warnings),
        )
    errors.update(_validate_collaboration_names(manifests, sources))
    errors.update(_validate_error_codes(manifests, sources))
    errors.update(_validate_domain_declarations(manifests, sources))
    errors.update(_validate_jobs(manifests, sources))
    errors.update(_validate_product_forms(manifests, sources))
    has_collaborations = any(manifest.collaborations for manifest in manifests)
    layout: ConcurrentStableDict[str, str] = (
        _layout_registry_map(manifests, warnings) if has_collaborations else ConcurrentStableDict()
    )
    domain_keys: ConcurrentStableSet[str] = ConcurrentStableSet(layout.keys())
    domain_services: ConcurrentStableDict[str, str] = ConcurrentStableDict(
        (domain, service) for domain, service in layout.items() if service
    )
    consumer_keys = _consumer_keys(manifests)
    branch_domains: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for manifest, source in zip(manifests, sources, strict=True):
        errors.update(
            _validate_manifest_entries(
                manifest,
                source,
                domain_keys=domain_keys,
                consumer_keys=consumer_keys,
                branch_domains=branch_domains,
                warnings=warnings,
            )
        )
    return ManifestInspection(
        manifests=ConcurrentStableFrozenList(manifests),
        sources=ConcurrentStableFrozenList(sources),
        errors=ConcurrentStableFrozenList(errors),
        warnings=ConcurrentStableFrozenList(warnings),
        domain_services=ConcurrentStableFrozenDict(domain_services),
    )


def register_manifest(manifest: ProductManifest) -> None:
    """把清单记录注册进基座运行期视图（各类声明；幂等、同键异值即拒）。

    Args:
        manifest: 产品登记清单。
    """
    register_product_records(manifest.products)
    register_service_records(manifest.services)
    register_product_routes(manifest.product_routes)
    register_data_source_records(manifest.data_sources)
    register_collaboration_records(manifest.collaborations)
    register_seed_records(manifest.seeds)
    register_error_code_records(manifest.error_codes)
    register_product_form_records(manifest.product_forms)
    register_domain_services(
        ConcurrentStableFrozenDict({entry.domain_key: entry.service_key for entry in manifest.domains})
    )


LOCAL_REGISTRY_DIR = "deploy/registry"
"""本仓自持声明目录（相对工程根的父级：仓根）。"""


def local_manifest_paths() -> ConcurrentStableList[Path]:
    """本仓自持声明路径（`deploy/registry/*.toml`，按文件名排序）。

    平台自注册（`02_06`）与单仓自检共用同一发现规则：只读**本仓**清单，不读别的产品仓。

    Returns:
        ConcurrentStableList[Path]: 清单路径（目录不存在为空）。
    """
    return _local_manifest_paths()


def _local_manifest_paths() -> ConcurrentStableList[Path]:
    """发现**本仓**自持声明（`<仓根>/deploy/registry/*.toml`，按文件名排序）。

    07B `02_03`：平台种子与产品种子同一形态——平台声明 `deploy/registry/platform.toml`
    与产品声明走同一扫描规则，无需逐个配置。目录不存在时返回空（极简环境 / CI 单包）。

    Returns:
        ConcurrentStableList[Path]: 本仓声明路径（排序稳定）。
    """
    directory = _MANIFEST_BASE.parent / LOCAL_REGISTRY_DIR
    if not directory.is_dir():
        return ConcurrentStableList()
    return ConcurrentStableList(sorted(directory.glob("*.toml")))


def _with_local_manifests(paths: Iterable[str | Path]) -> ConcurrentStableList[str | Path]:
    """把本仓声明**排在配置路径之前**（平台在前、外部产品在后）。

    Args:
        paths: 配置注入的清单路径序列。

    Returns:
        ConcurrentStableList[str | Path]: 合并后的路径序列（本仓在前）。
    """
    merged: ConcurrentStableList[str | Path] = ConcurrentStableList(_local_manifest_paths())
    merged.update(paths)
    return merged


def _resolve_manifest_path(raw: str | Path) -> Path:
    """把清单路径规整为绝对路径（相对路径按**后端工程根**解析）。

    Args:
        raw: 配置里的清单路径（绝对或相对）。

    Returns:
        Path: 绝对路径（不校验存在性）。
    """
    path = Path(raw)
    return path if path.is_absolute() else _MANIFEST_BASE / path


def load_product_manifests(paths: Iterable[str | Path]) -> ConcurrentStableList[ProductManifest]:
    """按配置路径批量装载、校验并注册产品清单（缺省空清单；不存在的路径跳过）。

    **装载即校验**：六类校验任一不满足即抛 `CatalogError` 拒启（聚合全部错误一次报出）；
    跳过项与降级提示以 `WARNING` 日志输出，不静默。

    Args:
        paths: 清单文件路径序列（相对路径按**后端工程根** `backend/` 解析，不随工作目录变化）。

    Returns:
        ConcurrentStableList[ProductManifest]: 已装载清单（插入序）。

    Raises:
        CatalogError: 清单非法或校验不通过（拒启）。
    """
    inspection = inspect_product_manifests(_with_local_manifests(paths))
    logger = get_logger("bms")
    for warning in inspection.warnings:
        logger.warning("product_manifest_warning", detail=warning)
    if inspection.errors:
        raise CatalogError("产品清单装载失败：" + "；".join(inspection.errors))
    for manifest in inspection.manifests:
        register_manifest(manifest)
    # 业务域 → 承载服务键（能力寻址第二段过渡实现的取数来源；派生视图，不是第二份声明）
    register_domain_services(inspection.domain_services)
    return ConcurrentStableList(inspection.manifests)
