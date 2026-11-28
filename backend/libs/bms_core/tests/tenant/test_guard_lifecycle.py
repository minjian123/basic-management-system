"""租户守卫与生命周期分发（Kiwi 2628）：只读通道、三入口、版本幂等、五动作。

为什么这层要测：异步路径（消费 / 任务 / 批处理）不经过 HTTP 中间件，停用租户的拦截全靠这里——
判定只有 `resolve` 一份，三个入口必须是同一个结论；只读通道是「运维窗口里能不能读」的开关，
判定宽一点就把写通道也打开了。生命周期分发则是 `tenant.deleted` / `tenant.purged` 的落地点：
版本比对错一次，产品的清理动作要么不执行、要么重复执行。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    ConfigError,
    EventContractError,
    ParamError,
    ServiceUnavailableError,
    TenantNotFoundError,
    TenantSuspendedError,
)
from bms_core.core.plugin import NULL_PLUGIN_NAME
from bms_core.db.tenant import TenantContext
from bms_core.events.base import EventEnvelope
from bms_core.tenant import guard as guard_module
from bms_core.tenant import lifecycle as lifecycle_module
from bms_core.tenant.guard import (
    READONLY_METHODS,
    SOURCE_TENANT_GUARD,
    BaseTenantGuard,
    SourceTenantGuard,
    SourceTenantGuardFactory,
    TenantTarget,
    get_tenant_guard,
    readonly_route_allowed,
    tenant_source_reader,
)
from bms_core.tenant.lifecycle import (
    LIFECYCLE_APPLIED,
    LIFECYCLE_SKIPPED,
    TENANT_ACTION_CREATED,
    TENANT_ACTION_DELETED,
    TENANT_ACTION_PURGED,
    TENANT_LIFECYCLE_EVENT_TYPES,
    BaseTenantResourceHandler,
    TenantLifecycleDispatcher,
    _context_of,
    build_tenant_lifecycle_event,
    get_tenant_resource_handler,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2628)


def _context(tenant_id: int | None = 7, code: str = "demo") -> TenantContext:
    """构造租户上下文。

    Args:
        tenant_id: 租户主键。
        code: 租户编码。

    Returns:
        TenantContext: 上下文。
    """
    return TenantContext(code=code, db_key=f"tenant_{code}", name=f"{code}-租户", tenant_id=tenant_id)


class _Guard(BaseTenantGuard):
    """守卫替身：记录 resolve / verify 入参。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            error: 非空时 `resolve` 恒抛该异常。
        """
        self.error = error
        self.resolved = ConcurrentStableList[tuple[str, bool]]()
        self.verified = ConcurrentStableList[str | None]()

    async def resolve(self, target: TenantTarget, *, readonly: bool = False) -> TenantContext:
        """记录定位与只读标记。

        Args:
            target: 租户定位。
            readonly: 只读通道。

        Returns:
            TenantContext: 固定上下文。

        Raises:
            Exception: 预置异常。
        """
        self.resolved.add((target.label, readonly))
        if self.error is not None:
            raise self.error
        return _context()

    def verify(self, context: TenantContext, scope: str | None = None) -> None:
        """记录扩展校验入参。

        Args:
            context: 租户上下文。
            scope: 业务范围标识。
        """
        del context
        self.verified.add(scope)


class _Lookup:
    """租户源替身：按标识分派并记录只读标记。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            error: 非空时任一取数恒抛该异常。
        """
        self.error = error
        self.calls = ConcurrentStableList[tuple[str, object, bool]]()

    def _record(self, kind: str, value: object, readonly: bool) -> TenantContext:
        """记录调用并返回上下文。

        Args:
            kind: 取数方式。
            value: 取值。
            readonly: 只读通道。

        Returns:
            TenantContext: 固定上下文。

        Raises:
            Exception: 预置异常。
        """
        self.calls.add((kind, value, readonly))
        if self.error is not None:
            raise self.error
        return _context()

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按主键取数。"""
        return self._record("id", tenant_id, readonly)

    async def by_code(self, code: str, *, readonly: bool = False) -> TenantContext:
        """按编码取数。"""
        return self._record("code", code, readonly)

    async def by_domain(self, domain: str, *, readonly: bool = False) -> TenantContext:
        """按域名取数。"""
        return self._record("domain", domain, readonly)


