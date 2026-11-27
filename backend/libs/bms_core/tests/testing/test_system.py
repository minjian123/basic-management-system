"""全系统装配组件（Kiwi 2594）：装配一次、取用与复位。

重写口径：装配容器是「真实运行形态」的替身，用例只用**假应用**（FastAPI + 计数器 lifespan）
验证六件事——按清单装配并进 lifespan、失败整体回滚、重复装配拒绝、客户端按服务路由、
逐例复位不重建应用、进程内传输被替换并在退出时还原。
进程级登记（`_system`）属全局量：用例层 `setup_layer` 保存、`cleanup_layer` 还原。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing import system as system_module
from bms_core.testing.case import UnitCase
from bms_core.testing.system import (
    AssembledSystem,
    AssembledTransport,
    ServiceContextMiddleware,
    assemble_count,
    assembled_at,
    get_assembled_system,
    in_process_service_calls,
    reset_assembled_system,
    set_assembled_system,
)

pytestmark = pytest.mark.kiwi_id(2594)


def _factory(events: ConcurrentStableList[str], key: str) -> Callable[[], FastAPI]:
    """造一个带计数器 lifespan 的假应用工厂。"""

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
        del app
        events.append(f"start:{key}")
        yield
        events.append(f"stop:{key}")

    def _build() -> FastAPI:
        app = FastAPI(lifespan=_lifespan)

        @app.get("/ping")
        async def _ping() -> dict[str, str]:  # bare-collections:allow - FastAPI 路由返回体（框架按 JSON 序列化）
            return {"service": key}

        return app

    return _build


class TestAssembly(UnitCase):
    """装配：顺序、回调、计数、失败回滚、重复拒绝。"""

    async def setup_layer(self) -> None:
        """保存进程级登记（本会话的装配态应用不能被用例清掉）。"""
        await super().setup_layer()
        self._saved_system = system_module._system  # pyright: ignore[reportPrivateUsage]

    async def cleanup_layer(self) -> None:
        """还原进程级登记。"""
        system_module._system = self._saved_system  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()

    async def test_runs_lifespan_once_and_records_metrics(self) -> None:
        """装配：按清单顺序建应用并进 lifespan；计数 +1、首装时刻落库。"""
        events: ConcurrentStableList[str] = ConcurrentStableList()
        created: ConcurrentStableList[str] = ConcurrentStableList()
        started: ConcurrentStableList[str] = ConcurrentStableList()
        counted_before = assemble_count()

        system = AssembledSystem(
            ConcurrentStableDict(
                {
                    "platform": _factory(events, "platform"),
                    "identity": _factory(events, "identity"),
                }
            ),
            before_create=created.append,
            before_start=lambda key, app: started.append(f"{key}:{type(app).__name__}"),
        )
        await system.assemble()

        try:
            assert tuple(system.apps) == ("platform", "identity")
            assert events == ["start:platform", "start:identity"]
            assert created == ["platform", "identity"]
            assert started == ["platform:FastAPI", "identity:FastAPI"]
            assert assemble_count() == counted_before + 1
            assert assembled_at() is not None
            # 每个应用都挂上了服务上下文中间件（请求期切配置分槽键）
            assert any(item.cls is ServiceContextMiddleware for item in system.app("platform").user_middleware)
        finally:
            await system.aclose()

        assert events == ["start:platform", "start:identity", "stop:identity", "stop:platform"]
        assert tuple(system.apps) == ()

    async def test_twice_is_rejected(self) -> None:
        """只允许装配一次：第二次直接报错，不静默重建。"""
        system = AssembledSystem(ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}))
        await system.assemble()
        try:
            with pytest.raises(RuntimeError, match="只允许装配一次"):
                await system.assemble()
        finally:
            await system.aclose()

    async def test_failure_rolls_back_everything(self) -> None:
        """中途失败：已进 lifespan 的应用全部退出、apps 清空、异常照抛（不带病继续）。"""
        events: ConcurrentStableList[str] = ConcurrentStableList()

        def _boom() -> FastAPI:
            raise RuntimeError("装配失败")

        system = AssembledSystem(ConcurrentStableDict({"platform": _factory(events, "platform"), "broken": _boom}))

        with pytest.raises(RuntimeError, match="装配失败"):
            await system.assemble()

        assert tuple(system.apps) == ()
        assert events == ["start:platform", "stop:platform"]

    async def test_aclose_without_assemble_is_noop(self) -> None:
        """未装配就收尾：不建栈、不抛错（夹具 teardown 可能早于装配）。"""
        system = AssembledSystem(ConcurrentStableDict(), counted=False)

        await system.aclose()

        assert tuple(system.apps) == ()

    async def test_uncounted_system_does_not_touch_metrics(self) -> None:
        """组件自测传 `counted=False`：不污染「一轮只装配一次」的取证。"""
        counted_before = assemble_count()
        system = AssembledSystem(
            ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}), counted=False
        )
        await system.assemble()
        try:
            assert assemble_count() == counted_before
        finally:
            await system.aclose()

    async def test_holds_insertion_order(self) -> None:
        """服务清单保持插入序（装配顺序即声明顺序）；未装配时无栈、无应用。"""
        system = AssembledSystem(
            ConcurrentStableDict(
                {"b": _factory(ConcurrentStableList(), "b"), "a": _factory(ConcurrentStableList(), "a")}
            ),
            counted=False,
        )

        assert tuple(system._factories) == ("b", "a")  # pyright: ignore[reportPrivateUsage]
        assert tuple(system.apps) == ()
        assert system._stack is None  # pyright: ignore[reportPrivateUsage]


class TestAppLookupAndClient(UnitCase):
    """取应用与客户端。"""

    async def setup_layer(self) -> None:
        """保存进程级登记。"""
        await super().setup_layer()
        self._saved_system = system_module._system  # pyright: ignore[reportPrivateUsage]

    async def cleanup_layer(self) -> None:
        """还原进程级登记。"""
        system_module._system = self._saved_system  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()

    async def test_lookup_reports_available_services(self) -> None:
        """未装配的服务：报错里带可用清单，便于定位（不静默返回 None）。"""
        system = AssembledSystem(
            ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}), counted=False
        )
        await system.assemble()
        try:
            with pytest.raises(RuntimeError, match="可用：platform"):
                system.app("tenant")
        finally:
            await system.aclose()

        with pytest.raises(RuntimeError, match="可用：无"):
            AssembledSystem(ConcurrentStableDict()).app("platform")

    async def test_client_routes_to_assembled_app_and_injects_headers(self) -> None:
        """客户端按服务键指向已装配应用（不起服务器），默认请求头统一注入。"""
        system = AssembledSystem(
            ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}),
            counted=False,
        )
        await system.assemble()
        try:
            async with system.client("platform", headers=ConcurrentStableFrozenDict({"X-Probe": "1"})) as client:
                response = await client.get("/ping")
                assert client.headers["x-probe"] == "1"
            assert response.status_code == 200
            assert response.json() == {"service": "platform"}

            # 不传默认头：客户端照常可用（头为空不是错误）
            async with system.client("platform") as client:
                assert (await client.get("/ping")).status_code == 200
        finally:
            await system.aclose()

    async def test_context_middleware_passes_non_http_scope(self) -> None:
        """非 HTTP 作用域（lifespan）直接透传，不切配置分槽键。"""
        seen: ConcurrentStableList[str] = ConcurrentStableList()

        async def _inner(scope: Any, receive: Any, send: Any) -> None:
            seen.append(str(scope["type"]))

        middleware = ServiceContextMiddleware(_inner)
        await middleware({"type": "lifespan"}, None, None)

        assert seen == ["lifespan"]

    async def test_context_middleware_sets_service_from_scope(self) -> None:
        """请求期按 `scope["app"]` 上的服务身份切配置分槽键，退出即还原。"""
        from bms_core.core.config import current_service

        seen: ConcurrentStableList[str] = ConcurrentStableList()

        async def _inner(scope: Any, receive: Any, send: Any) -> None:
            del scope, receive, send
            seen.add(current_service())

        middleware = ServiceContextMiddleware(_inner)
        scope = {
            "type": "http",
            "app": SimpleNamespace(state=SimpleNamespace(service_identity=SimpleNamespace(name="platform"))),
        }
        await middleware(scope, None, None)

        assert tuple(seen) == ("platform",)
        assert current_service() == ""

    async def test_reset_per_test_clears_tenant_cache_only_when_present(self) -> None:
        """逐例复位：清租户源缓存；没有该缓存的应用直接跳过（不重建应用）。"""
        cache = MemoryCacheRegion()
        cache.set("tenant:demo", object(), ttl=0)

        with_cache = SimpleNamespace(state=SimpleNamespace(tenant_source=SimpleNamespace(cache=cache)))
        system = AssembledSystem(ConcurrentStableDict(), counted=False)
        system.apps["platform"] = cast("Any", with_cache)
        system.apps["identity"] = cast("Any", SimpleNamespace())

        system.reset_per_test()

        assert cache.get("tenant:demo") is None


class TestProcessRegistry(UnitCase):
    """进程级登记三件套。"""

    async def setup_layer(self) -> None:
        """保存进程级登记。"""
        await super().setup_layer()
        self._saved_system = system_module._system  # pyright: ignore[reportPrivateUsage]

    async def cleanup_layer(self) -> None:
        """还原进程级登记。"""
        system_module._system = self._saved_system  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()

    async def test_registry_requires_assembly_first(self) -> None:
        """未装配即取 → 报错；登记 / 取 / 清三件套闭环。"""
        reset_assembled_system()
        with pytest.raises(RuntimeError, match="尚未装配"):
            get_assembled_system()

        system = AssembledSystem(ConcurrentStableDict(), counted=False)
        set_assembled_system(system)
        assert get_assembled_system() is system

        reset_assembled_system()
        with pytest.raises(RuntimeError, match="尚未装配"):
            get_assembled_system()


class TestAssembledTransport(UnitCase):
    """进程内传输与工厂替换。"""

    async def test_routes_by_host_and_rejects_unknown(self) -> None:
        """主机名即服务键，未装配的服务显式报错（不回落网络）。"""
        system = AssembledSystem(
            ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}), counted=False
        )
        await system.assemble()
        transport = AssembledTransport(system)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://platform") as client:
                response = await client.get("/ping")
                assert response.json() == {"service": "platform"}
                # 同一服务复用已建传输（httpx 退出客户端时会关传输，故在块内断言）
                assert tuple(transport.transports) == ("platform",)
                assert (await client.get("/ping")).status_code == 200

            with pytest.raises(RuntimeError, match="未装配"):
                await transport.handle_async_request(httpx.Request("GET", "http://tenant/ping"))
        finally:
            await transport.aclose()
            await system.aclose()

        assert tuple(transport.transports) == ()

    async def test_in_process_calls_patch_factory_and_restore(self) -> None:
        """装配期把服务间客户端换成进程内传输，退出后还原工厂方法。"""
        from bms_core.core.assembly import HttpServiceClientFactory

        class _FakeClient:
            def __init__(self) -> None:
                self._transport: object | None = None

        def _fake_create(self: object, options: object = None) -> _FakeClient:
            del self, options
            return _FakeClient()

        self.monkeypatch.setattr(HttpServiceClientFactory, "create", _fake_create)
        system = AssembledSystem(
            ConcurrentStableDict({"platform": _factory(ConcurrentStableList(), "platform")}), counted=False
        )
        await system.assemble()
        try:
            async with in_process_service_calls(system) as transport:
                client = HttpServiceClientFactory.__new__(HttpServiceClientFactory).create()
                assert client._transport is transport  # pyright: ignore[reportPrivateUsage]
            assert HttpServiceClientFactory.create is _fake_create
        finally:
            await system.aclose()
