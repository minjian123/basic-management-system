"""pytest 公共夹具（测试体系）：配置隔离 / 平台库 / 请求上下文 / 插件注册表。

收编口径：与各 `conftest.py` 同名同语义，**存量用例零改动**；仓库 / 服务专属的差异
（`configure_token_env`、fakeredis、服务环境变量）由各自 conftest 覆写本模块夹具并追加，
不在包内依赖 `tests_support`（保证产品仓可直接复用）。
"""

import asyncio
import hashlib
import importlib
import inspect
import os
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Final, cast
from urllib.parse import quote

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import Settings, get_settings
from bms_core.core.context import (
    current_client_ip,
    current_request_id,
    current_tenant,
    current_tenant_context_var,
    current_tenant_id,
    current_trace_id,
    current_user_id,
)
from bms_core.core.exceptions import ConfigError
from bms_core.core.id import MAX_WORKER_ID, id_generator
from bms_core.db.sqlite import create_async_engine, sqlite_busy_timeout_seconds
from bms_core.db.sync import SYNC_ONLY_DIALECTS, create_sync_engine
from bms_core.permission.cache import reset_permission_cache_store
from bms_core.testing import namespace as namespace_module
from bms_core.testing.namespace import Namespace
from bms_core.testing.paths import configure_project_root, project_root

__all__ = (
    "ALL_SHARED_DB_NAMES",
    "TEST_DB_DIALECT_ENV",
    "TEST_DB_DIRNAME",
    "apply_platform_db",
    "assembled_system",
    "clear_shared_db_files",
    "clear_tenant_cache",
    "configure_project_root",
    "ensure_shared_db",
    "isolated_topology",
    "isolation_enabled",
    "isolation_notice",
    "needed_shared_databases",
    "ns",
    "platform_db",
    "postgres_db_url",
    "prepare_shared_databases",
    "project_root",
    "require_shared_db",
    "reset_plugin_registry",
    "reset_request_context",
    "resolve_fixture",
    "resolve_prepare",
    "service_settings",
    "shared_db_url",
    "shared_platform_db_url",
    "shared_platform_engine",
    "shared_tenant_db_url",
    "shared_tenant_engine",
    "shared_tenant_writable_db_url",
    "tenant_db",
    "test_db_dialect",
    "test_db_dir",
    "version_for",
    "worker_id_for_snowflake",
)


def clear_isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """删除 `BMS_` 前缀环境变量（保留 `BMS_TEST_` 前缀，供测试自身固定注入）。

    Args:
        monkeypatch: pytest monkeypatch 夹具。
    """
    for key in list(os.environ):
        if key.startswith("BMS_") and not key.startswith("BMS_TEST_"):
            monkeypatch.delenv(key, raising=False)


def worker_id_for_snowflake() -> int:
    """当前执行 worker 的雪花 WorkerId（串行 0，xdist `gw0`→1、`gw1`→2 …）。

    为什么需要：雪花 ID 的 WorkerId 缺省 0，而 `-n auto` 下多个 worker 会在**同一毫秒**各自从
    序列 0 开始生成 → 不同进程产出**相同 ID**。实测后果：跨库 2PC 用例的 XA `XID`
    （`<全局事务 ID>|<分支>` 派生）撞上另一 worker 已开的同名分支，报 MySQL `XAER_DUPID`。
    按 worker 编号错开工作节点位后，并行进程的 ID 空间互不相交。

    Returns:
        int: 0 ~ 2^40-1 的 WorkerId。
    """
    name = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(name[2:]) + 1 if name.startswith("gw") and name[2:].isdigit() else 0
    return index % (MAX_WORKER_ID + 1)


@pytest.fixture(name="bms_isolate_settings")
def isolate_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """隔离配置：清 `BMS_` 环境变量与 `.env` 读取、关闭真实 provider、重置配置单例。

    夹具名为 `bms_isolate_settings`（避免与仓库 / 服务 conftest 的 `isolate_settings` 覆盖冲突：
    后者需显式依赖本夹具以「先公共隔离、后服务追加」）。

    Args:
        monkeypatch: pytest monkeypatch 夹具。

    Yields:
        None: 用例运行期。
    """
    clear_isolated_env(monkeypatch)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    _reset_isolated_runtime(_apply_isolated_env(monkeypatch.setenv))
    yield
    get_settings.cache_clear()
    reset_permission_cache_store()


def _apply_isolated_env(setenv: Callable[[str, str], None]) -> int:
    """把测试隔离环境逐项写入给定 setter（函数级 `monkeypatch.setenv` / 模块级 `os.environ`）。

    单一实现：函数级夹具与模块级夹具都经这里写入，避免两套环境清单漂移。

    Args:
        setenv: 环境变量写入函数。

    Returns:
        int: 按 worker 注入的雪花 WorkerId（供调用方重设生成器）。
    """
    # 单库化（04-6-2）：库一律走共享测试库 / 白名单独占库的**显式 URL**，不再按 worker 派生 sqlite_dir；
    # 连接串模板同样固定关闭（dev 默认启用「每服务每租户」模板，会让显式 URL 失效）
    setenv("BMS_DATABASE__PLATFORM__URL_TEMPLATE", "")
    setenv("BMS_DATABASE__TENANTS__URL_TEMPLATE", "")
    # 可观测真实 provider 关闭：避免单元用例引入全局 TracerProvider / 导出线程与网络噪声
    setenv("BMS_METRICS__PROVIDER", "")
    setenv("BMS_TRACER__PROVIDER", "")
    # 跨服务调用 / 会话存储 / 限流真实实现关闭：单测不真实外呼、不连 Redis
    setenv("BMS_SERVICE_CLIENT__PROVIDER", "")
    setenv("BMS_SESSION_STORE__PROVIDER", "")
    setenv("BMS_RATE_LIMITER__PROVIDER", "")
    setenv("BMS_REDIS__PROVIDER", "")
    setenv("BMS_REDIS__REQUIRED", "false")
    setenv("BMS_IDEMPOTENCY__PROVIDER", "")
    setenv("BMS_CONSISTENCY_BARRIER__PROVIDER", "")
    # 事件消费运行时关闭（测试体系）：dev 环境覆盖打开真实 msg 消费，单进程测试没有消息平台对端，
    # 装配期 `BaseEventConsumerGroup.setup()` 会按组发起连接，逐个消费组等 DNS 超时（本机实测
    # `http://msg:8000` 每次 2.7s × 8 次 ≈ 21.5s，占 `test_root_returns_app_info` setup 的 86%）。
    # 只关 `enabled`、不动 `provider`：配置分层读到的实现选择仍是真实值，真实消费由
    # `tests/integration/test_event_bus_msg.py` 等专项用例显式开启。
    setenv("BMS_EVENT_CONSUMER__ENABLED", "false")
    # 事务恢复器常驻任务（05_07）：生产 leader 在共享平台账本库跑「对账 + 全表保留期清理」；
    # 测试每个工作进程各自装配一次，若仍解析为 `poll`，装配期 setup() 会跨 worker 清掉其他
    # 并行用例故意造出的超期终态行（bms#2183 实测：装配日志 handled=38 且有全表清理轮次）。
    # 与其他常驻 provider 同口径显式置 `null`；恢复器行为由专项用例直接构造覆盖。
    setenv("BMS_TRANSACTION_MANAGER__TRANSACTION_RECOVERY", "null")
    setenv("BMS_CACHE__PROVIDER", "memory")
    setenv("BMS_CAPTCHA__PROVIDER", "")
    setenv("BMS_MASKING__PROVIDER", "")
    setenv("BMS_DISTRIBUTED_LOCK__PROVIDER", "")
    # 拓扑分发关闭（2026-11-16）：分发失败改拒启后，单测没有「平台已就绪」的对端，
    # 属「本来就该关」的配置而非降级；验证分发的用例直接构造 Settings(distribute=True)。
    setenv("BMS_TOPOLOGY__DISTRIBUTE", "false")
    # 单进程测试没有平台对端：启动期目录校验显式关闭（不是容错，是「无对端」的环境配置）；
    # 校验本身由 `tests/core/test_service_catalog_startup.py` 显式开启覆盖。
    setenv("BMS_APP__VALIDATE_CATALOG_ON_STARTUP", "false")
    # 接库初始化只做一次（测试体系）：共享库结构 / 表归属登记由准备集建好，每个用例再重做一遍
    # 只会把跨进程写门排队时间翻倍（实测 1.4 秒/用例，24 路并行完全不提速）。需要验证这些启动
    # 步骤的用例显式把本开关置回 false（直接调用对应函数亦可）。
    setenv("BMS_APP__SKIP_DB_INIT", "true")
    # 运行期改表结构在测试里一律关闭（测试体系）：结构只有「数据初始化」一次机会，请求路径只写
    # 元数据等初始化补建列。测试加载的 `config.dev.toml` 把这个开关置成了 true（开发态即时建列），
    # 必须在这里显式关回去；需要真跑建列的用例只在 `own_db` 独占临时库上单点置 true。
    setenv("BMS_APP__ALLOW_RUNTIME_DDL", "false")
    # 操作审计中间件（06_01）默认关闭：单测不因每个写请求额外写发件箱（审计专项用例显式开启）
    setenv("BMS_AUDIT_LOG__ENABLED", "false")
    # 权限 / 数据范围强制占位：`get_settings()` 是进程级单例，服务套件（platform / identity）会在
    # `prepare_settings` 里把它改成 `provider = rbac`；同进程跑其他套件（含基座自身不登记数据来源的
    # 测试应用）时若沿用该残留，装配期即按「`rbac` 却无取数实现」拒启（与用例意图无关）。
    # 置空后 `resolve_plugin` 回落到 `null` 占位实现，用例结果与套件执行顺序无关；
    # 真实 RBAC 的判定口径由各服务 `tests/permission/` 专项用例自建校验器 / 数据来源覆盖。
    setenv("BMS_PERMISSION__PROVIDER", "")
    setenv("BMS_DATA_SCOPE__PROVIDER", "")
    # 并行下 WorkerId 必须按 worker 错开（缺省 0 会让多进程同毫秒生成相同雪花 ID；见
    # `worker_id_for_snowflake`）。经配置注入，lifespan 的 `validate_startup` 会据此重设生成器；
    # **同时直接重设一次**——不启应用的用例（交易 2PC 真库用例直接构造协调器）没有 lifespan，
    # 只靠配置注入会一直用 WorkerId=0，多 worker 同毫秒仍生成相同雪花 ID（派生同一 XA `xid`，
    # MySQL 报 `XAER_DUPID`；bms#1629 实测）。
    worker_id = worker_id_for_snowflake()
    setenv("BMS_APP__WORKER_ID", str(worker_id))
    # WorkerId 动态注册（03_06）在单测里关闭：注册要连 Redis 并逐用例占号，会与上面的按 worker 注入
    # 冲突（每用例一套 fakeredis，占号无意义）；注册路径由 `tests/workerid/` 专项用例显式开启覆盖。
    setenv("BMS_WORKER_ID__ENABLED", "false")
    return worker_id