class TestReadonlyRouteAllowed(UnitCase):
    """只读通道判定：方法、前缀、服务键三条件，缺一不放行。"""

    async def test_rejects_write_methods_and_empty_routes(self) -> None:
        """写方法与空配置一律不放行（写通道永不因配置打开）。"""
        assert frozenset({"GET", "HEAD"}) == READONLY_METHODS
        assert (
            readonly_route_allowed(
                service_key="msg",
                method="POST",
                path="/api/v1/msg/admin/x",
                routes=ConcurrentStableList(["msg:/api/v1/msg/admin/"]),
            )
            is False
        )
        assert (
            readonly_route_allowed(service_key="msg", method="GET", path="/any", routes=ConcurrentStableList()) is False
        )

    async def test_matches_prefix_with_or_without_service_key(self) -> None:
        """前缀命中即放行；条目不带服务键时对任意服务生效。"""
        routes = ConcurrentStableList(["msg:/api/v1/msg/admin/"])
        assert (
            readonly_route_allowed(service_key="msg", method="GET", path="/api/v1/msg/admin/tenants", routes=routes)
            is True
        )
        assert (
            readonly_route_allowed(service_key="other", method="GET", path="/api/v1/msg/admin/x", routes=routes)
            is False
        )
        # 无服务键的条目仍要求 `:` 分隔（实现按冒号切分；裸路径被当作畸形条目跳过）
        assert (
            readonly_route_allowed(
                service_key=None,
                method="head",
                path="/api/v1/msg/admin/x",
                routes=ConcurrentStableList([":/api/v1/msg/"]),
            )
            is True
        )
        assert (
            readonly_route_allowed(
                service_key=None,
                method="GET",
                path="/api/v1/msg/admin/x",
                routes=ConcurrentStableList(["/api/v1/msg/"]),
            )
            is False
        )
        # 无服务键时条目里的 owner 不参与匹配，路径不命中就继续下一轮
        assert (
            readonly_route_allowed(
                service_key=None, method="GET", path="/api/v1/other", routes=ConcurrentStableList(["msg:/api/v1/msg/"])
            )
            is False
        )

    async def test_malformed_entries_warn_and_skip(self) -> None:
        """畸形条目（无冒号 / 无前缀）记告警并跳过，不影响后续条目。"""
        events = ConcurrentStableList[str]()

        def _warning(event: str, **kwargs: object) -> None:
            """记录告警。

            Args:
                event: 事件名。
                **kwargs: 字段。
            """
            events.add(f"{event}:{kwargs.get('entry')}")

        self.monkeypatch.setattr(guard_module, "_LOGGER", SimpleNamespace(warning=_warning))
        routes = ConcurrentStableList(["broken", "msg:", "msg:/api/v1/msg/"])
        assert readonly_route_allowed(service_key="msg", method="GET", path="/api/v1/msg/x", routes=routes) is True
        assert list(events) == ["tenant_readonly_route_malformed:broken", "tenant_readonly_route_malformed:msg:"]


class TestTenantTarget(UnitCase):
    """租户定位：三选一、形态校验、标签与上下文派生。"""

    async def test_requires_exactly_one_identifier(self) -> None:
        """三个标识恰好一个非空。"""
        with pytest.raises(ParamError, match="恰提供一个"):
            TenantTarget()
        with pytest.raises(ParamError, match="恰提供一个"):
            TenantTarget(code="demo", domain="demo.example.com")

    async def test_validates_identifier_shapes(self) -> None:
        """主键 / 编码 / 域名形态非法即拒（形态先于取数）。"""
        with pytest.raises(ParamError, match="主键形态非法"):
            TenantTarget(tenant_id="abc")
        with pytest.raises(ParamError, match="编码形态非法"):
            TenantTarget(code="1bad")
        with pytest.raises(ParamError, match="域名形态非法"):
            TenantTarget(domain="single")

    async def test_label_priority_and_from_context(self) -> None:
        """标签主键优先；上下文派生在有主键时用主键、否则回落编码。"""
        assert TenantTarget(tenant_id="7").label == "7"
        assert TenantTarget(code="demo").label == "demo"
        assert TenantTarget.from_context(_context(tenant_id=7)).tenant_id == "7"
        assert TenantTarget.from_context(_context(tenant_id=None, code="demo")).code == "demo"
        with pytest.raises(ParamError, match="缺少可用标识"):
            TenantTarget.from_context(_context(tenant_id=None, code=""))


