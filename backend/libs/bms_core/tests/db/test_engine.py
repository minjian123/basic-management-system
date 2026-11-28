"""db 引擎工厂与引擎注册表（Kiwi 2613）：连接串派生、副本轮询、懒加载与逐出、连接预算。

为什么这两块一起测：工厂负责「键 → 连接串 → 引擎」，注册表负责「引擎的生命周期与上限」。
两边口径不一致就会出现「注册表以为回收了、工厂还缓存着」或「越界键在注册表被拦、在工厂被放行」
这类只在装配期暴露的问题（契约冒烟门禁历史上就是被这类问题打红的）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import DbPoolSettings, Settings
from bms_core.core.exceptions import ConfigError, DataOwnershipError
from bms_core.db import engine as engine_module
from bms_core.db import registry as registry_module
from bms_core.db.dialects.dm_ssl import DM_SSL_MISSING
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.registry import (
    EngineRegistry,
    PoolBudgetRow,
    pool_budget_rows,
    pool_budget_warnings,
    tenant_pool_budget_warnings,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2613)

MEMORY_URL = "sqlite+aiosqlite:///:memory:"
"""内存 SQLite（建引擎不建连）。"""

POSTGRES_URL = "postgresql+psycopg://bms:secret@127.0.0.1:5432/bms_platform"
"""PostgreSQL 连接串（只验证参数派生，不建连）。"""


def _target(**overrides: object) -> Any:
    """按缺省目标派生一份数据库目标配置（只覆盖用例关心的字段）。

    Args:
        **overrides: 需要覆盖的字段（`url` / `url_template` / `replicas` / `password` 等）。

    Returns:
        Any: `DatabaseTargetSettings` 实例。
    """
    base = Settings().database.platform
    return base.model_copy(update=overrides)


class TestEngineUrlDerivation(UnitCase):
    """连接串派生：库键 → 模板占位 → 库名；归档与空模板回落 `url`。"""

    async def test_platform_and_tenant_templates(self) -> None:
        """平台键经 `{service}` / `{database}` 派生；租户键再带 `{tenant}`。"""
        cfg = Settings()
        cfg.app.service = "platform"
        cfg.database.platform = _target(url_template="postgresql+psycopg://h/{database}")
        cfg.database.tenants = _target(url_template="postgresql+psycopg://h/{service}/{tenant}")
        factory = EngineFactory(cfg)
        assert factory.resolve_url(PLATFORM_DB_KEY) == "postgresql+psycopg://h/bms_platform"
        assert factory.resolve_url("tenant_demo") == "postgresql+psycopg://h/platform/demo"

    async def test_qualified_key_uses_its_own_service_segment(self) -> None:
        """全限定键的服务段参与库名派生（运维跨服务取址）。"""
        cfg = Settings()
        cfg.database.platform = _target(url_template="postgresql+psycopg://h/{database}")
        factory = EngineFactory(cfg, allow_cross_service=True)
        assert factory.resolve_url("platform_identity") == "postgresql+psycopg://h/bms_identity"

    @pytest.mark.own_db("验证连接串派生：只拼路径字符串，不建库不建连", scope="memory")
    async def test_empty_template_and_archive_fall_back_to_url(self) -> None:
        """模板为空与归档库回落目标 `url`（归档不服务化）。"""
        cfg = Settings()
        cfg.database.sqlite_dir = ""
        cfg.database.platform = _target(url=POSTGRES_URL, url_template="")
        cfg.database.archive = _target(url="sqlite+aiosqlite:///archive.db", url_template="")
        factory = EngineFactory(cfg)
        assert factory.resolve_url() == POSTGRES_URL
        assert factory.resolve_url("archive") == "sqlite+aiosqlite:///archive.db"

    async def test_template_needs_service_identifier(self) -> None:
        """模板含服务占位但当前服务为空即拒（不猜单元）。"""
        cfg = Settings()
        cfg.app.service = ""
        cfg.database.platform = _target(url_template="postgresql+psycopg://h/{service}")
        factory = EngineFactory(cfg)
        with pytest.raises(ConfigError, match="连接串模板需要服务标识"):
            factory.resolve_url()

    async def test_illegal_template_placeholder_is_rejected(self) -> None:
        """模板占位非法（未知键 / 非法格式）即拒。"""
        cfg = Settings()
        cfg.database.platform = _target(url_template="postgresql+psycopg://h/{unknown}")
        with pytest.raises(ConfigError, match="连接串模板占位非法"):
            EngineFactory(cfg).resolve_url()

    async def test_dm_url_is_normalized_to_xa_dialect(self) -> None:
        """达梦连接串统一归一为自定义 XA 方言 `dmxa`。"""
        cfg = Settings()
        cfg.database.platform = _target(url="dm+dmPython://u:p@h:5236/demo", url_template="")
        assert EngineFactory(cfg).resolve_url().startswith("dmxa+dmPython://")

    async def test_password_is_appended_only_for_resolved_url(self) -> None:
        """`resolve_url` 不带密码；`resolved_url` 合成分字段密码。"""
        cfg = Settings()
        cfg.database.platform = _target(url="postgresql+psycopg://bms@127.0.0.1:5432/demo", password="secret")
        factory = EngineFactory(cfg)
        assert "secret" not in factory.resolve_url()
        assert "secret" in factory.resolved_url()

    @pytest.mark.own_db("验证连接串派生：只拼路径字符串，不建库不建连", scope="memory")
    async def test_sqlite_dir_rewrites_relative_paths(self) -> None:
        """配置了 `sqlite_dir` 基址时相对 SQLite 路径被归一（开发 / 测试库落点）。"""
        cfg = Settings()
        cfg.database.sqlite_dir = str(self.workdir)
        cfg.database.platform = _target(url="sqlite+aiosqlite:///relative.db", url_template="")
        resolved = EngineFactory(cfg).resolve_url()
        assert str(self.workdir).replace("\\", "/") in resolved.replace("\\", "/")

    async def test_replicas_are_exposed(self) -> None:
        """副本连接串按库键暴露（只读轮询的取址来源）。"""
        cfg = Settings()
        cfg.database.platform = _target(replicas=ConcurrentStableList([POSTGRES_URL]))
        assert EngineFactory(cfg).replicas(PLATFORM_DB_KEY) == ConcurrentStableList([POSTGRES_URL])


class TestEngineKeyValidation(UnitCase):
    """取键入口的归属校验：相对键放行、越界拒、运维豁免。"""

    async def test_defaults_to_platform_key(self) -> None:
        """缺省键为平台相对键。"""
        cfg = Settings()
        cfg.app.service = "platform"
        assert EngineFactory(cfg).validate_key().raw == PLATFORM_DB_KEY

    async def test_cross_service_rejected_and_allowed(self) -> None:
        """全限定键越界即拒；运维豁免后放行。"""
        cfg = Settings()
        cfg.app.service = "platform"
        with pytest.raises(DataOwnershipError, match="禁止访问他单元数据库"):
            EngineFactory(cfg).validate_key("platform_identity")
        allowed = EngineFactory(cfg, allow_cross_service=True).validate_key("platform_identity")
        assert allowed.service == "identity"


class TestEngineCreation(UnitCase):
    """建引擎：缓存复用、副本轮询、同步方言拒绝、池参数口径。"""

    async def test_sqlite_engine_is_cached(self) -> None:
        """同一 `(键, 角色)` 复用同一引擎实例。"""
        cfg = Settings()
        cfg.database.platform = _target(url=MEMORY_URL, url_template="")
        factory = EngineFactory(cfg)
        try:
            first = factory.create(PLATFORM_DB_KEY)
            assert isinstance(first, AsyncEngine)
            assert factory.create(PLATFORM_DB_KEY) is first
        finally:
            await factory.aclose()

    async def test_read_only_round_robins_replicas(self) -> None:
        """只读且有副本时按进程内游标轮询；无副本回落主引擎。"""
        cfg = Settings()
        cfg.database.platform = _target(
            url=MEMORY_URL,
            url_template="",
            replicas=ConcurrentStableList([MEMORY_URL, "sqlite+aiosqlite:///:memory:"]),
        )
        factory = EngineFactory(cfg)
        try:
            first = factory.create(PLATFORM_DB_KEY, read_only=True)
            second = factory.create(PLATFORM_DB_KEY, read_only=True)
            third = factory.create(PLATFORM_DB_KEY, read_only=True)
            assert first is not second
            assert third is first
            assert factory._round_robin.get(PLATFORM_DB_KEY) == 1
        finally:
            await factory.aclose()

    async def test_sync_only_dialect_is_rejected(self) -> None:
        """达梦（同步驱动）走异步建引擎即拒，提示改用同步门面。"""
        cfg = Settings()
        cfg.database.platform = _target(url="dm+dmPython://u:p@h:5236/demo", url_template="")
        factory = EngineFactory(cfg)
        with pytest.raises(ConfigError, match="为同步驱动、无异步实现"):
            factory.create(PLATFORM_DB_KEY)

    async def test_sync_engine_and_dm_self_check(self) -> None:
        """同步引擎按 `(键, 角色)` 缓存；达梦建引擎前做加密模块自检（缺失只告警）。"""
        cfg = Settings()
        cfg.database.platform = _target(url=MEMORY_URL, url_template="")
        factory = EngineFactory(cfg)
        try:
            engine = factory.create_sync(PLATFORM_DB_KEY)
            assert isinstance(engine, Engine)
            assert factory.create_sync(PLATFORM_DB_KEY) is engine
        finally:
            await factory.aclose()

    async def test_dm_ssl_self_check_warns_when_missing(self) -> None:
        """加密模块缺失时只记告警（不阻断建引擎）。"""
        cfg = Settings()
        cfg.database.platform = _target(url="dm+dmPython://u:p@h:5236/demo", url_template="")
        factory = EngineFactory(cfg)
        self.monkeypatch.setattr(engine_module, "ensure_dm_ssl_module", lambda: DM_SSL_MISSING)
        self.monkeypatch.setattr(engine_module, "dm_ssl_hint", lambda: "hint-text")
        fake_engine = SimpleNamespace(dispose=lambda: None)

        def _fake_create_engine(*args: object, **kwargs: object) -> Any:
            """替身建引擎（不导入真实驱动）。

            Args:
                *args: 位置参数（未使用）。
                **kwargs: 关键字参数（未使用）。

            Returns:
                Any: 假同步引擎。
            """
            return fake_engine

        self.monkeypatch.setattr(engine_module.sqlalchemy, "create_engine", _fake_create_engine)
        try:
            assert factory.create_sync(PLATFORM_DB_KEY) is fake_engine
        finally:
            await factory.aclose()
        # 模块已在加载路径内（返回非缺失标记）时只静默放行
        self.monkeypatch.setattr(engine_module, "ensure_dm_ssl_module", lambda: "D:/dm/dpi/lib/dmssl.dll")
        engine_module._ensure_dm_ssl("dm")

    async def test_other_dialects_skip_connect_timeout(self) -> None:
        """非 mysql / postgresql 方言不带 `connect_timeout`（池参数仍在）。"""
        cfg = Settings()
        cfg.app.service = "platform"
        factory = EngineFactory(cfg)
        kwargs = factory._engine_kwargs(cfg.database.platform, "dm")
        assert "connect_args" not in kwargs
        assert kwargs.get("pool_size") is not None

    async def test_postgres_pool_arguments(self) -> None:
        """PostgreSQL 引擎带池参数与 `connect_timeout`。"""
        cfg = Settings()
        cfg.database.platform = _target(
            url="postgresql+psycopg://bms@127.0.0.1:5432/demo",
            url_template="",
            pool=DbPoolSettings(pool_size=3, max_overflow=4, connect_timeout=7),
        )
        factory = EngineFactory(cfg)
        try:
            engine = factory.create(PLATFORM_DB_KEY)
            assert isinstance(engine, AsyncEngine)
            assert cast("Any", engine.pool).size() == 3
        finally:
            await factory.aclose()

    async def test_drop_releases_async_and_sync_engines(self) -> None:
        """`drop` 释放该键的主 / 同步引擎并清游标；`aclose` 清空全部缓存。"""
        cfg = Settings()
        cfg.database.platform = _target(url=MEMORY_URL, url_template="")
        factory = EngineFactory(cfg)
        factory.create(PLATFORM_DB_KEY)
        factory.create_sync(PLATFORM_DB_KEY)
        assert tuple(factory._engines)
        await factory.drop(PLATFORM_DB_KEY)
        assert tuple(factory._engines) == ()
        assert tuple(factory._sync_engines) == ()
        # 并发释放：键还在但值已被别的协程取走（`get_and_remove` 返回 None）时跳过 dispose
        factory._engines.set((PLATFORM_DB_KEY, "stale"), cast("Any", None))
        factory._sync_engines.set((PLATFORM_DB_KEY, "stale"), cast("Any", None))
        await factory.drop(PLATFORM_DB_KEY)
        assert tuple(factory._engines) == ()
        assert tuple(factory._sync_engines) == ()
        await factory.aclose()


@asynccontextmanager
async def _no_gate() -> AsyncGenerator[None]:
    """空上下文（门钩子替身）。

    Yields:
        None: 无副作用。
    """
    yield


class _StubLock:
    """分布式锁替身：记录取锁参数。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.held: ConcurrentStableList[tuple[str, int, float]] = ConcurrentStableList()

    def hold(self, key: str, *, ttl: int, wait: float) -> Any:
        """返回记录型上下文。

        Args:
            key: 锁键。
            ttl: 租约秒数。
            wait: 等待秒数。

        Returns:
            Any: 异步上下文管理器。
        """
        self.held.append((key, ttl, wait))
        return _no_gate()


