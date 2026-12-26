"""core 层配置基座：真实读取 config.toml + 环境分层 + `BMS_` 覆盖 + 启动校验。

- 加载优先级（高 → 低）：生效环境回写 `app.env` → 显式入参 → 进程环境变量（`BMS_` 前缀，
  嵌套键双层下划线）→ `backend/.env` → `config.{env}.toml`（环境覆盖）→ `config.toml`（基线）。
- 生效环境由 `BMS_ENV`（进程环境 / `backend/.env`）指定，未设置时取 `[app].env`，再缺省 `dev`；
  非法值、缺必填键、类型 / 取值非法、未知或拼错键一律启动即报错并指出键名（不打印键值）。
- 密钥类配置只走环境变量，不入 `config.toml` / `.env.example` / 日志。
- 所有模型继承 `BaseSchema`（纳入基类体系，稳定序列化）。
"""

import os
import re
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from dotenv import dotenv_values
from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings as PydanticBaseSettings,
)
from pydantic_settings import (
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)
from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.core.id_bits import MAX_WORKER_ID
from bms_core.core.keyspace import DEFAULT_KEY_PREFIX
from bms_core.core.objects.roots import BaseFrameworkObject
from bms_core.core.paths import resolve_backend_root
from bms_core.core.service_endpoints import normalize_service_endpoints, normalize_service_instances
from bms_core.permission.profile import DEFAULT_PROFILE, ensure_profile_supported, normalize_profile
from bms_core.schemas.base import (
    CONTRACT_COLLECTION,
    CONTRACT_STABLE_DICT,
    CONTRACT_STABLE_LIST,
    BaseSchema,
)

_PACKAGE_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]*$")
"""服务包名前缀格式（`[app].package_prefix`）：小写字母起、仅小写字母 / 数字 / 下划线。"""

_ENVIRONMENTS = ("dev", "test", "prod")
_ENV_SELECTOR = "BMS_ENV"
_BASE_CONFIG = "config.toml"
_ENV_FILE = ".env"
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _find_config_dir() -> Path:
    """定位配置目录（后端工程根）：经统一入口解析（环境变量优先，其次向上搜 `config.toml`）。

    工作区形态下配置随 `backend/` 工程根（非包内）；依赖外置形态下包体在依赖仓、工程根仍在
    仓库内，故统一走 `bms_core.core.paths.resolve_backend_root`——搜索不穿透符号链接，外置态
    仍能命中仓库内工程根。

    Returns:
        Path: 含 `config.toml` 的工程根目录。

    Raises:
        ConfigError: 环境变量取值无效，或向上未找到含 `config.toml` 的目录（工程布局异常）。
    """
    return resolve_backend_root(_BASE_CONFIG, anchor=Path(__file__))


_CONFIG_DIR = _find_config_dir()  # backend/


