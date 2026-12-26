"""异步引擎工厂：按数据源与读写角色创建 / 缓存引擎。

- 方言：SQLite `sqlite+aiosqlite`（开发 / 测试）、MySQL `mysql+aiomysql`、
  PostgreSQL `postgresql+psycopg`、达梦 `dmxa+dmPython`（**自定义 XA 同步方言**，见下）。
- 主 / 副本多绑定：写走主引擎；只读有副本时按进程内轮询选副本，无副本回落主引擎。
- 库键与库名经 `bms_core/db/keys.py` 单一来源派生：**相对键**（`platform` / `tenant_{code}`）按当前
  服务解析为 `bms_{service}` / `bms_{service}_{code}`；**全限定键**（`platform_{service}` /
  `tenant_{service}_{code}`）显式指向某服务。平台目标占位 `{service}` / `{database}`，租户目标占位
  `{service}` / `{tenant}` / `{database}`；空模板回落 `url` 单库（开发 SQLite 兼容）；归档库恒取 `url`。
- **越界拒绝**：取键入口先经 `validate_key` 校验服务归属，全限定键越界抛 `DataOwnershipError`（10008）；
  豁免只给两处**只读**用途：运维侧（`ops`）与作业 worker 枚举租户时读租户注册库 `platform_tenant`
  （均经 `allow_cross_service=True` 的**独立**工厂，执行路径仍严格归属）。
- 建引擎**不建连**；URL 经配置基座读取；连接池参数按服务（`[app].service`）取覆盖。
- 达梦为同步驱动、无异步方言（原生 `dm` 与自定义 XA 方言 `dmxa`）：`create` 对其抛 `ConfigError`
  （运行期经 `app/db/sync.py` 的
  同步门面 `SyncSession` 接入，见《后端基类清单》）；`create_sync` 提供同步引擎
  （达梦运行期与四库连通性验证），支持与异步路径同源的副本路由；**达梦建引擎前置自检**
  客户端通信加密模块（`dmssl`）加载路径——Windows 就地修复、POSIX 明确告警（`-70089`，
  见 `db/dialects/dm_ssl.py`）。
- 工厂链：`EngineFactory → BaseDbFactory → BaseFactory → BasePluggable`（02-54）；实现可替换
  （插件键 `engine_factory`，配置经 `[engine_factory].provider` 选择，缺省 `default`）。
"""

import sqlalchemy
from sqlalchemy import Engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import DatabaseTargetSettings, DbPoolSettings, Settings, get_settings
from bms_core.core.exceptions import ConfigError
from bms_core.core.factory import BaseDbFactory
from bms_core.core.logging import get_logger
from bms_core.db.dialects.dm_ssl import DM_SSL_MISSING, dm_ssl_hint, ensure_dm_ssl_module
from bms_core.db.keys import (
    DB_KIND_ARCHIVE,
    DB_KIND_PLATFORM,
    PLATFORM_DB_KEY,
    DbKey,
    database_name,
    resolve_db_key,
)
from bms_core.db.observability import SlowSqlObserver
from bms_core.db.sqlite import create_async_engine as create_sqlite_engine
from bms_core.db.sync import SYNC_ONLY_DIALECTS, dm_connect_args, to_sync_driver_url
from bms_core.metrics.base import BaseMetrics

_SQLITE = "sqlite"
_CONNECT_TIMEOUT_DIALECTS = frozenset({"mysql", "postgresql"})
"""支持 `connect_args={"connect_timeout": ...}` 的异步方言。"""

_LOGGER = get_logger("bms_core.db.engine")


def _ensure_dm_ssl(dialect: str) -> None:
    """达梦同步引擎**建连前自检**：客户端通信加密模块加载路径（`-70089`）。

    Windows 就地修复（运行期 `PATH`）；POSIX 缺失时**明确告警并给出可复制的修复命令**
    （**不静默降级**，也不阻断建引擎——个别部署可能由系统 `libssl` 满足）。详见
    `bms_core/db/dialects/dm_ssl.py`。

    Args:
        dialect: 方言名（`dm` / `dmxa`，仅用于日志定位）。
    """
    if ensure_dm_ssl_module() == DM_SSL_MISSING:
        _LOGGER.warning("达梦客户端通信加密模块未在加载路径内", dialect=dialect, hint=dm_ssl_hint())