class _StubFactory:
    """引擎工厂替身：只记录调用，产出可丢弃的假引擎。"""

    def __init__(self, *, url: str = "postgresql+psycopg://h/db") -> None:
        """初始化。

        Args:
            url: `resolve_url` 返回值（决定跨实例锁是否豁免）。
        """
        self._url = url
        self.validated: ConcurrentStableList[str | None] = ConcurrentStableList()
        self.created: ConcurrentStableList[tuple[str, bool]] = ConcurrentStableList()
        self.dropped: ConcurrentStableList[str] = ConcurrentStableList()
        self.closed = False

    def validate_key(self, db_key: str | None = None) -> object:
        """记录校验调用。

        Args:
            db_key: 数据源键。

        Returns:
            object: 固定解析结果。
        """
        self.validated.append(db_key)
        return SimpleNamespace(raw=db_key or PLATFORM_DB_KEY)

    def resolve_url(self, db_key: str = PLATFORM_DB_KEY) -> str:
        """返回固定连接串。

        Args:
            db_key: 数据源键（未使用）。

        Returns:
            str: 连接串。
        """
        del db_key
        return self._url

    def create(self, db_key: str, *, read_only: bool = False) -> Any:
        """产出假引擎。

        Args:
            db_key: 数据源键。
            read_only: 读写角色。

        Returns:
            Any: 假引擎。
        """
        self.created.append((db_key, read_only))
        return SimpleNamespace(key=(db_key, read_only), dispose=lambda: None)

    def create_sync(self, db_key: str, *, read_only: bool = False) -> Any:
        """产出假同步引擎。

        Args:
            db_key: 数据源键。
            read_only: 读写角色。

        Returns:
            Any: 假同步引擎。
        """
        self.created.append((f"sync:{db_key}", read_only))
        return SimpleNamespace(key=(db_key, read_only), dispose=lambda: None)

    async def drop(self, db_key: str) -> None:
        """记录释放（注册表按异步释放调用）。

        Args:
            db_key: 数据源键。
        """
        self.dropped.append(db_key)

    async def aclose(self) -> None:
        """记录整体释放。"""
        self.closed = True