class TestGuardEntrypoints(UnitCase):
    """三个入口共用一份判定，扩展钩子逐个入口都调用。"""

    async def test_require_resolves_and_verifies(self) -> None:
        """常规入口按定位判定后调用扩展校验（scope 原样转交）。"""
        guard = _Guard()
        context = await guard.require(TenantTarget(code="demo"), scope="ns-1")
        assert context.code == "demo"
        assert list(guard.resolved) == [("demo", False)]
        assert list(guard.verified) == ["ns-1"]

    async def test_readonly_forwards_flag(self) -> None:
        """只读通道把标记透传给取数判定，扩展校验照常执行。"""
        guard = _Guard()
        await guard.require(TenantTarget(code="demo"), scope="ns", readonly=True)
        assert list(guard.resolved) == [("demo", True)]
        assert list(guard.verified) == ["ns"]

    async def test_per_round_delegates(self) -> None:
        """每轮入口与单次入口结论一致。"""
        guard = _Guard()
        await guard.per_round(TenantTarget(code="demo"))
        assert list(guard.resolved) == [("demo", False)]

    async def test_batch_checks_once(self) -> None:
        """批处理入口进入时校验一次。"""
        guard = _Guard()
        async with guard.batch(TenantTarget(code="demo")) as context:
            assert context.code == "demo"
        assert len(guard.resolved) == 1

    async def test_require_sync_rejects_running_loop(self) -> None:
        """运行中的事件循环里调同步入口即拒（不降级成放行）。"""
        with pytest.raises(ConfigError, match="不可在运行中的事件循环内调用"):
            _Guard().require_sync(TenantTarget(code="demo"))

    async def test_base_verify_is_noop(self) -> None:
        """基类扩展钩子缺省什么都不做（产品按需覆写）。"""
        assert BaseTenantGuard.verify(cast("Any", _Guard()), _context()) is None

    def test_require_sync_runs_without_loop(self) -> None:
        """无线程内事件循环时同步入口正常返回。"""
        guard = _Guard()
        assert guard.require_sync(TenantTarget(code="demo"), scope="ns").code == "demo"
        assert list(guard.verified) == ["ns"]


class TestTargetResolution(UnitCase):
    """定位缺省化：显式定位优先，否则取含主键的请求上下文。"""

    async def test_explicit_target_wins(self) -> None:
        """显式定位不读上下文。"""
        self.monkeypatch.setattr(guard_module, "get_tenant_context", lambda: _context(tenant_id=99))
        guard = _Guard()
        await guard.require(TenantTarget(code="demo"))
        assert list(guard.resolved) == [("demo", False)]

    async def test_missing_context_is_rejected(self) -> None:
        """无上下文即拒。"""
        self.monkeypatch.setattr(guard_module, "get_tenant_context", lambda: None)
        with pytest.raises(ConfigError, match="未提供租户标识"):
            await _Guard().require()

    async def test_demo_fallback_context_is_rejected(self) -> None:
        """演示兜底（无主键）一律拒——否则异步路径会被无形放行。"""
        self.monkeypatch.setattr(guard_module, "get_tenant_context", lambda: _context(tenant_id=None))
        with pytest.raises(ConfigError, match="未提供租户标识"):
            await _Guard().require()

    async def test_context_with_tenant_id_is_used(self) -> None:
        """有主键的上下文派生为定位。"""
        self.monkeypatch.setattr(guard_module, "get_tenant_context", lambda: _context(tenant_id=42))
        guard = _Guard()
        await guard.require()
        assert list(guard.resolved) == [("42", False)]