class BaseSettings(BaseSchema):
    """配置分区公共基：拒绝未知键、允许字段名填充（继承 BaseSchema 公共配置）。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class AppSettings(BaseSettings):
    """应用元信息。"""

    name: str
    env: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    worker_id: int = Field(default=0, ge=0, le=MAX_WORKER_ID)
    service: str = ""
    """服务标识（微服务名；空则取服务包声明，启动期 `attach_service` 回写解析结果）。

    用于选取按服务的连接池覆盖与租户库 `url_template` 的 `{service}` 占位（见 `core/service.py`）。
    """

    unit: str = ""
    """部署单元标识（07C `03_02`；空则回落 `service`——既有部署库名不变）。

    部署单元是业务域的**组合**（架构 39 §2）：一个单元承载一个或多个业务域、对应一套库。库名与库键的
    单元段取本值；缺省形态下单元标识即服务标识，故存量部署零改动。单元所含域由域布局声明
    （`deploy/boundaries/domain_layout.json`）按承载服务反推，不在此配置。
    """

    docs_enabled: bool = True
    """文档端点开关（Swagger `/docs` / ReDoc `/redoc` / OpenAPI `/openapi.json`）。

    基线开（dev / test 便于联调），`config.prod.toml` 置 `false` 关闭（契约唯一来源为 CI 快照
    `deploy/contracts/`）；`app.openapi()` 方法不受影响，CI 契约生成仍可用。
    """

    validate_catalog_on_startup: bool = True
    """启动期是否执行接库服务目录校验（`_validate_service_catalog`）。

    缺省开（生产必须）：目录为空 / 快照不可达都拒启。单进程测试没有平台对端，由测试基座置
    `false`——这是「无对端」的环境配置，不是容错降级；校验本身仍由基座目录用例显式开启覆盖。
    """

    skip_db_init: bool = False
    """启动期是否跳过「接库初始化」（建表 / 表归属播种与对账 / 库数量上报）。

    缺省关（生产必须执行）：库结构由数据初始化建好，服务启动只做校验与引导；开发态
    `auto_create` 打开时顺带补建缺失表。单进程测试的共享库已由准备集建好结构、播好归属登记，
    每个用例再重做一遍只是把跨进程写门排队时间翻倍（测试体系 实测 1.4 秒/用例），由测试基座
    置 `true` 跳过——这是「初始化只做一次」的环境配置，不是容错降级；上述步骤本身仍由专项用例
    直接调用覆盖。
    """

    allow_runtime_ddl: bool = False
    """运行期是否允许改表结构（表单定制自建字段的 `ALTER TABLE ... ADD COLUMN`）。

    缺省关（**测试与生产都必须关**）：库结构只有「数据初始化」一次机会——建表 / 加列统一由
    `ops.init_schema` / `ops.migrate_tenants` 与 `ops.build_ext_columns` 等初始化通道完成；
    请求路径只写元数据（`ddl_status=pending`）并等初始化补建列。只有**开发态**置 `true`
    （`config.dev.toml`），让开发者改完表单结构即时看到列。测试基座显式置 `false`：测试里需要
    真跑建列的用例一律在**独占临时库**（`own_db`）上单点打开，绝不改共享库结构。
    """

    package_prefix: str = "bms"
    """服务包名前缀（env `BMS_APP__PACKAGE_PREFIX`）——链的服务模型模块按
    `{package_prefix}_{service}.models` 解析（见 `db/migration.py::service_model_modules`）。

    默认 `bms`（平台既有口径，现有部署零影响）；**产品部署配自有前缀**（如某产品配其产品键，服务包
    `{产品键}_{域}`），使模型解析、迁移与开发库自动建表按产品包名取模型（12_04）。
    """

    @field_validator("package_prefix")
    @classmethod
    def _validate_package_prefix(cls, value: str) -> str:
        """校验包名前缀（小写字母起、仅小写字母 / 数字 / 下划线）。

        Args:
            value: 配置值。

        Returns:
            str: 校验后的值。

        Raises:
            ValueError: 取值非法。
        """
        if not _PACKAGE_PREFIX_RE.match(value):
            raise ValueError(f"app.package_prefix 取值非法：{value}（须为小写字母起、仅小写字母 / 数字 / 下划线）")
        return value


class ServerSettings(BaseSettings):
    """HTTP 服务。"""

    host: str
    port: int
    workers: int = 1
    workers_by_service: Annotated[ConcurrentStableDict[str, int], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """按服务的 worker 数覆盖：`{服务标识 → worker 数}`；缺省回落 `workers`（连接预算按服务核算用）。"""

    certfile: str = ""
    """TLS 证书路径（`[server].certfile`；空 = 不启用 TLS，与 `keyfile` 同给或同空）。"""

    keyfile: str = ""
    """TLS 私钥路径（`[server].keyfile`；空 = 不启用 TLS，与 `certfile` 同给或同空）。"""

    graceful_timeout_seconds: int = Field(default=30, ge=1, le=600)
    """优雅停机等待在途的上限（秒；关闭监听后超过该时长即强制收尾）。"""

    h2_max_concurrent_streams: int = Field(default=100, ge=1, le=10_000)
    """单连接并发流上限（hypercorn `h2_max_concurrent_streams`，经 SETTINGS 下发给客户端）。"""

    h2_max_header_list_size: int = Field(default=65_536, ge=1_024, le=1_048_576)
    """单连接头部列表上限（字节；hypercorn `h2_max_header_list_size`）。"""

    keep_alive_timeout_seconds: int = Field(default=5, ge=1, le=600)
    """空闲连接回收阈值的秒数（无活跃流时；hypercorn `keep_alive_timeout`，到点直接关连接）。"""

    keep_alive_max_requests: int = Field(default=1_000, ge=1, le=1_000_000)
    """单连接请求数退休阈值（hypercorn `keep_alive_max_requests`，到量后连接退休并触发 GOAWAY）。"""

    @model_validator(mode="after")
    def _validate_tls_pair(self) -> ServerSettings:
        """校验 TLS 证书与私钥同给或同空。

        Returns:
            ServerSettings: 自身。

        Raises:
            ConfigError: 只给了证书或只给了私钥（半配置无法建立 TLS）。
        """
        if bool(self.certfile.strip()) != bool(self.keyfile.strip()):
            raise ConfigError("[server].certfile 与 [server].keyfile 必须同时配置或同时留空")
        return self

    def workers_for(self, service: str) -> int:
        """取该服务生效的 worker 数（服务覆盖优先，缺省回落全局 `workers`）。

        Args:
            service: 服务标识（`[app].service`）。

        Returns:
            int: 生效 worker 数。
        """
        return self.workers_by_service.get(service, self.workers)


class LogSettings(BaseSettings):
    """日志（真实渲染见 03-2）。"""

    level: str
    format: Literal["console", "json"] = "json"
    slow_request_ms: int = 1000
    slow_sql_enabled: bool = True
    """慢 SQL 观测开关（false = 不安装慢 SQL 监听，无慢 SQL 日志与指标）。"""
    slow_sql_ms: int = Field(default=1000, ge=1)
    """慢 SQL 阈值（毫秒；`duration_ms >= 阈值` 输出 WARNING `slow_sql` 并计指标）。"""
    redact_keys: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_LIST)
    """追加的敏感日志键名（内置名单恒生效，配置**只可追加不可移除**）。"""
    redact_suffixes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """追加的敏感日志键名后缀（同上，只可追加）。"""

    @field_validator("level")
    @classmethod
    def _normalize_level(cls, value: str) -> str:
        """日志级别归一化为大写并校验取值。

        Args:
            value: 原始级别字符串。

        Returns:
            str: 归一化级别。

        Raises:
            ValueError: 取值不在允许集合内。
        """
        upper = value.strip().upper()
        if upper not in _LOG_LEVELS:
            raise ValueError(f"log.level 取值非法：{value}（允许 {'/'.join(_LOG_LEVELS)}）")
        return upper


class HealthSettings(BaseSettings):
    """健康检查（就绪探针超时，毫秒；见 03-3）。"""

    check_timeout_ms: int = Field(default=2000, ge=1)
    total_timeout_ms: int = Field(default=5000, ge=1)


class PaginationSettings(BaseSettings):
    """分页契约限制（页码限深；游标分页不受限）。"""

    max_page: int = Field(default=100, ge=1)
    """页码分页最大深度（`BasePageQuery.page` 上限；超限按参数非法 10001）。"""


class PrintRenderSettings(BaseSettings):
    """打印渲染参数（段 `[print]`；04_02）。

    只承载渲染器自身参数；模板定义来源与编排参数分别经 `[print_template]` / `[print_exporter]` 与
    系统参数 `export.pdf.*` 表达。
    """

    font_path: str = ""
    """TTF 中文字体路径；空表示用 reportlab 内置 CID 字体（`STSong-Light`，零字体文件）。"""

    font_size: float = Field(default=10.0, gt=0)
    """正文字号（磅）。"""

    margin_mm: float = Field(default=15.0, gt=0)
    """页边距（毫米）。"""

    footer_enabled: bool = True
    """是否渲染页脚（打印人 / 打印时间 / 页码）。"""


class DictSettings(BaseSettings):
    """字典取数缓存与三防参数（段 `[dict]`；02_01）。"""

    type_ttl_seconds: int = Field(default=300, ge=1)
    """类型缓存 TTL（秒；有数据的条目集，写入 Redis 时叠加通用抖动）。"""

    empty_ttl_seconds: int = Field(default=30, ge=1)
    """空结果缓存 TTL（秒；防穿透，远短于 `type_ttl_seconds`）。"""

    lock_ttl_seconds: int = Field(default=5, ge=1)
    """回源互斥锁 TTL（秒；防击穿）。"""

    lock_wait_seconds: float = Field(default=0.05, ge=0.0)
    """未获锁时短暂等待后重读缓存的时长（秒）。"""

    l1_max_items: int = Field(default=1024, ge=1)
    """进程内 L1 条目上限（LRU；整类型与 id 子集共享）。"""

    probe_limit: int = Field(default=2001, ge=1)
    """探针条数上限（前端以 `limit=2001` 判别超大字典；阈值 2000）。"""

    invalidate_on_write: bool = True
    """所有者域写后是否自动失效（关掉即失效器退化为 no-op，压测 / 排障用）。"""


class ConfigCacheSettings(BaseSettings):
    """系统参数读缓存参数（段 `[config]`；02_02）。

    与字典段（`[dict]`）分治：参数按**参数键**失效（`DEL` + 版本键 `INCR`），字典按 `dict:version` 失效。
    """

    value_ttl_seconds: int = Field(default=300, ge=1)
    """命中值缓存 TTL（秒；写入共享层时叠加通用抖动）。"""

    missing_ttl_seconds: int = Field(default=30, ge=1)
    """缺失键负缓存 TTL（秒；防穿透，远短于 `value_ttl_seconds`）。"""

    version_check: bool = True
    """读取时是否比对 `bms:{tenant}:config:version`（false = 退回旧行为，仅排障用）。"""

    l1_max_items: int = Field(default=1024, ge=1)
    """进程内 L1 条目上限（LRU）。"""


class CacheGuardSettings(BaseSettings):
    """读穿三防公共辅助参数（段 `[cache_guard]`；01_01）。

    统一供 `CacheReadThrough` 使用：空值负缓存（防穿透）、回源互斥锁（防击穿）、TTL 抖动（防雪崩）；
    总开关关闭即整体旁路（直接回源、不读写缓存）。缺省值与 `[dict]` 既有三防默认对齐，既有缓存域
    配置字段保持各自不变。
    """

    enabled: bool = True
    """读穿三防总开关（false = 整体旁路：直接回源，不读不写缓存、不取锁）。"""

    empty_cache_enabled: bool = True
    """空值（负缓存）开关（false = 确认不存在时不写空值标记）。"""

    lock_enabled: bool = True
    """回源互斥锁开关（false = 不取锁直接回源）。"""

    jitter_enabled: bool = True
    """TTL 抖动开关（false = 使用精确基础 TTL）。"""

    empty_ttl_seconds: int = Field(default=30, ge=1)
    """空值负缓存 TTL（秒；防穿透，远短于正值缓存 TTL）。"""

    lock_ttl_seconds: int = Field(default=5, ge=1)
    """回源互斥锁 TTL（秒；防击穿）。"""

    lock_wait_seconds: float = Field(default=0.05, ge=0)
    """未获锁时等待后二次重读缓存的时长（秒）。"""

    jitter_ratio: float = Field(default=0.1, ge=0, le=1)
    """TTL 抖动比例（0~1；叠加范围 0 ~ int(基础 TTL × 比例)）。"""


def _ensure_iana_timezone(value: str, *, field: str) -> None:
    """校验时区标识是合法 IANA 时区（`ZoneInfo` 试构造，不走 `available_timezones()`）。

    为什么不用 `available_timezones()`：它经 `importlib.resources` 读 tzdata 包数据，
    importlib 被测试替身替换时会抛出与配置无关的异常；`ZoneInfo` 走 `tzpath` 文件查找，不受影响且更快。

    Args:
        value: 时区标识。
        field: 配置项名（报错定位用）。

    Raises:
        ValueError: 非法时区。
    """
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"{field} 不是合法的 IANA 时区：{value}") from exc


class I18nSettings(BaseSettings):
    """国际化缓存参数（段 `[i18n]`；05_01）。

    语言清单与语言包共用**租户级版本键**（`bms:{tenant}:i18n:version`）；写路径先 `DEL` 再 `INCR`，
    读路径按版本比对（版本不一致即回源），`version_check=false` 时退回纯 TTL（仅排障用）。
    """

    messages_ttl_seconds: int = Field(default=300, ge=1)
    """语言包缓存 TTL（秒；写入共享层时叠加通用抖动）。"""

    locales_ttl_seconds: int = Field(default=300, ge=1)
    """语言清单缓存 TTL（秒）。"""

    version_check: bool = True
    """读取时是否比对版本键（false = 退回纯 TTL）。"""

    l1_max_items: int = Field(default=64, ge=1)
    """进程内 L1 条目上限（LRU）。"""

    default_timezone: str = "Asia/Shanghai"
    """时区兜底（05_02）：语言映射缺失或生效语言未映射时使用，必须是 IANA 时区标识。"""

    timezone_by_locale: Annotated[ConcurrentStableDict[str, str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableDict(
            {"zh-CN": "Asia/Shanghai", "en-US": "UTC"},
        )
    )
    """「语言 → 时区」映射（05_02）：用户未设置时区时的缺省来源，键大小写不敏感。"""

    @field_validator("default_timezone")
    @classmethod
    def _validate_default_timezone(cls, value: str) -> str:
        """校验兜底时区（IANA 白名单，配错即拒启）。

        Args:
            value: 配置值。

        Returns:
            str: 校验后的时区标识。

        Raises:
            ValueError: 不在 IANA 时区清单内。
        """
        _ensure_iana_timezone(value, field="default_timezone")
        return value

    @field_validator("timezone_by_locale")
    @classmethod
    def _validate_timezone_by_locale(cls, value: ConcurrentStableDict[str, str]) -> ConcurrentStableDict[str, str]:
        """校验语言 → 时区映射（每个时区都须在 IANA 清单内）。

        Args:
            value: 配置值。

        Returns:
            ConcurrentStableDict[str, str]: 校验后的映射。

        Raises:
            ValueError: 存在非法时区。
        """
        for locale, zone in value.items():
            _ensure_iana_timezone(zone, field=f"timezone_by_locale.{locale}")
        return value


class FileSettings(BaseSettings):
    """文件管理进程级参数（段 `[file]`；03_01）。

    与系统参数（`sys_config`）分工：本段是**部署期**参数（分片粒度、校验强度、批量上限），
    随环境一致；大小上限、类型白名单、预签名 TTL 属**运行期可调**参数，走 `file.upload.*` /
    `file.download.*` 参数键（`FileLimits` 读取，缺省回落代码默认）。
    """

    part_size: int = Field(default=5 * 1024 * 1024, ge=5 * 1024 * 1024)
    """分片缺省大小（字节；S3 / MinIO 组合下限 5MB，末片除外）。"""

    max_parts: int = Field(default=10000, ge=1)
    """单文件分片数上限（S3 / MinIO 组合对象源上限）。"""

    session_ttl_seconds: int = Field(default=86400, ge=60)
    """上传会话有效期（秒）；同时是 Redis 会话快照 TTL 与 `sys_file.expires_at` 的基准。"""

    verify_sha256_on_merge: bool = True
    """合并后是否整文件复算 SHA256（关掉只保留片级校验，大文件场景省一次全量读回）。"""

    orphan_batch: int = Field(default=100, ge=1)
    """单次孤儿回收处理上限。"""


class TenantMembershipSettings(BaseSettings):
    """用户↔租户可达关系数据源（段 `[tenant_membership]`；11_01）。"""

    source: str = ""
    """关系数据源实现（`local` / `remote`；空串 = 自动：租户服务用 `local`、其余服务用 `remote`）。"""


class PlatformTenantSettings(BaseSettings):
    """默认平台租户（段 `[platform_tenant]`；任务 `04_01`）。"""

    code: str = "platform"
    """平台租户编码（全小写；`sys_tenant.kind=platform` 的唯一一条）。"""

    name: str = "平台管理"
    """平台租户名称（引导创建时写入）。"""

    auto_bootstrap: bool = True
    """启动期是否幂等引导平台租户（dev / test 开箱即用；生产置 false 并改用 `ops.bootstrap_platform`）。"""


class TenantQuotaSettings(BaseSettings):
    """租户配额默认值（段 `[tenant_quota]`；任务 `04_01`）。"""

    default_user_count: int = Field(default=500, ge=0)
    """默认用户数限额。"""

    default_storage_bytes: int = Field(default=107374182400, ge=0)
    """默认存储限额（字节；100 GiB）。"""

    default_open_calls: int = Field(default=10000, ge=0)
    """默认开放接口日调用量限额。"""


class TenantSettings(BaseSettings):
    """多租户解析与引擎生命周期（租户注册表缓存 / 引擎上限与阈值 / 豁免路径 / 回落策略）。"""

    resolve_cache_ttl: int = Field(default=60, ge=1)
    """租户解析缓存 TTL（秒；经缓存基座写入，命中即用）。"""
    source: str = ""
    """租户源实现（`local` / `remote`；空串 = 自动：租户服务用 `local`、其余服务用 `remote`）。"""
    engine_max_active: int = Field(default=32, ge=1)
    """租户引擎活跃上限（超出按 LRU 逐出最久未用租户引擎）。"""
    engine_idle_timeout: float = Field(default=1800.0, ge=0)
    """租户引擎闲置回收阈值（秒；每次访问先清扫）。"""
    allow_demo_fallback: bool = True
    """无任何来源时是否回落演示租户（开发兜底；生产应置 false 直接拒绝）。"""
    dev_override_tenant: str = ""
    """开发态显式租户（租户**编码**；msg 任务 `01-1-1` 引入）。

    **仅开发便利**：无令牌入口（如数据面直连）在 dev / test 下可显式指定租户；懒解析链
    （`resolve_request_tenant`）**不自动消费**本项，由各服务入口按需读取并自行校验环境。
    生产环境非空即**启动失败**（`validate_startup`），防止本地便利开关随配置流入生产。"""
    exempt_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(
            [
                "/",
                "/docs",
                "/redoc",
                "/openapi.json",
                "/healthz",
                "/readyz",
                "/metrics",
                "/.well-known/jwks.json",
                "/api/v1/auth/introspect",
            ]
        )
    )
    """租户解析豁免路径（精确匹配；这些路径不解析租户、不设置租户上下文）。"""
    deferred_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(
            [
                "/api/v1/auth/login",
                "/api/v1/auth/platform-tenant",
                "/api/v1/auth/forgot-password",
                "/api/v1/auth/reset-password",
                "/api/v1/captcha",
                "/api/v1/auth/sso",
                "/api/open/token",
            ]
        )
    )
    """免登录链路延迟解析路径（前缀匹配；有来源则解析、无来源置空放行，由端点层再解析）。"""
    dev_tenants: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["demo"])
    )
    """启动期自动建表覆盖的租户编码（`[database].auto_create` 为真时生效）；
    每服务按 `tenant_{code}` 相对键建表，实际库名由 `url_template` 解析。"""


class DbPoolSettings(BaseSettings):
    """数据库连接池参数。"""

    pool_size: int = 5
    max_overflow: int = 10
    pool_timeout: float = 30.0
    pool_recycle: int = 1800
    connect_timeout: float = 10.0
    """建连超时（秒）；非 SQLite 经驱动 `connect_args` 传入（达梦口径随阶段二 01-05 实测）。"""


class DatabaseTargetSettings(BaseSettings):
    """单个数据库目标（url 不含密码；密码经环境变量注入）。"""

    url: str
    replicas: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_LIST)
    url_template: str = ""
    """连接串模板（空串回落 `url` 单库）。**平台目标**占位 `{service}` / `{database}`（= `bms_{service}`）；
    **租户目标**占位 `{service}` / `{tenant}` / `{database}`（= `bms_{service}_{tenant}`）。
    服务化后平台目标亦按模板拆分（各服务连自身平台服务库）；基础默认不启用。"""
    password: str = ""
    max_connections: int = Field(default=0, ge=0)
    """该库最大连接数；`0` 表示不校验连接预算。"""
    max_connections_by_service: Annotated[ConcurrentStableDict[str, int], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """按服务的最大连接数覆盖：`{服务标识 → max_connections}`；缺省回落目标级（每服务独立库口径）。"""
    pool: DbPoolSettings = Field(default_factory=DbPoolSettings)
    services: Annotated[ConcurrentStableDict[str, DbPoolSettings], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """按服务的连接池覆盖：`{服务标识 → 池参数}`（服务标识取 `[app].service`）。"""

    def max_connections_for(self, service: str) -> int:
        """取该服务生效的最大连接数（服务覆盖优先，缺省回落目标级）。

        Args:
            service: 服务标识（`[app].service`）。

        Returns:
            int: 生效最大连接数（`0` = 不校验）。
        """
        return self.max_connections_by_service.get(service, self.max_connections)

    def resolved_url(self) -> str:
        """取最终连接串（分字段密码优先合成，供建引擎使用）。

        Returns:
            str: 可能含密码的连接串（禁止写入日志）。
        """
        if not self.password:
            return self.url
        return make_url(self.url).set(password=self.password).render_as_string(hide_password=False)

    def effective_pool(self, service: str) -> DbPoolSettings:
        """取该服务生效的连接池参数（服务覆盖优先，缺省回落到目标默认池）。

        Args:
            service: 服务标识（`[app].service`）。

        Returns:
            DbPoolSettings: 生效的池参数。
        """
        return self.services.get(service, self.pool)


_SQLITE_BACKEND = "sqlite"


def resolve_sqlite_dir(url: str, sqlite_dir: str) -> str:
    """按 `sqlite_dir` 基址归一 SQLite 连接串的相对文件路径。

    - `sqlite_dir` 为空、连接串非 SQLite、内存库（`:memory:`）或无文件名时原样返回；
    - 文件路径为绝对路径时原样返回；
    - 相对 `sqlite_dir` 以配置目录（`backend/`）为锚，避免随进程 CWD 漂移；
    - 基址非空时自动创建目录（新克隆 / CI 首次运行无需预建）。

    Args:
        url: 数据库连接串（不含或含密码均可，仅改写文件路径部分）。
        sqlite_dir: SQLite 相对路径基址（空串表示不介入）。

    Returns:
        str: 可能改写文件路径后的连接串（方言与其余部分不变）。
    """
    if not sqlite_dir:
        return url
    parsed = make_url(url)
    if parsed.get_backend_name() != _SQLITE_BACKEND:
        return url
    database = parsed.database
    if not database or database == ":memory:":
        return url
    path = Path(database)
    if path.is_absolute():
        return url
    base = Path(sqlite_dir)
    if not base.is_absolute():
        base = _CONFIG_DIR / base
    base = base.resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = (base / path).resolve()
    return parsed.set(database=str(target)).render_as_string(hide_password=False)


class DatabaseSettings(BaseSettings):
    """三库目标（平台 / 租户 / 归档；dev 默认多 SQLite 文件）。"""

    auto_create: bool = False
    """**启动期建表总开关**（四库方言：SQLite / MySQL / PostgreSQL / 达梦；幂等 `create_all(checkfirst=True)`）。

    **默认关闭**：正式环境不在应用启动时建表，由部署链的 ops 显式建表入口（`ops.init_schema`）
    先建表、后起服务。开发环境在 `config.dev.toml` 显式开启（单进程、无并发，图方便）；
    测试期由测试基座 `[app].skip_db_init=true` 跳过每例启动建表，结构由初始化独立阶段一次建好。"""
    name_prefix: str = "bms"
    """库名前缀（env `BMS_DATABASE__NAME_PREFIX`）——平台库 `{prefix}_{service}`、服务租户库
    `{prefix}_{service}_{code}`、归档库 `{prefix}_archive` 的统一来源（`db/keys.py` 派生）。

    默认 `bms`（基座既有口径，现有部署零影响）；产品部署可配自有前缀（如某产品配其产品键），
    使库名体现产品标识而仍经基座统一派生（禁止业务侧自拼库名，见《后端开发规范》）。"""
    sqlite_dir: str = ""
    """SQLite 相对文件路径统一基址（env `BMS_DATABASE__SQLITE_DIR`）。

    空串表示不介入，相对路径沿用「当前工作目录」语义；非空时仅对 SQLite 方言的相对文件路径生效，
    相对基址以配置目录（`backend/`）为锚（不随进程 CWD 漂移），首次解析自动建目录。"""
    platform: DatabaseTargetSettings
    tenants: DatabaseTargetSettings
    archive: DatabaseTargetSettings

    def apply_sqlite_dir(self, url: str) -> str:
        """按 `sqlite_dir` 基址归一相对 SQLite 路径（引擎 / 迁移解析连接串时统一调用）。

        Args:
            url: 数据库连接串（不含或含密码均可，仅改写文件路径部分）。

        Returns:
            str: 归一后的连接串（`sqlite_dir` 为空或非适用连接串时原样返回）。
        """
        return resolve_sqlite_dir(url, self.sqlite_dir)


class RedisSettings(BaseSettings):
    """Redis 基础能力（`[redis]`）：连接参数 + 客户端实现选择（03_04 / 需求 03-5）。

    - 连接参数一处集中，经统一客户端能力域（`redis_client`）共享给各能力域使用
      （单进程同步 / 异步各一个连接池，禁止各域自建连）。
    - `required=true`（缺省）表示 Redis 为**基础（必需）能力**：`provider` 不得为空，
      取客户端失败即报 `RedisUnavailableError`（`10012` / 503），不静默降级；
      `provider=null` 仅作应急旁路，须同时置 `required=false`（启动期校验拦截）。
    """

    provider: str = "redis"
    """客户端实现名（缺省 `redis` 即启用；`null` 仅应急旁路）。"""

    url: str = "redis://localhost:6379/0"
    """连接串（`BMS_REDIS__URL`）。"""

    db: int | None = None
    """库号覆盖（非空时覆盖 url 中的库号）。"""

    pool_size: int = Field(default=0, ge=0)
    """单进程连接池上限（0 = 客户端默认）。"""

    socket_timeout_ms: int = Field(default=500, ge=1)
    """命令超时（毫秒）——架构要求「Redis 操作短超时快速失败」。"""

    socket_connect_timeout_ms: int = Field(default=500, ge=1)
    """建连超时（毫秒）。"""

    health_check_interval_s: int = Field(default=30, ge=0)
    """连接健康探测间隔（秒）。"""

    key_prefix: str = "bms"
    """统一键前缀（键口径 `{前缀}:{租户|global}:{域}:{业务键}`）。"""

    required: bool = True
    """必需标志：为真时 `provider` 不得为空（启动期校验），缺省实现取客户端即报 `10012`。"""


class WorkerIdLeaseSettings(BaseSettings):
    """雪花 WorkerId 动态注册（`[worker_id]`；03_06 / 需求 03-7）。

    - 键口径 `{key_prefix}:{env}:{unit|service|default}:worker_id:v2:{id}`（`key_prefix` 取 `[redis]`）；
    - `[app].worker_id` 语义为「显式偏好 + 兜底」：非 0 优先占该号，占不到改由租约分配；
      Redis 不可用 / 探测用尽回落该值并告警；生产环境仍为 0（未取到号）即拒启（`ConfigError`）；
    - `enabled=false` 等价 `provider=null`：不访问 Redis，直接用 `[app].worker_id`（单测公共夹具置 false）。
    """

    enabled: bool = True
    """注册开关（false = 不注册，直接用 `[app].worker_id`）。"""

    provider: str = "redis"
    """实现名：`redis`（Redis 租约，缺省）/ `null`（应急旁路）。"""

    lease_ttl_seconds: int = Field(default=60, ge=5)
    """租约 TTL（秒）：进程崩溃后经该时长可回收号。"""

    heartbeat_seconds: int = Field(default=20, ge=1)
    """心跳间隔（秒；须小于 `lease_ttl_seconds`）。"""

    probe_limit: int = Field(default=256, ge=1, le=65535)
    """单次占号探测上限（随机起点 + 回绕；用尽即按降级口径回落 `[app].worker_id`）。"""

    @model_validator(mode="after")
    def _validate_heartbeat(self) -> WorkerIdLeaseSettings:
        """校验心跳间隔小于租约 TTL（否则续租永远赶不上过期）。

        Returns:
            WorkerIdLeaseSettings: 自身。

        Raises:
            ValueError: `heartbeat_seconds` 不小于 `lease_ttl_seconds`。
        """
        if self.heartbeat_seconds >= self.lease_ttl_seconds:
            raise ValueError(
                f"worker_id.heartbeat_seconds（{self.heartbeat_seconds}）必须小于 "
                f"lease_ttl_seconds（{self.lease_ttl_seconds}）"
            )
        return self


class MinioSettings(BaseSettings):
    """对象存储端点 / 凭据（桶名统一取 `[storage].options.bucket`）。"""

    endpoint: str = ""
    access_key: str = ""
    secret_key: str = ""
    secure: bool = False


class TokenKeySettings(BaseSettings):
    """JWT 单把密钥（kid 为映射键；公钥可入配置，私钥只经环境变量 / Secret 注入）。

    服务 JWT（`[service_token].keys`）与用户令牌（`[security].keys`）共用本结构。
    """

    algorithm: str = "RS256"
    """签名算法（白名单 RS256 / ES256）。"""

    public_key: str = ""
    """公钥 PEM（非敏感，可入配置）。"""

    private_key: str = ""
    """私钥 PEM（空串；经 `BMS_SERVICE_TOKEN__KEYS` / `BMS_SECURITY__KEYS` 等环境变量注入）。"""


class SecuritySettings(BaseSettings):
    """安全配置（`[security]`；认证原语口径，密钥只走环境变量 / Secret）。"""

    secret_key: str = ""
    """通用密钥（会话指纹 HMAC 与生产启动校验）；生产必填（`BMS_SECURITY__SECRET_KEY`）。"""

    access_token_expire_minutes: int = Field(default=30, ge=1)
    """access token 有效期（分钟；架构 14 定为 30 分钟）。"""

    refresh_token_expire_days: int = Field(default=14, ge=1)
    """refresh token 有效期（天；架构 14 定为 14 天滚动轮换）。"""

    session_refresh_expire_hours: int = Field(default=24, ge=1)
    """会话级 refresh 有效期（小时；`remember_me=false` 未勾选「记住我」时取此值）。

    会话级登录同时下发**会话 Cookie**（浏览器关闭即失效）；本值为其有界安全上限
    （refresh JWT `exp` / `sys_session.expires_at` / Redis 会话标记 TTL 三者对齐）。
    """

    active_kid: str = ""
    """当前签名密钥 kid（用户令牌多把签名私钥时必填）。"""

    keys: Annotated[ConcurrentStableDict[str, TokenKeySettings], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """用户令牌密钥集（kid → 密钥材料；kid 须带 `usr-` 前缀；空集允许装配，使用时 fail-closed）。"""


class CorsSettings(BaseSettings):
    """跨域。"""

    allow_origins: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    allow_methods: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["*"])
    )
    allow_headers: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["*"])
    )
    allow_credentials: bool = True


class PluginSelection(BaseSettings):
    """能力实现选择：`provider` + 非敏感 `options`（密钥只走 Secret / 环境变量）。"""

    provider: str = ""
    """实现名（空串 / 未配置 → 解析到 `null` 缺省实现）。"""

    options: Annotated[ConcurrentStableDict[str, object], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """非敏感选项（键位由各实现解读；密钥不入配置 / 不入日志）。"""


class ShardingSettings(PluginSelection):
    """分片路由能力选择（`[sharding]`；02_01）：默认按月真实实现，空串拒启。

    `provider` 可配 `monthly`（真实按月分片）或 `null`（显式关闭 / 占位）；不得留空或纯空白，
    否则配置校验失败拒启（不静默降级为 `null`）。未知实现名 / 契约版本不兼容由插件装配拒启。
    """

    provider: str = "monthly"
    """实现名（`monthly` 真实按月路由 / `null` 显式关闭；不得留空）。"""

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """校验 provider 非空（空白即拒启，不静默降级）。

        Args:
            value: 配置值。

        Returns:
            str: 去首尾空白后的实现名。

        Raises:
            ValueError: 空串或纯空白。
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("sharding.provider 不得为空（应显式配置 monthly 或 null）")
        return stripped