def _dialect_name(url: str) -> str:
    """取连接串方言名（`+` 前段，如 `mysql` / `postgresql` / `dm` / `dmxa` / `sqlite`）。

    Args:
        url: 数据库连接串。

    Returns:
        str: 后端方言名。
    """
    return make_url(url).get_backend_name()


def _normalize_dialect_url(url: str) -> str:
    """把达梦连接串方言归一为自定义 XA 方言 `dmxa`。

    存量配置可能仍写 `dm+dmPython`；平台**全部达梦连接统一改走 `dmxa`**（两阶段经 `DBMS_XA`，
    见 `dialects/dm_xa.py`），非达梦串原样返回。

    Args:
        url: 数据库连接串。

    Returns:
        str: 归一后的连接串（达梦 → `dmxa+dmPython`）。
    """
    parsed = make_url(url)
    if parsed.get_backend_name() in ("dm", "dmxa"):
        # 达梦模式名由连接参数承载且大小写敏感；建模式通道统一大写，连接串模式段同步归一，
        # 避免模板占位 `{tenant}` 展开后的小写库名连接报「无效的模式名」。
        if parsed.database:
            parsed = parsed.set(database=parsed.database.upper())
        return parsed.set(drivername="dmxa+dmPython").render_as_string(hide_password=False)
    return url


def _with_password(url: str, target: DatabaseTargetSettings) -> str:
    """按目标的分字段密码合成连接串（无密码则原样返回）。

    Args:
        url: 连接串（主库或副本）。
        target: 数据库目标配置。

    Returns:
        str: 可能含密码的连接串（禁止写入日志）。
    """
    if not target.password:
        return url
    return make_url(url).set(password=target.password).render_as_string(hide_password=False)