class TestSourceGuard(UnitCase):
    """默认实现：按标识分派租户源，停用 / 未知记告警，不可达原样冒泡。"""

    async def test_dispatches_by_identifier(self) -> None:
        """三种定位分别走 by_id / by_code / by_domain，只读标记透传。"""
        lookup = _Lookup()
        guard = SourceTenantGuard(source_provider=lambda: cast("Any", lookup))
        await guard.resolve(TenantTarget(tenant_id="7"))
        await guard.resolve(TenantTarget(code="demo"), readonly=True)
        await guard.resolve(TenantTarget(domain="demo.example.com"))
        assert list(lookup.calls) == [
            ("id", "7", False),
            ("code", "demo", True),
            ("domain", "demo.example.com", False),
        ]

    async def test_suspended_and_unknown_are_logged(self) -> None:
        """停用与未知各记一条告警后原样抛出。"""
        events = ConcurrentStableList[str]()

        def _warning(event: str, **kwargs: object) -> None:
            """记录告警。

            Args:
                event: 事件名。
                **kwargs: 字段。
            """
            events.add(f"{event}:{kwargs.get('tenant')}")

        self.monkeypatch.setattr(guard_module, "_LOGGER", SimpleNamespace(warning=_warning))
        suspended = SourceTenantGuard(source_provider=lambda: cast("Any", _Lookup(error=TenantSuspendedError("停用"))))
        with pytest.raises(TenantSuspendedError):
            await suspended.resolve(TenantTarget(code="demo"))
        unknown = SourceTenantGuard(source_provider=lambda: cast("Any", _Lookup(error=TenantNotFoundError("未知"))))
        with pytest.raises(TenantNotFoundError):
            await unknown.resolve(TenantTarget(code="demo"))
        assert list(events) == ["tenant_guard_blocked:demo", "tenant_guard_unknown:demo"]

    async def test_other_errors_bubble_without_warning(self) -> None:
        """租户源不可达不额外记告警（fail-closed 由上层映射 503）。"""
        events = ConcurrentStableList[str]()

        def _warning(event: str, **kwargs: object) -> None:
            """记录告警。

            Args:
                event: 事件名。
                **kwargs: 字段。
            """
            events.add(event)

        self.monkeypatch.setattr(guard_module, "_LOGGER", SimpleNamespace(warning=_warning))
        guard = SourceTenantGuard(source_provider=lambda: cast("Any", _Lookup(error=ServiceUnavailableError("不可达"))))
        with pytest.raises(ServiceUnavailableError):
            await guard.resolve(TenantTarget(code="demo"))
        assert list(events) == []

    async def test_plugin_metadata(self) -> None:
        """默认实现名与契约键对齐插件体系。"""
        assert (SOURCE_TENANT_GUARD, BaseTenantGuard.key, BaseTenantGuard.plugin_key) == (
            "source",
            "tenant_guard",
            "tenant_guard",
        )
        assert BaseTenantGuard.plugin_name == NULL_PLUGIN_NAME


class TestSourceReader(UnitCase):
    """惰性租户源读取器与工厂。"""

    async def test_reader_returns_assembled_source(self) -> None:
        """装配好的租户源原样返回。"""
        source = _Lookup()
        reader = tenant_source_reader(SimpleNamespace(state=SimpleNamespace(tenant_source=source)))
        assert reader() is source

    async def test_reader_rejects_missing_source(self) -> None:
        """应用无 state 或缺租户源即拒（守卫不可用要说清楚）。"""
        with pytest.raises(ConfigError, match="租户源未装配"):
            tenant_source_reader(SimpleNamespace())()
        with pytest.raises(ConfigError, match="租户源未装配"):
            tenant_source_reader(SimpleNamespace(state=SimpleNamespace()))()

    async def test_factory_reads_source_lazily(self) -> None:
        """工厂构造时不读租户源，每次判定读一次（不捕获旧实例）。"""
        source = _Lookup()

        class _CountingState:
            """只读计数器：记录 `tenant_source` 被读取的次数。"""

            def __init__(self) -> None:
                """初始化计数。"""
                self.reads = 0

            @property
            def tenant_source(self) -> object:
                """返回租户源并计数。

                Returns:
                    object: 租户源。
                """
                self.reads += 1
                return source

        state = _CountingState()
        guard = SourceTenantGuardFactory(SimpleNamespace(state=state)).create()
        assert state.reads == 0
        await guard.resolve(TenantTarget(code="demo"))
        await guard.resolve(TenantTarget(code="demo"))
        assert (state.reads, len(source.calls)) == (2, 2)