FallbackActionName = Literal["raise", "default", "skip", "degrade"]
"""降级动作配置取值（与 `FallbackAction` 枚举一致；配置层免反向导入）。"""


class CircuitBreakerOverrideSettings(BaseSettings):
    """熔断按依赖覆盖项（`[circuit_breaker.overrides.<依赖标识>]`；缺省字段回落全局）。"""

    failure_threshold: int | None = Field(default=None, ge=1)
    """窗口内连续失败阈值覆盖。"""

    failure_window_seconds: int | None = Field(default=None, ge=1)
    """连续失败统计窗口覆盖（秒）。"""

    open_seconds: int | None = Field(default=None, ge=1)
    """打开态持续时长覆盖（秒）。"""

    half_open_max_calls: int | None = Field(default=None, ge=1)
    """半开态最大在途探测数覆盖。"""

    half_open_probe_timeout_seconds: int | None = Field(default=None, ge=1)
    """半开探测租约超时覆盖（秒）。"""


class CircuitBreakerSettings(PluginSelection):
    """熔断器能力选择与策略（`[circuit_breaker]`；14_02_01）。

    `provider` 默认 `in_process`（进程内三态真实实现），可显式置 `null` 回退占位；
    空串 / 纯空白启动拒启，未知实现由插件装配拒启。阈值与窗口逐项启动校验，支持按依赖覆盖。
    """

    provider: str = "in_process"
    """实现名（`in_process` 真实实现 / `null` 占位；不得留空）。"""

    failure_threshold: int = Field(default=5, ge=1)
    """窗口内连续失败达到该次数即打开。"""

    failure_window_seconds: int = Field(default=30, ge=1)
    """连续失败计数有效窗口（秒；距上次失败超窗重算）。"""

    open_seconds: int = Field(default=30, ge=1)
    """打开态持续时长（秒；到期进入半开探测）。"""

    half_open_max_calls: int = Field(default=1, ge=1)
    """半开态最大在途探测名额。"""

    half_open_probe_timeout_seconds: int = Field(default=30, ge=1)
    """半开探测租约超时（秒；超时未回报按失败重开）。"""

    overrides: Annotated[ConcurrentStableDict[str, CircuitBreakerOverrideSettings], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """按依赖标识的阈值覆盖（键为依赖标识，如 `service:msg`；省略字段回落全局）。"""

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """校验 provider 非空（空白即拒启，不静默降级）。

        Args:
            value: 配置值。

        Returns:
            str: 去首尾空白后的实现名。

        Raises:
            ValueError: 空串或纯空白。
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("circuit_breaker.provider 不得为空（应显式配置 in_process 或 null）")
        return stripped

    @model_validator(mode="after")
    def _validate_overrides(self) -> CircuitBreakerSettings:
        """校验覆盖键非空。

        Returns:
            CircuitBreakerSettings: 自身。

        Raises:
            ValueError: 依赖标识为空或纯空白。
        """
        for dependency in self.overrides:
            if not dependency.strip():
                raise ValueError("circuit_breaker.overrides 依赖标识不得为空")
        return self


class FallbackRuleSettings(BaseSettings):
    """单个依赖的降级规则（`[fallback.rules.<依赖标识>]`）。"""

    action: FallbackActionName
    """依赖默认动作（必填；四枚举之一）。"""

    exceptions: Annotated[ConcurrentStableDict[str, FallbackActionName], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """异常类名（沿 MRO 匹配）→ 降级动作覆盖。"""

    @model_validator(mode="after")
    def _validate_exception_names(self) -> FallbackRuleSettings:
        """校验异常类名非空。

        Returns:
            FallbackRuleSettings: 自身。

        Raises:
            ValueError: 异常类名为空或纯空白。
        """
        for exception_name in self.exceptions:
            if not exception_name.strip():
                raise ValueError("fallback.rules 的 exceptions 异常类名不得为空")
        return self


class FallbackSettings(PluginSelection):
    """降级能力选择与配置化矩阵（`[fallback]`；14_02_01）。

    `provider` 默认 `matrix`（配置化矩阵真实实现），可显式置 `null` 回退占位；空串 / 纯空白启动拒启。
    `default_action` 本阶段只允许 `raise`（未知 / 未配置依赖 fail-closed）；受保护依赖的非 `raise`
    配置由矩阵选项构造期拒启。
    """

    provider: str = "matrix"
    """实现名（`matrix` 真实实现 / `null` 占位；不得留空）。"""

    default_action: FallbackActionName = "raise"
    """未配置 / 未知依赖默认动作（只允许 `raise`）。"""

    rules: Annotated[ConcurrentStableDict[str, FallbackRuleSettings], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """依赖标识 → 规则；缺省内建 redis / msg / elasticsearch → degrade，其余回 raise。"""

    extra_protected_dependencies: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """追加受保护依赖（内置 database / minio / mail_sms / external_api 不可移除）。"""

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """校验 provider 非空（空白即拒启，不静默降级）。

        Args:
            value: 配置值。

        Returns:
            str: 去首尾空白后的实现名。

        Raises:
            ValueError: 空串或纯空白。
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("fallback.provider 不得为空（应显式配置 matrix 或 null）")
        return stripped

    @field_validator("default_action")
    @classmethod
    def _validate_default_action(cls, value: str) -> str:
        """校验默认动作只允许 raise（未知依赖不得静默放行）。

        Args:
            value: 配置值。

        Returns:
            str: 原值。

        Raises:
            ValueError: 非 raise。
        """
        if value != "raise":
            raise ValueError("fallback.default_action 只允许 raise（未知 / 未配置依赖必须 fail-closed）")
        return value

    @model_validator(mode="after")
    def _validate_dependency_names(self) -> FallbackSettings:
        """校验规则依赖键与追加受保护依赖非空。

        Returns:
            FallbackSettings: 自身。

        Raises:
            ValueError: 依赖标识为空或纯空白。
        """
        for dependency in self.rules:
            if not dependency.strip():
                raise ValueError("fallback.rules 依赖标识不得为空")
        for dependency in self.extra_protected_dependencies:
            if not dependency.strip():
                raise ValueError("fallback.extra_protected_dependencies 不得包含空串")
        return self


class HelpPackageSettings(BaseSettings):
    """帮助包装载配置（`[help_package]`；12_01）。

    HTTP 装载端点只接受**根目录内的相对路径**，越界 / 绝对路径一律拒绝（`40021`）；
    命令行装载不受该配置约束（运维显式传 `--package`）。
    """

    root: str = Field(
        default="../deploy/help/packages",
        description="帮助包装载根目录（相对路径按进程工作目录解析；包内容不入库）",
    )


class HelpCoverageSettings(BaseSettings):
    """帮助覆盖率台账配置（`[help_coverage]`；08_04）。

    只承载**部署可变的文件路径**；阻断开关走命令行 / 环境变量，不混入配置。
    """

    exemption_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["../deploy/help/coverage_exemptions.json"])
    )
    """豁免文件路径（可多个；相对路径按进程工作目录解析，缺省读仓内平台豁免文件）。"""


