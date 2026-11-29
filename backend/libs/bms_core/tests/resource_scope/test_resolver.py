"""作用域解析与四步校验（Kiwi 2747）：三入口一套判定、失败码分流、同步入口护栏。

为什么钉住：这是「这条请求能不能碰这个资源」的唯一判定点，所有入口（`require` / `per_round` /
`batch` / `frame` / `require_sync` / 管理面依赖）都委托同一个 `resolve`——各写一套就必然分叉。
判定顺序不可调：参数自洽 → 租户可用性 → 模块登记态 → 资源类型注册与归属 → 资源取值 → 产品规则；
失败码按层分流（10001 / 80001~80002 / 82009~82012），对外消息不区分「是否存在」。
另有两条易漏口径：`require_sync` 不得在有运行中事件循环时调用；`frame` 的上下文必须按 Token 复位，
异常路径同样复位，否则帧间会残留上一帧作用域。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
from types import MappingProxyType, SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import (
    ConfigError,
    ParamError,
    ScopeModuleDisabledError,
    ScopeModuleNotRegisteredError,
    ScopeResourceOutOfBoundsError,
    ScopeResourceTypeNotRegisteredError,
)
from bms_core.db.tenant import TenantContext
from bms_core.resource_scope import resolver as resolver_module
from bms_core.resource_scope.base import (
    SCOPE_RESOURCE_DISABLED,
    SCOPE_RESOURCE_ENABLED,
    ResourceScopeKey,
    ScopeResourceTypeRecord,
    register_scope_resource_types,
    reset_scope_resource_types,
)
from bms_core.resource_scope.resolver import (
    SCOPE_RESOURCE_SOURCES,
    ResolvedScope,
    SourceScopeResolver,
    SourceScopeResolverFactory,
    get_scope_resolver,
    read_scope_owner,
    read_scope_resource,
    require_scope,
)
from bms_core.resource_scope.rules import EMPTY_SCOPE_RULE_CHAIN, BaseScopeRule, ScopeRuleChain
from bms_core.services.module_registry import (
    ModuleRecord,
    ModuleStatus,
    register_service_records,
    reset_service_records,
)
from bms_core.tenant.guard import TenantTarget
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2747)


def _tenant(tenant_id: int = 1) -> TenantContext:
    """构造租户上下文。

    Args:
        tenant_id: 租户主键。

    Returns:
        TenantContext: 租户上下文。
    """
    return TenantContext(code="t1", db_key="tenant_t1", name="租户一", tenant_id=tenant_id)


class _Guard:
    """租户可用性守卫（只实现判定所需的 `require`）。"""

    def __init__(self, context: TenantContext | None = None) -> None:
        """初始化。

        Args:
            context: `require` 的返回（None 表示无主键上下文）。
        """
        self._context = context if context is not None else _tenant()

    async def require(self, target: TenantTarget | None = None) -> TenantContext:
        """返回固定租户上下文。

        Args:
            target: 租户定位（忽略）。

        Returns:
            TenantContext: 租户上下文。
        """
        del target
        return self._context


class _FixedResolver(resolver_module.BaseScopeResolver):
    """固定返回给定作用域的解析器（验证公共入口委托）。"""

    def __init__(self, *, scope: ResolvedScope | None = None, rule_chain: ScopeRuleChain | None = None) -> None:
        """初始化。

        Args:
            scope: 待返回的作用域（None 时构造模块级作用域）。
            rule_chain: 规则链。
        """
        super().__init__(rule_chain=rule_chain)
        self._scope = scope if scope is not None else ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(1, "bms"))
        self.calls = 0

    async def resolve(self, target: TenantTarget | None = None, **kwargs: object) -> ResolvedScope:
        """返回固定作用域。

        Args:
            target: 租户定位（忽略）。
            **kwargs: 其余参数（忽略）。

        Returns:
            ResolvedScope: 固定作用域。
        """
        del target, kwargs
        self.calls += 1
        return self._scope


class _RejectingRule(BaseScopeRule):
    """恒拒绝的规则（验证 `verify` 落到规则链）。"""

    def verify(self, scope: ResolvedScope) -> None:
        """恒拒绝。

        Args:
            scope: 作用域。

        Raises:
            ScopeModuleDisabledError: 恒抛（借业务错表达拒绝）。
        """
        del scope
        raise ScopeModuleDisabledError("规则拒绝")


def _request(
    *,
    path: ConcurrentStableDict[str, str] | None = None,
    query: ConcurrentStableDict[str, str] | None = None,
    app: object = None,
) -> Request:
    """构造携带指定参数与应用的请求对象。

    Args:
        path: 路径参数。
        query: 查询参数。
        app: 应用对象。

    Returns:
        Request: 请求对象。
    """
    return cast(
        "Request",
        SimpleNamespace(
            path_params=ConcurrentStableDict(path or {}),
            query_params=ConcurrentStableDict(query or {}),
            app=app,
        ),
    )


class TestResolvedScope(UnitCase):
    """解析结果：派生状态、文本形态与扩展位。"""

    async def test_effective_status(self) -> None:
        """无类型恒启用；有类型按记录两态派生。"""
        no_type = ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(1, "bms"))
        active = ResolvedScope(
            tenant=_tenant(),
            key=ResourceScopeKey(1, "bms", "user"),
            resource_type=ScopeResourceTypeRecord(resource_type_key="bms.user", name="用户"),
        )
        inactive = ResolvedScope(
            tenant=_tenant(),
            key=ResourceScopeKey(1, "bms", "user"),
            resource_type=ScopeResourceTypeRecord(resource_type_key="bms.user", name="用户", admin_status="disabled"),
        )

        assert no_type.effective_status == SCOPE_RESOURCE_ENABLED
        assert active.effective_status == SCOPE_RESOURCE_ENABLED
        assert inactive.effective_status == SCOPE_RESOURCE_DISABLED

    async def test_properties_and_text(self) -> None:
        """三属性取自三级标识；文本形态与标识一致。"""
        scope = ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(7, "bms", "user"))

        assert (scope.tenant_id, scope.module_key, scope.resource_key) == (7, "bms", "user")
        assert scope.as_text() == "7/bms/user"

    async def test_extensions_are_frozen_and_immutable(self) -> None:
        """扩展位构造即冻结；派生新作用域不改原实例（覆盖同名键）。"""
        scope = ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(1, "bms"), extensions={"trace": "a"})

        derived = scope.with_extensions(trace="b", extra=1)

        assert dict(scope.extensions) == {"trace": "a"}
        assert dict(derived.extensions) == {"trace": "b", "extra": 1}
        with pytest.raises(TypeError):
            cast("Any", scope.extensions)["trace"] = "c"

    async def test_frozen_extensions_are_kept_as_is(self) -> None:
        """已冻结的扩展位不再二次包装（避免每次派生都复制一份映射）。"""
        frozen = MappingProxyType({"a": 1})

        scope = ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(1, "bms"), extensions=frozen)

        assert scope.extensions is frozen

    async def test_extensions_copy_without_overrides(self) -> None:
        """不传覆盖项时复制原扩展位（仍是新实例）。"""
        scope = ResolvedScope(tenant=_tenant(), key=ResourceScopeKey(1, "bms"), extensions={"a": 1})

        assert dict(scope.with_extensions().extensions) == {"a": 1}


class TestBaseResolver(UnitCase):
    """公共入口：委托同一判定、上下文写入与复位、同步护栏。"""

    async def test_identity_and_rule_chain(self) -> None:
        """端口标识；规则链缺省为空链，注入即生效。"""
        chain = ScopeRuleChain(rules=ConcurrentStableFrozenList[BaseScopeRule]([_RejectingRule()]))
        resolver = _FixedResolver(rule_chain=chain)

        assert resolver.key == "scope_resolver"
        assert resolver.rule_chain is chain
        assert _FixedResolver().rule_chain is EMPTY_SCOPE_RULE_CHAIN

    async def test_require_delegates_to_resolve(self) -> None:
        """`require` 只判定不写上下文（避免残留到下一帧）。"""
        resolver = _FixedResolver()

        scope = await resolver.require(module_key="bms")

        assert scope.module_key == "bms"
        assert resolver.calls == 1

    async def test_per_round_returns_scope(self) -> None:
        """异步循环守卫每轮判定一次并返回结论。"""
        resolver = _FixedResolver()

        assert (await resolver.per_round(module_key="bms")).module_key == "bms"

    async def test_batch_and_frame_reset_context(self) -> None:
        """批处理与帧入口：进入写入、退出复位（异常路径同样复位）。"""
        resolver = _FixedResolver()

        async with resolver.batch(module_key="bms") as scope:
            assert scope.module_key == "bms"

        async with resolver.frame(module_key="bms") as frame_scope:
            assert frame_scope.module_key == "bms"

        with pytest.raises(RuntimeError, match="帧内异常"):
            async with resolver.frame(module_key="bms"):
                raise RuntimeError("帧内异常")

    async def test_require_sync_rejects_running_loop(self) -> None:
        """有运行中事件循环时同步入口即拒（不死锁）。"""
        with pytest.raises(ConfigError, match="require_sync 不可在运行中的事件循环内调用"):
            _FixedResolver().require_sync(module_key="bms")

    async def test_require_sync_works_off_loop(self) -> None:
        """无事件循环的线程内可用（同步 ops 入口）。"""
        scope = await asyncio.to_thread(_FixedResolver().require_sync, None, module_key="bms")

        assert scope.module_key == "bms"

    async def test_verify_runs_rule_chain(self) -> None:
        """`verify` 落到规则链（拒绝即抛）。"""
        chain = ScopeRuleChain(rules=ConcurrentStableFrozenList[BaseScopeRule]([_RejectingRule()]))

        with pytest.raises(ScopeModuleDisabledError, match="规则拒绝"):
            _FixedResolver(rule_chain=chain).verify(_FixedResolver()._scope)  # pyright: ignore[reportPrivateUsage]


class TestSourceResolver(UnitCase):
    """默认实现：三级解析与四步校验的失败码分流。"""

    async def setup_layer(self) -> None:
        """登记模块与资源类型（进程级视图），并复位到干净状态。"""
        await super().setup_layer()
        reset_service_records()
        reset_scope_resource_types()
        register_service_records(
            [
                ModuleRecord(module_key="bms", name="基座", table_prefix="sys_", event_domain="bms"),
                ModuleRecord(
                    module_key="txn", name="事务", table_prefix="txn_", event_domain="txn", status=ModuleStatus.DISABLED
                ),
            ]
        )
        register_scope_resource_types(
            [
                ScopeResourceTypeRecord(
                    resource_type_key="bms.user", name="用户", max_length=8, name_pattern="^[a-z]{1,8}$"
                ),
                ScopeResourceTypeRecord(
                    resource_type_key="bms.role",
                    name="角色",
                    max_length=8,
                    name_pattern="^[a-z]{1,8}$",
                    admin_status="disabled",
                ),
            ]
        )

    async def cleanup_layer(self) -> None:
        """复位进程级视图。"""
        reset_service_records()
        reset_scope_resource_types()
        await super().cleanup_layer()

    def resolver(self, context: TenantContext | None = None) -> SourceScopeResolver:
        """构造默认实现（注入租户守卫）。

        Args:
            context: 守卫返回的上下文。

        Returns:
            SourceScopeResolver: 解析器。
        """
        return SourceScopeResolver(guard_provider=lambda: cast("Any", _Guard(context)))

    async def test_module_level_scope(self) -> None:
        """模块级作用域：只校验模块键，无类型记录。"""
        scope = await self.resolver().resolve(module_key="bms")

        assert (scope.module_key, scope.resource_key, scope.resource_type) == ("bms", None, None)
        assert scope.tenant_id == 1

    async def test_resource_scope_happy_path(self) -> None:
        """资源级作用域：类型命中且取值合规。"""
        scope = await self.resolver().resolve(module_key="bms", resource_type="bms.user", resource_key="user")

        assert scope.resource_key == "user"
        assert scope.resource_type is not None
        assert scope.effective_status == SCOPE_RESOURCE_ENABLED

    async def test_resource_key_requires_type(self) -> None:
        """只给资源标识不给类型即参数错（避免用错类型规则校验）。"""
        with pytest.raises(ParamError, match="须同时提供"):
            await self.resolver().resolve(module_key="bms", resource_key="user")

    async def test_missing_tenant_id_is_config_error(self) -> None:
        """租户上下文缺主键即配置错（构不成三级作用域）。"""
        with pytest.raises(ConfigError, match="缺少主键"):
            await self.resolver(TenantContext(code="t1", db_key="tenant_t1", name="t1")).resolve(module_key="bms")

    async def test_illegal_module_and_type_forms(self) -> None:
        """模块键 / 类型标识形态非法即参数错。"""
        with pytest.raises(ParamError, match="模块键形态非法"):
            await self.resolver().resolve(module_key="Bms")
        with pytest.raises(ParamError, match="资源类型标识形态非法"):
            await self.resolver().resolve(module_key="bms", resource_type="bmsuser", resource_key="user")

    async def test_unknown_module(self) -> None:
        """模块未登记即 82009（对外不区分是否存在）。"""
        with pytest.raises(ScopeModuleNotRegisteredError):
            await self.resolver().resolve(module_key="ghost")

    async def test_disabled_module(self, monkeypatch: Any) -> None:
        """模块已登记但未启用即 82010。"""
        disabled = ModuleRecord(
            module_key="bms", name="基座", table_prefix="sys_", event_domain="bms", status=ModuleStatus.DISABLED
        )
        monkeypatch.setattr(resolver_module, "_find_module", lambda module_key: disabled)

        with pytest.raises(ScopeModuleDisabledError):
            await self.resolver().resolve(module_key="bms")

    async def test_cross_module_type_is_rejected(self) -> None:
        """类型标识前缀必须是本模块（跨模块即按未注册处理）。"""
        with pytest.raises(ScopeResourceTypeNotRegisteredError):
            await self.resolver().resolve(module_key="bms", resource_type="txn.user", resource_key="user")

    async def test_unknown_and_inactive_type(self) -> None:
        """类型未注册 / 运营期停用同码（对外不区分）。"""
        with pytest.raises(ScopeResourceTypeNotRegisteredError):
            await self.resolver().resolve(module_key="bms", resource_type="bms.ghost", resource_key="ghost")
        with pytest.raises(ScopeResourceTypeNotRegisteredError):
            await self.resolver().resolve(module_key="bms", resource_type="bms.role", resource_key="admin")

    async def test_owner_tenant_must_match(self) -> None:
        """声明归属租户与当前租户不符即越界。"""
        with pytest.raises(ScopeResourceOutOfBoundsError, match="资源越界"):
            await self.resolver().resolve(
                module_key="bms", resource_type="bms.user", resource_key="user", owner_tenant_id=999
            )

    async def test_resource_key_must_match_pattern(self) -> None:
        """取值不满足类型命名规则即越界。"""
        with pytest.raises(ScopeResourceOutOfBoundsError, match="资源越界"):
            await self.resolver().resolve(module_key="bms", resource_type="bms.user", resource_key="USER")

    async def test_rule_chain_runs_after_checks(self) -> None:
        """第四步规则链在四步通过后执行（拒绝即抛）。"""
        chain = ScopeRuleChain(rules=ConcurrentStableFrozenList[BaseScopeRule]([_RejectingRule()]))
        resolver = SourceScopeResolver(guard_provider=lambda: cast("Any", _Guard()), rule_chain=chain)

        with pytest.raises(ScopeModuleDisabledError, match="规则拒绝"):
            await resolver.resolve(module_key="bms")


class TestFactoryAndInjection(UnitCase):
    """工厂与依赖注入：规则链按声明构造、应用未装配即配置错。"""

    async def test_factory_without_requirements(self) -> None:
        """无扩展声明即空链；守卫惰性读取（缺 settings 时调用即报错）。"""
        app = SimpleNamespace(state=SimpleNamespace())

        resolver = SourceScopeResolverFactory(app).create()

        assert isinstance(resolver, SourceScopeResolver)
        assert bool(resolver.rule_chain) is False
        with pytest.raises(ConfigError, match="应用未装配 settings"):
            await resolver.resolve(module_key="bms")

    async def test_factory_accepts_options_argument(self) -> None:
        """工厂 `create(options)` 兼容调用方传参（零参口径）。"""
        app = SimpleNamespace(state=SimpleNamespace(extension_requirements=[]))

        assert isinstance(SourceScopeResolverFactory(app).create(None), SourceScopeResolver)

    async def test_factory_resolves_guard_from_settings(self, monkeypatch: Any) -> None:
        """守卫按应用配置惰性解析（装配后即可用，不捕获实例）。"""
        guard = _Guard()
        module = ModuleRecord(module_key="bms", name="基座", table_prefix="sys_", event_domain="bms")
        monkeypatch.setattr(resolver_module, "resolve_plugin", lambda *args, **kwargs: guard)
        monkeypatch.setattr(resolver_module, "_find_module", lambda module_key: module)
        settings = Settings.model_validate({"tenant_guard": {"provider": "source"}})
        app = SimpleNamespace(state=SimpleNamespace(settings=settings, extension_requirements=[]))

        scope = await SourceScopeResolverFactory(app).create().resolve(module_key="bms")

        assert scope.tenant_id == 1

    async def test_get_scope_resolver_resolves_plugin(self, monkeypatch: Any) -> None:
        """依赖注入按装配配置解析实现。"""
        sentinel = object()
        monkeypatch.setattr(resolver_module, "resolve_plugin", lambda *args, **kwargs: sentinel)
        app = SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(scope_resolver=SimpleNamespace(provider="x")))
        )

        assert get_scope_resolver(_request(app=app)) is sentinel


class TestRequireScope(UnitCase):
    """管理面依赖工厂与取参。"""

    async def test_illegal_resource_source(self) -> None:
        """取参位置非法在装配期即报错。"""
        with pytest.raises(ConfigError, match="取参位置非法"):
            require_scope("bms", "bms.user", resource_from="body")

    async def test_dependency_reads_path_and_owner(self, monkeypatch: Any) -> None:
        """依赖按配置读资源标识与归属租户，并返回已校验作用域。"""
        resolver = _FixedResolver()
        monkeypatch.setattr(resolver_module, "get_scope_resolver", lambda request: resolver)
        dependency = require_scope("bms", "bms.user", resource_from="path", owner=True)

        scope = await dependency(_request(path={"resource_key": "user"}, query={"owner_tenant_id": "1"}))

        assert scope.module_key == "bms"
        assert resolver.calls == 1

    async def test_dependency_reads_query_without_owner(self, monkeypatch: Any) -> None:
        """查询参数取值 + 不读归属租户。"""
        monkeypatch.setattr(resolver_module, "get_scope_resolver", lambda request: _FixedResolver())
        dependency = require_scope("bms", "bms.user", resource_from="query", resource_param="key")

        assert (await dependency(_request(query={"key": "user"}))).module_key == "bms"

    async def test_missing_or_illegal_params(self) -> None:
        """资源标识缺失即参数错；归属租户非十进制即参数错。"""
        with pytest.raises(ParamError, match="资源标识缺失"):
            read_scope_resource(_request(), resource_from="path", param="resource_key")
        with pytest.raises(ParamError, match="形态非法"):
            read_scope_owner(_request(query={"owner_tenant_id": "abc"}))

    async def test_owner_param_optional(self) -> None:
        """未提供归属租户返回 None，合法十进制返回整数。"""
        assert read_scope_owner(_request()) is None
        assert read_scope_owner(_request(query={"owner_tenant_id": "7"})) == 7

    async def test_sources_constant(self) -> None:
        """支持的取参位置两种（请求体不由工厂读）。"""
        assert list(SCOPE_RESOURCE_SOURCES) == ["path", "query"]