class TestGuardProvider(UnitCase):
    """依赖注入提供者按配置解析插件。"""

    async def test_resolves_by_configured_provider(self) -> None:
        """按 `[tenant_guard].provider` 解析并校验契约版本。"""
        calls = ConcurrentStableList[tuple[object, ...]]()

        def _resolve(*args: object, **kwargs: object) -> object:
            """记录解析入参。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。

            Returns:
                object: 哨兵。
            """
            calls.add((*args, kwargs.get("expected_version")))
            return "guard"

        self.monkeypatch.setattr(guard_module, "resolve_plugin", _resolve)
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=SimpleNamespace(tenant_guard=SimpleNamespace(provider="source")))
            )
        )
        assert get_tenant_guard(cast("Any", request)) == "guard"
        assert calls[0] == ("tenant_guard", "source", BaseTenantGuard.contract_version)

    async def test_resource_handler_uses_its_own_provider(self) -> None:
        """资源处理器按 `[tenant_resources].provider` 解析（与守卫不同键）。"""
        calls = ConcurrentStableList[tuple[object, ...]]()

        def _resolve(*args: object, **kwargs: object) -> object:
            """记录解析入参。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。

            Returns:
                object: 哨兵。
            """
            calls.add((*args, kwargs.get("expected_version")))
            return "handler"

        self.monkeypatch.setattr(lifecycle_module, "resolve_plugin", _resolve)
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=SimpleNamespace(tenant_resources=SimpleNamespace(provider="null")))
            )
        )
        assert get_tenant_resource_handler(cast("Any", request)) == "handler"
        assert calls[0] == ("tenant_resources", "null", BaseTenantResourceHandler.contract_version)