def _reset_isolated_runtime(worker_id: int) -> None:
    """应用隔离环境的进程级副作用（权限缓存 / 雪花生成器 / 配置单例）。

    Args:
        worker_id: `_apply_isolated_env` 返回的 WorkerId。
    """
    # 三层权限缓存是**进程级单份**（`04-2`）：跨套件 / 跨用例共用会串味（同租户同用户同版本命中别处数据）
    reset_permission_cache_store()
    id_generator.reconfigure(worker_id)
    get_settings.cache_clear()


def apply_module_loop_scope(items: Iterable[Any], directory: Path) -> None:
    """把 `directory` 下异步用例的事件循环作用域设为模块级（装配常驻 B1 的配套）。

    为什么需要：模块级 `service_app` 让整份文件共用一个 app，异步用例必须跑在同一个循环里；
    只给 async 用例加标记，同步用例不标记，避免 pytest-asyncio 的「非 async 却带 asyncio 标记」告警。

    Args:
        items: 收集到的用例（`pytest.Item` 列表）。
        directory: 套件目录（只处理其下的用例）。
    """
    root = directory.resolve()
    for item in items:
        path = Path(str(item.path)).resolve()
        if path != root and root not in path.parents:
            continue
        if inspect.iscoroutinefunction(getattr(item, "function", None)):
            item.add_marker(pytest.mark.asyncio(loop_scope="module"))


@pytest.fixture(name="bms_isolated_env_module", scope="module")
def isolated_env_module() -> Iterator[None]:
    """模块级隔离环境：装配常驻（`service_app` 提 module 级）要求隔离先于装配就位。

    为什么需要：pytest 先建高作用域夹具，模块级 `service_app` 会比函数级 `bms_isolate_settings`
    先执行；若环境仍是真实配置，应用装配会按真实 Redis / 拓扑 / 令牌启动而拒启。

    单一实现：环境清单复用 `_apply_isolated_env`；退出时把环境与配置模型整体还原，
    不向其它模块泄漏。

    Yields:
        None: 模块运行期。
    """
    snapshot = dict(os.environ)
    previous_env_file = Settings.model_config.get("env_file")
    for key in [item for item in os.environ if item.startswith("BMS_") and not item.startswith("BMS_TEST_")]:
        del os.environ[key]
    Settings.model_config["env_file"] = None
    _reset_isolated_runtime(_apply_isolated_env(lambda key, value: os.environ.__setitem__(key, value)))
    try:
        yield
    finally:
        for key in [item for item in os.environ if item not in snapshot]:
            del os.environ[key]
        os.environ.update(snapshot)
        Settings.model_config["env_file"] = previous_env_file
        get_settings.cache_clear()
        reset_permission_cache_store()


def resolve_fixture(request: pytest.FixtureRequest, name: str) -> Any | None:
    """尝试解析指定夹具；套件未提供该夹具时返回 `None`（不报错）。

    注意：不能用 `request.fixturenames` 判断——它只含**已解析**的夹具（依赖链），
    不含「可用但尚未请求」的夹具（如仅定义在 conftest 里的 `platform_db_url`）。

    Args:
        request: pytest 夹具请求。
        name: 夹具名。

    Returns:
        Any | None: 夹具值；缺失时为 `None`。
    """
    try:
        return request.getfixturevalue(name)
    except pytest.FixtureLookupError:
        return None


def apply_platform_db(url: Any, monkeypatch: pytest.MonkeyPatch) -> bool:
    """把平台库 URL 注入 `BMS_DATABASE__PLATFORM__URL` 并重置配置单例。

    Args:
        url: 会话级平台库连接串；`None` 表示本套件不使用平台库。
        monkeypatch: pytest monkeypatch 夹具。

    Returns:
        bool: 是否已应用（`False` 表示无平台库、已跳过）。
    """
    if url is None:
        return False
    monkeypatch.setenv("BMS_DATABASE__PLATFORM__URL", str(url))
    get_settings.cache_clear()
    return True