class _StubMetrics:
    """指标替身：记录 gauge 调用。"""

    def __init__(self) -> None:
        """初始化空记录。"""
        self.gauges: ConcurrentStableList[tuple[str, float, ConcurrentStableFrozenDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def gauge(self, name: str, *, value: float, labels: ConcurrentStableFrozenDict[str, str]) -> None:
        """记录一次 gauge。

        Args:
            name: 指标名。
            value: 取值。
            labels: 标签。
        """
        self.gauges.append((name, value, ConcurrentStableFrozenDict(dict(labels))))


class TestEngineRegistry(UnitCase):
    """引擎注册表：懒加载、清扫、逐出、跨实例锁、释放与指标记账。"""

    async def test_get_caches_and_tracks_usage(self) -> None:
        """首次取建引擎并记账；再次取命中缓存；只读走工厂只读分支。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory))
        engine = await registry.get(PLATFORM_DB_KEY)
        assert engine is await registry.get(PLATFORM_DB_KEY)
        await registry.get(PLATFORM_DB_KEY, read_only=True)
        assert factory.created == [(PLATFORM_DB_KEY, False), (PLATFORM_DB_KEY, True)]
        assert factory.validated.count(PLATFORM_DB_KEY) == 3
        assert registry.active_keys() == ConcurrentStableList([PLATFORM_DB_KEY])

    async def test_second_check_inside_lock_reuses_engine(self) -> None:
        """进入创建窗口后二次检查命中（另一协程已建好）即复用，不重复建引擎。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory))
        seeded = SimpleNamespace(dispose=lambda: None)

        def _seed(db_key: str) -> Any:
            """取锁前先塞入已建引擎（模拟并发创建者）。

            Args:
                db_key: 数据源键。

            Returns:
                Any: 进程内锁。
            """
            registry._engines.set(db_key, cast("Any", seeded))
            return asyncio.Lock()

        self.monkeypatch.setattr(registry, "_lock_for", _seed)
        assert await registry.get(PLATFORM_DB_KEY) is seeded
        assert factory.created == []

    async def test_process_lock_is_reused_per_key(self) -> None:
        """同一数据源键复用同一把进程内锁（引擎被释放后再取不重建锁）。"""
        registry = EngineRegistry(cast("Any", _StubFactory()))
        await registry.get("tenant_demo")
        first = registry._locks.get("tenant_demo")
        registry._engines.get_and_remove("tenant_demo")
        await registry.get("tenant_demo")
        assert registry._locks.get("tenant_demo") is first

    async def test_cross_instance_lock_is_taken_for_servers(self) -> None:
        """非 SQLite 数据源在创建窗口取跨实例锁。"""
        lock = _StubLock()
        registry = EngineRegistry(cast("Any", _StubFactory()), lock=cast("Any", lock))
        await registry.get(PLATFORM_DB_KEY)
        assert lock.held == [(registry.redis_lock_key(PLATFORM_DB_KEY), 30, 0)]

    async def test_sqlite_skips_cross_instance_lock(self) -> None:
        """SQLite 数据源免跨实例锁（dev 单机库无跨实例并发）。"""
        lock = _StubLock()
        registry = EngineRegistry(cast("Any", _StubFactory(url=MEMORY_URL)), lock=cast("Any", lock))
        await registry.get(PLATFORM_DB_KEY)
        assert lock.held == []

    async def test_idle_tenant_engine_is_swept(self) -> None:
        """闲置超阈值的租户引擎在下次访问时回收；平台键不回收。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory), idle_timeout=0.0)
        await registry.get("tenant_demo")
        await registry.get(PLATFORM_DB_KEY)
        assert factory.dropped == ["tenant_demo"]
        assert "tenant_demo" not in registry.active_keys()

    async def test_tenant_engines_are_evicted_at_capacity(self) -> None:
        """活跃租户引擎达到上限时逐出最久未用者。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory), max_active=1, idle_timeout=3600.0)
        await registry.get("tenant_a")
        await registry.get("tenant_b")
        assert factory.dropped == ["tenant_a"]
        assert "tenant_a" not in registry.active_keys()

    async def test_sync_path_records_and_releases(self) -> None:
        """同步路径只对租户键记账；`release` 只回收租户键，平台键不参与。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory))
        registry._sync_keys.add("tenant_sync")
        assert registry.active_keys() == ConcurrentStableList(["tenant_sync"])
        await registry.release(PLATFORM_DB_KEY)
        assert factory.dropped == []
        await registry.release("tenant_sync")
        assert factory.dropped == ["tenant_sync"]
        assert registry.active_keys() == ConcurrentStableList()

    async def test_sync_only_probe(self) -> None:
        """同步方言判定委托连接串（达梦为同步）。"""
        assert EngineRegistry(cast("Any", _StubFactory(url="dmxa+dmPython://u@h/db"))).is_sync_only() is True
        assert EngineRegistry(cast("Any", _StubFactory())).is_sync_only() is False

    async def test_get_sync_adds_tenant_key(self) -> None:
        """同步取引擎对租户键记账，平台键不记账。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory))
        await registry.get_sync("tenant_demo")
        assert "tenant_demo" in registry._sync_keys
        await registry.get_sync(PLATFORM_DB_KEY)
        assert PLATFORM_DB_KEY not in registry._sync_keys

    async def test_db_count_metrics(self) -> None:
        """库数量指标：未装指标器为空操作；装了按库类别上报。"""
        plain = EngineRegistry(cast("Any", _StubFactory()))
        await plain.record_db_counts()
        metrics = _StubMetrics()
        registry = EngineRegistry(cast("Any", _StubFactory()), metrics=cast("Any", metrics), metrics_service="platform")
        await registry.get(PLATFORM_DB_KEY)
        await registry.get("tenant_demo")
        assert {item[2]["kind"] for item in metrics.gauges} == {"platform", "tenant"}
        assert all(item[2]["service"] == "platform" for item in metrics.gauges)

    async def test_connection_budget_formula(self) -> None:
        """连接预算算式：`workers × (pool + overflow) ≤ max_connections × 70%`。"""
        assert EngineRegistry.check_connection_budget(workers=4, pool_size=5, max_overflow=10, max_connections=100)
        assert not EngineRegistry.check_connection_budget(workers=10, pool_size=5, max_overflow=10, max_connections=100)

    async def test_aclose_and_unknown_kind(self) -> None:
        """整体释放清空缓存；非法键在记账路径按「未知类别」处理（不抛错）。"""
        factory = _StubFactory()
        registry = EngineRegistry(cast("Any", factory))
        await registry.get(PLATFORM_DB_KEY)
        registry._sync_keys.add("tenant_demo")
        await registry.aclose()
        assert factory.closed is True
        assert registry.active_keys() == ConcurrentStableList()
        assert registry_module._db_kind("shard_x") is None
        assert registry_module._db_kind(PLATFORM_DB_KEY) == "platform"