class EngineFactory(BaseDbFactory[str | None, AsyncEngine]):
    """异步引擎工厂：按 `(db_key, 读写角色)` 创建并缓存引擎。"""

    key: str = "engine_factory"

    def __init__(self, settings: Settings | None = None, *, allow_cross_service: bool = False) -> None:
        """初始化。

        Args:
            settings: 应用配置（数据库 URL 与连接池参数）；缺省取全局配置单例。
            allow_cross_service: 是否允许跨服务数据源键（**仅两处只读用途**：`ops` 运维通道、
                作业 worker 读取租户注册库；`False` 时全限定键的服务段必须为当前服务，
                否则 `DataOwnershipError` 10008）。
        """
        self._settings = settings or get_settings()
        self._allow_cross_service = allow_cross_service
        self._engines: ConcurrentStableDict[tuple[str, str], AsyncEngine] = ConcurrentStableDict()
        self._sync_engines: ConcurrentStableDict[tuple[str, str], Engine] = ConcurrentStableDict()
        self._round_robin: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        self._slow_sql = SlowSqlObserver(
            enabled=self._settings.log.slow_sql_enabled,
            threshold_ms=self._settings.log.slow_sql_ms,
        )

    @property
    def slow_sql_observer(self) -> SlowSqlObserver:
        """慢 SQL 观察者（供装配注入指标器与测试核对）。

        Returns:
            SlowSqlObserver: 慢 SQL 观察者实例。
        """
        return self._slow_sql

    def set_slow_sql_metrics(self, metrics: BaseMetrics | None) -> None:
        """注入慢 SQL 指标器（应用装配在 metrics 解析后调用）。

        Args:
            metrics: 指标器；None 表示关闭慢 SQL 指标上报。
        """
        self._slow_sql.set_metrics(metrics)

    def validate_key(self, db_key: str | None = None) -> DbKey:
        """解析并校验数据源键归属（取键入口统一前置；注册表复用同一判定）。

        Args:
            db_key: 数据源键；None / 空串取 `platform`（本服务平台库）。

        Returns:
            DbKey: 库键解析结果。

        Raises:
            ConfigError: 键形态非法或全限定键服务标识未登记。
            DataOwnershipError: 全限定键越界且未开启运维豁免（10008）。
        """
        return resolve_db_key(
            db_key or PLATFORM_DB_KEY,
            service=self._settings.app.service,
            allow_cross_service=self._allow_cross_service,
        )

    def create(self, options: str | None = None, *, read_only: bool = False) -> AsyncEngine:
        """创建 / 复用异步引擎（不建连）。

        Args:
            options: 数据源键（`platform` / `archive` / 其余按租户库）；缺省 `platform`。
            read_only: 是否只读；只读时若有副本则轮询选副本，无副本回落主引擎。

        Returns:
            AsyncEngine: 异步引擎。

        Raises:
            ConfigError: 该方言为同步驱动（达梦），异步路径不可用。
        """
        key, target = self._resolve(options)
        url, role = self._resolve_url_role(key, target, read_only=read_only)
        engine = self._engines.get((key.raw, role))
        if engine is not None:
            return engine
        dialect = _dialect_name(url)
        if dialect in SYNC_ONLY_DIALECTS:
            raise ConfigError(
                f"数据库方言 {dialect} 为同步驱动、无异步实现（运行期请走同步门面 SyncSession）：{key.raw}"
            )
        engine = create_sqlite_engine(url, **self._engine_kwargs(target, dialect))
        self._engines.set((key.raw, role), engine)
        self._slow_sql.install(engine, db_kind=key.kind, dialect=dialect)
        return engine

    def create_sync(self, options: str | None = None, *, read_only: bool = False) -> Engine:
        """创建 / 复用同步引擎（达梦运行期与四库连通性验证用）。

        副本路由与异步路径同源：`read_only=True` 且配置了副本时轮询选副本，无副本回落主库。
        **驱动换同步**：连接串可能带异步驱动（`mysql+aiomysql` / `sqlite+aiosqlite` /
        `postgresql+asyncpg`），同步引擎必须换成同后端同步驱动（见 `db/sync.py`
        `to_sync_driver_url`），否则一建连就 `MissingGreenlet`。

        Args:
            options: 数据源键；缺省 `platform`。
            read_only: 是否只读（True 时经副本路由）。

        Returns:
            Engine: 同步引擎（不建连）。
        """
        key, target = self._resolve(options)
        url, role = self._resolve_url_role(key, target, read_only=read_only)
        engine = self._sync_engines.get((key.raw, role))
        if engine is not None:
            return engine
        dialect = _dialect_name(url)
        if dialect in SYNC_ONLY_DIALECTS:
            _ensure_dm_ssl(dialect)
        engine = sqlalchemy.create_engine(
            to_sync_driver_url(url), pool_pre_ping=True, connect_args=dm_connect_args(url)
        )
        self._sync_engines.set((key.raw, role), engine)
        self._slow_sql.install(engine, db_kind=key.kind, dialect=dialect)
        return engine

    def replicas(self, db_key: str) -> ConcurrentStableList[str]:
        """取该库配置的只读副本连接串列表。

        Args:
            db_key: 数据源键。

        Returns:
            ConcurrentStableList[str]: 副本连接串列表（可能为空）。
        """
        return ConcurrentStableList(self._resolve(db_key)[1].replicas)

    def resolve_url(self, db_key: str = PLATFORM_DB_KEY) -> str:
        """取数据源连接串（不含分字段密码；迁移脚本与 `ops` 复用）。

        平台 / 租户键经各自 `url_template` 模板解析；空模板与归档库取目标 `url`。

        Args:
            db_key: 数据源键（缺省平台库）。

        Returns:
            str: 连接串（不含分字段密码）。
        """
        key, target = self._resolve(db_key)
        return self._target_url(key, target)

    def resolved_url(self, db_key: str = PLATFORM_DB_KEY) -> str:
        """取数据源连接串（含分字段密码；供迁移 / 建删库等运维路径使用）。

        Args:
            db_key: 数据源键（缺省平台库）。

        Returns:
            str: 连接串（**禁止写入日志**）。
        """
        key, target = self._resolve(db_key)
        return _with_password(self._target_url(key, target), target)

    def _resolve(self, db_key: str | None) -> tuple[DbKey, DatabaseTargetSettings]:
        """解析库键并取数据库目标配置（先校验归属，再按库类别取目标）。

        Args:
            db_key: 数据源键；None / 空串取 `platform`。

        Returns:
            tuple[DbKey, DatabaseTargetSettings]: （库键解析结果, 目标配置）。
        """
        key = self.validate_key(db_key)
        database = self._settings.database
        if key.kind == DB_KIND_ARCHIVE:
            return key, database.archive
        if key.kind == DB_KIND_PLATFORM:
            return key, database.platform
        return key, database.tenants

    def _target_url(self, key: DbKey, target: DatabaseTargetSettings) -> str:
        """解析库键到连接串（平台 / 租户键经 `url_template` 模板；空模板回落 `url`）。

        模板占位：`{service}`（生效服务标识：全限定键的服务段，相对键取 `[app].service`）、
        `{tenant}`（租户编码；平台键为空串）、`{database}`（库名单一来源派生：
        `bms_{service}` / `bms_{service}_{tenant}`）。

        Args:
            key: 库键解析结果。
            target: 数据库目标配置。

        Returns:
            str: 连接串（不含分字段密码）。

        Raises:
            ConfigError: 模板占位非法或需服务标识而未提供。
        """
        if key.kind == DB_KIND_ARCHIVE:
            return _normalize_dialect_url(self._settings.database.apply_sqlite_dir(target.url))
        template = target.url_template
        if not template:
            return _normalize_dialect_url(self._settings.database.apply_sqlite_dir(target.url))
        effective = key.service or self._settings.app.service
        needs_service = "{service}" in template or "{database}" in template
        if needs_service and not effective:
            raise ConfigError(
                f"数据源键 {key.raw} 的连接串模板需要服务标识（{{service}} / {{database}}）："
                "请配置 [app].service 或改用全限定键 platform_{service} / tenant_{service}_{code}"
            )
        database = (
            database_name(key, service=effective, prefix=self._settings.database.name_prefix) if needs_service else ""
        )
        try:
            value = template.format(service=effective, tenant=key.tenant_code or "", database=database)
        except (KeyError, IndexError, ValueError) as exc:
            raise ConfigError(f"数据库连接串模板占位非法：{template}（{exc}）") from exc
        return _normalize_dialect_url(self._settings.database.apply_sqlite_dir(value))

    def _resolve_url_role(self, key: DbKey, target: DatabaseTargetSettings, *, read_only: bool) -> tuple[str, str]:
        """解析连接串与角色键（写主库；只读有副本则轮询，无副本回落主库）。

        Args:
            key: 库键解析结果。
            target: 数据库目标配置。
            read_only: 是否只读。

        Returns:
            tuple[str, str]: （连接串, 角色键）。
        """
        if not read_only or not target.replicas:
            return _with_password(self._target_url(key, target), target), "write"
        index = self._round_robin.get(key.raw, 0)
        self._round_robin.set(key.raw, (index + 1) % len(target.replicas))
        return _with_password(_normalize_dialect_url(target.replicas[index]), target), f"read:{index}"

    def _engine_kwargs(self, target: DatabaseTargetSettings, dialect: str) -> ConcurrentStableDict[str, object]:
        """构造引擎参数（SQLite 无池参数；余下附池参数与建连超时）。

        Args:
            target: 数据库目标配置。
            dialect: 方言名。

        Returns:
            ConcurrentStableDict[str, object]: `create_async_engine` 关键字参数。
        """
        if dialect == _SQLITE:
            return ConcurrentStableDict({"pool_pre_ping": True})
        pool: DbPoolSettings = target.effective_pool(self._settings.app.service)
        kwargs: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "pool_pre_ping": True,
                "pool_size": pool.pool_size,
                "max_overflow": pool.max_overflow,
                "pool_timeout": pool.pool_timeout,
                "pool_recycle": pool.pool_recycle,
            }
        )
        if dialect in _CONNECT_TIMEOUT_DIALECTS:
            kwargs.set("connect_args", {"connect_timeout": int(pool.connect_timeout)})
        return kwargs

    async def drop(self, db_key: str) -> None:
        """释放并移除指定数据源的全部引擎（主 / 副本 / 同步）。

        Args:
            db_key: 数据源键。
        """
        roles = [role for (key, role) in self._engines if key == db_key]
        for role in roles:
            engine = self._engines.get_and_remove((db_key, role))
            if engine is not None:
                self._slow_sql.uninstall(engine)
                await engine.dispose()
        sync_roles = [role for (key, role) in self._sync_engines if key == db_key]
        for sync_role in sync_roles:
            sync_engine = self._sync_engines.get_and_remove((db_key, sync_role))
            if sync_engine is not None:
                self._slow_sql.uninstall(sync_engine)
                sync_engine.dispose()
        self._round_robin.get_and_remove(db_key)

    async def aclose(self) -> None:
        """释放全部缓存引擎（幂等）。"""
        for engine in self._engines.values():
            self._slow_sql.uninstall(engine)
            await engine.dispose()
        for key in list(self._engines):
            self._engines.get_and_remove(key)
        for sync_engine in self._sync_engines.values():
            self._slow_sql.uninstall(sync_engine)
            sync_engine.dispose()
        for key in list(self._sync_engines):
            self._sync_engines.get_and_remove(key)
        for db_key in list(self._round_robin):
            self._round_robin.get_and_remove(db_key)