class TestLifecycleEvent(UnitCase):
    """事件构造：类型白名单、载荷字段与聚合键。"""

    async def test_builds_envelope_with_optional_fields(self) -> None:
        """五类类型可构造；version / extra / trace / 时间按需写入。"""
        occurred = datetime(2026, 1, 1, 0, 0, 0)
        event = build_tenant_lifecycle_event(
            event_type="tenant.purged",
            tenant_id=7,
            db_key="tenant_demo",
            status="purged",
            version=5,
            occurred_at=occurred,
            trace_id="t-1",
            extra=ConcurrentStableDict({"dropped_services": ConcurrentStableList(["msg"])}),
        )
        assert event.event_type == "tenant.purged"
        assert event.tenant_id == "7"
        assert event.aggregate_key == "tenant:7"
        assert (event.trace_id, event.occurred_at) == ("t-1", occurred)
        assert event.payload["tenant_id"] == "7"
        assert (event.payload["db_key"], event.payload["status"]) == ("tenant_demo", "purged")
        assert (event.payload["version"], list(cast("Any", event.payload["dropped_services"]))) == (5, ["msg"])

    async def test_omits_version_when_absent(self) -> None:
        """未给版本时不写载荷字段（消费侧按 0 处理）。"""
        event = build_tenant_lifecycle_event(event_type="tenant.created", tenant_id="7", db_key="d", status="active")
        assert "version" not in event.payload

    async def test_rejects_unknown_event_type(self) -> None:
        """非五类事件类型即拒（编程错误）。"""
        with pytest.raises(ConfigError, match="非法租户生命周期事件类型"):
            build_tenant_lifecycle_event(event_type="tenant.renamed", tenant_id=7, db_key="d", status="active")
        assert set(TENANT_LIFECYCLE_EVENT_TYPES) == {
            "tenant.created",
            "tenant.suspended",
            "tenant.activated",
            "tenant.deleted",
            "tenant.purged",
        }

    async def test_context_requires_mandatory_fields(self) -> None:
        """缺 tenant_id / 非十进制 / 缺 db_key / 缺 status 都判契约错误。"""
        base = ConcurrentStableDict[str, object]({"tenant_id": "7", "db_key": "d", "status": "active"})

        def _event(payload: ConcurrentStableDict[str, object]) -> EventEnvelope:
            """构造信封。

            Args:
                payload: 载荷。

            Returns:
                EventEnvelope: 信封。
            """
            return EventEnvelope(event_type="tenant.created", payload=payload)

        with pytest.raises(EventContractError, match="缺少 tenant_id"):
            _context_of(_event(ConcurrentStableDict({"db_key": "d", "status": "active"})), action="created")
        with pytest.raises(EventContractError, match="缺少 tenant_id"):
            _context_of(_event(ConcurrentStableDict({"tenant_id": "", "db_key": "d", "status": "a"})), action="created")
        with pytest.raises(EventContractError, match="非十进制"):
            _context_of(
                _event(ConcurrentStableDict({"tenant_id": "abc", "db_key": "d", "status": "a"})), action="created"
            )
        with pytest.raises(EventContractError, match="缺少 db_key"):
            _context_of(_event(ConcurrentStableDict({"tenant_id": "7", "status": "a"})), action="created")
        with pytest.raises(EventContractError, match="缺少 status"):
            _context_of(_event(ConcurrentStableDict({"tenant_id": "7", "db_key": "d"})), action="created")
        assert _context_of(_event(base), action="created").version == 0

    async def test_context_rejects_non_integer_version(self) -> None:
        """版本非整数（含布尔）即判契约错误。"""
        for value in ("5", True):
            payload = ConcurrentStableDict[str, object](
                {"tenant_id": "7", "db_key": "d", "status": "a", "version": value}
            )
            with pytest.raises(EventContractError, match="version 非整数"):
                _context_of(EventEnvelope(event_type="tenant.created", payload=payload), action="created")


class _Handler(BaseTenantResourceHandler):
    """资源动作替身：记录动作与账本，可配置失败。"""

    def __init__(self, *, applied: int = -1, error: Exception | None = None) -> None:
        """初始化。

        Args:
            applied: 已处理版本。
            error: 非空时动作恒抛该异常。
        """
        self._applied = applied
        self.error = error
        self.actions = ConcurrentStableList[str]()
        self.marks = ConcurrentStableList[tuple[str, int]]()

    async def applied_version(self, *, tenant_id: int, action: str) -> int:
        """返回预置版本。"""
        del tenant_id, action
        return self._applied

    async def mark_applied(self, *, tenant_id: int, action: str, version: int) -> None:
        """记录记账。"""
        del tenant_id
        self.marks.add((action, version))

    async def on_created(self, context: Any) -> None:
        """记录动作。"""
        self.actions.add("created")

    async def on_suspended(self, context: Any) -> None:
        """记录动作。"""
        self.actions.add("suspended")

    async def on_activated(self, context: Any) -> None:
        """记录动作。"""
        self.actions.add("activated")

    async def on_deleted(self, context: Any) -> None:
        """记录动作。"""
        self.actions.add("deleted")

    async def on_purged(self, context: Any) -> None:
        """记录动作（可配置失败）。"""
        if self.error is not None:
            raise self.error
        self.actions.add("purged")


def _event_for(event_type: str, *, version: int = 2, tenant_id: str = "7") -> EventEnvelope:
    """构造生命周期事件。

    Args:
        event_type: 事件类型。
        version: 版本戳。
        tenant_id: 租户主键文本。

    Returns:
        EventEnvelope: 事件。
    """
    return EventEnvelope(
        event_type=event_type,
        payload=ConcurrentStableDict(
            {"tenant_id": tenant_id, "db_key": "tenant_demo", "status": "active", "version": version}
        ),
        event_id="e-1",
    )


