"""租户独立库路由与批量迁移演练（阶段十三 `02_04`；可重复执行、自动清理）。

用法（从 `backend` 目录执行，使用仓内 venv）：

```bash
# 仅 SQLite 临时库（缺省，秒级自检；临时 SQLite 文件落工作区根 tmp/drill_tenant_routing/<随机>/）
uv run python -m ops.drill_tenant_routing
uv run python -m ops.drill_tenant_routing --engine sqlite --dry-run
uv run python -m ops.drill_tenant_routing --engine sqlite --report ../../tmp/02_04_drill_sqlite.json

# 三库真实临时库（管理连接串只经环境变量注入，不写死、不落盘、不输出）
export BMS_DRILL_MYSQL_ADMIN_URL='mysql+aiomysql://root:<password>@<host>:<port>'
export BMS_DRILL_POSTGRES_ADMIN_URL='postgresql+psycopg://postgres:<password>@<host>:<port>/postgres'
export BMS_DRILL_DM8_ADMIN_URL='dm+dmPython://SYSDBA:<password>@<host>:<port>'
uv run python -m ops.drill_tenant_routing --engine all --require-all --report ../../tmp/02_04_drill_all.json
```

口径见《[租户独立库路由与批量迁移演练说明](../../bms文档/资料/开发服务器/linux/租户独立库路由与批量迁移演练说明.md)》与详细设计：

- **复用既有编排**：建库走 `ops.provision_tenant`，分链建表走
  `ops.migrate_tenants.build_tasks` + `ops.init_schema.run_tasks`，批量迁移走
  `ops.migrate_tenants.build_tasks` + `run_tasks`，库键 / 库名 / 表集全部由既有单一来源派生；
  不改路由、拓扑、模型、迁移机制与既有 ops 行为。
- **目标矩阵**：全部启用服务 × 固定演练租户 `demo` / `acme` + 归档库（当前 34 个目标）；
  临时库名前缀 `bms_test_drill_<本次随机8位>`（经 `[database].name_prefix` 注入），预检存在即拒、
  结束（含失败）按本次清单逐个 drop 并复核无残留，不触碰既有 `bms_test_*` 常驻测试库。
- **演练阶段**：预检 → 建库 → 分链建表首跑 / 幂等重跑 → 批量迁移首跑 / 幂等重跑（当前无迁移脚本，
  逐链「无脚本（跳过）」）→ 单库失败不中断汇总 → 租户隔离与数据所有权冒烟 → 清理。
- **冒烟**：路由区分、demo 探针行 acme 不可见、跨单元取引擎 `DataOwnershipError`（10008）、
  轻量直调 `require_auth` 验证跨租户访问被拒（不起业务服务）。
- **输出**：控制台脱敏摘要 + 可选 `--report` JSON；任何输出不含密码与原始管理连接串；
  `--dry-run` 不建连、不建目录、不写报告。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.engine import URL, make_url
from starlette.requests import Request

from bms_core.api.base import require_auth
from bms_core.config.models import SysConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings, get_settings
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import AuthError, ConfigError, DataOwnershipError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.admin import create_database, database_exists, drop_database, resolve_target
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import archive_database_name, build_platform_db_key, build_tenant_db_key
from bms_core.db.migration import MigrationSeries
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import session_scope
from bms_core.db.tenant import TenantContext
from bms_core.edge.base import EdgeIdentity
from bms_core.services.module_registry import enabled_service_keys
from bms_core.tenant.registry import TenantRef
from ops import init_schema, migrate_tenants, provision_tenant
from ops.migrate_tenants import MigrationSummary, MigrationTask

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

ENGINE_SQLITE = "sqlite"
ENGINE_MYSQL = "mysql"
ENGINE_POSTGRES = "postgres"
ENGINE_DM8 = "dm8"
ENGINE_ALL = "all"
ENGINE_CHOICES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (ENGINE_SQLITE, ENGINE_MYSQL, ENGINE_POSTGRES, ENGINE_DM8, ENGINE_ALL)
)
REAL_ENGINES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList((ENGINE_MYSQL, ENGINE_POSTGRES, ENGINE_DM8))
"""真实库引擎（顺序固定，--engine all 时按此顺序执行）。"""

ADMIN_URL_ENV: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
    {
        ENGINE_MYSQL: "BMS_DRILL_MYSQL_ADMIN_URL",
        ENGINE_POSTGRES: "BMS_DRILL_POSTGRES_ADMIN_URL",
        ENGINE_DM8: "BMS_DRILL_DM8_ADMIN_URL",
    }
)
"""真实库管理连接串环境变量名（仅环境变量注入，不读配置文件与本地凭据文件）。"""

_BACKENDS: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenList[str]] = ConcurrentStableFrozenDict(
    {
        ENGINE_MYSQL: ConcurrentStableFrozenList(("mysql",)),
        ENGINE_POSTGRES: ConcurrentStableFrozenList(("postgresql",)),
        ENGINE_DM8: ConcurrentStableFrozenList(("dm", "dmxa")),
    }
)
"""各引擎允许的后端名（按 `make_url(url).get_backend_name()`）。"""

_DRIVERS: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
    {
        ENGINE_MYSQL: "mysql+aiomysql",
        ENGINE_POSTGRES: "postgresql+psycopg",
        ENGINE_DM8: "dm+dmPython",
    }
)
"""各引擎归一的驱动名（管理连接串与目标模板同源；达梦引擎层再归一 `dmxa`）。"""

DRILL_TENANTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("demo", "acme"))
"""固定演练租户编码（与既有测试租户集一致）。"""

DRILL_TENANT_SERVICE: str = "platform"
"""隔离冒烟使用的当前服务 / 部署单元标识（与服务目录平台服务一致）。"""

PREFIX_ROOT = "bms_test_drill"
"""临时库名前缀根（实际前缀为 `bms_test_drill_<8位随机>`，满足 `bms_test` 前缀要求且不撞常驻测试库）。"""

_TOKEN_PATTERN = re.compile(r"^[0-9a-f]{8}$")
_DEFAULT_WORKDIR_NAME = "drill_tenant_routing"
_DEFAULT_PROBE_TABLE = "sys_config"
_NOOP = "未执行"
_FAILED_SCHEMA_LABEL = "drill-fail-schema"
_FAILED_MIGRATE_LABEL = "drill-fail-migrate"


@dataclass(frozen=True)
class DrillStage(BaseValueObject):
    """演练单阶段结果。"""

    name: str
    status: str
    summary: str
    elapsed_ms: int

    def as_payload(self) -> object:
        """转可 JSON 序列化结构。

        Returns:
            object: 内置 dict / 标量。
        """
        return {"name": self.name, "status": self.status, "summary": self.summary, "elapsed_ms": self.elapsed_ms}


@dataclass(frozen=True)
class DrillEngineReport(BaseValueObject):
    """单引擎演练报告。"""

    engine: str
    status: str
    prefix: str
    target_count: int
    stages: ConcurrentStableFrozenList[DrillStage]
    cleanup: str
    error: str
    elapsed_ms: int

    def as_payload(self) -> object:
        """转可 JSON 序列化结构。

        Returns:
            object: 内置 dict / 列表。
        """
        return {
            "engine": self.engine,
            "status": self.status,
            "prefix": self.prefix,
            "target_count": self.target_count,
            "stages": [stage.as_payload() for stage in self.stages],
            "cleanup": self.cleanup,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class DrillRunReport(BaseValueObject):
    """一次演练汇总报告。"""

    token: str
    prefix: str
    engine_option: str
    elapsed_ms: int
    exit_code: int
    engines: ConcurrentStableFrozenList[DrillEngineReport]

    def as_payload(self) -> object:
        """转可 JSON 序列化结构。

        Returns:
            object: 内置 dict / 列表。
        """
        return {
            "token": self.token,
            "prefix": self.prefix,
            "engine_option": self.engine_option,
            "elapsed_ms": self.elapsed_ms,
            "exit_code": self.exit_code,
            "engines": [engine.as_payload() for engine in self.engines],
        }


@dataclass(frozen=True)
class EnginePlan(BaseValueObject):
    """引擎执行计划（可执行 / 未配置跳过）。"""

    engine: str
    admin_url: str = ""
    runnable: bool = True
    reason: str = ""


class _NoopSessionStore(BaseFrameworkObject):
    """`require_auth` 会话存储占位：跨租户校验在会话读取前即拒绝，不触达真实存储。"""

    async def save(self, session_id: str, payload: object, *, tenant: str | None = None, ttl: int = 0) -> None:
        """空实现。"""
        del session_id, payload, tenant, ttl

    async def load(self, session_id: str, *, tenant: str | None = None) -> object:
        """空实现（不应被调用）。"""
        del session_id, tenant
        return None

    async def delete(self, session_id: str, *, tenant: str | None = None) -> None:
        """空实现。"""
        del session_id, tenant


class _FailingSeries(BaseFrameworkObject):
    """迁移编排故障注入用清单占位（不落迁移脚本、不改仓库；仅触发既有异常捕获分支）。"""

    name: str = "drill_fail:failing"

    @property
    def version_location(self) -> Path:
        """访问即抛错（模拟清单版本目录不可读 / 清单执行异常）。

        Raises:
            RuntimeError: 恒抛。
        """
        raise RuntimeError("演练注入：模拟清单版本目录读取失败")


def _default_workdir() -> Path:
    """缺省演练目录：工作区根 `tmp/drill_tenant_routing`（bms 仓根上一级）。

    Returns:
        Path: 缺省工作目录。
    """
    repo_root = Path(__file__).resolve().parents[2]
    return repo_root.parent / "tmp" / _DEFAULT_WORKDIR_NAME


def _elapsed_ms(start: float) -> int:
    """自起点起耗时毫秒数。

    Args:
        start: `time.perf_counter()` 起点。

    Returns:
        int: 毫秒数（非负）。
    """
    return max(0, int((time.perf_counter() - start) * 1000))


def _token_type(value: str) -> str:
    """校验显式 `--token` 形态（8 位小写十六进制）。

    Args:
        value: 命令行值。

    Returns:
        str: 合法值。

    Raises:
        argparse.ArgumentTypeError: 形态非法。
    """
    if not _TOKEN_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError("--token 须为 8 位小写十六进制（如 1a2b3c4d）")
    return value


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(
        description="租户独立库路由与批量迁移演练（临时库自动创建 / 清理；bms_test 前缀随机命名）"
    )
    parser.add_argument(
        "--engine",
        default=ENGINE_SQLITE,
        choices=ENGINE_CHOICES,
        help="演练引擎：sqlite（缺省）/ mysql / postgres / dm8 / all",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="--engine all 时缺任一真实库管理连接串即失败退出 1（严格模式）",
    )
    parser.add_argument("--report", default="", help="可选：JSON 报告写入路径（不含凭据）")
    parser.add_argument("--dry-run", action="store_true", help="仅打印引擎计划与矩阵规模，不建连、不建目录 / 库")
    parser.add_argument("--workdir", default="", help="SQLite 临时目录父目录（缺省工作区根 tmp/drill_tenant_routing）")
    parser.add_argument(
        "--token", type=_token_type, default=None, help="本次随机后缀（8 位小写十六进制，缺省随机生成）"
    )
    return parser


def _parse_admin_url(engine: str, admin_url: str) -> URL:
    """解析并校验真实库管理连接串（归一驱动名，不回显连接串 / 密码）。

    Args:
        engine: 引擎标识（mysql / postgres / dm8）。
        admin_url: 环境变量给出的管理连接串。

    Returns:
        URL: 归一驱动名后的 URL。

    Raises:
        ConfigError: 连接串无法解析或方言与引擎不匹配。
    """
    try:
        parsed = make_url(admin_url)
    except Exception as exc:
        raise ConfigError(f"{engine} 管理连接串无法解析（{type(exc).__name__}）") from exc
    backend = parsed.get_backend_name()
    allowed = _BACKENDS.get(engine, ConcurrentStableFrozenList())
    if backend not in allowed:
        raise ConfigError(f"{engine} 管理连接串方言不匹配：期望 {' / '.join(allowed)}，实际 {backend}")
    return parsed.set(drivername=_DRIVERS[engine])


def _build_engine_plans(engine_option: str, *, require_all: bool) -> ConcurrentStableList[EnginePlan]:
    """按 `--engine` 与 `--require-all` 构造引擎计划。

    Args:
        engine_option: `--engine` 取值。
        require_all: 是否严格模式（`all` 缺配置即失败）。

    Returns:
        ConcurrentStableList[EnginePlan]: 引擎计划列表。

    Raises:
        ConfigError: 显式真实引擎未配置连接串 / `--require-all` 缺真实库配置 / 连接串非法。
    """
    if engine_option == ENGINE_SQLITE:
        return ConcurrentStableList([EnginePlan(ENGINE_SQLITE)])
    if engine_option != ENGINE_ALL:
        env_name = ADMIN_URL_ENV[engine_option]
        admin_url = os.environ.get(env_name, "").strip()
        if not admin_url:
            raise ConfigError(f"未配置 {engine_option} 管理连接串：请注入环境变量 {env_name}")
        _parse_admin_url(engine_option, admin_url)
        return ConcurrentStableList([EnginePlan(engine_option, admin_url=admin_url)])

    plans: ConcurrentStableList[EnginePlan] = ConcurrentStableList([EnginePlan(ENGINE_SQLITE)])
    missing: ConcurrentStableList[str] = ConcurrentStableList()
    for engine in REAL_ENGINES:
        env_name = ADMIN_URL_ENV[engine]
        admin_url = os.environ.get(env_name, "").strip()
        if not admin_url:
            missing.add(env_name)
            reason = f"未配置 {env_name}（跳过）"
            plans.add(EnginePlan(engine, runnable=False, reason=reason))
            continue
        _parse_admin_url(engine, admin_url)
        plans.add(EnginePlan(engine, admin_url=admin_url))
    if require_all and missing:
        raise ConfigError("严格模式（--require-all）缺少真实库管理连接串：" + "、".join(missing))
    return plans


def _admin_templates(engine: str, admin_url: str, prefix: str) -> tuple[str, str, str]:
    """由管理连接串派生平台 / 租户模板、归档 URL 与分字段密码。

    Args:
        engine: 引擎标识。
        admin_url: 管理连接串。
        prefix: 本次库名前缀。

    Returns:
        tuple[str, str, str]: （平台 / 租户 URL 模板、归档库 URL、密码）。
    """
    parsed = _parse_admin_url(engine, admin_url)
    password = parsed.password or ""
    base = parsed._replace(password=None)  # pyright: ignore[reportPrivateUsage]  # SQLAlchemy 清空密码无公开方法
    template = base._replace(database="{database}").render_as_string(hide_password=False)  # pyright: ignore[reportPrivateUsage]
    archive_name = archive_database_name(prefix=prefix)
    archive_url = base._replace(database=archive_name).render_as_string(hide_password=False)  # pyright: ignore[reportPrivateUsage]
    return template, archive_url, password


def _environment_updates(engine: str, admin_url: str, prefix: str, sqlite_dir: Path) -> ConcurrentStableDict[str, str]:
    """构造本次引擎的 `BMS_*` 配置覆盖（只覆盖数据库目标与当前服务，不改其它配置）。

    Args:
        engine: 引擎标识。
        admin_url: 真实库管理连接串（SQLite 时为占位空串）。
        prefix: 本次临时库名前缀。
        sqlite_dir: SQLite 本引擎临时目录。

    Returns:
        ConcurrentStableDict[str, str]: 环境变量键值更新。
    """
    updates: ConcurrentStableDict[str, str] = ConcurrentStableDict(
        {"BMS_APP__SERVICE": DRILL_TENANT_SERVICE, "BMS_DATABASE__NAME_PREFIX": prefix}
    )
    if engine == ENGINE_SQLITE:
        archive_name = archive_database_name(prefix=prefix)
        updates.set("BMS_DATABASE__SQLITE_DIR", str(sqlite_dir))
        updates.set("BMS_DATABASE__PLATFORM__URL_TEMPLATE", "sqlite+aiosqlite:///./{database}.db")
        updates.set("BMS_DATABASE__TENANTS__URL_TEMPLATE", "sqlite+aiosqlite:///./{database}.db")
        updates.set("BMS_DATABASE__ARCHIVE__URL", f"sqlite+aiosqlite:///./{archive_name}.db")
        for target in ("PLATFORM", "TENANTS", "ARCHIVE"):
            updates.set(f"BMS_DATABASE__{target}__PASSWORD", "")
        return updates
    template, archive_url, password = _admin_templates(engine, admin_url, prefix)
    updates.set("BMS_DATABASE__PLATFORM__URL_TEMPLATE", template)
    updates.set("BMS_DATABASE__TENANTS__URL_TEMPLATE", template)
    updates.set("BMS_DATABASE__ARCHIVE__URL", archive_url)
    for target in ("PLATFORM", "TENANTS", "ARCHIVE"):
        updates.set(f"BMS_DATABASE__{target}__PASSWORD", password)
    return updates


@contextmanager
def _drill_environment(updates: ConcurrentStableDict[str, str]) -> Generator[None]:
    """临时应用 `BMS_*` 环境变量并刷新配置缓存；退出时恢复原值并再次刷新。

    Args:
        updates: 待设置的环境变量键值。

    Yields:
        None: 在覆盖生效期内执行。
    """
    previous: ConcurrentStableDict[str, str | None] = ConcurrentStableDict()
    for key, value in updates.items():
        previous.set(key, os.environ.get(key))
        os.environ[key] = value
    get_settings.cache_clear()
    try:
        yield
    finally:
        for key, old_value in previous.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value
        get_settings.cache_clear()


def _planned_tasks() -> ConcurrentStableList[MigrationTask]:
    """按当前注入配置派生本引擎 34 个目标（全启用服务 × demo/acme + 归档库）。

    Returns:
        ConcurrentStableList[MigrationTask]: 目标矩阵（含已解析 URL 与标签）。

    Raises:
        ConfigError: 服务目录无启用服务或目标矩阵为空。
    """
    units = enabled_service_keys()
    if not units:
        raise ConfigError("服务目录无已启用服务，无法派生演练矩阵")
    tenants = ConcurrentStableList(TenantRef(code=code, db_basis=code) for code in DRILL_TENANTS)
    tasks = migrate_tenants.unit_tasks(
        ConcurrentStableList(units),
        tenants,
        settings=get_settings(),
        include_platform=True,
        include_tenants=True,
        include_archive=True,
    )
    if not tasks:
        raise ConfigError("演练目标矩阵为空")
    return tasks


def _count_datasources(tasks: ConcurrentStableList[MigrationTask]) -> tuple[int, int, int]:
    """统计目标矩阵中平台服务库 / 服务租户库 / 归档库数量。

    Args:
        tasks: 目标矩阵。

    Returns:
        tuple[int, int, int]: （平台服务库数、服务租户库数、归档库数）。
    """
    platform_count = 0
    tenant_count = 0
    archive_count = 0
    for task in tasks:
        if task.datasource == "platform":
            platform_count += 1
        elif task.datasource == "tenant":
            tenant_count += 1
        else:
            archive_count += 1
    return platform_count, tenant_count, archive_count


def _matrix_args() -> argparse.Namespace:
    """批量编排矩阵参数（全目标 / 两个固定演练租户）。

    Returns:
        argparse.Namespace: 兼容 `migrate_tenants.build_tasks` 的命名空间。
    """
    return migrate_tenants.build_parser().parse_args(["--target", "all", "--code", "demo", "--code", "acme"])


def _sanitize_exception(exc: Exception, secrets_list: ConcurrentStableFrozenList[str]) -> str:
    """异常文本脱敏并截断（隐藏已知管理密码，避免连接串密码进入输出）。

    Args:
        exc: 异常。
        secrets_list: 需要替换的敏感串列表。

    Returns:
        str: 脱敏后的异常摘要（最多 200 字符）。
    """
    text = f"{type(exc).__name__}: {exc}"
    for secret in secrets_list:
        if secret:
            text = text.replace(secret, "***")
    return text[:200]


def _mask_url(url: str) -> str:
    """脱敏连接串（隐藏密码）。

    Args:
        url: 连接串。

    Returns:
        str: 脱敏连接串。
    """
    return make_url(url).render_as_string(hide_password=True)


class _EngineDrill(BaseFrameworkObject):
    """单引擎演练执行器：按阶段执行并按本次目标清理。"""

    def __init__(self, plan: EnginePlan, *, workdir: Path, token: str) -> None:
        """初始化。

        Args:
            plan: 引擎计划。
            workdir: 演练父目录（SQLite 在其下建 `<token>/`）。
            token: 本次随机后缀。
        """
        self.plan = plan
        self.engine = plan.engine
        self.workdir = workdir
        self.token = token
        self.prefix = f"{PREFIX_ROOT}_{token}"
        self.sqlite_dir = workdir / token
        self.stages: ConcurrentStableList[DrillStage] = ConcurrentStableList()
        self.tasks: ConcurrentStableList[MigrationTask] = ConcurrentStableList()
        self._first_schema_created = 0
        self._first_schema_existing = 0
        self._last_migration_tasks: ConcurrentStableList[MigrationTask] = ConcurrentStableList()
        self._namespace_ready = False
        self._failed = False
        self._error = ""
        self._cleanup_summary = _NOOP
        self._secrets: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
        if plan.admin_url:
            parsed = _parse_admin_url(plan.engine, plan.admin_url)
            if parsed.password:
                self._secrets = ConcurrentStableFrozenList((parsed.password,))

    async def execute(self) -> DrillEngineReport:
        """执行本引擎全部阶段并返回报告（含清理）。

        Returns:
            DrillEngineReport: 引擎演练报告。
        """
        started = time.perf_counter()
        if not self.plan.runnable:
            return DrillEngineReport(
                engine=self.engine,
                status="skipped",
                prefix="",
                target_count=0,
                stages=ConcurrentStableFrozenList(),
                cleanup=_NOOP,
                error=self.plan.reason,
                elapsed_ms=_elapsed_ms(started),
            )
        try:
            updates = _environment_updates(self.engine, self.plan.admin_url, self.prefix, self.sqlite_dir)
        except Exception as exc:
            message = _sanitize_exception(exc, self._secrets)
            self._failed = True
            self._error = message
            self.stages.add(DrillStage("准备（配置解析）", "failed", f"失败：{message}", _elapsed_ms(started)))
            self._cleanup_summary = "未准备（无本次目标）"
            return self._build_report(started)

        with _drill_environment(updates):
            try:
                await self._run_phases()
            finally:
                await self._run_cleanup()
        return self._build_report(started)

    def _build_report(self, started: float) -> DrillEngineReport:
        """构造引擎报告。

        Args:
            started: 起点时间戳。

        Returns:
            DrillEngineReport: 引擎报告。
        """
        status = "failed" if self._failed else "passed"
        return DrillEngineReport(
            engine=self.engine,
            status=status,
            prefix=self.prefix,
            target_count=len(self.tasks),
            stages=ConcurrentStableFrozenList(self.stages),
            cleanup=self._cleanup_summary,
            error=self._error,
            elapsed_ms=_elapsed_ms(started),
        )

    async def _run_phases(self) -> None:
        """按序执行各演练阶段；首个失败后其余阶段标跳过。"""
        phases: ConcurrentStableList[tuple[str, Callable[[], Any]]] = ConcurrentStableList(
            (
                ("准备（配置注入与命名空间预检）", self._prepare),
                ("建库（provision_tenant + 归档库）", self._provision),
                ("分链建表首跑（init_schema）", self._schema_first),
                ("分链建表幂等重跑（init_schema）", self._schema_rerun),
                ("批量迁移首跑（migrate_tenants）", self._migrate_first),
                ("批量迁移幂等重跑（migrate_tenants）", self._migrate_rerun),
                ("单库失败不中断（init_schema + migrate_tenants）", self._failure_isolation),
                ("租户隔离与数据所有权冒烟", self._isolation_smoke),
            )
        )
        ok = True
        for name, action in phases:
            if not ok:
                self.stages.add(DrillStage(name, "skipped", "前置阶段失败（跳过）", 0))
                continue
            stage_started = time.perf_counter()
            try:
                summary = await action()
            except Exception as exc:
                message = _sanitize_exception(exc, self._secrets)
                self.stages.add(DrillStage(name, "failed", f"失败：{message}", _elapsed_ms(stage_started)))
                self._failed = True
                self._error = message
                ok = False
            else:
                self.stages.add(DrillStage(name, "passed", summary, _elapsed_ms(stage_started)))

    async def _prepare(self) -> str:
        """准备阶段：派生目标矩阵并预检命名空间无冲突。

        Returns:
            str: 阶段摘要。

        Raises:
            ConfigError: 临时目标已存在（拒绝覆盖或清理他人对象）。
        """
        self.tasks = _planned_tasks()
        planned_count = len(self.tasks)
        platform_count, tenant_count, archive_count = _count_datasources(self.tasks)
        existing: ConcurrentStableList[str] = ConcurrentStableList()
        for task in self.tasks:
            if await database_exists(resolve_target(task.url)):
                existing.add(task.label)
        if existing:
            raise ConfigError(f"临时目标已存在，拒绝覆盖或清理他人对象：{', '.join(existing)}")
        self._namespace_ready = True
        return (
            f"目标 {planned_count} 个（平台服务库 {platform_count} / 服务租户库 {tenant_count} / "
            f"归档库 {archive_count}），命名空间无冲突"
        )

    async def _provision(self) -> str:
        """建库阶段：`ops.provision_tenant` 建平台 / 服务租户库 + 归档库建库。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 建库返回失败或归档库非新建。
        """
        args = provision_tenant.build_parser().parse_args(["--code", "demo", "--code", "acme"])
        code = await provision_tenant.run(args)
        if code != 0:
            raise RuntimeError("ops.provision_tenant 返回失败（退出码 1）")
        archive_tasks = ConcurrentStableList(task for task in self.tasks if task.datasource == "archive")
        if not archive_tasks:
            raise RuntimeError("目标矩阵缺少归档库任务")
        archive_task = archive_tasks[0]
        created = await create_database(resolve_target(archive_task.url))
        if not created:
            raise RuntimeError(f"归档库目标已存在（拒绝复用）：{archive_task.label}")
        platform_count, tenant_count, _archive_count = _count_datasources(self.tasks)
        return f"平台服务库 {platform_count} / 服务租户库 {tenant_count}（ops.provision_tenant 通过）；归档库 1（新建）"

    async def _schema_first(self) -> str:
        """建表首跑：复用 `build_tasks` + `ops.init_schema.run_tasks`。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 存在失败或新建表数为 0。
        """
        tasks = await migrate_tenants.build_tasks(_matrix_args())
        summary = await init_schema.run_tasks(tasks)
        init_schema.report(summary, tasks)
        if summary.failed:
            raise RuntimeError(f"建表首跑失败：{', '.join(summary.failed)}")
        expected = len(tasks)
        if len(summary.succeeded) + len(summary.skipped) != expected:
            raise RuntimeError(f"建表首跑目标计数不符：{len(summary.succeeded) + len(summary.skipped)}/{expected}")
        if summary.created <= 0:
            raise RuntimeError("建表首跑新建表数为 0")
        self._first_schema_created = summary.created
        self._first_schema_existing = summary.existing
        return (
            f"目标 {expected}：成功 {len(summary.succeeded)} / 跳过 {len(summary.skipped)} / 失败 0；"
            f"新建 {summary.created} 表 / 已存在 {summary.existing} 表"
        )

    async def _schema_rerun(self) -> str:
        """建表幂等重跑：断言新建 0 且已存在总数守恒。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 失败 / 新建非 0 / 已存在计数不守恒。
        """
        tasks = await migrate_tenants.build_tasks(_matrix_args())
        summary = await init_schema.run_tasks(tasks)
        init_schema.report(summary, tasks)
        if summary.failed:
            raise RuntimeError(f"建表重跑失败：{', '.join(summary.failed)}")
        if summary.created != 0:
            raise RuntimeError(f"建表重跑仍新建 {summary.created} 张表（不满足幂等）")
        expected_existing = self._first_schema_created + self._first_schema_existing
        if summary.existing != expected_existing:
            raise RuntimeError(f"建表重跑已存在表数不守恒：{summary.existing}/{expected_existing}")
        if len(summary.succeeded) + len(summary.skipped) != len(tasks):
            raise RuntimeError("建表重跑目标计数不符")
        return (
            f"目标 {len(tasks)}：成功 {len(summary.succeeded)} / 跳过 {len(summary.skipped)} / 失败 0；"
            f"新建 0 表 / 已存在 {summary.existing} 表（与首跑守恒）"
        )

    async def _run_migration_once(self) -> MigrationSummary:
        """执行一次全矩阵 `ops.migrate_tenants`。

        Returns:
            MigrationSummary: 执行汇总。
        """
        tasks = await migrate_tenants.build_tasks(_matrix_args())
        summary = await migrate_tenants.run_tasks(tasks)
        migrate_tenants.report(summary, tasks)
        self._last_migration_tasks = tasks
        return summary

    async def _migrate_first(self) -> str:
        """批量迁移首跑：并无迁移脚本时逐链跳过并如实记录。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 存在失败或目标计数不符。
        """
        summary = await self._run_migration_once()
        if summary.failed:
            raise RuntimeError(f"批量迁移首跑失败：{', '.join(summary.failed)}")
        total = len(self._last_migration_tasks)
        if len(summary.succeeded) + len(summary.skipped) != total:
            raise RuntimeError("批量迁移首跑目标计数不符")
        note = "（当前无迁移脚本：无脚本跳过）" if summary.succeeded == ConcurrentStableList() else ""
        return f"目标 {total}：成功 {len(summary.succeeded)} / 跳过 {len(summary.skipped)} / 失败 0{note}"

    async def _migrate_rerun(self) -> str:
        """批量迁移幂等重跑：断言无失败且无新增成功迁移。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 存在失败 / 仍有成功迁移 / 目标计数不符。
        """
        summary = await self._run_migration_once()
        if summary.failed:
            raise RuntimeError(f"批量迁移重跑失败：{', '.join(summary.failed)}")
        if summary.succeeded:
            raise RuntimeError(f"批量迁移重跑仍有 {len(summary.succeeded)} 个目标发生迁移（不满足幂等）")
        total = len(self._last_migration_tasks)
        if len(summary.succeeded) + len(summary.skipped) != total:
            raise RuntimeError("批量迁移重跑目标计数不符")
        return f"目标 {total}：成功 0 / 跳过 {len(summary.skipped)} / 失败 0（幂等重跑）"

    def _failing_schema_url(self, sample_url: str) -> str:
        """由样例平台库 URL 派生必然失败的建表目标 URL。

        Args:
            sample_url: 样例平台库连接串（含本次前缀）。

        Returns:
            str: 指向未创建库 / 模式或不存在父目录的 URL。
        """
        parsed = make_url(sample_url)
        if self.engine == ENGINE_SQLITE:
            missing_path = self.sqlite_dir / f"{self.prefix}_missing" / "probe.db"
            failing_db = str(missing_path)
        elif self.engine == ENGINE_DM8:
            failing_db = f"{self.prefix}_missing".upper()
        else:
            failing_db = f"{self.prefix}_missing"
        return parsed._replace(database=failing_db).render_as_string(hide_password=False)  # pyright: ignore[reportPrivateUsage]

    async def _failure_isolation(self) -> str:
        """单库失败不中断：分别驱动建表与迁移编排的失败汇总与继续语义。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 失败目标未按预期进入汇总或其余目标未继续处理。
        """
        schema_tasks = await migrate_tenants.build_tasks(_matrix_args())
        if not schema_tasks:
            raise RuntimeError("失败注入缺少建表任务样例")
        sample_schema = schema_tasks[0]
        failing_schema = dataclasses.replace(
            sample_schema,
            label=_FAILED_SCHEMA_LABEL,
            url=self._failing_schema_url(sample_schema.url),
            schema="",
        )
        patched_schema: ConcurrentStableList[MigrationTask] = ConcurrentStableList([sample_schema, failing_schema])
        patched_schema.extend(schema_tasks[1:])
        schema_summary = await init_schema.run_tasks(patched_schema)
        if list(schema_summary.failed) != [_FAILED_SCHEMA_LABEL]:
            raise RuntimeError(f"建表失败注入未按预期汇总：{list(schema_summary.failed)}")
        if len(schema_summary.succeeded) + len(schema_summary.skipped) != len(patched_schema) - 1:
            raise RuntimeError("建表失败注入后其余目标未继续处理")

        migration_tasks = self._last_migration_tasks
        if not migration_tasks:
            raise RuntimeError("失败注入缺少迁移任务样例")
        failing_series = cast("MigrationSeries", cast("Any", _FailingSeries()))
        failing_migrate = MigrationTask(
            unit="platform",
            datasource="platform",
            series=ConcurrentStableList([failing_series]),
            label=_FAILED_MIGRATE_LABEL,
            url=migration_tasks[0].url,
            schema="",
        )
        patched_migrate: ConcurrentStableList[MigrationTask] = ConcurrentStableList(
            [migration_tasks[0], failing_migrate]
        )
        patched_migrate.extend(migration_tasks[1:])
        migration_summary = await migrate_tenants.run_tasks(patched_migrate)
        if list(migration_summary.failed) != [_FAILED_MIGRATE_LABEL]:
            raise RuntimeError(f"迁移失败注入未按预期汇总：{list(migration_summary.failed)}")
        if len(migration_summary.succeeded) + len(migration_summary.skipped) != len(patched_migrate) - 1:
            raise RuntimeError("迁移失败注入后其余目标未继续处理")
        return (
            f"init_schema 失败目标 1 个且其余 {len(patched_schema) - 1} 个继续；"
            f"migrate_tenants 失败任务 1 个且其余 {len(patched_migrate) - 1} 个继续；均退出码 1"
        )

    async def _isolation_smoke(self) -> str:
        """租户隔离与数据所有权冒烟（路由区分 / 数据不可见 / 10008 / 跨租户拒绝）。

        Returns:
            str: 阶段摘要。

        Raises:
            RuntimeError: 任一断言不满足。
        """
        settings = get_settings()
        factory = EngineFactory(settings, allow_cross_service=False)
        registry = EngineRegistry(factory)
        try:
            demo_key = build_tenant_db_key("demo", service=DRILL_TENANT_SERVICE)
            acme_key = build_tenant_db_key("acme", service=DRILL_TENANT_SERVICE)
            demo_url = _mask_url(factory.resolve_url(demo_key))
            acme_url = _mask_url(factory.resolve_url(acme_key))
            if demo_url == acme_url:
                raise RuntimeError("租户路由未区分 demo / acme 物理库")
            probe_key = f"drill.probe.{self.token}"
            async with session_scope(registry, db_key=demo_key) as session:
                session.add(SysConfig(config_key=probe_key, name="演练探针", value=self.token))
                await session.flush()
                await session.commit()
            acme_count = await self._probe_count(registry, acme_key, probe_key)
            if acme_count != 0:
                raise RuntimeError(f"acme 库出现 demo 探针行：{acme_count}")
            demo_rows = await self._probe_values(registry, demo_key, probe_key)
            if list(demo_rows) != [self.token]:
                raise RuntimeError("demo 库探针行不可读或值不符")
            await self._assert_ownership_boundary(settings, registry)
            await self._assert_cross_tenant_rejected(settings)
        finally:
            await registry.aclose()
        return "路由区分 / 数据不可见 / 数据所有权 10008 / 跨租户访问拒绝（AuthError）四项通过"

    async def _probe_count(self, registry: EngineRegistry, db_key: str, probe_key: str) -> int:
        """统计指定租户库的探针行数（遵循异步 / 同步方言分流）。

        Args:
            registry: 引擎注册表。
            db_key: 租户库键。
            probe_key: 探针键。

        Returns:
            int: 探针行数。
        """
        async with session_scope(registry, db_key=db_key) as session:
            statement = select(func.count()).select_from(SysConfig).where(SysConfig.config_key == probe_key)
            result = await session.execute(statement)
            return int(result.scalar_one())

    async def _probe_values(self, registry: EngineRegistry, db_key: str, probe_key: str) -> ConcurrentStableList[str]:
        """读取指定租户库探针行的 value 列表。

        Args:
            registry: 引擎注册表。
            db_key: 租户库键。
            probe_key: 探针键。

        Returns:
            ConcurrentStableList[str]: value 列表（通常恰好 1 项）。
        """
        async with session_scope(registry, db_key=db_key) as session:
            statement = select(SysConfig).where(SysConfig.config_key == probe_key)
            result = await session.execute(statement)
            rows = result.scalars().all()
            return ConcurrentStableList(str(row.value) for row in rows)

    async def _assert_ownership_boundary(self, settings: Settings, registry: EngineRegistry) -> None:
        """断言运行期跨单元取引擎被拒（10008）且运维通道放行。

        Args:
            settings: 当前配置。
            registry: 运行期限定注册表。

        Raises:
            RuntimeError: 未拒绝 / 错误码不符 / 运维通道被拒。
        """
        cross_key = build_platform_db_key("tenant")
        try:
            await registry.get(cross_key)
        except DataOwnershipError as exc:
            if exc.code != ErrorCode.DATA_OWNERSHIP:
                raise RuntimeError(f"跨单元取引擎错误码不符：{exc.code}") from exc
        else:
            raise RuntimeError(f"跨单元取引擎未被拒绝：{cross_key}")
        ops_factory = EngineFactory(settings, allow_cross_service=True)
        ops_factory.validate_key(cross_key)

    async def _assert_cross_tenant_rejected(self, settings: Settings) -> None:
        """轻量直调 `require_auth` 验证跨租户来源不一致被拒（不起业务服务）。

        Args:
            settings: 当前配置对象。

        Raises:
            RuntimeError: 未抛 `AuthError`「跨租户访问被拒」。
        """
        app = SimpleNamespace(state=SimpleNamespace(tenant_source=None, settings=settings))
        resolved = TenantContext(code="acme", db_key="tenant_platform_acme", name="acme", tenant_id=22)
        identity = EdgeIdentity(subject="1", user_id=1, tenant_id="11", tenant_code="demo", session_id="sid-drill")
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/drill",
            "headers": [(b"host", b"localhost"), (b"x-tenant-id", b"acme")],
            "query_string": b"",
            "state": {"tenant": resolved, "edge_identity": identity},
            "app": app,
        }
        request = Request(cast("Any", scope))
        try:
            await require_auth(request, verifier=cast("Any", None), store=cast("Any", _NoopSessionStore()))
        except AuthError as exc:
            if "跨租户访问被拒" not in str(exc):
                raise RuntimeError(f"跨租户拒绝异常文案不符：{exc}") from exc
        else:
            raise RuntimeError("跨租户请求未被拒绝")

    async def _run_cleanup(self) -> None:
        """清理阶段（`finally` 必执行）：按本次目标 drop 并复核无残留。"""
        started = time.perf_counter()
        if not self._namespace_ready:
            summary = "未创建（不清理既有对象）" if self.tasks else "未准备（无本次目标）"
            self._cleanup_summary = summary
            self.stages.add(DrillStage("清理临时对象", "skipped", summary, _elapsed_ms(started)))
            return
        failures: ConcurrentStableList[str] = ConcurrentStableList()
        dropped = 0
        absent = 0
        try:
            for task in reversed(self.tasks):
                target = resolve_target(task.url)
                try:
                    if await database_exists(target):
                        await drop_database(target)
                        dropped += 1
                    else:
                        absent += 1
                except Exception as exc:  # 单目标清理失败继续其余目标
                    failures.add(f"{task.label}（{_sanitize_exception(exc, self._secrets)}）")
            if self.engine == ENGINE_SQLITE and self.sqlite_dir.exists():
                try:
                    shutil.rmtree(self.sqlite_dir)
                except Exception as exc:
                    failures.add(f"目录 {self.sqlite_dir.name}（{_sanitize_exception(exc, self._secrets)}）")
            leftovers: ConcurrentStableList[str] = ConcurrentStableList()
            for task in self.tasks:
                try:
                    if await database_exists(resolve_target(task.url)):
                        leftovers.add(task.label)
                except Exception as exc:
                    leftovers.add(f"{task.label}（复核异常：{type(exc).__name__}）")
            if self.engine == ENGINE_SQLITE and self.sqlite_dir.exists():
                leftovers.add(f"临时目录 {self.sqlite_dir.name}")
        except Exception as exc:  # 清理编排自身异常也要落报告并继续退出
            failures.add(_sanitize_exception(exc, self._secrets))
            leftovers = ConcurrentStableList()
        if failures or leftovers:
            detail = "；".join(failures) if failures else f"残留：{', '.join(leftovers)}"
            summary = f"失败：{detail}"
            self._cleanup_summary = summary
            self._failed = True
            self._error = summary
            self.stages.add(DrillStage("清理临时对象", "failed", summary, _elapsed_ms(started)))
            return
        summary = f"已清理 {len(self.tasks)} 个临时目标（删除 {dropped} / 不存在 {absent}）"
        self._cleanup_summary = summary
        self.stages.add(DrillStage("清理临时对象", "passed", summary, _elapsed_ms(started)))


async def _run_engine(plan: EnginePlan, *, workdir: Path, token: str) -> DrillEngineReport:
    """执行单个引擎演练。

    Args:
        plan: 引擎计划。
        workdir: 父目录。
        token: 随机后缀。

    Returns:
        DrillEngineReport: 引擎报告。
    """
    return await _EngineDrill(plan, workdir=workdir, token=token).execute()


async def run_drill(
    engine_option: str, *, require_all: bool, workdir: Path, token: str | None = None
) -> DrillRunReport:
    """执行演练（可重复调用；不写报告文件）。

    Args:
        engine_option: `--engine` 取值。
        require_all: 严格模式。
        workdir: SQLite 父目录。
        token: 可选后缀（缺省随机 8 位十六进制）。

    Returns:
        DrillRunReport: 演练汇总报告。
    """
    started = time.perf_counter()
    resolved_token = token or secrets.token_hex(4)
    plans = _build_engine_plans(engine_option, require_all=require_all)
    engines: ConcurrentStableList[DrillEngineReport] = ConcurrentStableList()
    failed = False
    for plan in plans:
        report = await _run_engine(plan, workdir=workdir, token=resolved_token)
        engines.add(report)
        if report.status == "failed":
            failed = True
    return DrillRunReport(
        token=resolved_token,
        prefix=f"{PREFIX_ROOT}_{resolved_token}",
        engine_option=engine_option,
        elapsed_ms=_elapsed_ms(started),
        exit_code=1 if failed else 0,
        engines=ConcurrentStableFrozenList(engines),
    )


def _print_plan(plans: ConcurrentStableList[EnginePlan], *, token: str, workdir: Path) -> None:
    """打印 dry-run 计划（脱敏）。

    Args:
        plans: 引擎计划列表。
        token: 本次随机后缀。
        workdir: SQLite 父目录。
    """
    units = enabled_service_keys()
    targets = len(units) * (1 + len(DRILL_TENANTS)) + 1
    prefix = f"{PREFIX_ROOT}_{token}"
    print(
        f"[drill_tenant_routing] 计划：前缀 {prefix}；"
        f"矩阵 {len(units)} 服务 × 租户 {list(DRILL_TENANTS)} + 归档库（{targets} 目标）"
    )
    for plan in plans:
        if not plan.runnable:
            print(f"[drill_tenant_routing]   {plan.engine:<8} 未配置 {ADMIN_URL_ENV[plan.engine]}（跳过）")
            continue
        if plan.engine == ENGINE_SQLITE:
            print(f"[drill_tenant_routing]   {plan.engine:<8} 临时目录 {workdir / token}（SQLite）")
        else:
            masked = _mask_url(plan.admin_url)
            print(
                f"[drill_tenant_routing]   {plan.engine:<8} 管理连接 {masked}（环境变量 {ADMIN_URL_ENV[plan.engine]}）"
            )
    print("[drill_tenant_routing] dry-run：不建连、不建目录、不写报告")


def _print_report(report: DrillRunReport) -> None:
    """打印脱敏摘要。

    Args:
        report: 演练报告。
    """
    passed = 0
    skipped = 0
    failed = 0
    for engine in report.engines:
        print(
            f"[drill_tenant_routing] {engine.engine:<8} {engine.status:<7} 目标 {engine.target_count} "
            f"清理：{engine.cleanup} 耗时 {engine.elapsed_ms}ms"
        )
        for stage in engine.stages:
            print(f"[drill_tenant_routing]   - {stage.name}：{stage.status} {stage.summary}（{stage.elapsed_ms}ms）")
        if engine.status == "passed":
            passed += 1
        elif engine.status == "skipped":
            skipped += 1
            if engine.error:
                print(f"[drill_tenant_routing]     ! {engine.error}")
        else:
            failed += 1
            if engine.error:
                print(f"[drill_tenant_routing]     ! {engine.error}")
    print(
        f"[drill_tenant_routing] 汇总：通过 {passed} / 跳过 {skipped} / 失败 {failed}；"
        f"总耗时 {report.elapsed_ms}ms；退出码 {report.exit_code}"
    )


def _write_report(path_text: str, report: DrillRunReport) -> None:
    """把报告写入 JSON 文件（不创建父目录；失败抛 ConfigError）。

    Args:
        path_text: 目标路径。
        report: 演练报告。

    Raises:
        ConfigError: 写盘失败。
    """
    path = Path(path_text)
    try:
        payload = json.dumps(report.as_payload(), ensure_ascii=False, indent=2)
        path.write_text(payload + "\n", encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"报告写入失败（{path}）：{type(exc).__name__}: {exc}") from exc
    print(f"[drill_tenant_routing] 报告已写入：{path}")


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数（缺省取系统参数）。

    Returns:
        int: 退出码（0 通过 / 1 失败）。
    """
    args = build_parser().parse_args(argv)
    try:
        token = args.token or secrets.token_hex(4)
        workdir = Path(args.workdir).expanduser() if args.workdir else _default_workdir()
        plans = _build_engine_plans(args.engine, require_all=args.require_all)
        if args.dry_run:
            _print_plan(plans, token=token, workdir=workdir)
            return 0
        report = _run_async(run_drill(args.engine, require_all=args.require_all, workdir=workdir, token=token))
        _print_report(report)
        if args.report:
            _write_report(args.report, report)
        return report.exit_code
    except ConfigError as exc:
        print(f"[drill_tenant_routing] 失败：{exc}")
        return 1


def _run_async(coroutine: Any) -> DrillRunReport:
    """运行异步演练入口（Windows 切 Selector 事件循环以支持 psycopg 异步）。

    Args:
        coroutine: 演练协程。

    Returns:
        DrillRunReport: 演练报告。
    """
    if sys.platform == "win32":
        return asyncio.run(coroutine, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coroutine)


if __name__ == "__main__":
    raise SystemExit(main())