class TestPoolBudget(UnitCase):
    """连接预算核算与告警：服务 × 库类别的统一内核。"""

    def _settings(self, **target_overrides: object) -> Settings:
        """构造预算核算用配置（池参数与上限收敛到固定值）。

        Args:
            **target_overrides: 覆盖平台 / 租户 / 归档目标字段的前缀写法定制（`platform_*` 等）。

        Returns:
            Settings: 配置实例。
        """
        cfg = Settings()
        pool = DbPoolSettings(pool_size=5, max_overflow=10)
        cfg.server.workers = 4
        cfg.server.workers_by_service = cast("Any", {})
        cfg.database.platform = _target(pool=pool, max_connections=100)
        cfg.database.tenants = _target(pool=pool, max_connections=100)
        cfg.database.archive = _target(pool=pool, max_connections=0)
        for name, value in target_overrides.items():
            setattr(cfg.database, name, value)
        return cfg

    async def test_rows_cover_service_and_data_source(self) -> None:
        """三块口径齐全：平台服务库 → 服务租户库 → 归档库（归档不带服务段）。"""
        cfg = self._settings()
        rows = pool_budget_rows(cfg, services=ConcurrentStableList(["platform", "identity"]))
        assert [row.datasource for row in rows] == ["platform", "platform", "tenants", "tenants", "archive"]
        archive = rows[-1]
        assert archive.service == ""
        assert archive.name == "archive"
        assert archive.active_tenants == 0

    async def test_row_budget_math_and_describe(self) -> None:
        """预算上限 = 上限 × 70%；超限文案含服务、库类别与算式。"""
        cfg = self._settings()
        rows = pool_budget_rows(cfg, services=ConcurrentStableList(["platform"]), active_tenants=3)
        platform_row = rows[0]
        assert platform_row.total == 4 * (5 + 10)
        assert platform_row.limit == pytest.approx(70.0)
        assert platform_row.ok is True
        tenants_row = rows[1]
        assert tenants_row.total == 3 * 4 * (5 + 10)
        assert tenants_row.ok is False
        assert "3 活跃租户 × workers=4" in tenants_row.describe()
        assert "超出 max_connections=100 的 70% 连接预算" in tenants_row.describe()
        archive_row = rows[-1]
        assert archive_row.ok is True
        assert "workers=" in archive_row.describe()

    async def test_warnings_report_only_exceeded_rows(self) -> None:
        """告警只列超限行；租户口径按活跃上限单独核算。"""
        cfg = self._settings()
        tight = _target(pool=DbPoolSettings(pool_size=1, max_overflow=1), max_connections=1)
        cfg.database.platform = tight
        cfg.database.tenants = tight
        warnings = pool_budget_warnings(cfg)
        assert warnings
        assert all("超出 max_connections" in item for item in warnings)
        tenant_warnings = tenant_pool_budget_warnings(cfg, max_active=2)
        assert tenant_warnings
        assert all("活跃租户" in item for item in tenant_warnings)

    async def test_pool_budget_row_contract(self) -> None:
        """核算行契约：`max_connections == 0` 视为不校验。"""
        row = PoolBudgetRow(
            name="platform.platform",
            service="platform",
            datasource="platform",
            workers=4,
            active_tenants=0,
            pool_size=5,
            max_overflow=10,
            max_connections=0,
            total=60,
        )
        assert row.ok is True
        assert row.limit == 0.0