class TestDispatcher(UnitCase):
    """分发器：类型校验、版本幂等、五动作路由。"""

    async def test_rejects_non_lifecycle_events(self) -> None:
        """非生命周期事件即判契约错误（消费侧转死信）。"""
        with pytest.raises(EventContractError, match="非租户生命周期事件"):
            await TenantLifecycleDispatcher(handler=_Handler()).dispatch(EventEnvelope(event_type="order.created"))

    async def test_skips_when_version_not_newer(self) -> None:
        """版本不新即跳过（不调动作、不记账）。"""
        handler = _Handler(applied=2)
        dispatcher = TenantLifecycleDispatcher(handler=handler)
        assert await dispatcher.dispatch(_event_for("tenant.deleted", version=2)) == LIFECYCLE_SKIPPED
        assert handler.actions == ConcurrentStableList()
        assert handler.marks == ConcurrentStableList()

    async def test_applies_and_records(self) -> None:
        """版本更新时执行动作并记账。"""
        handler = _Handler(applied=1)
        dispatcher = TenantLifecycleDispatcher(handler=handler)
        assert await dispatcher.dispatch(_event_for("tenant.deleted", version=2)) == LIFECYCLE_APPLIED
        assert list(handler.actions) == ["deleted"]
        assert list(handler.marks) == [("deleted", 2)]

    async def test_routes_all_five_actions(self) -> None:
        """五类事件各路由到对应动作（分支全覆盖）。"""
        handler = _Handler(applied=-1)
        dispatcher = TenantLifecycleDispatcher(handler=handler)
        for event_type in (
            "tenant.created",
            "tenant.suspended",
            "tenant.activated",
            "tenant.deleted",
            "tenant.purged",
        ):
            await dispatcher.dispatch(_event_for(event_type))
        assert list(handler.actions) == ["created", "suspended", "activated", "deleted", "purged"]

    async def test_action_failure_propagates_without_mark(self) -> None:
        """动作失败原样上抛且不记账（交给消费组重试 / 死信）。"""
        handler = _Handler(error=RuntimeError("清理失败"))
        dispatcher = TenantLifecycleDispatcher(handler=handler)
        with pytest.raises(RuntimeError, match="清理失败"):
            await dispatcher.dispatch(_event_for("tenant.purged"))
        assert handler.marks == ConcurrentStableList()

    async def test_default_actions_and_purged_warning(self) -> None:
        """基类四动作空操作，`on_purged` 缺省记告警（不静默）。"""
        events = ConcurrentStableList[str]()

        def _warning(event: str, **kwargs: object) -> None:
            """记录告警。

            Args:
                event: 事件名。
                **kwargs: 字段。
            """
            events.add(f"{event}:{kwargs.get('tenant_id')}")

        self.monkeypatch.setattr(
            lifecycle_module, "_LOGGER", SimpleNamespace(warning=_warning, info=lambda *a, **k: None)
        )

        class _Bare(BaseTenantResourceHandler):
            """只实现账本、不动作用默认实现。"""

            async def applied_version(self, *, tenant_id: int, action: str) -> int:
                """无记录。"""
                del tenant_id, action
                return -1

            async def mark_applied(self, *, tenant_id: int, action: str, version: int) -> None:
                """不记账。"""
                del tenant_id, action, version

        handler = _Bare()
        context = lifecycle_module.TenantLifecycleContext(
            tenant_id=7, action=TENANT_ACTION_DELETED, version=1, db_key="d", status="deleted"
        )
        assert await handler.on_created(context) is None
        assert await handler.on_suspended(context) is None
        assert await handler.on_activated(context) is None
        assert await handler.on_deleted(context) is None
        assert await handler.on_purged(context) is None
        assert list(events) == ["tenant_purged_unhandled:7"]
        assert TENANT_ACTION_CREATED == "created"
        assert TENANT_ACTION_PURGED == "purged"