class PermissionSettings(PluginSelection):
    """权限引擎配置（`[permission]`；在能力选择之外追加引擎档位）。

    档位（`profile`）决定引擎能力集合：`smb`（中小企业基础版，当前已实现）/ `enterprise`（大型企业精细化）/
    `enterprise_hr`（大型企业人事结构化）；未实现的档位在启动期报错（fail-closed），不静默降级为 `smb`。

    `provider` 由 `null`（恒放行占位）切为 `rbac` 即启用真实校验；`options` 承载快照 TTL、豁免角色等实现参数。
    """

    profile: str = DEFAULT_PROFILE
    """引擎档位（缺省 `smb`；取值与含义见 `bms_core.permission.profile`）。"""

    @model_validator(mode="after")
    def _validate_profile(self) -> PermissionSettings:
        """校验档位合法且已实现（未实现即启动失败，不静默降级）。

        Returns:
            PermissionSettings: 自身。

        Raises:
            ConfigError: 档位非法或尚未实现。
        """
        ensure_profile_supported(normalize_profile(self.profile))
        return self


class TenantModuleSettings(PluginSelection):
    """租户模块门禁（段 `[tenant_module]`；任务 `04_01`）。

    `provider = "remote"` 时经 tenant 服务内部只读契约取租户模块状态；空串为占位实现（不拦截）。
    """

    ttl: int = Field(default=5, ge=0)
    """状态缓存 TTL（秒；0 表示不缓存、每请求回源）。"""


class ErrorMapperSettings(PluginSelection):
    """错误码覆盖（段 `[error_mapper]`；msg 任务 `01-1-1` 引入）。

    `provider` 为空串（缺省）表示**不覆盖**：统一错误响应原样出平台码，行为与接入前逐字节一致；
    产品在 `configure_plugins()` 登记自有实现后填实现名，`build_error_response()` 单点按实现改写。
    """

    provider: str = ""
    """实现名（空串 = 不覆盖，不解析插件；实现须自行保证目标码已登记）。"""


class TenantGuardSettings(PluginSelection):
    """租户可用性守卫（段 `[tenant_guard]`；任务 `04_02`）。

    `provider = "source"`（缺省）时复用租户源（全局版本戳，停用即时生效）；`null` 为占位实现，
    **调用即报错**（fail-closed，不静默放行）。产品经 `configure_plugins()` 登记自有实现名后可覆盖。
    """

    provider: str = "source"
    """实现名（缺省 `source`；空串解析到 `null` 占位，调用即 `ConfigError`）。"""

    readonly_routes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList[str]()
    )
    """管理面只读放行前缀（任务 `04_03`，07 §7 第 58 项）：`服务键:路径前缀`，如 `msg:/api/v1/msg/admin/`。

    仅对 `GET` / `HEAD` 生效，且只放行「停用 / 注销即拒」这一条（鉴权与权限码照旧）；**缺省空 =
    一条不放行**（fail-closed）——配置写错的后果是「只读窗口读不到」，不会把写通道打开。
    """


class TenantResourcesSettings(PluginSelection):
    """产品资源动作（段 `[tenant_resources]`；任务 `07D 01_04`）。

    `null`（缺省）为占位实现：四类动作 no-op、账本在进程内——**基座自身不承载产品资源**，
    因此缺省不报错；产品接入时须显式选自有实现，否则删除事件会被「处理成功」而不清理资源
    （占位实现每次动作记 WARNING 便于发现漏配）。
    """

    provider: str = "null"
    """实现名（缺省 `null`；产品经 `configure_plugins()` 登记自有实现名后覆盖）。"""


class ScopeResolverSettings(PluginSelection):
    """作用域解析与校验（段 `[scope_resolver]`；任务 `07D 01_02`）。

    `provider = "source"`（缺省）时复用租户可用性守卫与进程内只读视图（模块目录 + 作用域资源类型）；
    `null` 为占位实现，**调用即报错**（fail-closed，不静默放行）。
    """

    provider: str = "source"
    """实现名（缺省 `source`；空串解析到 `null` 占位，调用即 `ConfigError`）。"""


class ResourceAclSettings(PluginSelection):
    """资源级授权（段 `[resource_acl]`；任务 `07D 02_05`）。

    资源级 ACL 属产品特有扩展，基座**不实现通用引擎**：`null`（缺省）为占位实现，**调用即报错**
    （fail-closed，不静默放行）；产品声明 `resource_acl` 扩展点后须选自有实现名。
    """

    provider: str = "null"
    """实现名（缺省 `null`；产品接入后改自有实现名，如 `msg`）。"""


class TracerSettings(PluginSelection):
    """链路配置（`[tracer]`；在能力选择之外追加 OTLP 端点 / 采样 / 导出参数）。

    真实实现（`provider = "otel"`）经 `bms_core.tracing.setup` 配置全局 TracerProvider 与自动埋点；
    端点 / 采样率属非敏感配置，密钥一律经环境变量注入、不入日志。
    """

    otlp_endpoint: str = "http://localhost:4318"
    """OTLP/HTTP 端点（collector；容器化后经 `BMS_TRACER__OTLP_ENDPOINT` 覆盖为 `http://otel-collector:4318`）。"""

    sampler: Literal[
        "always_on",
        "always_off",
        "traceidratio",
        "parentbased_always_on",
        "parentbased_traceidratio",
    ] = "parentbased_traceidratio"
    """采样器（父级比例采样为缺省，兼顾排查与开销）。"""

    sampler_ratio: float = Field(default=1.0, ge=0.0, le=1.0)
    """比例采样率（0~1；dev 全采，prod 可下调）。"""

    export_timeout_ms: int = Field(default=10000, ge=1)
    """OTLP 导出超时（毫秒）。"""

    insecure: bool = True
    """OTLP/HTTP 明文（内网；生产经 TLS 时可关）。"""


class EdgeSettings(PluginSelection):
    """边缘信任与请求净化配置（`[edge]`；在能力选择之外追加旁路开关与豁免路径）。"""

    require_gateway_identity: bool = False
    """旁路防护开关：true 时非豁免路径缺网关注入身份即拒（dev/test 关，prod 开）。"""

    exempt_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """旁路拒绝 / 租户净化豁免路径（精确匹配；空取基座缺省集）。"""


class GatewaySettings(PluginSelection):
    """网关认证接线配置（`[gateway]`；公开路径 / 网关服务标识 / 服务 JWT 时长）。

    认证接线经网关 `forward-auth` 转认证服务内部校验端点完成（07_03）；IdP 凭据归
    `[identity_provider]`、服务 JWT 私钥归 `[service_token]`，本分区只放非敏感接线参数。
    """

    service_identity: str = "gateway"
    """网关换发服务 JWT 的 `service` 标识（服务 JWT `sub`；代表「来自网关」的服务身份）。"""

    token_ttl_seconds: int = Field(default=60, ge=1)
    """网关服务 JWT 有效期（秒；短时令牌）。"""

    public_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(
            [
                "/api/identity/v1/auth/login",
                "/api/identity/v1/auth/platform-tenant",
                "/api/identity/v1/auth/refresh",
                "/api/identity/v1/captcha",
                "/api/identity/v1/auth/sso",
                "/api/identity/v1/oidc",
            ]
        )
    )
    """公开路径（免认证，网关外部路径形态、前缀匹配；认证端点据此放行前置端点）。"""


