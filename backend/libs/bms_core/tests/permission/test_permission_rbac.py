"""rbac 权限校验器（Kiwi 2638）：预加载一次、快照判定、数据来源解析优先级、缺源拒启、闲置注销巡检。

为什么这层要测：`[permission].provider = rbac` 是生产唯一在用的权限实现。三条最贵的故障都在这里：
① 预加载没做幂等 → 多权限码端点重复取数；② 数据来源按进程级「最后登记者」取 → 多服务同进程装配时
identity 的请求走到 platform 的取数实现（表现为 500 而非 403）；③ 缺数据来源却静默放行 → 全站越权。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core import context as context_module
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import PluginError
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.permission import rbac as rbac_module
from bms_core.permission import sources as sources_module
from bms_core.permission.cache import (
    DEFAULT_IDLE_SWEEP_INTERVAL,
    DEFAULT_IDLE_TIMEOUT,
    PermissionCacheStore,
)
from bms_core.permission.rbac import (
    RBAC_PROVIDER_NAME,
    RbacPermissionChecker,
    RbacPermissionCheckerFactory,
    register_rbac_permission,
)
from bms_core.permission.snapshot import (
    TIER_PLATFORM_ADMIN,
    TIER_STANDARD,
    TIER_SYSTEM_ADMIN,
    PermissionSnapshot,
    get_current_permission_snapshot,
    set_current_permission_snapshot,
)
from bms_core.permission.sources import (
    BasePermissionDataSource,
    PermissionGrant,
    PermissionMetadata,
    PermissionSubjectData,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2638)

TENANT = "1001"
"""租户主键（雪花 id 字符串）。"""


class _Source(BasePermissionDataSource):
    """数据来源替身：记录取数次数并返回预置数据。"""

    def __init__(self, subject: PermissionSubjectData | None = None) -> None:
        """初始化。

        Args:
            subject: 预置聚合输入（None 表示空集）。
        """
        self.subject = subject if subject is not None else PermissionSubjectData()
        self.metadata = PermissionMetadata()
        self.subject_calls = 0
        self.metadata_calls = 0

    async def load_subject(self, *, user_id: int) -> PermissionSubjectData:
        """返回预置聚合输入并计数。

        Args:
            user_id: 用户主键（未使用）。

        Returns:
            PermissionSubjectData: 预置聚合输入。
        """
        self.subject_calls += 1
        return self.subject

    async def load_metadata(self, *, locale: str = DEFAULT_LOCALE) -> PermissionMetadata:
        """返回预置元数据并计数。

        Args:
            locale: 语言标识（未使用）。

        Returns:
            PermissionMetadata: 预置元数据。
        """
        self.metadata_calls += 1
        return self.metadata


class _Cache:
    """缓存域替身（只实现引擎与失效路径用到的三个异步方法）。"""

    def __init__(self) -> None:
        """初始化计数器与版本表。"""
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.increased = ConcurrentStableList[str]()
        self.deleted = ConcurrentStableList[str]()

    async def aget(self, key: str) -> object | None:
        """读版本号。

        Args:
            key: 缓存键。

        Returns:
            object | None: 值。
        """
        return self.values.get(key)

    async def aincrease(self, key: str) -> int:
        """版本号 +1 并记录。

        Args:
            key: 缓存键。

        Returns:
            int: 递增后版本。
        """
        self.increased.add(key)
        current = self.values.get(key)
        value = (current if isinstance(current, int) and not isinstance(current, bool) else 0) + 1
        self.values.set(key, value)
        return value

    async def adelete(self, key: str) -> bool:
        """删键并记录。

        Args:
            key: 缓存键。

        Returns:
            bool: 删到为 True。
        """
        self.deleted.add(key)
        return self.values.pop(key, None) is not None


def _request(*, cache: object | None = None, pinned: object | None = None) -> Any:
    """构造最小请求替身（预加载只用到 `state` 与 `app.state`）。

    Args:
        cache: `app.state.cache`（引擎的版本号来源）。
        pinned: `app.state.permission_data_source_factory`（应用固化的工厂）。

    Returns:
        Any: 请求替身。
    """
    state = SimpleNamespace()
    app_state = SimpleNamespace(cache=cache)
    if pinned is not None:
        app_state.permission_data_source_factory = pinned
    return SimpleNamespace(state=state, app=SimpleNamespace(state=app_state))


@contextmanager
def _current_user(user_id: int | None, tenant_id: str | None = TENANT) -> Generator[None]:
    """临时设置用户 / 租户上下文（收尾还原）。

    Args:
        user_id: 用户主键（None 表示无用户上下文）。
        tenant_id: 租户主键。

    Yields:
        None: 上下文生效期间。
    """
    user_token = context_module.current_user_id.set(user_id)
    tenant_token = context_module.current_tenant_id.set(tenant_id)
    try:
        yield
    finally:
        context_module.current_tenant_id.reset(tenant_token)
        context_module.current_user_id.reset(user_token)


@contextmanager
def _isolated_sources() -> Generator[None]:
    """隔离进程级数据来源注册表（先快照、收尾原样还原，避免污染同进程其它用例）。

    Yields:
        None: 注册表为空期间。
    """
    saved_sources: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList(
        (key, sources_module._SOURCES.get(key)) for key in sources_module._SOURCES
    )
    saved_factories: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList(
        (key, sources_module._FACTORIES.get(key)) for key in sources_module._FACTORIES
    )
    sources_module.reset_permission_data_sources()
    try:
        yield
    finally:
        sources_module.reset_permission_data_sources()
        for key, value in saved_sources:
            sources_module._SOURCES.set(key, value)
        for key, value in saved_factories:
            sources_module._FACTORIES.set(key, value)


@contextmanager
def _snapshot(value: PermissionSnapshot | None) -> Generator[None]:
    """临时设置当前请求快照（收尾清空）。

    Args:
        value: 快照。

    Yields:
        None: 快照生效期间。
    """
    set_current_permission_snapshot(value)
    try:
        yield
    finally:
        set_current_permission_snapshot(None)


class TestCheckerJudgement(UnitCase):
    """同步判定的四条分支：未预加载 / 豁免 / 码集 / 校验链。"""

    async def test_rejects_when_not_prepared(self) -> None:
        """未预加载即从严拒绝（提示依赖漏挂，而非默认放行）。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        with _snapshot(None):
            assert checker.check("sys:user:create") is False

    async def test_allows_exempt_tiers(self) -> None:
        """豁免层级（系统管理员 / 平台管理员）恒真，不看码集。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        for tier in (TIER_SYSTEM_ADMIN, TIER_PLATFORM_ADMIN):
            with _snapshot(PermissionSnapshot(tier=tier)):
                assert checker.check("anything:at:all") is True

    async def test_follows_code_set(self) -> None:
        """标准层级按码集判定：持有放行、未持有拒绝。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        snapshot = PermissionSnapshot(tier=TIER_STANDARD, permission_codes=ConcurrentStableSet(["sys:user:create"]))
        with _snapshot(snapshot):
            assert checker.check("sys:user:create") is True
            assert checker.check("sys:user:delete") is False

    async def test_guard_chain_can_deny(self) -> None:
        """码集命中后仍要过校验链；链拒即拒，且上下文带齐码 / 用户 / 租户。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        seen: ConcurrentStableList[Any] = ConcurrentStableList()
        snapshot = PermissionSnapshot(tier=TIER_STANDARD, permission_codes=ConcurrentStableSet(["sys:user:create"]))

        def _deny(context: Any) -> bool:
            """记录上下文并恒拒。

            Args:
                context: 校验链上下文。

            Returns:
                bool: 恒 False。
            """
            seen.add(context)
            return False

        self.monkeypatch.setattr(rbac_module, "guards_allow", _deny)
        with _snapshot(snapshot), _current_user(77):
            assert checker.check("sys:user:create") is False
        context = seen[0]
        assert (context.code, context.user_id, context.tenant_id) == ("sys:user:create", 77, TENANT)


class TestPrepare(UnitCase):
    """请求级预加载：幂等、无用户上下文直落平台层、有用户上下文经引擎计算。"""

    async def test_prepare_runs_once_per_request(self) -> None:
        """同一请求二次预加载直接返回（多权限码端点复用一次取数）。"""
        source = _Source()
        cache = _Cache()
        calls = ConcurrentStableList[Any]()

        async def _factory(request: Any) -> BasePermissionDataSource:
            """返回预置来源并计数。

            Args:
                request: 当前请求（未使用）。

            Returns:
                BasePermissionDataSource: 数据来源。
            """
            del request
            calls.add("factory")
            return source

        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=cache, pinned=_factory)
        with _current_user(7):
            await checker.aprepare(request=request)
            await checker.aprepare(request=request)
        assert len(calls) == 1
        assert source.subject_calls == 1

    async def test_prepare_without_user_sets_platform_snapshot(self) -> None:
        """无用户上下文（服务身份 / 平台运营）落平台层快照，且不解析数据来源。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=_Cache())
        with _isolated_sources(), _current_user(None):
            await checker.aprepare(request=request)
            snapshot = get_current_permission_snapshot()
        assert snapshot is not None
        assert (snapshot.tier, snapshot.exempt) == (TIER_PLATFORM_ADMIN, True)

    async def test_prepare_builds_snapshot_from_source(self) -> None:
        """有用户上下文时经引擎取数并写快照（版本取缓存、码集来自授权行）。"""
        source = _Source(
            PermissionSubjectData(
                role_ids=ConcurrentStableSet([3]),
                role_types=ConcurrentStableDict({3: "custom"}),
                grants=ConcurrentStableList([PermissionGrant(perm_type="permission", target_id=30)]),
            )
        )
        source.metadata.permission_codes.set(30, "sys:user:create")
        cache = _Cache()

        async def _factory(request: Any) -> BasePermissionDataSource:
            """返回预置来源。

            Args:
                request: 当前请求（未使用）。

            Returns:
                BasePermissionDataSource: 数据来源。
            """
            del request
            return source

        checker = RbacPermissionChecker(store=PermissionCacheStore(), ttl=99)
        request = _request(cache=cache, pinned=_factory)
        with _current_user(7):
            await checker.aprepare(request=request)
            snapshot = get_current_permission_snapshot()
            assert checker.check("sys:user:create") is True
        assert snapshot is not None
        assert (snapshot.version, snapshot.tier) == (0, TIER_STANDARD)
        assert set(snapshot.permission_codes) == {"sys:user:create"}