@pytest.fixture
def platform_db(
    isolate_settings: None, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """平台库隔离：把平台库 URL 指向会话级种子库。

    - 显式依赖 `bms_isolate_settings`：保证「先清环境、后设 URL」的顺序；
    - 无 `platform_db_url` 的套件（如交易服务单测不依赖平台库）自动跳过，不报夹具缺失。

    Args:
        isolate_settings: 配置隔离夹具（仅用于排序）。
        request: pytest 夹具请求（判断是否需要平台库）。
        monkeypatch: pytest monkeypatch 夹具。

    Yields:
        None: 用例运行期。
    """
    if not apply_platform_db(resolve_fixture(request, "platform_db_url"), monkeypatch):
        yield
        return
    yield
    get_settings.cache_clear()


@pytest.fixture
def tenant_db(shared_tenant_db_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """把租户库连接串指向共享租户库（单库叠加口径）。

    与各服务 conftest 的同名夹具同义：用例显式请求本夹具才注入，未请求的套件不受影响。

    Args:
        shared_tenant_db_url: 共享租户库连接串（会话级）。
        monkeypatch: pytest monkeypatch 夹具。

    Returns:
        str: 共享租户库连接串。
    """
    monkeypatch.setenv("BMS_DATABASE__TENANTS__URL", shared_tenant_db_url)
    get_settings.cache_clear()
    return shared_tenant_db_url


@pytest.fixture
def reset_request_context() -> Iterator[None]:
    """用例结束后复位请求上下文（链路 / 请求 / 来源 / 租户 / 用户），防跨用例污染。

    Yields:
        None: 用例运行期。
    """
    yield
    current_trace_id.set(None)
    current_request_id.set(None)
    current_client_ip.set(None)
    current_tenant.set(None)
    current_tenant_id.set(None)
    current_tenant_context_var.set(None)
    current_user_id.set(None)


@pytest.fixture
def reset_plugin_registry() -> Iterator[None]:
    """用例前后解除插件注册表冻结，防跨用例 / 跨模块导入顺序敏感。

    为什么前后都要复位：测试模块在**导入期**可能触发 `build_plugin_registry()`
    （如 `bms_core.jobs.plugins`），而导入发生在两个用例之间、不在任何用例的清理范围内；
    只在用例结束后复位，下一个用例仍可能带着冻结注册表启动（表现为装配期登记直接抛
    `PluginError`，且与 xdist 分片顺序有关）。

    Yields:
        None: 用例运行期。
    """
    from bms_core.core.plugin import default_plugin_registry

    default_plugin_registry().reset()
    yield
    default_plugin_registry().reset()


@pytest.fixture
def isolated_topology() -> Iterator[None]:
    """用例隔离：保存并恢复进程级拓扑状态（快照 / 当前版本 / 实例上下文）。

    拓扑快照与实例上下文是**进程级可变全局**：能力入站的域归属判定（`instance_domains()`）
    与单元寻址直接读它们，不经数据库。用例改写后不恢复，同 worker 的后继用例会看到被改过的
    域集合，表现为「业务域未在本实例启用」的 403——这与「本用例的库是否干净」无关，
    靠独占库无法隔离。范式与 `isolate_catalog_records` 的其余进程级表一致：用例前留存、
    用例后恢复（留存而非清空，使不经装配直调解析函数的用例仍看到与用例开始前一致的状态）。

    Yields:
        None: 用例运行期。
    """
    from bms_core.collaboration.topology import restore_topology_state, topology_state

    state = topology_state()
    yield
    restore_topology_state(state)


def clear_tenant_cache(app: object) -> None:
    """清空应用租户源的进程内缓存 Region（进程级缓存实例，防跨用例残留）。

    Args:
        app: 应用实例（取 `state.tenant_source.cache`）。
    """
    state = getattr(app, "state", None)
    source = getattr(state, "tenant_source", None)
    cache = getattr(source, "cache", None)
    if isinstance(cache, MemoryCacheRegion):
        cache.clear()


def service_settings(service: str) -> Settings:
    """取某服务键对应的配置实例（与全系统装配里该服务应用读到的是**同一个对象**）。

    为什么需要它：`get_settings()` 按当前服务键分槽（测试体系）。用例在请求之外调用
    `get_settings()` 时服务键为空、拿到的是**默认单例**；而装配常驻的应用在请求期由
    服务上下文中间件把服务键切到自身，读的是该服务槽里的实例。两者不是同一个对象，
    在默认单例上改配置不会影响应用（表现为「改了配置但端点行为没变」）。

    Args:
        service: 服务键（如 `platform`）。

    Returns:
        Settings: 该服务的配置实例（调用方改它才会被该服务的请求读到）。
    """
    from bms_core.core.config import reset_current_service, set_current_service

    token = set_current_service(service)
    try:
        return get_settings()
    finally:
        reset_current_service(token)


TEST_DB_DIRNAME = "test"
"""会话测试库子目录名（落 `<仓内>/.cache/test/`，与覆盖率产物 `.cache/coverage/` 同区）。"""

TEST_DB_DIALECT_ENV = "BMS_TEST_DB_DIALECT"
"""测试库方言开关（《测试规范》§2 第 12 条）：只接受 `postgres`（缺省即它）。

SQLite 档已于 2026-11-30 废止（拍板）：测试库唯一连 mjbk 的 PostgreSQL
（`bms_test_pg` / `bms_test_pg_t1` / `bms_test_pg_archive`），并发由真库事务隔离承担；
显式设 `sqlite` 一律 `ConfigError`，不再提供「串行档跑 SQLite」的回退路径。
"""

_SUPPORTED_DIALECTS: Final = ("postgres",)
"""支持的方言取值（写错即报错，不静默回落——回落会把并行档悄悄跑成串行）。"""

_POSTGRES_URL_ENV: Final = ConcurrentStableDict(
    {
        "platform": "BMS_TEST_DB_URL",
        "tenant": "BMS_TEST_TENANT_DB_URL",
        "tenant_writable": "BMS_TEST_TENANT_WRITABLE_DB_URL",
        "archive": "BMS_TEST_ARCHIVE_DB_URL",
    }
)
"""PostgreSQL 档各数据源的连接串环境变量（与 `ops/test_db.py` 的 `TEST_URL_ENV` 同口径）。"""

_TEST_PG_ACCOUNT: Final = "bms_test"
"""PostgreSQL 测试账号（与 `ops/test_db.py::TEST_ACCOUNT` 同口径）。"""

_TEST_PG_DATABASES: Final = ConcurrentStableDict(
    {
        "platform": "bms_test_pg",
        "tenant": "bms_test_pg_t1",
        "tenant_writable": "bms_test_pg_t2",
        "archive": "bms_test_pg_archive",
    }
)
"""PostgreSQL 测试库名（`ops/test_db.py` 建库清单同口径；破坏性用例专用租户库派生 `_t2`）。"""

_DEV_ENV_RELATIVE: Final = Path("deploy") / ".env"
"""开发机凭据文件（相对仓根，已 gitignore）：仅在本机兜底拼连接串，CI 一律走真环境变量。"""

_DEFAULT_PG_PORT: Final = "5432"
"""PostgreSQL 缺省端口（`deploy/.env` 可用 `POSTGRES_TEST_PORT` 覆盖）。"""

_INITIAL_CWD: Final = Path.cwd()
"""进程启动时的工作目录（用例 `chdir` 到临时目录后仍能定位仓根 `deploy/.env`）。"""


def _dev_env_values() -> ConcurrentStableDict[str, str]:
    """读开发机 `deploy/.env` 的键值（缺失或不可读返回空表，不抛错）。

    Returns:
        ConcurrentStableDict[str, str]: 键 → 值（去首尾空白与成对引号）。
    """
    values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    candidates = (project_root(), project_root().parent, _INITIAL_CWD, _INITIAL_CWD.parent)
    for base in candidates:
        path = base / _DEV_ENV_RELATIVE
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values.set(key.strip(), value.strip().strip('"').strip("'"))
        break
    return values


def _dev_env_postgres_url(name: str) -> str:
    """按开发机 `deploy/.env` 兜底拼 PostgreSQL 连接串（`MJBK_IP` + `POSTGRES_TEST_PASSWORD`）。

    Args:
        name: 逻辑数据源名（`platform` / `tenant` / `tenant_writable` / `archive`）。

    Returns:
        str: 连接串；`deploy/.env` 缺键或数据源名未知时返回空串（由调用方报错）。
    """
    database = _TEST_PG_DATABASES.get(name)
    if database is None:
        return ""
    values = _dev_env_values()
    host = values.get("MJBK_IP", "")
    password = values.get("POSTGRES_TEST_PASSWORD", "")
    if not host or not password:
        return ""
    port = values.get("POSTGRES_TEST_PORT", "") or _DEFAULT_PG_PORT
    return f"postgresql+psycopg://{_TEST_PG_ACCOUNT}:{quote(password, safe='')}@{host}:{port}/{database}"


def test_db_dialect() -> str:
    """当前测试库方言（只可能 `postgres`；SQLite 档已废止）。

    方言只由环境变量决定：**用例与助手不得自行判断方言**（《测试规范》§2 第 12 条），
    取用方一律经本函数与 `shared_db_url` 等入口。

    Returns:
        str: `postgres`（唯一支持值）。

    Raises:
        ConfigError: 取值不在支持清单内。
    """
    raw = os.environ.get(TEST_DB_DIALECT_ENV, "").strip().lower()
    if raw == "sqlite":
        raise ConfigError(
            f"{TEST_DB_DIALECT_ENV}=sqlite 已废止（2026-11-30 拍板）：测试库唯一连 PostgreSQL，"
            "SQLite 档不再提供；请改设 postgres（缺省即 postgres，连接串可由 deploy/.env 兜底）。"
        )
    if raw and raw != "postgres":
        raise ConfigError(
            f"{TEST_DB_DIALECT_ENV}={raw!r} 不支持：只接受 postgres（SQLite 档已废止）；"
            "连接串由 BMS_TEST_DB_URL / BMS_TEST_TENANT_DB_URL 注入，本机可由 deploy/.env 兜底。"
        )
    return "postgres"


def postgres_db_url(name: str) -> str:
    """取 PostgreSQL 档某数据源的连接串（环境变量注入，缺省报错不猜）。

    `tenant_writable`（破坏性用例专用租户库）未单独配置时，按主租户库派生第三个库
    （库名追加 `_t2`）——它是**租户数据源的第二个实例**，仍属「两个逻辑数据源」口径。

    Args:
        name: 逻辑数据源名（`platform` / `tenant` / `tenant_writable` / `archive`）。

    Returns:
        str: 连接串。

    Raises:
        ConfigError: 未配置对应环境变量，或数据源名未知。
    """
    env_name = _POSTGRES_URL_ENV.get(name)
    if env_name is None:
        raise ConfigError(f"未知测试数据源 {name!r}：只接受 {sorted(_POSTGRES_URL_ENV)}")
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    if name == "tenant_writable":
        tenant = os.environ.get(_POSTGRES_URL_ENV["tenant"], "").strip()
        if tenant:
            url = make_url(tenant)
            return url.set(database=f"{url.database}_t2").render_as_string(hide_password=False)
    fallback = _dev_env_postgres_url(name)
    if fallback:
        return fallback
    raise ConfigError(
        f"并行档缺少 {env_name}：请先按 ops/test_db.py 建库，再导出连接串"
        "（BMS_TEST_DB_URL / BMS_TEST_TENANT_DB_URL / BMS_TEST_ARCHIVE_DB_URL）；"
        "本机可在 deploy/.env 配 MJBK_IP / POSTGRES_TEST_PASSWORD 走兜底。"
    )


ISOLATED_ENV = "BMS_TEST_ISOLATED_DB"
"""隔离调试开关（需求 04-6 第 3 条）：置 `1` 时共享库改落 basetemp 下的独立目录。"""

_ISOLATED_DIRNAME = "test-db-isolated"
"""隔离调试库目录名（`<basetemp>/test-db-isolated/`，仅单例调 bug 时使用）。"""

_FALSE_VALUES = frozenset({"", "0", "false", "no"})


def isolation_enabled() -> bool:
    """是否处于隔离调试模式（`BMS_TEST_ISOLATED_DB=1`）。

    仅用于单例调特定 bug 时拿一套干净库；默认关闭，单文件 / 单用例调试与 CI 同口径。

    Returns:
        bool: 开关是否打开。
    """
    return os.environ.get(ISOLATED_ENV, "").strip().lower() not in _FALSE_VALUES


def isolation_notice() -> str:
    """隔离调试模式的会话头提示（未开启时返回空串）。

    Returns:
        str: 空串或一行醒目提示。
    """
    if not isolation_enabled():
        return ""
    return f"[bms_testing_plugin] 当前为隔离调试模式（{ISOLATED_ENV}=1）：测试库落 {test_db_dir()}，结果不代表 CI 口径"


_INIT_TIMEOUT = 10.0
"""共享库初始化等待上限（秒）；超时即红，不做无限等待（2026-11-21 统一收到 10s）。"""

_READY_WAIT_TIMEOUT = 600.0
"""worker 侧等初始化就绪的上限（秒）：只等标记、不抢锁，故可以给足时间（一次建库数十秒）。"""

ALL_SHARED_DB_NAMES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("archive", "platform", "tenant"))
"""共享库的**建库顺序**（`prepare_shared_databases` 按此拓扑排序后执行），archive 必须排第一。

为什么 archive 在前：平台库的准备会连带在归档库里落 `sys_archive_record`（同一份初始化脚本覆盖
归档库），若先建平台库，轮到归档库时「已有一张表、却还没有就绪标记」会被
`_require_rebuild_allowed` 判成「有结构但版本戳未知」而拒跑（2026-12-05 实测）。归档库先建好、
写好标记，平台库后续的幂等建表不再触发该判据。

`tenant_writable`（破坏性用例专用第四库）不在此列：它按夹具闭包按需建，排在上述三库之后。
"""

_LOCK_STALE = 5.0
"""残留锁判定阈值（秒）：锁文件 mtime 超过该值视为上次进程崩溃。

**必须小于 `_INIT_TIMEOUT`**：两者相等时，等待方会在超时前一刻同时判陈旧、同时 `unlink`、
同时重建，Windows 上「删除挂起 + 新建同名」会抛 `PermissionError`（实测：24 路并行
一次打出 29 个 setup 错误）。留一半余量，让回收发生在放弃等待之前。
"""

_READY_POLL = 0.2
"""非选主 worker 轮询 `.ready` 的间隔（秒）。"""


def test_db_dir() -> Path:
    """会话测试库目录。

    常规模式落 `<工程根>/.cache/test`（工程根由插件在会话起始钉定，缺省即当前工作目录）；
    隔离调试模式（`BMS_TEST_ISOLATED_DB=1`）落 `<工程根>/.cache/test-db-isolated`。

    Returns:
        Path: 已创建的目录。
    """
    subdir = _ISOLATED_DIRNAME if isolation_enabled() else TEST_DB_DIRNAME
    directory = project_root() / ".cache" / subdir
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def shared_db_path(name: str) -> Path:
    """共享库文件路径（`<会话测试库目录>/<name>.db`）。

    Args:
        name: 逻辑数据源名（如 `platform` / `tenant`）。

    Returns:
        Path: 共享库文件路径。
    """
    return test_db_dir() / f"{name}.db"


def db_file_identity(database: str) -> str:
    """库文件路径的归一形态（门名判定的唯一口径：同库必同串、异库必异串）。

    只做「绝对化 + 正斜杠 + 小写」：不做 `resolve()`（会跟随符号链接且慢），也不读文件系统。
    Windows 大小写不敏感，故统一小写；跨进程判定因此稳定。

    Args:
        database: 库文件路径（SQLite 连接串的 `database` 段 / 引擎 URL 的 `database`）。

    Returns:
        str: 归一后的库身份串。
    """
    return Path(database).expanduser().absolute().as_posix().casefold()


def shared_db_identity(name: str) -> str:
    """共享库的归一身份串（与 `db_file_identity` 同口径，供门名判定比对）。

    PostgreSQL 档无法用文件路径表达身份，退化为「去密码的连接串」：同一库必得同一串。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。

    Returns:
        str: 归一后的共享库身份串。
    """
    if test_db_dialect() == "postgres":
        return make_url(postgres_db_url(name)).render_as_string(hide_password=True)
    return db_file_identity(shared_db_path(name).as_posix())


def shared_db_url(name: str) -> str:
    """共享库连接串（两档同源：串行档本机 SQLite，并行档 PostgreSQL）。

    **不在 URL 上拼超时参数**（2026-11-27 拍板）：门已退场，连接级兜底统一由建引擎时的
    `connect_args` 给出（见 `_dialect_options`）——同一份连接串在 SQLite 与 PostgreSQL 两档
    通用，库里也不存在「`?timeout=` 只对 SQLite 有效」的隐式方言判断。

    Args:
        name: 逻辑数据源名（如 `platform` / `tenant`）。

    Returns:
        str: 并行档为环境变量给出的 PostgreSQL 串；串行档为 `sqlite+aiosqlite:///<绝对路径>`。
    """
    if test_db_dialect() == "postgres":
        return postgres_db_url(name)
    return f"sqlite+aiosqlite:///{shared_db_path(name).as_posix()}"


def clear_shared_db_files() -> ConcurrentStableList[str]:
    """清掉残留的初始化锁文件（会话入口调用），**不碰库数据、不清就绪标记**。

    **测试进程永不删库**（2026-11-27 拍板）：库的建 / 删 / 改结构只由初始化通道
    （`ops/test_db.py` 与准备集）负责。原因是一次实测——xdist 多个 worker 同时进入初始化，
    任何一个 worker 执行清库都会把别的 worker 正在用的库清空（PostgreSQL 档 `DROP SCHEMA`
    必然成功，表现为成片「表不存在」；SQLite 档靠句柄占用「删不掉」侥幸躲过）。

    就绪标记 `.ready` 同样不清：它是「库按哪个版本戳建好」的凭据，清掉会让版本校验失效。

    Returns:
        ConcurrentStableList[str]: 未能删除的文件名清单（仅残留锁）。
    """
    directory = test_db_dir()
    failed: ConcurrentStableList[str] = ConcurrentStableList()
    for path in sorted(directory.glob("*.init.lock")):
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            failed.append(path.name)
    return failed


@contextmanager
def _init_lock(name: str) -> Generator[None]:
    """文件锁选主（`O_CREAT|O_EXCL`）；残留锁按 mtime 判过期后重抢一次。

    Args:
        name: 逻辑数据源名。

    Yields:
        None: 持有锁期间。

    Raises:
        TimeoutError: 120 秒内未抢到锁。
    """
    lock = test_db_dir() / f"{name}.init.lock"
    deadline = time.monotonic() + _INIT_TIMEOUT
    while True:
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError, PermissionError:
            # Windows：目标文件「删除挂起」或正被他人创建时，`O_CREAT|O_EXCL` 抛的是
            # `PermissionError`（EACCES）而不是 `FileExistsError`。按同一语义处理（视为有人
            # 持锁、继续轮询），否则一次竞争就会把整批 worker 打成 setup 错误。
            try:
                stale = time.time() - lock.stat().st_mtime > _LOCK_STALE
            except OSError:
                stale = False
            if stale:
                try:
                    lock.unlink()
                except OSError:
                    # 陈旧但删不掉（别的进程还开着 / Windows 删除挂起）：**不能无限 continue**，
                    # 到点必须失败——曾经在这里空转把整轮会话挂死。
                    if time.monotonic() > deadline:
                        raise TimeoutError(
                            f"共享库初始化锁陈旧但无法回收：{lock}（{_INIT_TIMEOUT:.0f}s 内重试失败）"
                        ) from None
                    time.sleep(_READY_POLL)
                continue
            if time.monotonic() > deadline:
                listing = sorted(p.name for p in test_db_dir().glob("*"))
                holder = "未知"
                with suppress(OSError):
                    holder = lock.read_text(encoding="utf-8").strip() or "空"
                raise TimeoutError(
                    f"共享库初始化锁超时（{_INIT_TIMEOUT:.0f}s）：{lock}；持有者 {holder}；目录内容 {listing}"
                ) from None
            time.sleep(_READY_POLL)
            continue
        os.close(handle)
        with suppress(OSError):
            lock.write_text(f"pid={os.getpid()} at={time.strftime('%H:%M:%S')}", encoding="utf-8")
        break
    try:
        yield
    finally:
        with suppress(OSError):
            lock.unlink()


def _default_prepare(url: str) -> None:
    """缺省建库（同步入口）：按已导入模型的 `Base.metadata` 建表（不含业务种子）。

    Args:
        url: 共享库连接串。
    """
    asyncio.run(_default_prepare_async(url))


async def _default_prepare_async(url: str) -> None:
    """缺省建库（异步入口）：同步版在事件循环里调用会撞 `asyncio.run`。

    Args:
        url: 共享库连接串。
    """
    from bms_core.models.base import Base

    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


def ensure_shared_db(
    name: str,
    prepare: Callable[[str], None] | None = None,
    *,
    version: str = "1",
) -> str:
    """确保共享库已就绪（全 worker 只建一次），返回连接串（同步入口）。

    同步入口自己跑选主与等待：准备回调多为**同步**包装（内部再 `asyncio.run` 建库播种），
    交给异步版本会与外层事件循环嵌套冲突。异步夹具请改用 `ensure_shared_db_async`。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。
        prepare: 建库与播种回调（缺省只建表）；只在选主 worker 上执行一次。
        version: schema 版本戳；与 `.ready` 内容不一致即重建。

    Returns:
        str: 共享库连接串。

    Raises:
        TimeoutError: 等待初始化就绪超时。
    """
    url = shared_db_url(name)
    ready = test_db_dir() / f"{name}.ready"

    def _is_ready() -> bool:
        """就绪判据：标记与库侧都就绪（空库不算，避免残留标记把空库当已建好）。"""
        return _shared_db_ready(name, version)

    if _is_ready():
        return url
    with _init_lock(name):
        # 抢到锁后再判一次：可能上一个持锁者已经建好
        if _is_ready():
            return url

        _require_rebuild_allowed(name, version)
        (prepare or _default_prepare)(url)
        ready.write_text(version, encoding="utf-8")
    deadline = time.monotonic() + _INIT_TIMEOUT
    while not _marker_ready(name, version):
        if time.monotonic() > deadline:
            listing = sorted(p.name for p in test_db_dir().glob("*"))
            raise TimeoutError(f"共享库就绪标记未出现：{ready}（目录内容 {listing}）") from None
        time.sleep(_READY_POLL)
    return url


async def ensure_shared_db_async(
    name: str,
    prepare: Callable[[str], Any] | None = None,
    *,
    version: str = "1",
) -> str:
    """确保共享库已就绪（异步版）：协程回调直接 `await`，同步回调退化为同步实现。

    为什么需要异步版：准备集本身是异步的（建表 + 播种走 SQLAlchemy async 引擎），
    而异步夹具（`pytest_asyncio` 的 `async def` 夹具）里不能再 `asyncio.run`——
    同步包装器内部一 `asyncio.run` 就会撞上外层事件循环。

    与同步版的差异：异步版自己抢初始化锁阻塞等待（锁内已完成准备），因此不需要再轮询
    `.ready`——本进程写完标记即可返回。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。
        prepare: 建库与播种回调（协程函数优先；同步回调走同步实现）；只在选主者上执行一次。
        version: schema 版本戳；与 `.ready` 内容不一致即重建。

    Returns:
        str: 共享库连接串。
    """
    if prepare is not None and not inspect.iscoroutinefunction(prepare):
        return ensure_shared_db(name, prepare, version=version)
    url = shared_db_url(name)
    ready = test_db_dir() / f"{name}.ready"

    def _is_ready() -> bool:
        """就绪判据：标记与库侧都就绪（空库不算，避免残留标记把空库当已建好）。"""
        return _shared_db_ready(name, version)

    if _is_ready():
        return url
    with _init_lock(name):
        # 抢到锁后再判一次：可能上一个持锁者已经建好
        if _is_ready():
            return url

        _require_rebuild_allowed(name, version)
        if prepare is None:
            await _default_prepare_async(url)
        else:
            await prepare(url)
        ready.write_text(version, encoding="utf-8")
    return url


def _shared_db_exists(name: str) -> bool:
    """库侧是否已有结构（串行档判文件非空，并行档判 `public` 下有表）。

    Args:
        name: 逻辑数据源名。

    Returns:
        bool: 已有结构返回 True。
    """
    if test_db_dialect() == "postgres":
        return _postgres_has_tables(postgres_db_url(name))
    try:
        return (test_db_dir() / f"{name}.db").stat().st_size > 0
    except OSError:
        return False


def _rebuild_hint(name: str) -> str:
    """给出该数据源的显式重建命令（测试进程不代劳，只指路）。

    Args:
        name: 逻辑数据源名。

    Returns:
        str: 一行可执行提示。
    """
    if test_db_dialect() == "postgres":
        return (
            "cd backend && python -m ops.test_db drop --engine postgres --scope all --execute && "
            "python -m ops.test_db create --engine postgres --scope all --execute && "
            "python -m ops.test_db migrate --engine postgres --scope all --execute"
        )
    return f"删除 {shared_db_path(name)}（含 -wal / -shm 伴生文件）后重跑"


def _require_rebuild_allowed(name: str, version: str) -> None:
    """库已有结构但版本戳不符时**拒绝自动重建**：报错并给出显式重建入口。

    为什么不在测试进程里清库：库的生命周期归初始化通道（`ops/test_db.py` 与准备集）。
    测试进程一旦能删库，xdist 的任意 worker 都可能把别的 worker 正在用的库清空
    （实测：PostgreSQL 档 `DROP SCHEMA` 必然成功 → 成片「表不存在」）。

    Args:
        name: 逻辑数据源名。
        version: 当前代码期望的版本戳。

    Raises:
        RuntimeError: 库已有结构且版本戳不一致。
    """
    if not _shared_db_exists(name):
        # 空库 / 库不存在：就地初始化（建表 + 播种都是幂等写，不删除任何已有对象）。
        return
    stamp: str | None = None
    with suppress(OSError):
        stamp = (test_db_dir() / f"{name}.ready").read_text(encoding="utf-8").strip()
    if stamp == version:
        return
    raise RuntimeError(
        f"共享库 {name} 已有结构，但版本戳 {stamp or '未知'} 与当前代码期望的 {version} 不一致。"
        "测试进程不会自动清库（严禁）：结构变更必须走初始化通道重建，请执行——"
        f"{_rebuild_hint(name)}；重建后重跑即可。"
    )


def resolve_prepare(request: pytest.FixtureRequest, name: str) -> Callable[[str], None] | None:
    """解析套件自定义的建库回调。

    解析顺序（04-6-2 决策 15）：`{name}_db_prepare` → `shared_db_prepare`（兼容回退）。
    platform / tenant 的准备内容不同（建表集与种子各异），故按数据源分别取名，
    避免共用单一回调后靠库文件名猜数据源。

    Args:
        request: pytest 夹具请求。
        name: 逻辑数据源名（`platform` / `tenant`）。

    Returns:
        Callable[[str], None] | None: 回调；套件未提供时为 `None`（走缺省建表）。
    """
    for fixture_name in (f"{name}_db_prepare", "shared_db_prepare"):
        candidate = resolve_fixture(request, fixture_name)
        if candidate is not None and callable(candidate):
            return cast("Callable[[str], None]", candidate)
    return None


_SCHEMA_SOURCE_PACKAGES: Final = ("bms_core.models",)
"""参与共享库版本戳的模型源码包：模型加列 / 改约束必须让共享库自动重建。

产品仓若有自有模型包，可在自己的准备夹具里调用 `version_for(..., packages=(...))` 追加。
"""


def version_for(prepare: Callable[[str], None] | None, *, packages: Iterable[str] = ()) -> str:
    """派生 `.ready` 版本戳（准备集源码 + 指定模型包源码；任一变化即重建）。

    为什么自动派生：手写常量需要人记得改，忘了就是「改了种子但旧库沿用」——
    现象是诡异的断言失败而非明确报错。取准备回调所在文件的摘要，改注释也会触发一次
    重建（只影响下一次会话，可忽略）。

    **模型源码必须一起参与**（2026-11-21 实测的坑）：只摘要准备集源码时，模型加一列不会改变
    版本戳，`create_all(checkfirst=True)` 又只补表不补列，共享库便永久停在旧结构上，报
    `no such column`。把模型包源码纳入后，改模型即自动重建，不再依赖人工在准备集里 bump 注释。

    Args:
        prepare: 建库回调；`None` 表示走缺省建表。
        packages: 参与摘要的模型包名（其目录下全部 `.py` 递归计入）。

    Returns:
        str: 12 位十六进制摘要；准备集与模型包都无法定位源码时返回 `1`。
    """
    hasher = hashlib.sha256()
    digested = False
    if prepare is not None:
        source = _source_file(prepare)
        if source:
            try:
                hasher.update(Path(source).read_bytes())
                digested = True
            except OSError:
                return "1"
    for package in packages:
        digest = _package_source_digest(package)
        if digest:
            hasher.update(digest.encode("utf-8"))
            digested = True
    return hasher.hexdigest()[:12] if digested else "1"


def _source_file(obj: object) -> str | None:
    """取对象所在源文件路径（取不到返回 None，不抛错）。

    Args:
        obj: 函数 / 模块等可定位源码的对象。

    Returns:
        str | None: 源文件绝对路径；动态编译或无 `__file__` 时为 None。
    """
    try:
        return inspect.getsourcefile(obj)  # pyright: ignore[reportArgumentType]
    except OSError, TypeError:
        return None


def _package_source_digest(package: str) -> str:
    """取包目录下全部 `.py` 的源码摘要（按相对路径排序；读失败的文件跳过）。

    Args:
        package: 包名（如 `bms_core.models`）。

    Returns:
        str: 十六进制摘要；包不可导入或无 `__file__` 时返回空串。
    """
    try:
        module = importlib.import_module(package)
    except ImportError:
        return ""
    module_file = getattr(module, "__file__", None)
    if not module_file:
        return ""
    directory = Path(cast("str", module_file)).parent
    hasher = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        hasher.update(path.relative_to(directory).as_posix().encode("utf-8"))
        with suppress(OSError):
            hasher.update(path.read_bytes())
    return hasher.hexdigest()


def require_shared_db(name: str, *, version: str) -> str:
    """校验共享库已由**初始化阶段**建好（worker 侧只校验，绝不重建）。

    为什么不再允许 worker 重建：并发用例开跑后，任何 worker 发现版本戳不一致就删库重建，
    会在别的 worker 读写中途把共享库删掉（Windows 上是 `WinError 32`，非 Windows 上是数据被清空 /
    `database is locked`）。初始化是**独立阶段**：worker 在收集完成、跑用例前统一建库，之后只读校验。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。
        version: 当前代码期望的版本戳。

    Returns:
        str: 共享库连接串。

    Raises:
        RuntimeError: 库文件缺失、就绪标记缺失，或版本戳与当前代码不一致。
    """
    url = shared_db_url(name)
    directory = test_db_dir()
    ready = directory / f"{name}.ready"
    # worker 可能早于控制器初始化完成就开始跑用例：**标记不存在**时按「等初始化」处理（等的是标记，
    # 不抢锁、不建库）；标记已在但版本不符属「库是按上一版代码建的」，直接报错（重跑一次即可重建），
    # 不能在这里干等。
    try:
        stamp_now = ready.read_text(encoding="utf-8").strip()
    except OSError:
        stamp_now = ""
    if not stamp_now:
        _wait_shared_db_ready(name, version)
    if test_db_dialect() == "sqlite":
        database = directory / f"{name}.db"
        if not database.exists():
            raise RuntimeError(
                f"共享库文件缺失：{database}。初始化阶段没跑到（须先建库、后跑用例）；"
                "请从工程根启动 pytest，或检查控制器是否加载了 bms_core.testing.plugin。"
            )
    elif not _shared_db_reachable(url):
        raise RuntimeError(
            f"共享库不可达：{make_url(url).render_as_string(hide_password=True)}。"
            "并行档须先按 ops/test_db.py 建库（create / migrate），并确认 BMS_TEST_DB_URL 系列变量正确。"
        )
    if not ready.exists():
        raise RuntimeError(
            f"共享库未初始化：{ready} 不存在。共享库现在由**初始化阶段**在跑用例前统一建库；"
            "请从工程根启动 pytest（勿在 worker 里手工建库）。"
        )
    stamp = ready.read_text(encoding="utf-8").strip()
    if stamp != version:
        raise RuntimeError(
            f"共享库版本戳不一致：{name}.ready={stamp}，当前代码期望 {version}。"
            "初始化阶段未能完成（或库是上一版代码建的）。重新跑一次即可：初始化阶段会删库重建。"
        )
    return url


def _shared_db_reachable(url: str) -> bool:
    """共享库连通性探测（`SELECT 1`，**方言无关**）：库被删或网络不可达时给明确报错，不等用例超时。

    三库真库档（MySQL / 达梦）同样要探测：CI 的 integration-* 档每轮 drop → create 空库，
    库被删时必须在这里就报清楚，而不是让用例成片超时。

    Args:
        url: 共享库连接串（PostgreSQL / MySQL / 达梦）。

    Returns:
        bool: 能连上返回 True。
    """
    from sqlalchemy import text

    try:
        engine = _probe_engine(url)
    except Exception:
        return False
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        return False
    finally:
        engine.dispose()
    return True


def needed_shared_databases(items: Iterable[Any]) -> ConcurrentStableList[str]:
    """从收集到的用例推断本次会话需要哪些共享库（初始化阶段用）。

    判据是用例的夹具闭包：直接或间接依赖 `shared_platform_db_url` / `shared_tenant_db_url`
    即视为需要（服务 conftest 的 `platform_db_url` / `tenant_db` 都依赖它们，闭包里一定出现）。

    Args:
        items: 收集到的用例项。

    Returns:
        ConcurrentStableList[str]: 需要建的数据源名（`platform` / `tenant` / `archive`，可同时）。
    """
    closure: ConcurrentStableSet[str] = ConcurrentStableSet()
    for item in items:
        closure.update(getattr(item, "fixturenames", ()))
    needed: ConcurrentStableList[str] = ConcurrentStableList()
    if {"shared_platform_db_url", "shared_platform_engine", "platform_db", "platform_db_url"} & closure:
        needed.add("platform")
    if {"shared_tenant_db_url", "shared_tenant_engine", "tenant_db", "tenant_db_url"} & closure:
        needed.add("tenant")
    if {"shared_tenant_writable_db_url"} & closure:
        needed.add("tenant_writable")
    # 归档库：装配夹具（autouse）与归档库用例都直接依赖 `shared_archive_db_url`，命中即需建库。
    if {"shared_archive_db_url", "shared_archive_engine"} & closure:
        needed.add("archive")
    return needed


def prepare_shared_databases(names: Iterable[str], *, wait_only: bool = False) -> ConcurrentStableList[str]:
    """**初始化阶段**：在跑任何用例之前把共享库建好（每个数据源只建一次，全程持写门）。

    `wait_only=True` 是 **worker 侧**口径：只等就绪标记、绝不抢锁重建。初始化只允许控制器进程
    做（见 `plugin.pytest_sessionstart`）——worker 抢锁正是「把正在建库的持锁者判成陈旧、抢锁后
    撞有结构无版本戳」的来源（CI #1819~#1821 实测）。

    为什么要单列阶段：建表 + 播种是「读 → 写」的长事务（实测 2.4s），并发用例开跑后再建，
    其它 worker 的门内写会在 SQLite 层撞上这把写锁（`database is locked`），甚至被删库。

    幂等与并发：就绪标记命中即跳过；未命中时由 `ensure_shared_db` 在 `_init_lock` 里选主重建，
    其余调用方等到就绪标记出现后直接返回——因此允许多个 worker 同时调用。

    准备回调从 `tests_support.shared_db` 取（`prepare_platform` / `prepare_tenant`）；
    产品仓可用环境变量 `BMS_TEST_SHARED_DB_MODULE` 指定自己的模块。

    Args:
        names: 需要建的数据源（`platform` / `tenant`；由收集到的用例实际用到的夹具决定）。

    Returns:
        ConcurrentStableList[str]: 本次真正建过的数据源名（已就绪的不计）。

    Raises:
        RuntimeError: 需要建库但找不到准备回调模块。
    """
    module = _load_prepare_module()
    built: ConcurrentStableList[str] = ConcurrentStableList()
    for name in sorted(names, key=_build_order):
        attribute = f"prepare_{name}"
        prepare = getattr(module, attribute, None) if module is not None else None
        if prepare is None:
            raise RuntimeError(
                f"缺少共享库准备回调 {attribute}：初始化阶段无法建库。"
                "请在工程根提供 tests_support/shared_db.py（或设置 BMS_TEST_SHARED_DB_MODULE）。"
            )
        try:
            version = version_for(prepare, packages=_SCHEMA_SOURCE_PACKAGES)
            already_ready = _shared_db_ready(name, version)
        except ConfigError:
            # 该库没配连接串（如 txn-2pc 只配 MySQL / PG / 达梦三档，无归档库）：初始化跳过它，
            # 真正用到该库的用例仍会在 `require_shared_db` 拿到同一句明确报错。
            print(f"[bms_testing_plugin] 初始化阶段：跳过共享库 {name}（未配置连接串）", flush=True)
            continue
        if already_ready:
            continue
        if wait_only:
            try:
                shared_db_url(name)
            except ConfigError:
                # 与建库侧同一口径：该库没配连接串（如 txn-2pc 无归档 / 租户库）就**不进入等待**，
                # 否则 worker 会白等满超时（600s）后把整场判失败（CI #1966 实测）。
                print(f"[bms_testing_plugin] 初始化阶段：跳过共享库 {name}（未配置连接串）", flush=True)
                continue
            _wait_shared_db_ready(name, version)
            continue
        # 不在这里预删标记：xdist 多个 worker 同时进本函数，预删会删掉别的 worker 刚写好的标记，
        # 随后在锁内判「未就绪」而重建库（并行档 = 清 schema，会毁掉正在跑的用例）。
        # 「标记与库内容不一致」由 `_shared_db_ready` 的库侧判据兜底，重建由 `ensure_shared_db` 锁内完成。
        print(f"[bms_testing_plugin] 初始化阶段：建共享库 {name}（先建库、后跑用例）", flush=True)
        try:
            asyncio.run(_build_shared_db_under_gate(name, prepare, version))
        except ConfigError:
            # 该库没配连接串（如 txn-2pc 只配 MySQL / PG / 达梦三档，无归档库 / 租户库）：
            # 实建阶段才解析连接串，同样在这里跳过并打印；用到该库的用例另行明确报错。
            print(f"[bms_testing_plugin] 初始化阶段：跳过共享库 {name}（未配置连接串）", flush=True)
            continue
        built.add(name)
    return built


def _build_order(name: str) -> int:
    """建库顺序键（`ALL_SHARED_DB_NAMES` 里靠前的先建，未列出的最后）。

    Args:
        name: 逻辑数据源名。

    Returns:
        int: 排序键（越小越先建）。
    """
    order = list(ALL_SHARED_DB_NAMES)
    return order.index(name) if name in order else len(order)


def _wait_shared_db_ready(name: str, version: str) -> None:
    """worker 侧等待初始化完成（**只等标记、不抢锁、不建库**）。

    初始化由控制器在派生 worker 之前做完（`plugin.pytest_sessionstart`）；worker 到这里时标记通常
    已在位，本函数几乎立即返回。万一控制器慢/漏建，也只能等或明确报错——绝不接管重建。

    Args:
        name: 逻辑数据源名。
        version: 期望版本戳。

    Raises:
        RuntimeError: 等满 `_READY_WAIT_TIMEOUT` 仍未就绪。
    """
    ready = test_db_dir() / f"{name}.ready"
    deadline = time.monotonic() + _READY_WAIT_TIMEOUT
    while not _marker_ready(name, version):
        if time.monotonic() > deadline:
            listing = sorted(item.name for item in test_db_dir().glob("*"))
            raise RuntimeError(
                f"共享库 {name} 未就绪（等满 {_READY_WAIT_TIMEOUT:.0f}s）：初始化阶段应在 worker 派生之前"
                f"建好三库，worker 侧只校验不重建（并行档多进程抢锁会把持锁者判成陈旧并抢走锁）。"
                f"标记 {ready} 不存在或版本不符；目录内容 {listing}。"
            )
        time.sleep(_READY_POLL)


def _shared_db_ready(name: str, version: str) -> bool:
    """就绪判据：标记内容等于版本戳，且**库侧真的建好了**（串行档判文件非空，并行档抽样判表）。

    库侧判据不能省：标记可能残留（上次进程崩溃 / 手工清库 / 另一个 worker 误删），
    只看标记会把空库当就绪，用例随后成片报「表不存在」。

    Args:
        name: 逻辑数据源名。
        version: 期望版本戳。

    Returns:
        bool: 就绪返回 True。
    """
    directory = test_db_dir()
    try:
        if (directory / f"{name}.ready").read_text(encoding="utf-8").strip() != version:
            return False
    except OSError:
        return False
    if test_db_dialect() == "sqlite":
        try:
            return (directory / f"{name}.db").stat().st_size > 0
        except OSError:
            return False
    return _postgres_has_tables(postgres_db_url(name))


def _marker_ready(name: str, version: str) -> bool:
    """轻量就绪判据：只读标记（供等待轮询用，避免每 0.2s 连一次库）。

    Args:
        name: 逻辑数据源名。
        version: 期望版本戳。

    Returns:
        bool: 标记存在且版本一致返回 True。
    """
    try:
        return (test_db_dir() / f"{name}.ready").read_text(encoding="utf-8").strip() == version
    except OSError:
        return False


_PROBE_TIMEOUT_BACKENDS = frozenset({"postgresql", "mysql"})
"""接受 `connect_args={"connect_timeout": ...}` 的探测方言（达梦驱动不接受该参数）。"""

_POSTGRES_PROBE_TIMEOUT = 3
"""探测连接上限（秒）：目标不可达时必须在数秒内失败，**绝不允许挂住整个测试会话**。

没有这个超时曾经实测挂死：`create_engine` 对 `127.0.0.1:1` 这类地址的连接不设上限，
一次探测就把整轮会话卡住 45s 以上（用户侧表现为「程序死循环」）。
"""


def _probe_engine(url: str) -> Any:
    """建探测用同步引擎（按方言带超时）。**不开池**，用完即断。

    Args:
        url: 连接串。

    Returns:
        Any: 同步引擎。

    Raises:
        ValueError: 连接串方言不在探测支持面内（探测只服务真库档）。
    """
    parsed = make_url(url)
    backend = parsed.get_backend_name()
    if backend in _PROBE_TIMEOUT_BACKENDS:
        return create_sync_engine(url, poolclass=NullPool, connect_args={"connect_timeout": _POSTGRES_PROBE_TIMEOUT})
    if backend in SYNC_ONLY_DIALECTS:
        # 达梦驱动不接受 `connect_timeout`：只建引擎，超时由驱动自身承担。
        return create_sync_engine(url, poolclass=NullPool)
    raise ValueError(f"探测不支持的方言：{parsed.drivername}")


def _postgres_has_tables(url: str) -> bool:
    """并行档库侧判据：`public` 模式下至少有一张表（空库视为未初始化）。

    Args:
        url: PostgreSQL 连接串。

    Returns:
        bool: 有表返回 True；连不上 / 无表返回 False。
    """
    from sqlalchemy import text

    try:
        engine = _probe_engine(url)
    except Exception:  # 连接串非法 / 非 PostgreSQL 按未就绪处理
        return False
    try:
        with engine.connect() as connection:
            count = connection.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")).scalar()
    except Exception:  # 网络 / 认证 / 库不存在一律按未就绪处理
        return False
    finally:
        engine.dispose()
    return bool(count)


async def _build_shared_db_under_gate(name: str, prepare: Callable[[str], None], version: str) -> None:
    """在**该库自己的**写门内建一个共享库（初始化阶段唯一入口）。

    门必须按库取（「按库一把门」，门粒度是实际库文件）：建租户库若取平台门，并发的租户库写者
    不受该门约束，会在 0.1s 忙等后报 `database is locked`——实测末批 24 路会话起始数秒内成片
    失败、全部落在租户库表；探针显示 `rebuild tenant` 整段落在 `platform rw` 区间内、租户门为空。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。
        prepare: 建库与播种回调（同步实现，内部自开事件循环）。
        version: 版本戳。
    """
    # 初始化阶段只有控制器一个进程；门已退场（2026-11-27），直接建库。
    await asyncio.to_thread(ensure_shared_db, name, prepare, version=version)


def module_prepare(name: str) -> Callable[[str], None] | None:
    """从准备模块取建库回调（`tests_support.shared_db.prepare_<name>`）。

    为什么要它与夹具回调并用：**版本戳必须两边算得一样**。初始化阶段
    （`prepare_shared_databases`）按本模块取回调；而 worker 侧夹具用的是「套件声明的
    `{name}_db_prepare`」——某些工程根（如 `libs/bms_core`）的 conftest 不声明该夹具，
    夹具侧便拿不到回调、版本戳退化成「只摘要模型包」，与初始化阶段写入的戳不一致，表现为
    `共享库版本戳不一致` 的 setup 报错。故夹具侧在拿不到套件回调时**回落到同一模块**。

    Args:
        name: 逻辑数据源名（`platform` / `tenant`）。

    Returns:
        Callable[[str], None] | None: 建库回调；模块缺失或未提供时为 None。
    """
    module = _load_prepare_module()
    candidate = getattr(module, f"prepare_{name}", None) if module is not None else None
    return cast("Callable[[str], None]", candidate) if callable(candidate) else None


def _load_prepare_module() -> Any | None:
    """载入准备回调模块（`tests_support.shared_db`，可由环境变量覆盖）。

    Returns:
        Any | None: 模块；找不到为 None。
    """
    candidates = ConcurrentStableList(
        [os.environ.get("BMS_TEST_SHARED_DB_MODULE", "").strip() or "tests_support.shared_db"]
    )
    for candidate in candidates:
        try:
            return importlib.import_module(candidate)
        except ImportError:
            continue
    return None


@pytest.fixture(scope="session")
def shared_platform_db_url(request: pytest.FixtureRequest) -> str:
    """共享平台库（`platform`，控制器在 worker 起来前建好；worker 只校验）。

    Args:
        request: pytest 夹具请求（取套件自定义建库回调，仅用于派生版本戳）。

    Returns:
        str: 平台库连接串。
    """
    prepare = resolve_prepare(request, "platform") or module_prepare("platform")
    return require_shared_db("platform", version=version_for(prepare, packages=_SCHEMA_SOURCE_PACKAGES))


@pytest.fixture(scope="session")
def shared_tenant_db_url(request: pytest.FixtureRequest) -> str:
    """共享租户库（`tenant`，控制器在 worker 起来前建好；worker 只校验）。

    Args:
        request: pytest 夹具请求（取套件自定义建库回调，仅用于派生版本戳）。

    Returns:
        str: 租户库连接串。
    """
    prepare = resolve_prepare(request, "tenant") or module_prepare("tenant")
    return require_shared_db("tenant", version=version_for(prepare, packages=_SCHEMA_SOURCE_PACKAGES))


@pytest.fixture(scope="session")
def shared_tenant_writable_db_url(request: pytest.FixtureRequest) -> str:
    """破坏性操作用例专用租户库（`tenant_writable`，每轮一份；worker 只校验）。

    为什么单列：按租户批量撤销会话这类操作会撤销**本租户库全部在线会话**。生产上一个租户
    一个库，这类操作撤销的就是该租户自己的库；测试里主测试租户库被所有用例共用，必须按同一
    生产拓扑派生第二个租户库，只归破坏性用例使用，避免波及其他用例。

    Args:
        request: pytest 夹具请求（取套件自定义建库回调，仅用于派生版本戳）。

    Returns:
        str: 专用租户库连接串。
    """
    prepare = resolve_prepare(request, "tenant_writable") or module_prepare("tenant_writable")
    return require_shared_db("tenant_writable", version=version_for(prepare, packages=_SCHEMA_SOURCE_PACKAGES))


@pytest.fixture(scope="session")
def shared_archive_db_url(request: pytest.FixtureRequest) -> str:
    """共享归档库（`archive`，第三个物理库 `bms_test_pg_archive`；worker 只校验）。

    为什么单列数据源：归档库是**独立库、不服务化**——`sys_archive_record` 在它里，
    `sys_archive_policy` / `sys_archive_log` / `sys_archive_chain_tail` 在平台库。这不是
    「内存库模拟」的跨库，而是设计口径的跨库（《测试规范》§2 第 12 条三库拓扑），
    故与平台 / 租户库同源判定、同源初始化、同源校验。

    Args:
        request: pytest 夹具请求（取套件自定义建库回调，仅用于派生版本戳）。

    Returns:
        str: 归档库连接串。
    """
    prepare = resolve_prepare(request, "archive") or module_prepare("archive")
    return require_shared_db("archive", version=version_for(prepare, packages=_SCHEMA_SOURCE_PACKAGES))


def _dialect_options(url: str) -> ConcurrentStableDict[str, object]:
    """按方言给出引擎参数（测试库两档：SQLite 串行 / PostgreSQL 并行）。

    SQLite 保留忙等兜底与 autocommit；PostgreSQL 不传这些专有参数（事务按库原生语义）。

    Args:
        url: 连接串。

    Returns:
        dict[str, object]: 传给 `create_async_engine` 的额外参数。
    """
    if not url.startswith("sqlite"):
        return ConcurrentStableDict()
    return ConcurrentStableDict(
        {
            "connect_args": {"timeout": sqlite_busy_timeout_seconds()},
            "isolation_level": "AUTOCOMMIT",
        }
    )


@pytest.fixture
async def shared_platform_engine(shared_platform_db_url: str) -> AsyncIterator[AsyncEngine]:
    """共享平台库引擎（用例级，`NullPool`：用完即断，不跨用例串事务）。

    为什么放在基座：单库叠加口径下，用例**不得**自己 `create_async_engine`（护栏 G1 拦），
    需要直连共享库时一律经本夹具；`NullPool` 保证用例结束后连接不残留未提交事务。

    用例**不得**自己 `create_async_engine`（护栏 G1 拦），需要直连共享库时一律经本夹具；
    `NullPool` 保证用例结束后连接不残留未提交事务。并发由 PostgreSQL 的事务隔离与行锁承担
    （跨进程读写门已于 2026-11-27 退场，此处不再有门代理）。

    Args:
        shared_platform_db_url: 共享平台库连接串（会话级）。

    Yields:
        AsyncEngine: 指向共享平台库的门代理引擎。
    """
    engine = create_async_engine(shared_platform_db_url, poolclass=NullPool, **_dialect_options(shared_platform_db_url))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def shared_tenant_engine(shared_tenant_db_url: str) -> AsyncIterator[AsyncEngine]:
    """共享租户库引擎（用例级，`NullPool`；门代理与平台库同口径）。

    Args:
        shared_tenant_db_url: 共享租户库连接串（会话级）。

    Yields:
        AsyncEngine: 指向共享租户库的门代理引擎。
    """
    engine = create_async_engine(shared_tenant_db_url, poolclass=NullPool, **_dialect_options(shared_tenant_db_url))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def ns(request: pytest.FixtureRequest) -> Iterator[Namespace]:
    """当前用例的命名空间（单库叠加下生成唯一编码 / 限定断言）。

    Args:
        request: pytest 夹具请求。

    Yields:
        Namespace: 用例命名空间。
    """
    yield namespace_module.for_test(request)


async def assembled_system(
    shared_platform_db_url: str,
    shared_tenant_db_url: str,
    shared_archive_db_url: str,
) -> AsyncGenerator[Any]:
    """全系统装配（测试体系）：初始化之后、用例之前，把本仓全部后端服务装配一次。

    真实运行形态只有「已装配系统」一种，故本夹具 **autouse + 默认开启**：任何会话都先完成
    「初始化（共享库准备集）→ 装配一次」再跑用例。`BMS_TEST_ASSEMBLED=0` 是反向关闭开关，
    仅切换期排障使用，不作日常口径。

    本模块不依赖 `tests_support`（产品仓可直接复用）：仓库侧的服务工厂与对端声明按需延迟导入。

    Args:
        shared_platform_db_url: 会话级共享平台库连接串（保证初始化先完成）。
        shared_tenant_db_url: 会话级共享租户库连接串。

    Yields:
        Any: `AssembledSystem` 或 `None`（被 `BMS_TEST_ASSEMBLED=0` 关闭）。

    Raises:
        pytest.UsageError: 仓库未提供 `tests_support.assembled_services`（装配清单缺失）。
    """
    if os.environ.get("BMS_TEST_ASSEMBLED") == "0":  # pragma: no cover - 排障开关，门禁内不启用
        yield None
        return

    try:
        from tests_support.assembled_services import service_factories
    except ImportError as exc:  # pragma: no cover - 仓库漏配装配清单时的显式报错
        raise pytest.UsageError(f"未找到 tests_support.assembled_services：{exc}") from exc

    from bms_core.core.config import reset_current_service, set_current_service
    from bms_core.testing.system import (
        AssembledSystem,
        in_process_service_calls,
        reset_assembled_system,
        set_assembled_system,
    )
    from ops.contract_smoke import smoke_service_token_keys
    from tests_support.auth import configure_token_env
    from tests_support.redis import install_process_fake_redis_client
    from tests_support.tenant_source import installed_fake_tenant_source

    snapshot = dict(os.environ)
    previous_env_file = Settings.model_config.get("env_file")
    for key in [item for item in os.environ if item.startswith("BMS_") and not item.startswith("BMS_TEST_")]:
        del os.environ[key]
    Settings.model_config["env_file"] = None
    os.environ["BMS_DATABASE__PLATFORM__URL"] = shared_platform_db_url
    os.environ["BMS_DATABASE__TENANTS__URL"] = shared_tenant_db_url
    # 归档库是第三个物理库（不服务化）：装配态必须一起指向测试库，否则 `api/data` 这类
    # 直取归档库会话的端点会落到 `config.toml` 的本地 SQLite 文件（跨库语义彻底失真）。
    os.environ["BMS_DATABASE__ARCHIVE__URL"] = shared_archive_db_url
    os.environ["BMS_IDP_STATE_STORE__PROVIDER"] = ""
    os.environ["BMS_PLATFORM_TENANT__AUTO_BOOTSTRAP"] = "false"
    _reset_isolated_runtime(_apply_isolated_env(os.environ.__setitem__))
    # 装配态日志级别固定 INFO（测试体系）：装配夹具会清掉全部 `BMS_*`（含 CI 注入的 `BMS_LOG__LEVEL`），
    # 级别随之回落到 `config.dev.toml` 的 DEBUG，`aiosqlite` / SQLAlchemy 的逐语句 DEBUG 会把 CI job
    # 日志撑爆（实测超过 GitLab 16MB 上限被截断，失败明细整段丢失）。只在本夹具内设置（退出随
    # snapshot 还原），不影响断言配置默认值的用例。应用 INFO 事件仍可见，`log_events` 用例不受影响。
    os.environ["BMS_LOG__LEVEL"] = "INFO"
    install_process_fake_redis_client()
    configure_token_env(set_env=os.environ.__setitem__)
    service_keys, service_kid = smoke_service_token_keys()
    os.environ["BMS_SERVICE_TOKEN__KEYS"] = service_keys
    os.environ["BMS_SERVICE_TOKEN__ACTIVE_KID"] = service_kid
    os.environ["BMS_SERVICE_CLIENT__OPTIONS"] = '{"attach_service_token": true}'
    os.environ["BMS_SERVICE_CLIENT__PROVIDER"] = "http"
    # 每例的配置隔离夹具会清空 `BMS_*`；用例期签服务令牌要读密钥，另存一份 `BMS_TEST_` 前缀的
    # 副本（隔离夹具不清该前缀），供 `tests_support.service_token.issue_service_token` 使用。
    os.environ["BMS_TEST_SERVICE_TOKEN__KEYS"] = service_keys
    os.environ["BMS_TEST_SERVICE_TOKEN__ACTIVE_KID"] = service_kid
    get_settings.cache_clear()

    # 装配**不装载对端声明**：总体架构是「产品自持、装载注册」——产品声明由产品仓自持、经注册
    # 通道落库，平台按注册表快照装载投影；bms 不读产品仓源码或清单文件（CI 只 clone bms 时那些
    # 路径根本不存在，读不到就会分叉成两套装配）。需要跨产品前置的用例**自己造**（能力声明 +
    # 拓扑快照，按模块夹具登记、用完复位），装配与本仓都不保留对端声明副本。

    def _prepare(key: str, app: Any) -> None:
        client = getattr(app.state, "service_client", None)
        if client is not None:  # pragma: no branch - 装配进来的服务都带 service_client（跨服务内部调用依赖它）
            client._caller = key  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]

    def _before_create(key: str) -> None:
        set_current_service(key)

    system = AssembledSystem(service_factories(), before_create=_before_create, before_start=_prepare)
    service_token = set_current_service("")
    restored = False
    calls = in_process_service_calls(system)
    try:
        with installed_fake_tenant_source():
            async with calls:
                await system.assemble()
                set_assembled_system(system)
                # 装配期逐个服务切过配置分槽键，装配完成后必须恢复为空：否则非装配路径
                # （自建 app / 后台任务 / 声明校验）会一直读最后一个服务的配置。
                reset_current_service(service_token)
                restored = True
                get_settings.cache_clear()
                yield system
    finally:
        reset_assembled_system()
        if not restored:  # pragma: no cover - 装配抛错才走（yield 前异常）
            reset_current_service(service_token)
        await system.aclose()
        for key in [item for item in os.environ if item not in snapshot]:
            del os.environ[key]
        os.environ.update(snapshot)
        Settings.model_config["env_file"] = previous_env_file
        get_settings.cache_clear()