class IdentityProviderSettings(PluginSelection):
    """身份源配置（`[identity_provider]`；客户端密钥只走环境变量 / Secret，不写入配置文件）。"""

    issuer: str = ""
    """OIDC issuer（发现基点；如 `http://idp:8090/realms/bms`）。"""

    client_id: str = "bms-backend"
    """OIDC 客户端标识。"""

    client_secret: str = ""
    """OIDC 客户端密钥（空串；经 `BMS_IDENTITY_PROVIDER__CLIENT_SECRET` 注入）。"""

    redirect_uri: str = "http://localhost:8000/api/v1/auth/callback"
    """授权回调地址（须注册于 IdP redirectUris）。"""

    scopes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["openid", "profile", "email"])
    )
    """请求 scope。"""

    discovery_cache_ttl: float = 3600.0
    """Discovery 元数据缓存 TTL（秒）。"""

    jwks_cache_ttl: float = 300.0
    """JWKS 缓存 TTL（秒）。"""

    cas_server_url: str = ""
    """CAS 服务基址（如 `https://<cas-host>/cas`；`provider="cas"` 时必填）。"""

    cas_login_path: str = "/login"
    """CAS 登录端点路径。"""

    cas_service_validate_path: str = "/p3/serviceValidate"
    """CAS 校验端点路径（3.0 `p3/serviceValidate` 含属性；2.0 用 `/serviceValidate`）。"""

    attribute_map: Annotated[ConcurrentStableDict[str, ConcurrentStableList[str]], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """CAS 属性映射覆盖（`{username|name|email: [候选属性名…]}`；空集用内置默认映射）。"""

    wecom_corp_id: str = ""
    """企业微信 CorpID（授权 `appid`；`provider="wecom"` 时必填）。"""

    wecom_agent_id: str = ""
    """企业微信应用 AgentID（扫码与 H5 授权携带）。"""

    wecom_secret: str = ""
    """企业微信应用密钥（空串；经 `BMS_IDENTITY_PROVIDER__WECOM_SECRET` 注入）。"""

    wecom_mode: str = "qr"
    """企业微信授权形态（`qr` PC 扫码 / `oauth` 内嵌 H5 网页授权）。"""

    wecom_login_url: str = "https://login.work.weixin.qq.com/wwlogin/sso/login"
    """企业微信扫码登录入口。"""

    wecom_oauth_url: str = "https://open.weixin.qq.com/connect/oauth2/authorize"
    """企业微信内嵌 H5 网页授权入口。"""

    wecom_api_base_url: str = "https://qyapi.weixin.qq.com"
    """企业微信服务端接口基址。"""

    wecom_scope: str = "snsapi_base"
    """企业微信网页授权 scope（`mode=oauth`）。"""

    wecom_login_type: str = "CorpApp"
    """企业微信扫码登录类型（`mode=qr`；`CorpApp` / `ServiceApp`）。"""

    dingtalk_client_id: str = ""
    """钉钉 Client ID / AppKey（`provider="dingtalk"` 时必填）。"""

    dingtalk_client_secret: str = ""
    """钉钉 Client Secret / AppSecret（空串；经 `BMS_IDENTITY_PROVIDER__DINGTALK_CLIENT_SECRET` 注入）。"""

    dingtalk_login_url: str = "https://login.dingtalk.com/oauth2/auth"
    """钉钉新版 OAuth2 授权入口。"""

    dingtalk_api_base_url: str = "https://api.dingtalk.com"
    """钉钉新版服务端接口基址。"""

    dingtalk_scope: str = "openid"
    """钉钉授权 scope（`openid` / `openid corpid`）。"""

    dingtalk_prompt: str = "consent"
    """钉钉授权确认方式。"""


class ServiceClientSettings(PluginSelection):
    """服务间同步调用配置（`[service_client]`；在能力选择之外追加**端点覆盖**）。

    `endpoints` 是寻址补充，不是实现参数：容器部署按 `base_url_template` 派生（`http://{service}:8000`，
    Compose / K8s 服务名即 DNS）无需覆盖；**本机裸跑**各服务在回环别名上、`{service}` 名字要靠系统 hosts
    解析（写 hosts 需管理员权限），此时给「服务键 → 基址」覆盖即可，跨平台一致且不动系统文件。
    空表（缺省）表示完全按模板派生，行为与引入本字段前一致。
    """

    endpoints: Annotated[ConcurrentStableDict[str, str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """服务端点覆盖（服务键 → 基址；空表 = 按 `base_url_template` 派生）。"""

    instances: Annotated[
        ConcurrentStableDict[str, ConcurrentStableList[str]],
        CONTRACT_COLLECTION,
    ] = Field(default_factory=CONTRACT_STABLE_DICT)
    """多实例地址（服务键 → 地址列表；优先于 `endpoints` 与 `base_url_template`）。

    显式空列表 / 非 `http(s)` 地址即拒启（`ConfigError`）；不配置时回落 `endpoints` → 模板，
    行为与引入该字段前完全一致。
    """

    @model_validator(mode="after")
    def _validate_endpoints(self) -> ServiceClientSettings:
        """校验端点覆盖合法（非法即拒启，不静默回落模板）。

        Returns:
            ServiceClientSettings: 自身。

        Raises:
            ConfigError: 服务键为空，或基址不是 `http(s)://` 绝对地址。
        """
        normalize_service_endpoints(self.endpoints)
        normalize_service_instances(self.instances)
        return self


class ServiceTokenSettings(PluginSelection):
    """服务 JWT 自签配置（`[service_token]`；私钥只走环境变量 / Secret，不写入配置文件）。"""

    issuer: str = "bms"
    """自签签发方（服务 JWT `iss`；生产建议配置稳定 URI）。"""

    ttl_seconds: int = Field(default=300, ge=1)
    """服务 JWT 默认有效期（秒；短时令牌）。"""

    active_kid: str = ""
    """当前签名密钥 kid（多把签名私钥时必填）。"""

    keys: Annotated[ConcurrentStableDict[str, TokenKeySettings], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_DICT
    )
    """密钥集（kid → 密钥材料）；空集允许（仅校验方时只需公钥，签发时无可用私钥才拒）。"""


class SecretCipherSettings(PluginSelection):
    """敏感数据加密配置（`[secret_cipher]`；04_01）。

    密钥集只经环境变量 `BMS_SECRET_CIPHER__KEYS`（kid → base64url 无填充 32 字节）/
    `BMS_SECRET_CIPHER__ACTIVE_KID` 注入，不入 Git / 镜像；TOML 默认留空。
    """

    active_kid: str = ""
    """当前新加密密钥 kid（多把密钥时必填；单密钥可留空自动选用）。"""

    keys: Annotated[ConcurrentStableDict[str, str], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_DICT)
    """加密密钥集（kid → base64url 无填充 32 字节密钥）；空集允许装配，使用时 fail-closed。"""


class LoginSettings(BaseSettings):
    """本地登录防爆破与验证码强制配置（`[login]`；阈值 / 窗口，敏感项无）。

    口径与《架构设计 · 认证与会话》「密码与账号策略」节一致（5 次失败锁 15 分钟、连续失败 3 次强制
    验证码）；后续按租户 `sys_config` 覆盖归账号治理阶段（03_04 / 03_07）。
    """

    max_failures: int = Field(default=5, ge=1)
    """连续失败锁定阈值（达到即锁定账号）。"""

    lock_seconds: int = Field(default=900, ge=1)
    """账号锁定时长（秒，默认 15 分钟）。"""

    ip_rate_limit: int = Field(default=60, ge=1)
    """每 IP 每分钟登录请求上限（限流基座）。"""

    account_rate_limit: int = Field(default=20, ge=1)
    """每账号每分钟登录请求上限（限流基座）。"""

    cookie_secure: bool = True
    """refresh cookie 是否带 `Secure`（生产 true；dev 经 `config.dev.toml` 关以支持 http 本地联调）。"""


class SessionSettings(BaseSettings):
    """会话治理配置（`[session]`；多端并发上限）。

    口径与《架构设计 · 认证与会话》「会话管理」节一致（活跃会话上限默认 5，超限自动作废最旧会话）；
    租户级 `sys_config` 覆盖归后续阶段，本期取平台默认。
    """

    max_active: int = Field(default=5, ge=1)
    """同一账号活跃会话上限（登录成功后超限自动作废最旧会话）。"""

    device_check: bool = False
    """每请求是否校验设备 / IP 一致性（可选强度；开启时比对会话标记内 `ip` / `ua` 与当前请求）。"""


class PasswordResetSettings(BaseSettings):
    """找回密码配置（`[password_reset]`；token TTL 与限流阈值）。

    口径与《架构设计 · 认证与会话》「密码与账号策略」节一致（token TTL 15 分钟、单次有效；
    每账号 1 次 / 5 分钟、每 IP 5 次 / 小时）；按租户 `sys_config` 覆盖归后续阶段，本期取平台默认。
    """

    token_ttl_seconds: int = Field(default=900, ge=60)
    """重置 token 有效期（秒，默认 15 分钟）。"""

    account_rate_limit: int = Field(default=1, ge=1)
    """每账号（标识 / 用户维度）窗口内找回请求上限。"""

    account_rate_window: int = Field(default=300, ge=1)
    """账号维度限流窗口（秒，默认 5 分钟）。"""

    ip_rate_limit: int = Field(default=5, ge=1)
    """每 IP 窗口内找回请求上限。"""

    ip_rate_window: int = Field(default=3600, ge=1)
    """IP 维度限流窗口（秒，默认 1 小时）。"""

    reset_url: str = ""
    """重置页基址（`{reset_url}?token=…&tenant=…`；空串 = 通知内容回退纯令牌文案）。"""


class MailSettings(BaseSettings):
    """邮件与短信通知配置（`[mail]` / `[sms]`；07_03）。

    密钥类字段（SMTP 密码、云短信 AK / SK）只允许经环境变量 / `deploy/.env` 注入，
    `config.toml` 只保留空值与注释；代码不读取任何硬编码凭据。
    """

    render_timeout_seconds: float = Field(default=3.0, gt=0)
    """模板沙箱渲染超时（秒）。"""

    smtp_host: str = ""
    """SMTP 主机（空 = 未配置，发送返回 70305）。"""

    smtp_port: int = Field(default=465, ge=1, le=65535)
    """SMTP 端口。"""

    smtp_username: str = ""
    """SMTP 登录名。"""

    smtp_password: str = ""
    """SMTP 密码（仅环境变量 / deploy/.env 注入）。"""

    smtp_from: str = ""
    """发件邮箱。"""

    smtp_from_name: str = "BMS"
    """发件人显示名。"""

    smtp_security: str = "ssl"
    """连接安全方式：`ssl` / `starttls` / `plain`。"""

    smtp_timeout_seconds: float = Field(default=10.0, gt=0)
    """SMTP 连接与发送超时（秒）。"""


class AliyunSmsSettings(BaseSettings):
    """阿里云短信配置（`[sms.aliyun]`）。"""

    endpoint: str = "https://dysmsapi.aliyuncs.com"
    """Dysmsapi RPC 端点。"""

    access_key_id: str = ""
    """AccessKeyId。"""

    access_key_secret: str = ""
    """AccessKeySecret（仅环境变量 / deploy/.env 注入）。"""

    sign_name: str = ""
    """短信签名。"""

    region_id: str = "cn-hangzhou"
    """地域标识。"""

    captcha_template_id: str = ""
    """验证码内置模板的厂商模板 ID。"""

    password_reset_template_id: str = ""
    """密码重置内置模板的厂商模板 ID。"""


class TencentSmsSettings(BaseSettings):
    """腾讯云短信配置（`[sms.tencent]`）。"""

    endpoint: str = "https://sms.tencentcloudapi.com"
    """短信 API 端点。"""

    secret_id: str = ""
    """SecretId。"""

    secret_key: str = ""
    """SecretKey（仅环境变量 / deploy/.env 注入）。"""

    sdk_app_id: str = ""
    """短信应用 SdkAppId。"""

    sign_name: str = ""
    """短信签名。"""

    region: str = "ap-guangzhou"
    """地域。"""

    captcha_template_id: str = ""
    """验证码内置模板的厂商模板 ID。"""

    password_reset_template_id: str = ""
    """密码重置内置模板的厂商模板 ID。"""


class SmsSettings(BaseSettings):
    """短信通知配置（`[sms]`；渠道二选一与两家云配置）。"""

    channel: str = "aliyun"
    """当前生效渠道：`aliyun` / `tencent`。"""

    aliyun: AliyunSmsSettings = Field(default_factory=AliyunSmsSettings)
    """阿里云短信配置。"""

    tencent: TencentSmsSettings = Field(default_factory=TencentSmsSettings)
    """腾讯云短信配置。"""


class SsoSettings(BaseSettings):
    """SSO 登录链路配置（`[sso]`；流程状态 TTL / 跳转地址 / 限流 / PKCE / 回调基址）。

    口径与《详细设计 · SSO 登录完整链路》「配置契约」节一致：跳转地址**只取配置**（防开放重定向），
    `pkce` 默认强制 S256；阈值后续按租户 `sys_config` 覆盖留待。
    """

    state_ttl_seconds: int = Field(default=300, ge=1)
    """state / nonce / PKCE 流程状态 TTL（秒；一次性消费，过期即回调失败）。"""

    success_redirect: str = ""
    """回调成功前端地址（空 = 回退 JSON 响应，联调便利）。"""

    failure_redirect: str = ""
    """回调失败前端地址（空 = 回退统一 JSON 错误体）。"""

    ip_rate_limit: int = Field(default=60, ge=1)
    """每 IP 每分钟 authorize / callback 请求上限（限流基座）。"""

    provider_rate_limit: int = Field(default=60, ge=1)
    """每 IdP 每分钟 authorize 请求上限（限流基座）。"""

    pkce: bool = True
    """是否强制 PKCE（S256；不支持的 IdP 以协议适配层处理，不做全局关闭）。"""

    callback_base_url: str = "http://localhost:8000"
    """回调地址基址（派生 `redirect_uri`；网关形态经行 `config.redirect_uri` 覆盖）。"""

    jit_enabled: bool = False
    """JIT 自动建号全局开关（IdP 行 `config.jit_enabled` 缺配时回落；缺省关闭，需显式开启）。"""

    jit_allowed_tenants: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """JIT 租户白名单（空 = 不限制；非空时仅列内租户可自动建号）。"""

    jit_lock_ttl_seconds: int = Field(default=30, ge=1)
    """JIT 临界区分布式锁 TTL（秒）。"""

    jit_lock_wait_seconds: float = Field(default=5.0, ge=0)
    """JIT 临界区取锁等待时长（秒；0 = 不等待）。"""


class IdpManageSettings(BaseSettings):
    """外部 IdP 配置管理面配置（`[idp_manage]`；连通性测试限流与出站 URL 内网放行）。

    `allow_private_hosts` 为 `false` 时出站 URL（OIDC `issuer` / CAS `cas_server_url` / 企微与钉钉
    `api_base_url`）拒绝内网 / 回环 / 链路本地 / 元数据地址（SSRF）；企业自建内网 IdP 场景显式开启。
    """

    test_rate_limit: int = Field(default=10, ge=1)
    """连通性测试限流：每租户 + 操作者每分钟上限（防滥用）。"""

    allow_private_hosts: bool = False
    """出站 URL 是否允许私网 / 回环主机（企业内网 IdP 开启；生产默认关闭）。"""


class UserTokenSettings(PluginSelection):
    """用户令牌自签配置（`[user_token]`；密钥与 TTL 归 `[security]`，本分区只放选择与签发方）。"""

    issuer: str = "bms"
    """自签签发方（用户令牌 `iss`；与服务令牌同源标识，生产建议配置稳定 URI）。"""


class OidcProviderSettings(PluginSelection):
    """OIDC Provider 配置（`[oidc_provider]`；BMS 兼作 IdP 的 issuer / TTL / 未登录跳转）。

    密钥与算法沿用 `[security].keys`（`usr-` 前缀）；`issuer` 为 ID Token / access token 的 `iss`
    与四端点派生基点，可含 `{tenant}` 占位（生产按租户子域派生，dev 无占位则全租户同名）。
    """

    issuer: str = "http://localhost:8000/api/v1/oidc"
    """签发方（可含 `{tenant}` 占位；Discovery / 令牌 `iss` 与四端点据此派生）。"""

    authorization_code_ttl_seconds: int = Field(default=60, ge=1)
    """授权码一次性 TTL（秒）。"""

    id_token_ttl_seconds: int = Field(default=300, ge=1)
    """ID Token 有效期（秒）。"""

    access_token_ttl_seconds: int = Field(default=300, ge=1)
    """IdP access token 有效期（秒）。"""

    login_url: str = ""
    """`/authorize` 未登录跳转的前端登录页（空 = 直接 401；只取配置，防开放重定向）。"""


class DataOwnershipSettings(PluginSelection):
    """数据所有权守卫配置（`[data_ownership]`；在能力选择之外追加运行模式与例外白名单文件）。"""

    mode: Literal["off", "warn", "enforce"] = "warn"
    """运行模式：`off` 不检测 / `warn` 记录 + 计数 + 告警 / `enforce` 越界阻断（500 / 10008）。"""

    exceptions_file: str = "deploy/boundaries/data_ownership_exceptions.json"
    """读侧出口例外白名单文件（相对仓库根；缺文件视为空集）。"""


class AuditLogSettings(BaseSettings):
    """操作 / 登录日志捕获与查询参数（`[audit_log]`；06_01）。

    与能力选择分区 `[audit]`（`AuditCapturer`，字段级审计）是两个口径：本段只管
    **请求操作日志中间件与日志查询**，字段级审计（06_02）不读本段。
    """

    enabled: bool = True
    """操作日志捕获开关（False = 中间件不产生事件；登录日志捕获不受本开关影响）。"""

    record_methods: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["POST", "PUT", "PATCH", "DELETE"])
    )
    """记录的 HTTP 方法（大写；读方法按端点显式声明 `audit_read` 另记）。"""

    exclude_paths: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(
            [
                "/api/v1/auth/login",
                "/api/v1/auth/refresh",
                "/api/v1/auth/logout",
                "/api/v1/auth/introspect",
                "/api/open",
            ]
        )
    )
    """排除路径前缀（认证端点单独记登录日志、外部开放接口单独记调用审计，不重复记操作日志）。"""

    max_param_bytes: int = Field(default=8192, ge=0)
    """参数捕获上限（字节）：超限只记路径与查询串，不解析请求体。"""

    query_default_days: int = Field(default=30, ge=1)
    """查询未给时间范围时的默认回看天数。"""

    max_query_days: int = Field(default=366, ge=1)
    """单次查询最大时间跨度（天；超过按参数非法）。"""

    precreate_months_ahead: int = Field(default=1, ge=0)
    """分片预创建提前月数（0 = 仅当月）。"""

    chain_verify_months: int = Field(default=2, ge=1)
    """巡检默认校验最近月数（含当月）。"""


class OpenSettings(BaseSettings):
    """开放接口与网络回调运行参数（TOML 段 `[open]`；01_04）。

    作为部署级默认与回落来源（可用环境变量 `BMS_OPEN__<FIELD>` 覆盖）；租户级覆盖经
    `sys_config` 的 `open.*` 平台默认种子由 `bms_core.config.open_config.OpenConfig` 读取，
    读取失败 / 缺失 / 非法时回落本段对应字段（字段默认值为代码侧唯一默认）。
    """

    access_token_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    """开放接口访问令牌有效期（秒；令牌响应 `expires_in` 与撤销黑名单 TTL 对齐）。"""

    rate_limit_max_requests: int = Field(default=600, ge=1, le=1_000_000)
    """单应用默认限流档位：窗口内最大请求数。"""

    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    """单应用默认限流窗口（秒）。"""

    quota_alert_threshold_percent: int = Field(default=80, ge=1, le=100)
    """租户开放接口调用量配额用量告警阈值（百分比）。"""

    webhook_timeout_seconds: int = Field(default=5, ge=1, le=60)
    """网络回调出站推送单次超时（秒）。"""

    webhook_backoff_base_seconds: int = Field(default=2, ge=1, le=3600)
    """网络回调指数退避基数（秒；第 n 次重试延迟 `基数 × 2^(retry_count-1)`）。"""

    webhook_max_retries: int = Field(default=5, ge=0, le=20)
    """网络回调最大重试次数（不含首次投递；0 表示不重试）。"""

    webhook_fail_threshold: int = Field(default=10, ge=1, le=1000)
    """网络回调订阅连续失败自动停用阈值（成功清零 `fail_count`）。"""

    log_threshold_days: int = Field(default=90, ge=1, le=3650)
    """调用日志热表保留 / 归档阈值天数（与 `sys_archive_policy.threshold_days` 同值）。"""

    log_retention_days: int = Field(default=180, ge=1, le=3650)
    """调用日志归档库保留天数（与 `sys_archive_policy.retention_days` 同值）。"""

    alert_failure_rate_percent: int = Field(default=30, ge=1, le=100)
    """开放接口调用失败率告警阈值（百分比；全局固定窗口内失败调用占比达到该值即告警）。"""

    alert_window_seconds: int = Field(default=60, ge=10, le=3600)
    """开放接口调用失败率告警统计窗口（秒；全局固定窗口分桶）。"""

    webhook_allow_private_hosts: bool = False
    """网络回调地址私网 / 回环放行开关（部署级安全策略；`BMS_OPEN__WEBHOOK_ALLOW_PRIVATE_HOSTS` 覆盖）。"""