class TestSourceResolution(UnitCase):
    """数据来源解析三优先级与缺源拒启。"""

    async def test_pinned_factory_wins_over_process_registry(self) -> None:
        """应用固化的工厂优先于进程级「最后登记者」（多服务同进程装配的关键）。"""
        pinned_source = _Source()
        registered_source = _Source()

        async def _pinned(request: Any) -> BasePermissionDataSource:
            """返回应用固化的来源。

            Args:
                request: 当前请求（未使用）。

            Returns:
                BasePermissionDataSource: 来源。
            """
            del request
            return pinned_source

        async def _registered(request: Any) -> BasePermissionDataSource:
            """返回进程级登记的来源。

            Args:
                request: 当前请求（未使用）。

            Returns:
                BasePermissionDataSource: 来源。
            """
            del request
            return registered_source

        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=_Cache(), pinned=_pinned)
        with _isolated_sources(), _current_user(7):
            sources_module.register_permission_data_source_factory("other", _registered)
            await checker.aprepare(request=request)
        assert (pinned_source.subject_calls, registered_source.subject_calls) == (1, 0)

    async def test_request_factory_used_when_not_pinned(self) -> None:
        """无固化工厂时取进程级请求工厂（需要请求态会话的实现走这条）。"""
        factory_source = _Source()

        async def _factory(request: Any) -> BasePermissionDataSource:
            """返回工厂来源。

            Args:
                request: 当前请求（未使用）。

            Returns:
                BasePermissionDataSource: 来源。
            """
            del request
            return factory_source

        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=_Cache())
        with _isolated_sources(), _current_user(7):
            sources_module.register_permission_data_source_factory("factory", _factory)
            await checker.aprepare(request=request)
        assert factory_source.subject_calls == 1

    async def test_instance_source_used_as_last_resort(self) -> None:
        """既无固化工厂也无请求工厂时用实例型来源（跨服务契约取数的实现走这条）。"""
        source = _Source()
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=_Cache())
        with _isolated_sources(), _current_user(7):
            sources_module.register_permission_data_source(source)
            await checker.aprepare(request=request)
        assert source.subject_calls == 1

    async def test_missing_source_raises(self) -> None:
        """一个来源都没有即拒（provider 配了 rbac 却没注入取数实现）。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore())
        request = _request(cache=_Cache())
        with _isolated_sources(), _current_user(7), pytest.raises(PluginError, match="未登记权限数据来源"):
            await checker.aprepare(request=request)


def _settings() -> Any:
    """取一份独立的可改配置（用例之间不共享 `[permission]` 选项）。

    Returns:
        Any: 配置对象。
    """
    from bms_core.core.config import Settings

    return Settings()


class TestFactory(UnitCase):
    """工厂：缺源拒启、选项读取与回落、缓存仓重建。"""

    async def test_create_requires_registered_source(self) -> None:
        """未登记数据来源时构造即拒（启动期 fail-closed）。"""
        cfg = _settings()
        with _isolated_sources(), pytest.raises(PluginError, match="未登记权限数据来源"):
            RbacPermissionCheckerFactory(cfg).create()

    async def test_create_reads_options(self) -> None:
        """选项齐全时逐项落到实例（TTL / 豁免类型 / 语言 / 闲置注销）。"""
        cfg = _settings()
        cfg.permission.profile = "enterprise"
        cfg.permission.options.set("snapshot_ttl_seconds", 60)
        cfg.permission.options.set("exempt_role_types", ["system", "ops"])
        cfg.permission.options.set("locale", "en-US")
        cfg.permission.options.set("idle_timeout_seconds", 120)
        cfg.permission.options.set("idle_sweep_seconds", 15)
        source = _Source()
        with _isolated_sources():
            sources_module.register_permission_data_source(source)
            checker = RbacPermissionCheckerFactory(cfg).create()
        assert checker.idle_timeout == 120
        assert checker.sweep_interval == 15
        assert isinstance(checker.store, PermissionCacheStore)
        stats = checker.store.stats()
        assert stats["rule_max_elements"] > 0

    async def test_create_falls_back_on_bad_options(self) -> None:
        """选项类型不符即回落缺省（布尔不算整数；非列表豁免类型回落 system）。"""
        cfg = _settings()
        cfg.permission.options.set("snapshot_ttl_seconds", True)
        cfg.permission.options.set("exempt_role_types", "ops")
        cfg.permission.options.set("locale", "")
        source = _Source()
        with _isolated_sources():
            sources_module.register_permission_data_source(source)
            checker = RbacPermissionCheckerFactory(cfg).create()
        assert checker.idle_timeout == DEFAULT_IDLE_TIMEOUT
        assert checker.sweep_interval == DEFAULT_IDLE_SWEEP_INTERVAL
        assert checker.store.stats()["snapshot_max_items"] > 0


class TestRegistration(UnitCase):
    """登记：按注册表实例幂等（`is_built` 为真即跳过）。"""

    async def test_register_skips_built_registry(self) -> None:
        """注册表已构建即不再登记（装配期重复调用无副作用）。"""
        recorded = ConcurrentStableList[tuple[str, str, object]]()
        self.monkeypatch.setattr(rbac_module, "register_plugin", lambda *args: recorded.add(args))
        self.monkeypatch.setattr(rbac_module, "default_plugin_registry", lambda: SimpleNamespace(is_built=True))
        register_rbac_permission(_settings())
        assert len(recorded) == 0

    async def test_register_registers_on_fresh_registry(self) -> None:
        """注册表未构建时按 `(permission, rbac)` 登记工厂实例。"""
        recorded = ConcurrentStableList[tuple[str, str, object]]()
        self.monkeypatch.setattr(rbac_module, "register_plugin", lambda *args: recorded.add(args))
        self.monkeypatch.setattr(rbac_module, "default_plugin_registry", lambda: SimpleNamespace(is_built=False))
        register_rbac_permission(_settings())
        assert len(recorded) == 1
        key, name, factory = recorded[0]
        assert (key, name) == ("permission", RBAC_PROVIDER_NAME)
        assert isinstance(factory, RbacPermissionCheckerFactory)


class _RecordingLogger:
    """记录器替身（收集事件名与参数）。"""

    def __init__(self) -> None:
        """初始化记录表。"""
        self.events = ConcurrentStableList[tuple[str, str]]()

    def warning(self, event: str, **kwargs: object) -> None:
        """记录告警。

        Args:
            event: 事件名。
            **kwargs: 附加字段。
        """
        del kwargs
        self.events.add(("warning", event))

    def info(self, event: str, **kwargs: object) -> None:
        """记录信息。

        Args:
            event: 事件名。
            **kwargs: 附加字段。
        """
        del kwargs
        self.events.add(("info", event))


class TestIdleSweep(UnitCase):
    """闲置快照注销巡检：启停分支、单轮异常容忍、有淘汰即记日志。"""

    async def test_setup_skips_when_disabled(self) -> None:
        """阈值或周期非正即不起后台任务（不占事件循环）。"""
        store = PermissionCacheStore()
        for kwargs in (
            {"idle_timeout": 0, "sweep_interval": 1.0},
            {"idle_timeout": 60, "sweep_interval": 0},
        ):
            checker = RbacPermissionChecker(store=store, **kwargs)
            await checker.setup()
            try:
                assert checker.sweep_task is None
            finally:
                await checker.aclose()

    async def test_aclose_is_idempotent(self) -> None:
        """未起任务时关闭是空操作（装配期逆序回收会调一次）。"""
        checker = RbacPermissionChecker(store=PermissionCacheStore(), idle_timeout=0)
        assert await checker.aclose() is None

    async def test_sweep_tolerates_failures_and_logs_eviction(self) -> None:
        """单轮异常只记告警不终止；有淘汰即记信息事件。"""
        logger = _RecordingLogger()
        calls = ConcurrentStableList[int]()
        done = asyncio.Event()

        def _sweep(idle_seconds: int) -> int:
            """前两轮抛错、第三轮无淘汰、第四轮返回 1 条淘汰。

            Args:
                idle_seconds: 闲置阈值（未使用）。

            Returns:
                int: 淘汰用户数。

            Raises:
                RuntimeError: 前两轮。
            """
            del idle_seconds
            calls.add(1)
            if len(calls) < 3:
                raise RuntimeError("boom")
            if len(calls) == 3:
                return 0
            done.set()
            return 1

        self.monkeypatch.setattr(rbac_module, "get_logger", lambda name: logger)
        store = cast("Any", SimpleNamespace(sweep_idle=_sweep))
        checker = RbacPermissionChecker(store=store, idle_timeout=30, sweep_interval=0.01)
        await checker.setup()
        try:
            assert checker.sweep_task is not None
            await asyncio.wait_for(done.wait(), timeout=5)
            # 再调一次 setup：任务已在，不重复起
            await checker.setup()
            assert checker.sweep_task is not None
        finally:
            await checker.aclose()
        assert len(calls) >= 4
        assert ("warning", "permission_idle_sweep_failed") in logger.events
        # 第三轮 evicted 为 0：不记 info（避免每 60 秒刷一条空事件）
        assert ("info", "permission_idle_swept") in logger.events
        assert len([item for item in logger.events if item[1] == "permission_idle_swept"]) == 1