class MonitorSettings(BaseSettings):
    """系统监控与缓存管理运行参数（TOML 段 `[monitor]`；01_02）。

    作为部署级默认与回落来源（可用环境变量 `BMS_MONITOR__<FIELD>` 覆盖）；租户级覆盖经
    `sys_config` 的 `monitor.*` 平台默认种子由 `bms_core.config.monitor_config.MonitorConfig` 读取，
    读取失败 / 缺失 / 非法时回落本段对应字段（字段默认值为代码侧唯一默认）。
    `alert_recipients` / `alert_webhook_url` 为敏感部署地址，不入 `sys_config` 种子。
    """

    grafana_enabled: bool = False
    """Grafana 入口启用开关；`false` 返回未启用状态。"""

    grafana_base_url: str = ""
    """Grafana 基址（空=未配置）；不写内网地址、不含凭据。"""

    grafana_embed_enabled: bool = False
    """Grafana 嵌入形态开关（`true` iframe / `false` 跳转）。"""

    grafana_dashboard_path: str = ""
    """默认看板路径（空=仅基址）。"""

    cache_allowed_prefixes: str = ""
    """缓存前缀白名单收窄项（逗号分隔字符串；空=采用代码登记全量白名单）。"""

    cache_refresh_domains: str = ""
    """热数据刷新域收窄开关（逗号分隔字符串；空=全部已登记热数据域）。"""

    alert_enabled: bool = True
    """监控告警总开关。"""

    alert_sms_enabled: bool = False
    """短信告警通道开关。"""

    alert_recipients: str = ""
    """告警接收人（敏感部署地址，仅配置节 / 环境变量，不入 `sys_config` 种子）。"""

    alert_webhook_url: str = ""
    """群机器人告警地址（敏感部署地址，仅配置节 / 环境变量，不入 `sys_config` 种子）。"""


class BackupSettings(BaseSettings):
    """备份管理运行参数（TOML 段 `[backup]`；01_02）。

    作为部署级默认与回落来源（可用环境变量 `BMS_BACKUP__<FIELD>` 覆盖）；租户级覆盖经
    `sys_config` 的 `backup.*` 平台默认种子由 `bms_core.config.backup_config.BackupConfig` 读取，
    读取失败 / 缺失 / 非法时回落本段对应字段（字段默认值为代码侧唯一默认）。
    """

    default_retention_days: int = Field(default=30, ge=1, le=3650)
    """备份默认保留天数（任务未指定时采用）。"""

    run_timeout_seconds: int = Field(default=3600, ge=60, le=86400)
    """单次备份执行超时（秒；与作业中心超时语义衔接）。"""

    max_retries: int = Field(default=3, ge=0, le=10)
    """备份执行失败最大重试次数（0=不重试）。"""

    retry_backoff_seconds: int = Field(default=30, ge=1, le=3600)
    """失败重试退避基数（秒）。"""

    failure_alert_enabled: bool = True
    """备份失败告警开关。"""

    offsite_storage_enabled: bool = False
    """异机存储开关（真机 / 云备份联调归部署阶段）。"""


class BackupExecutorSettings(PluginSelection):
    """备份执行器能力选择（`[backup_executor]`；05_02）。

    插件化配置：`local`（SQLite / 本地文件真实实现，缺省）、`mysql` / `postgres` / `dm8`（dump 命令封装）；
    `provider` 不得留空或纯空白（空串 / 未知实现由配置校验或插件装配拒启，不静默降级）；
    `options` 只放非敏感项（dump 工具路径、临时目录等），连接信息取 `[database]`，口令仅经环境变量注入。
    """

    provider: str = "local"
    """实现名（`local` / `mysql` / `postgres` / `dm8`；不得留空）。"""

    @field_validator("provider")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        """校验 provider 非空（空白即拒启，不静默降级）。

        Args:
            value: 配置值。

        Returns:
            str: 去首尾空白后的实现名。

        Raises:
            ValueError: 空串或纯空白。
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("backup_executor.provider 不得为空（应显式配置 local / mysql / postgres / dm8）")
        return stripped


class ArchiveSettings(BaseSettings):
    """归档管理运行参数（`[archive]`；14_01）。

    与能力选择段 `[archive_policy]` / `[archive_query_router]`（插件 provider）分工：
    本段只放**执行与查询参数**，不参与插件装配；落点统一走配置，不再另落 sys_config 同名键。
    """

    batch_size_default: int = Field(default=1000, ge=1)
    """策略未配批次时的缺省批次大小。"""

    max_batch_rows: int = Field(default=10000, ge=1)
    """单批上限（策略 `batch_size` 校验上界）。"""

    cleanup_retention_days: int = Field(default=180, ge=1)
    """冷化文件在对象存储的保留天数（到期清理依据）。"""

    query_default_days: int = Field(default=30, ge=1)
    """归档数据查询未给时间范围时的默认回看天数。"""

    query_max_days: int = Field(default=366, ge=1)
    """单次归档查询最大时间跨度（天；超过按 93008 拒绝）。"""

    running_timeout_seconds: int = Field(default=7200, ge=60)
    """`running` 执行记录超时回收阈值（秒）。"""

    cold_chunk_rows: int = Field(default=1000, ge=1)
    """冷化单文件最多行数（按租户分文件）。"""

    file_prefix: str = Field(default="archive", min_length=1)
    """冷化对象 key 前缀。"""


class RecycleSettings(BaseSettings):
    """回收站运行参数（`[recycle]`；13_01）。

    与能力选择段无关：本段只放**超期清理执行参数**，不参与插件装配；
    保留期 / 批次 / 单轮上限 / running 超时统一走配置，不落 sys_config 同名键。
    """

    retention_days: int = Field(default=30, ge=1)
    """软删除数据保留天数（清理截止 = 当前时刻 − 保留天数）。"""

    batch_size: int = Field(default=500, ge=1)
    """单表单批删除条数。"""

    max_batch_rows: int = Field(default=10000, ge=1)
    """单表单轮最多删除条数（剩余交下一轮）。"""

    running_timeout_minutes: int = Field(default=60, ge=1)
    """`running` 清理批次超时回收阈值（分钟）。"""


class WorkflowSettings(BaseSettings):
    """工作流运行参数（`[workflow]`；03_05 / 04_02）。

    与能力选择段 `[workflow_engine]`（插件 provider）分工：本段只放**工作流运行参数**，
    不参与插件装配；扫描周期由内置任务种子 cron 表达，批大小 / 触发匹配上限 / 保留期走本配置节。
    """

    event_scan_batch_size: int = Field(default=200, ge=1)
    """单次工作流定时扫描作业最多处理到期等待行数。"""

    event_trigger_max_matches: int = Field(default=200, ge=1)
    """单次内部事件触发最多匹配等待行数（超出截断并标记 truncated）。"""

    event_retention_days: int = Field(default=30, ge=1)
    """终态（triggered / expired / canceled）等待记录保留天数（到期软删除清理）。"""

    task_scan_batch_size: int = Field(default=200, ge=1)
    """单次待办超时扫描作业最多处理到期候选数（同时作为单轮清理上限）。"""

    task_reminder_retention_days: int = Field(default=30, ge=1)
    """终态（已提醒且关联任务非 pending / 实例终态）提醒记录保留天数。"""


class AuditCaptureSettings(BaseSettings):
    """字段级变更审计捕获参数（`[audit_capture]`；06_02）。

    与操作日志段 `[audit_log]`、能力选择段 `[audit]`（`AuditCapturer` 实现选择）三者的分工：
    本段只管**ORM 变更捕获**（关键表白名单、同事务发件箱、预算与失败分档），不参与查询与链写入。
    """

    enabled: bool = True
    """捕获开关（False = 不挂会话事件监听，不产生字段级审计）。"""

    extra_tables: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """追加审计的表（配置只可追加，覆盖「现场按合规要求临时扩表」）。"""

    exclude_tables: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST
    )
    """排除审计的表（优先级最高；用于临时关掉噪声表）。"""

    max_changes_per_tx: int = Field(default=200, ge=1)
    """单事务字段级记录上限（超出丢弃溢出项并告警，防批量导入把事务撑爆）。"""

    max_value_chars: int = Field(default=2000, ge=1)
    """单个字段值序列化后的最大字符数（超出截断并标注）。"""

    fail_closed: bool = True
    """发件箱写入失败是否使业务失败（True = 回滚业务，「宁可拒绝写，不可无审计」）。"""


class OutboxSettings(PluginSelection):
    """发件箱投递器配置（`[outbox]`；在能力选择之外追加轮询与重试参数）。"""

    enabled: bool = False
    """后台轮询开关（真实投递器仍可经依赖注入 / CLI 手动调用）。"""

    poll_interval_seconds: float = Field(default=5.0, gt=0)
    """后台轮询间隔（秒）。"""

    batch_size: int = Field(default=100, ge=1)
    """单轮单库取待投递上限。"""

    max_retries: int = Field(default=5, ge=1)
    """转死信前的最大重试次数。"""

    retry_backoff_seconds: float = Field(default=1.0, ge=0)
    """指数退避基数（秒）：`backoff × 2^(retry_count-1)`。"""

    db_keys: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(default_factory=CONTRACT_STABLE_LIST)
    """后台轮询库键；空 = 平台库 + 引擎注册表活跃租户库键。"""


class ConsistencyBarrierSettings(PluginSelection):
    """一致性屏障配置（`[consistency_barrier]`；在能力选择之外追加等待 / 轮询参数）。"""

    default_timeout_ms: int = Field(default=3000, ge=1)
    """默认等待超时（毫秒）；超时抛 `ConsistencyBarrierTimeout`。"""

    default_poll_ms: int = Field(default=100, ge=1)
    """默认轮询间隔（毫秒）。"""


class EventSettings(PluginSelection):
    """事件配置（`[event]`；在能力选择之外追加签发契约校验模式）。"""

    contract_mode: Literal["off", "warn", "enforce"] = "enforce"
    """签发契约校验模式：`off` 不校验 / `warn` 记录告警放行 / `enforce` 未登记即拒发（10010）。"""


class EventConsumerSettings(PluginSelection):
    """事件消费组配置（`[event_consumer]`；在能力选择之外追加运行参数）。"""

    enabled: bool = False
    """消费开关：False 时只装载声明、不拉取（默认关，避免未部署 broker 的服务启动即报错）。"""

    host: Literal["in_service", "worker"] = "in_service"
    """宿主形态：`in_service` = 随服务进程启动；`worker` = 仅由独立 worker 进程启动（两者互斥）。"""

    group_prefix: str = "bms"
    """消费组名前缀（组名 `{前缀}.{域}`，如 `bms.audit.chain`）。"""

    concurrency: int = Field(default=4, ge=1)
    """每消费组默认并发（键级串行执行器的固定道数；有序组走动态道，受 `ordered_lane_limit` 约束）。"""

    batch_size: int = Field(default=32, ge=1)
    """单组单轮拉取上限。"""

    poll_interval_seconds: float = Field(default=1.0, gt=0)
    """无消息 / 出错时的轮询间隔（秒）。"""

    long_poll_ms: int = Field(default=20000, ge=1000)
    """长轮询挂起上限（毫秒）：单次 `poll` 最多等待；请求超时自动取本值 + 5 秒。"""

    tenant_refresh_seconds: int = Field(default=60, ge=10)
    """业务租户清单刷新间隔（秒）：平台租户固定包含，业务租户按其增删。"""

    visibility_timeout_seconds: int = Field(default=30, ge=1)
    """消息可见性超时（秒）：未 ack 的消息在该时长后由 broker 重投。"""

    max_retries: int = Field(default=3, ge=0)
    """转死信前的应用内重试次数（0 = 不重试，首次失败即死信）。"""

    retry_backoff_seconds: float = Field(default=1.0, ge=0)
    """重试退避基数（秒）：`backoff × 2^(n-1)`。"""

    dedup_ttl_seconds: int = Field(default=600, ge=1)
    """幂等短窗口 TTL（秒）：Redis 只读预判 + 成功后标记，窗口内重复投递直接跳过。"""

    timing_enabled: bool = Field(default=False)
    """批次分段计时开关：True 时每批输出一条 `event_consumer_batch_timing`（拉取 / 解码 / 去重 /
    排队 / 处理器 / 事务提交 / ack / 条数 / 链键道数；耗时单位毫秒）。"""

    commit_batch_size: int = Field(default=50, ge=1, le=500)
    """单次事务最多写入条数（与拉取 `batch_size` 解耦；实际取 `min(拉取条数, 本值)`）。"""

    ordered_lane_limit: int = Field(default=64, ge=1)
    """有序组动态道上限：活跃链键数超上限时，新键按稳定哈希合并到桶道。"""

    lane_idle_seconds: float = Field(default=600.0, gt=0)
    """有序组动态道空闲回收阈值（秒）：道内空闲超时后回收协程，键映射保留。"""


class TaskSchedulerSettings(BaseSettings):
    """任务调度运行参数（`[task_scheduler]`，01_02）。

    调度器（beat）与执行器（worker）都是 `ops/task_scheduler.py` 的长驻进程，**不进插件装配面**；
    本配置节只承载运行参数，不含能力实现选择（`[task]` 段保留为历史插件位）。
    """

    poll_interval_seconds: float = Field(default=30.0, gt=0)
    """beat 轮询间隔（秒）：cron 为分钟粒度，30s 足够；也是热加载信号丢失时的兜底周期。"""

    batch_size: int = Field(default=50, ge=1)
    """单租户单 tick 最多抢占条数（与 `tenant_concurrency` 共同约束单 tick 时长）。"""

    tenant_concurrency: int = Field(default=4, ge=1)
    """单 tick 内并发扫描的租户数。"""

    tenant_cache_ttl_seconds: int = Field(default=60, ge=1)
    """租户清单缓存 TTL（秒）：新开通租户最迟一个 TTL 后被纳入调度。"""

    lock_ttl_seconds: int = Field(default=90, ge=1)
    """`bms:global:lock:beat` 的 TTL（秒）；须显著大于 `poll_interval_seconds`。"""

    run_timeout_seconds: int = Field(default=1800, ge=1)
    """`running` 记录超时回收阈值（秒）：worker 失联时的兜底。"""

    worker_concurrency: int = Field(default=4, ge=1)
    """单 worker 进程并发执行数（每协程独立 BRPOP）。"""

    max_retries: int = Field(default=3, ge=0)
    """应用内重试次数（0 = 不重试）。"""

    retry_backoff_seconds: float = Field(default=1.0, ge=0)
    """重试退避基数（秒）：`backoff × 2^(n-1)`。"""

    result_max_chars: int = Field(default=4096, ge=1)
    """成功输出摘要截断长度。"""

    error_max_chars: int = Field(default=512, ge=1)
    """错误摘要截断长度（与死信同口径）。"""

    trigger_cooldown_seconds: int = Field(default=5, ge=0)
    """手动触发冷却（秒）：0 = 不限。"""

    queue_key: str = "bms:global:task:queue"
    """待执行队列键（LIST；`LPUSH` 入队 / `BRPOP` 出队）。"""

    change_channel: str = "bms:global:task:changed"
    """任务变更信号信道（pub/sub；只做唤醒，不承担正确性）。"""

    allowed_handler_prefixes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=lambda: ConcurrentStableList(["bms_core.tasks.builtin"])
    )
    """handler 允许的模块前缀（白名单；防任务定义写入任意代码路径）。"""


class JobSettings(BaseSettings):
    """异步作业中心运行参数（`[jobs]`，01_03）。

    进程级参数；作业消费者由每服务 `bms_<service>.jobs` 长驻进程承载，不进插件装配面。
    作业类型声明的 `timeout / max_attempts / backoff / concurrency` 覆盖本节默认值。
    """

    enabled: bool = True
    """作业中心开关（false = 只读写记录、不启动 worker）。"""

    worker_id: str = ""
    """worker 实例标识（缺省按 `{service}-{hostname}-{pid}` 生成；用于租约与排障）。"""

    poll_interval_seconds: float = Field(default=2.0, gt=0)
    """轮询间隔（秒）；唤醒信号只提前，不替代轮询。"""

    claim_batch_size: int = Field(default=10, ge=1)
    """单库单轮抢占上限。"""

    global_concurrency: int = Field(default=4, ge=1)
    """单 worker 进程全局在途上限。"""

    per_tenant_concurrency: int = Field(default=2, ge=1)
    """单租户在途上限（防单租户万行作业饿死其他租户）。"""

    lease_seconds: int = Field(default=300, ge=1)
    """租约时长（秒；须大于心跳间隔 × 3）。"""

    heartbeat_interval_seconds: int = Field(default=30, ge=1)
    """心跳 / 续租间隔（秒）。"""

    progress_interval_seconds: float = Field(default=2.0, ge=0)
    """进度事件节流间隔（秒；0 = 每次更新都发）。"""

    max_attempts_default: int = Field(default=3, ge=1)
    """默认最大执行次数。"""

    backoff_seconds_default: int = Field(default=30, ge=0)
    """默认退避基数（秒）。"""

    backoff_max_seconds: int = Field(default=3600, ge=0)
    """退避上限（秒）。"""

    timeout_seconds_default: int = Field(default=1800, ge=1)
    """默认单次执行超时（提示 / 监控；失联由租约兜底）。"""

    result_max_chars: int = Field(default=65536, ge=1)
    """结果 JSON 截断长度。"""

    error_max_chars: int = Field(default=512, ge=1)
    """错误摘要截断长度。"""

    retention_days: int = Field(default=30, ge=1)
    """终态作业保留天数。"""

    shutdown_grace_seconds: int = Field(default=60, ge=0)
    """优雅停机等待上限（秒）。"""

    tenant_cache_ttl_seconds: int = Field(default=60, ge=1)
    """租户清单缓存 TTL（秒）。"""

    change_channel: str = "bms:global:job:changed"
    """唤醒信号信道（仅唤醒，不承担正确性）。"""

    heartbeat_path: str = "/tmp/bms-jobs-heartbeat"
    """容器本地心跳文件：作业 worker 每轮 `tick()` 前刷新，健康检查读 `mtime`。

    缺省值与 `bms_core.jobs.heartbeat.DEFAULT_HEARTBEAT_PATH` 一致（不在本模块导入
    `jobs` 包，避免 `config ↔ jobs` 导入环；一致性由用例护栏）。
    """

    heartbeat_timeout_seconds: float = Field(default=30.0, gt=0)
    """心跳超时（秒）：`mtime` 超过该值判定 unhealthy。

    须显著大于 `poll_interval_seconds`（建议 ≥ 3 倍），否则正常轮询也会被判超时。
    """

    @model_validator(mode="after")
    def _validate_job_heartbeat(self) -> JobSettings:
        """校验心跳超时大于轮询间隔。

        Returns:
            JobSettings: 自身。

        Raises:
            ValueError: `heartbeat_timeout_seconds` 不大于 `poll_interval_seconds`。
        """
        if self.heartbeat_timeout_seconds <= self.poll_interval_seconds:
            raise ValueError(
                f"jobs.heartbeat_timeout_seconds（{self.heartbeat_timeout_seconds}）"
                f"必须大于 poll_interval_seconds（{self.poll_interval_seconds}）"
            )
        return self


class RegistrySettings(BaseSettings):
    """登记清单配置（`[registry]`）。

    07B `04_02`：`product_manifests` 已退役——清单来源固定为**本仓** `deploy/registry/*.toml`
    自动发现（平台自身声明 + 同仓产品声明）；跨仓声明的取数改走注册表（`02_06`），
    离线排障需要追加外部清单时用命令行 `--manifest`（`ops.check_modules` / `ops.gateway_config`）。
    """

    register_on_startup: bool = True
    """启动时是否把**平台自身声明**注册进注册表（07B `02_06`）。

    生产 / 部署态为 `true`（注册表是权威来源，启动期即落库并重建视图，失败拒启）。
    单测环境置 `false`：用例按需显式调用注册端点，避免启动钩子把夹具种下的目录行按
    「声明即全量」口径退役（那是生产期望行为，但会让既有用例的行凭空消失）。
    """


class TopologySettings(BaseSettings):
    """部署拓扑配置（`[topology]`，07C `02_02`）：分发开关与本实例承载单元集合。"""

    distribute: bool = True
    """启动期是否从平台内部出口拉取拓扑快照（其它进程的第二段解析依据）。

    生产 / 部署态为 `true`（拓扑是解析权威，平台是唯一写入方）；单测环境置 `false`：
    用例不起平台进程，拉取必然失败并走降级路径，徒增启动耗时与日志噪声。
    """

    units: Annotated[ConcurrentStableList[str] | None, CONTRACT_COLLECTION] = None
    """本实例承载的部署单元集合（决定 `local` / `colocated` / `remote` 判定）。

    `None`（未配置）= 取默认拓扑（`tenant_id=0`）的全部单元（单实例组形态，等价改造前）；
    显式给值 = 本实例只承载这些单元，其余单元解析为 `remote`；空集 = 不承载任何单元。
    集合内每个单元须在默认拓扑中登记，否则启动期拒启（配置漂移）。
    """

    domains: Annotated[ConcurrentStableList[str] | None, CONTRACT_COLLECTION] = None
    """**禁止声明的冗余项**（07C `04_03`）：本实例承载的业务域集合由拓扑解析，不在配置里写。

    承载域 = 默认拓扑启用域 ∩ 本实例承载单元（`collaboration/domain_scope.py::instance_domains`）。
    若同时声明「单元」与「域集合」，两处会漂移（改了单元忘了改域），故声明本字段即**拒启**
    （`model_validator` 给出明确错误），而不是静默择一。
    """

    @model_validator(mode="after")
    def _reject_domain_declaration(self) -> TopologySettings:
        """拒绝在配置里声明业务域集合（只声明单元，域由拓扑解析）。

        Returns:
            TopologySettings: 自身。

        Raises:
            ConfigError: 声明了 `[topology].domains`（两处声明必然漂移）。
        """
        if self.domains:
            raise ConfigError(
                f"[topology].domains 不得声明（已给 {list(self.domains)}）：业务域由拓扑解析——"
                "配置只声明 [topology].units，承载域＝默认拓扑启用域 ∩ 本实例承载单元"
            )
        return self


class TransactionManagerSettings(PluginSelection):
    """跨服务事务管理器配置（`[transaction_manager]`；在能力选择之外追加协调参数）。

    缺省 `provider` 为空 / `null` ⇒ **不启用强一致**（调用方走既有基线路径，参与端点明确拒绝）；
    改 `provider = "xa"` 即启用（业务调用面不变）。TM 是**纯跨库协调基础设施**（与租户 / 业务无关）。
    """

    branch_timeout_seconds: float = Field(default=30.0, gt=0)
    """单分支执行超时（秒）。"""

    prepare_timeout_seconds: float = Field(default=60.0, gt=0)
    """准备阶段超时（秒）；超时按失败处理（回滚全部分支）。"""

    deadline_seconds: float = Field(default=300.0, gt=0)
    """全局事务提交截止（秒）；到期仍未提交 ⇒ TM 置回滚。"""

    recovery_interval_seconds: float = Field(default=30.0, gt=0)
    """恢复器扫描间隔（秒；**仅 leader 驱动**）。"""

    transaction_recovery: str = ""
    """恢复器实现选择（`transaction_recovery` 插件键；空串 ⇒ `null` 不启用；仅 TM 服务缺省置 `poll`）。"""

    leader_lock_ttl_seconds: int = Field(default=30, ge=5)
    """领导者选举锁 TTL（秒）。"""

    leader_lock_key: str = "bms:global:lock:txn:leader"
    """领导者选举锁键（复用 `[distributed_lock]` 基座）。"""

    ledger_retention_days: int = Field(default=30, gt=0)
    """账本保留期（天）：终态事务与处置台账超期即**就地物理删除**（详设 05_07 §3.5）。"""


def _config_dir() -> Path:
    """配置目录（默认 backend/ 根；测试可 monkeypatch）。

    Returns:
        Path: 配置目录。
    """
    return _CONFIG_DIR


def _read_base_app_env() -> str:
    """读取基线 `config.toml` 的 `[app].env`（不存在时返回空串）。

    Returns:
        str: `[app].env` 原始值，缺失返回空串。
    """
    base = _config_dir() / _BASE_CONFIG
    if not base.is_file():
        return ""
    raw = tomllib.loads(base.read_text(encoding="utf-8"))
    app = raw.get("app")
    if not isinstance(app, dict):
        return ""
    return str(cast("dict[str, Any]", app).get("env", "")).strip()


def _resolve_environment() -> str:
    """解析生效环境：`BMS_ENV`（进程 / `.env`）→ `[app].env` → `dev`。

    Returns:
        str: 生效环境（dev / test / prod）。

    Raises:
        ConfigError: 环境取值非法。
    """
    raw = os.environ.get(_ENV_SELECTOR, "").strip()
    env_file = _config_dir() / _ENV_FILE
    if not raw and env_file.is_file():
        raw = (dotenv_values(env_file).get(_ENV_SELECTOR) or "").strip()
    if not raw:
        raw = _read_base_app_env()
    if not raw:
        return "dev"
    if raw not in _ENVIRONMENTS:
        allowed = "/".join(_ENVIRONMENTS)
        raise ConfigError(f"环境取值非法：{raw}（允许 {allowed}；由 BMS_ENV 或 [app].env 指定）")
    return raw


class _EnvSelectorSource(PydanticBaseSettingsSource):
    """强制回写 `app.env = 生效环境` 的配置源（优先序最高）。"""

    def __init__(self, settings_cls: type[PydanticBaseSettings], env: str) -> None:
        """初始化。

        Args:
            settings_cls: Settings 类。
            env: 生效环境。
        """
        super().__init__(settings_cls)
        self._env = env

    def get_field_value(  # pragma: no cover - 协议要求实现，运行期不经此路径
        self, field: FieldInfo, field_name: str
    ) -> tuple[Any, str, bool]:
        """不按字段取单值（统一在 `__call__` 返回；协议要求实现，运行期不经此路径）。

        Args:
            field: 字段信息。
            field_name: 字段名。

        Returns:
            tuple: 固定空值占位。
        """
        del field, field_name
        return None, "", False

    # bare-collections:allow（pydantic-settings 配置源契约：须内置 dict，deep_update 依赖 dict.copy）
    def __call__(self) -> dict[str, Any]:
        """返回 `app.env` 覆盖。

        Returns:
            dict[str, Any]: 仅含生效环境的嵌套字典。
        """
        return {"app": {"env": self._env}}


class Settings(PydanticBaseSettings, BaseSettings):  # pyright: ignore[reportIncompatibleVariableOverride]
    """应用配置（真实读取 `config.toml` + 分层覆盖 + 启动校验）。"""

    model_config = SettingsConfigDict(
        extra="forbid",
        populate_by_name=True,
        env_prefix="BMS_",
        env_nested_delimiter="__",
        env_file=_CONFIG_DIR / _ENV_FILE,
        case_sensitive=False,
    )

    app: AppSettings
    server: ServerSettings
    log: LogSettings
    health: HealthSettings = Field(default_factory=HealthSettings)
    pagination: PaginationSettings = Field(default_factory=PaginationSettings)
    tenant: TenantSettings = Field(default_factory=TenantSettings)
    database: DatabaseSettings
    registry: RegistrySettings = Field(default_factory=RegistrySettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    worker_id: WorkerIdLeaseSettings = Field(default_factory=WorkerIdLeaseSettings)
    minio: MinioSettings = Field(default_factory=MinioSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    topology: TopologySettings = Field(default_factory=TopologySettings)

    # 能力实现选择（分区名 = plugin_key；`object_storage` 别名 `storage`；未列分区取默认 → null）
    archive_policy: PluginSelection = Field(default_factory=PluginSelection)
    archive_query_router: PluginSelection = Field(default_factory=PluginSelection)
    open: OpenSettings = Field(default_factory=OpenSettings)
    """开放接口与网络回调运行参数（TOML 段 `[open]`；01_04）。"""
    monitor: MonitorSettings = Field(default_factory=MonitorSettings)
    """系统监控与缓存管理运行参数（TOML 段 `[monitor]`；01_02）。"""
    backup: BackupSettings = Field(default_factory=BackupSettings)
    """备份管理运行参数（TOML 段 `[backup]`；01_02）。"""
    backup_executor: BackupExecutorSettings = Field(default_factory=BackupExecutorSettings)
    """备份执行器能力选择（TOML 段 `[backup_executor]`；05_02）。"""
    archive_options: ArchiveSettings = Field(default_factory=ArchiveSettings, validation_alias="archive")
    """归档执行与查询参数（TOML 段 `[archive]`；字段名不叫 `archive` 以免与插件名混淆）。"""
    recycle_options: RecycleSettings = Field(default_factory=RecycleSettings, validation_alias="recycle")
    """回收站清理参数（TOML 段 `[recycle]`；字段名不叫 `recycle` 以免与插件名混淆）。"""
    workflow_options: WorkflowSettings = Field(default_factory=WorkflowSettings, validation_alias="workflow")
    """工作流事件驱动运行参数（TOML 段 `[workflow]`；字段名不叫 `workflow` 以免与插件名混淆）。"""
    audit: PluginSelection = Field(default_factory=PluginSelection)
    audit_log: AuditLogSettings = Field(default_factory=AuditLogSettings)
    audit_capture: AuditCaptureSettings = Field(default_factory=AuditCaptureSettings)
    audit_search: PluginSelection = Field(default_factory=PluginSelection)
    cache: PluginSelection = Field(default_factory=PluginSelection)
    cache_guard: CacheGuardSettings = Field(default_factory=CacheGuardSettings)
    """读穿三防公共辅助参数（TOML 段 `[cache_guard]`；01_01）。"""
    captcha: PluginSelection = Field(default_factory=PluginSelection)
    chat_action_gate: PluginSelection = Field(default_factory=PluginSelection)
    chat_session_store: PluginSelection = Field(default_factory=PluginSelection)
    chat_stream: PluginSelection = Field(default_factory=PluginSelection)
    circuit_breaker: CircuitBreakerSettings = Field(default_factory=CircuitBreakerSettings)
    code_validator: PluginSelection = Field(default_factory=PluginSelection)
    config_cache_region: PluginSelection = Field(default_factory=PluginSelection)
    config_source: PluginSelection = Field(default_factory=PluginSelection)
    config_options: ConfigCacheSettings = Field(default_factory=ConfigCacheSettings, validation_alias="config")
    file_options: FileSettings = Field(default_factory=FileSettings, validation_alias="file")
    """文件管理进程级参数（TOML 段 `[file]`；字段名不叫 `file` 以免与内置名混淆）。"""
    """系统参数读缓存参数（TOML 段 `[config]`；字段名不叫 `config` 以免与基类成员冲突）。"""
    consistency_barrier: ConsistencyBarrierSettings = Field(default_factory=ConsistencyBarrierSettings)
    dashboard_card_registry: PluginSelection = Field(default_factory=PluginSelection)
    data_ownership: DataOwnershipSettings = Field(default_factory=DataOwnershipSettings)
    data_scope: PluginSelection = Field(default_factory=PluginSelection)
    dict_cache_region: PluginSelection = Field(default_factory=PluginSelection)
    dict_options: DictSettings = Field(default_factory=DictSettings, validation_alias="dict")
    """字典取数缓存与三防参数（TOML 段 `[dict]`；字段名不叫 `dict` 以免遮蔽 `BaseSettings.dict()`）。"""
    data_source: PluginSelection = Field(default_factory=PluginSelection)
    dict_translator: PluginSelection = Field(default_factory=PluginSelection)
    distributed_lock: PluginSelection = Field(default_factory=PluginSelection)
    edge: EdgeSettings = Field(default_factory=EdgeSettings)
    error_mapper: ErrorMapperSettings = Field(default_factory=ErrorMapperSettings)
    event: EventSettings = Field(default_factory=EventSettings)
    event_consumer: EventConsumerSettings = Field(default_factory=EventConsumerSettings)
    exporter: PluginSelection = Field(default_factory=PluginSelection)
    fallback: FallbackSettings = Field(default_factory=FallbackSettings)
    field_type_registry: PluginSelection = Field(default_factory=PluginSelection)
    file_content_search: PluginSelection = Field(default_factory=PluginSelection)
    form_validator: PluginSelection = Field(default_factory=PluginSelection)
    """表单动态校验提供者（`[form_validator]`；缺省 `local`，占位实现 `null`；10_01）。"""
    gateway: GatewaySettings = Field(default_factory=GatewaySettings)
    global_search: PluginSelection = Field(default_factory=PluginSelection)
    hash_chain: PluginSelection = Field(default_factory=PluginSelection)
    health_check_registry: PluginSelection = Field(default_factory=PluginSelection)
    help_content: PluginSelection = Field(default_factory=PluginSelection)
    help_package: HelpPackageSettings = Field(default_factory=HelpPackageSettings)
    help_coverage: HelpCoverageSettings = Field(default_factory=HelpCoverageSettings)
    http_client: PluginSelection = Field(default_factory=PluginSelection)
    i18n_cache_region: PluginSelection = Field(default_factory=PluginSelection)
    i18n_options: I18nSettings = Field(default_factory=I18nSettings, validation_alias="i18n")
    """国际化缓存参数（TOML 段 `[i18n]`；字段名不叫 `i18n` 以免与命名空间歧义）。"""
    icon_registry: PluginSelection = Field(default_factory=PluginSelection)
    idempotency: PluginSelection = Field(default_factory=PluginSelection)
    identity_provider: IdentityProviderSettings = Field(default_factory=IdentityProviderSettings)
    idp_manage: IdpManageSettings = Field(default_factory=IdpManageSettings)
    idp_state_store: PluginSelection = Field(default_factory=PluginSelection)
    importer: PluginSelection = Field(default_factory=PluginSelection)
    llm_provider: PluginSelection = Field(default_factory=PluginSelection)
    locale_registry: PluginSelection = Field(default_factory=PluginSelection)
    login: LoginSettings = Field(default_factory=LoginSettings)
    mail: MailSettings = Field(default_factory=MailSettings)
    masking: PluginSelection = Field(default_factory=PluginSelection)
    metrics: PluginSelection = Field(default_factory=PluginSelection)
    multipart_upload: PluginSelection = Field(default_factory=PluginSelection)
    notifier: PluginSelection = Field(default_factory=PluginSelection)
    notification_center: PluginSelection = Field(default_factory=PluginSelection)
    notification_preference: PluginSelection = Field(default_factory=PluginSelection)
    oauth_server: PluginSelection = Field(default_factory=PluginSelection)
    oidc_provider: OidcProviderSettings = Field(default_factory=OidcProviderSettings)
    option_set_registry: PluginSelection = Field(default_factory=PluginSelection)
    outbox: OutboxSettings = Field(default_factory=OutboxSettings)
    outbox_store: PluginSelection = Field(default_factory=PluginSelection)
    password_policy: PluginSelection = Field(default_factory=PluginSelection)
    password_hasher: PluginSelection = Field(default_factory=PluginSelection)
    password_reset: PasswordResetSettings = Field(default_factory=PasswordResetSettings)
    permission: PermissionSettings = Field(default_factory=PermissionSettings)
    preference: PluginSelection = Field(default_factory=PluginSelection)
    print_exporter: PluginSelection = Field(default_factory=PluginSelection)
    print_render: PrintRenderSettings = Field(default_factory=PrintRenderSettings, validation_alias="print")
    print_template: PluginSelection = Field(default_factory=PluginSelection)
    query_provider_registry: PluginSelection = Field(default_factory=PluginSelection)
    query_scheme_store: PluginSelection = Field(default_factory=PluginSelection)
    rate_limiter: PluginSelection = Field(default_factory=PluginSelection)
    realtime_publisher: PluginSelection = Field(default_factory=PluginSelection)
    replay_guard: PluginSelection = Field(default_factory=PluginSelection)
    resource_acl: ResourceAclSettings = Field(default_factory=ResourceAclSettings)
    scope_checker: PluginSelection = Field(default_factory=PluginSelection)
    scope_resolver: ScopeResolverSettings = Field(default_factory=ScopeResolverSettings)
    search_index: PluginSelection = Field(default_factory=PluginSelection)
    secret_cipher: SecretCipherSettings = Field(default_factory=SecretCipherSettings)
    service_client: ServiceClientSettings = Field(default_factory=ServiceClientSettings)
    service_token: ServiceTokenSettings = Field(default_factory=ServiceTokenSettings)
    session: SessionSettings = Field(default_factory=SessionSettings)
    session_security: PluginSelection = Field(default_factory=PluginSelection)
    session_store: PluginSelection = Field(default_factory=PluginSelection)
    sharding: ShardingSettings = Field(default_factory=ShardingSettings)
    sms: SmsSettings = Field(default_factory=SmsSettings)
    sso: SsoSettings = Field(default_factory=SsoSettings)
    storage: PluginSelection = Field(default_factory=PluginSelection)
    task: PluginSelection = Field(default_factory=PluginSelection)
    task_scheduler: TaskSchedulerSettings = Field(default_factory=TaskSchedulerSettings)
    jobs: JobSettings = Field(default_factory=JobSettings)
    """异步作业中心运行参数（TOML 段 `[jobs]`）。"""
    tenant_membership: TenantMembershipSettings = Field(default_factory=TenantMembershipSettings)
    tenant_module: TenantModuleSettings = Field(default_factory=TenantModuleSettings)
    tenant_guard: TenantGuardSettings = Field(default_factory=TenantGuardSettings)
    tenant_resources: TenantResourcesSettings = Field(default_factory=TenantResourcesSettings)
    tenant_quota: TenantQuotaSettings = Field(default_factory=TenantQuotaSettings)
    platform_tenant: PlatformTenantSettings = Field(default_factory=PlatformTenantSettings)
    tenant_self_service: PluginSelection = Field(default_factory=PluginSelection)
    token_codec: PluginSelection = Field(default_factory=PluginSelection)
    token_verifier: PluginSelection = Field(default_factory=PluginSelection)
    tracer: TracerSettings = Field(default_factory=TracerSettings)
    transaction_manager: TransactionManagerSettings = Field(default_factory=TransactionManagerSettings)
    translator: PluginSelection = Field(default_factory=PluginSelection)
    user_token: UserTokenSettings = Field(default_factory=UserTokenSettings)
    webhook_sender: PluginSelection = Field(default_factory=PluginSelection)
    workflow_engine: PluginSelection = Field(default_factory=PluginSelection)
    engine_factory: PluginSelection = Field(default_factory=PluginSelection)
    session_factory: PluginSelection = Field(default_factory=PluginSelection)
    id_generator: PluginSelection = Field(default_factory=PluginSelection)

    if TYPE_CHECKING:
        # 仅类型检查期：真实初始化由 pydantic-settings 从多源装配，运行时字段键由源提供；
        # 该存根避免严格模式把「必填模型字段」误判为构造必传实参。
        def __init__(self, **data: Any) -> None: ...

    @model_validator(mode="after")
    def _align_redis_key_prefix(self) -> Settings:
        """把配置中带 ``bms:`` 缺省前缀的键字段对齐到生效 ``[redis].key_prefix``。

        Returns:
            Settings: 自身。
        """
        prefix = self.redis.key_prefix.strip() or DEFAULT_KEY_PREFIX
        self.redis.key_prefix = prefix
        if prefix == DEFAULT_KEY_PREFIX:
            return self
        anchors: ConcurrentStableList[tuple[object, str]] = ConcurrentStableList(
            (
                (self.task_scheduler, "queue_key"),
                (self.task_scheduler, "change_channel"),
                (self.jobs, "change_channel"),
                (self.transaction_manager, "leader_lock_key"),
            )
        )
        old = f"{DEFAULT_KEY_PREFIX}:"
        for section, field in anchors:
            value = str(getattr(section, field))
            if value.startswith(old):
                setattr(section, field, f"{prefix}:{value[len(old) :]}")
        return self

    @classmethod
    def settings_customise_sources(  # pyright: ignore[reportIncompatibleMethodOverride]  # 08_05：注解落集合类，值形态由契约/外部决定
        cls,
        settings_cls: type[PydanticBaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> ConcurrentStableList[PydanticBaseSettingsSource]:
        """组装配置源（高 → 低：生效环境 → 入参 → 环境变量 → .env → 环境覆盖 → 基线）。

        Args:
            settings_cls: Settings 类。
            init_settings: 显式入参源。
            env_settings: 进程环境变量源。
            dotenv_settings: `.env` 源。
            file_secret_settings: 密钥目录源。

        Returns:
            tuple: 配置源元组（靠前优先）。
        """
        env = _resolve_environment()
        overlay = _config_dir() / f"config.{env}.toml"
        files = [_config_dir() / _BASE_CONFIG] + ([overlay] if overlay.is_file() else [])
        return ConcurrentStableList(
            (
                _EnvSelectorSource(settings_cls, env),
                init_settings,
                env_settings,
                dotenv_settings,
                file_secret_settings,
                TomlConfigSettingsSource(settings_cls, toml_file=files, deep_merge=True),
            )
        )


def _summarize(error: ValidationError) -> str:
    """汇总校验错误（仅键路径与原因，不含键值）。

    Args:
        error: Pydantic 校验异常。

    Returns:
        str: 逐条「键路径：原因」的汇总文本。
    """
    lines: ConcurrentStableList[str] = ConcurrentStableList()
    for item in error.errors():
        path = ".".join(str(part) for part in item["loc"]) or "(根)"
        lines.add(f"{path}：{item['msg']}")
    return "配置校验失败：" + "；".join(lines)


def load_settings() -> Settings:
    """读取并校验配置（缺必填键 / 类型取值非法 / 未知键 → 启动失败并指出键名）。

    Returns:
        Settings: 应用配置。

    Raises:
        ConfigError: 校验失败。
    """
    try:
        return Settings()
    except ValidationError as exc:
        raise ConfigError(_summarize(exc)) from exc


@lru_cache(maxsize=1)
def _cached_settings() -> Settings:
    """取默认配置单例（未指定服务键时的唯一实例）。

    Returns:
        Settings: 应用配置单例。
    """
    return load_settings()


def _clear_settings_cache() -> None:
    """清空配置缓存（测试隔离用；与原先 `lru_cache` 的 `cache_clear` 同义）。"""
    _cached_settings.cache_clear()


class _SettingsProvider(BaseFrameworkObject):
    """配置取值入口：可调用取配置，并保留 `cache_clear`（既有测试隔离调用点不变）。

    为什么不用函数：`get_settings.cache_clear()` 在测试基座与各服务夹具里被大量调用；
    改为普通函数后该属性不存在。

    `__name__` 必须显式给：FastAPI 的 `Depends(get_settings)` 取 `call.__name__` 做依赖标识，
    实例缺该属性会在构依赖时 `AttributeError`（表现为接口 500）。
    """

    __name__ = "get_settings"
    __qualname__ = "get_settings"
    __module__ = __name__

    def __call__(self) -> Settings:
        """取应用配置。

        Returns:
            Settings: 应用配置。
        """
        return _cached_settings()

    def cache_clear(self) -> None:
        """清空全部配置缓存。"""
        _clear_settings_cache()


get_settings = _SettingsProvider()


def validate_startup(settings: Settings) -> None:
    """启动期补充校验与接线（lifespan 调用）。

    WorkerId 接线分两段（03_06）：本函数先按 `[app].worker_id` 落地（保证「注册关闭」路径与
    测试隔离仍按配置生效），随后由 `worker_id_registry` 装配取号覆盖；生产「未取到号（仍为 0）」
    的拒启改由 `bms_core.workerid.ensure_worker_id_ready` 在注册完成后判定。

    Args:
        settings: 应用配置。

    Raises:
        ConfigError: 生产环境缺少必要密钥，或开启了开发态专用开关。
    """
    if settings.app.env == "prod" and not settings.security.secret_key:
        raise ConfigError("生产环境必须提供 security.secret_key（BMS_SECURITY__SECRET_KEY）")
    if settings.app.env == "prod" and settings.tenant.dev_override_tenant:
        raise ConfigError("生产环境不得启用 [tenant].dev_override_tenant（开发态显式租户覆盖，仅在 dev / test 生效）")
    from bms_core.core.id import id_generator

    id_generator.reconfigure(settings.app.worker_id)
