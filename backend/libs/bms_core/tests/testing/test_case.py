"""测试基类体系（Kiwi 2579）：生命周期 / 分层记录 / 接线 / 能力层报错。

重写口径：被测对象是 `Case` 的模板契约，属**纯单元**——`db_kind` / `service_key` 留空，
不碰共享库、不装配应用；需要接线的路径用假 `CaseProviders` 注入，收尾把实现**放回**原值
（不是 reset 成 None：同进程后续用例会因未接线直接报错）。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing import case as case_module
from bms_core.testing.case import (
    ApiCase,
    Case,
    CaseProviders,
    DbCase,
    FlowCase,
    UnitCase,
    get_case_providers,
    register_case_providers,
    reset_case_providers,
)
from tests_support.shared_access import shared_platform_url

pytestmark = [
    pytest.mark.kiwi_id(2579),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="create"),
]


class _Recorder(UnitCase):
    """记录分层钩子调用顺序的替身。"""

    def __init__(self) -> None:
        """初始化调用记录。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def setup_layer(self) -> None:
        """记录分层装配。"""
        await super().setup_layer()
        self.calls.add("setup_layer")

    async def assert_invariants(self) -> None:
        """记录不变量断言。"""
        self.calls.add("assert_invariants")

    async def cleanup_layer(self) -> None:
        """记录分层清理。"""
        self.calls.add("cleanup_layer")


class TestLifecycle(UnitCase):
    """生命周期顺序与命名空间 / 分层记录。"""

    async def test_order_and_namespace(self) -> None:
        """生命周期：setup_layer → assert_invariants → cleanup_layer；命名空间与分层记录就绪。"""
        case = _Recorder()
        case.nodeid = "tests/test_case.py::test_x"

        await case.asyncSetUp()
        try:
            assert case.ns.prefix.startswith("w")
            assert len(case.ns.prefix) == 10
            assert tuple(case.layers) == (f"ns={case.ns.prefix}",)
        finally:
            await case.asyncTearDown()

        assert tuple(case.calls) == ("setup_layer", "assert_invariants", "cleanup_layer")

    async def test_cleanup_runs_when_invariants_fail(self) -> None:
        """不变量失败：cleanup_layer 仍执行（finally 语义），异常照抛。"""

        class _Broken(_Recorder):
            async def assert_invariants(self) -> None:
                self.calls.add("assert_invariants")
                raise AssertionError("不变量失败")

        case = _Broken()
        await case.asyncSetUp()

        with pytest.raises(AssertionError, match="不变量失败"):
            await case.asyncTearDown()

        assert tuple(case.calls) == ("setup_layer", "assert_invariants", "cleanup_layer")


class TestProviders(UnitCase):
    """接线：身份与参数经 `CaseProviders` 生效并记录到层。"""

    async def test_identity_and_config_go_through_providers(self) -> None:
        """身份与参数经 `CaseProviders` 生效，并记进 `layers`（出厂问题能定位到层）。"""
        calls: ConcurrentStableList[object] = ConcurrentStableList()

        @asynccontextmanager
        async def _config(values: ConcurrentStableFrozenDict[str, object]) -> AsyncGenerator[None]:
            calls.add(("config", tuple(sorted(values))))
            yield

        async def _identity(name: str) -> None:
            calls.add(("identity", name))

        def _db_url(kind: str) -> str:
            raise AssertionError(f"本用例不该取库：{kind}")

        def _headers() -> ConcurrentStableFrozenDict[str, str]:
            return ConcurrentStableFrozenDict({"Authorization": "Bearer probe"})

        saved = get_case_providers()
        register_case_providers(CaseProviders(db_url=_db_url, identity=_identity, config=_config, headers=_headers))
        try:

            class _Declared(UnitCase):
                identity = "system_admin"
                config = ConcurrentStableFrozenDict({"a.b": 1})

            case = _Declared()
            await case.asyncSetUp()
            await case.asyncTearDown()

            assert ("identity", "system_admin") in calls
            assert ("config", ("a.b",)) in calls
            assert any(layer.startswith("identity=") for layer in case.layers)
            assert any(layer.startswith("config=") for layer in case.layers)
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_unwired_providers_report_config_error(self) -> None:
        """未接线就取库：显式报错，不静默降级。"""

        class _WantsDb(DbCase):
            pass

        saved = get_case_providers()
        self.monkeypatch.setattr(case_module, "_case_providers", None)
        try:
            case = _WantsDb()
            case.nodeid = "t.py::db"
            with pytest.raises(RuntimeError, match="未接线"):
                await case.asyncSetUp()
        finally:
            if saved is not None:
                register_case_providers(saved)


class TestCapabilityLayers(UnitCase):
    """能力层默认声明与配置错误。"""

    async def test_api_case_without_service_key_reports_config_error(self) -> None:
        """能力层：没声明 `service_key` 却要客户端，属配置错误——显式报错，不静默返回空壳。"""
        case = ApiCase()
        case.nodeid = "t.py::a"
        await case.asyncSetUp()
        try:
            with pytest.raises(RuntimeError, match="service_key"):
                _ = case.http
        finally:
            await case.asyncTearDown()

    async def test_db_kind_opens_session_and_records_layer(self) -> None:
        """声明 `db_kind` 时基类开好会话：会话可用，`layers` 记下库类型（库地址取共享库）。"""
        url = shared_platform_url()
        saved = get_case_providers()

        async def _identity(name: str) -> None:
            raise AssertionError(f"本用例不该授权：{name}")

        @asynccontextmanager
        async def _config(values: ConcurrentStableFrozenDict[str, object]) -> AsyncGenerator[None]:
            raise AssertionError(f"本用例不该改参数：{values}")
            yield  # pragma: no cover - 上句必抛，仅为生成器形状

        register_case_providers(
            CaseProviders(
                db_url=lambda kind: url,
                identity=_identity,
                config=_config,
                headers=lambda: ConcurrentStableFrozenDict(),
            )
        )
        try:

            class _Db(DbCase):
                pass

            case = _Db()
            case.nodeid = "t.py::db"
            await case.asyncSetUp()
            try:
                from sqlalchemy import text

                result = await case.db.execute(text("SELECT 1"))
                assert result.scalar_one() == 1
                assert f"db={DbCase.db_kind}" in case.layers
            finally:
                await case.asyncTearDown()
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_api_case_with_service_key_builds_client(self) -> None:
        """声明 `service_key` 时基类按服务地址建真实 HTTP 客户端并注入认证头。"""
        saved = get_case_providers()

        class _Api(ApiCase):
            service_key = "platform"

        register_case_providers(
            CaseProviders(
                db_url=lambda kind: (_ for _ in ()).throw(AssertionError(kind)),
                identity=lambda name: _async_noop(),
                config=lambda values: _fail_config(values),
                headers=lambda: ConcurrentStableFrozenDict({"Authorization": "Bearer probe"}),
                service_url=lambda key: f"http://127.0.0.1:9/{key}",
            )
        )
        try:
            case = _Api()
            case.nodeid = "t.py::api"
            await case.asyncSetUp()
            try:
                assert case.http is case.client
                assert str(case.http.base_url) == "http://127.0.0.1:9/platform/"
                assert "service=platform" in case.layers
                assert case.http.headers["Accept-Language"] == "zh-CN"
                assert case.http.headers["Authorization"] == "Bearer probe"
            finally:
                await case.asyncTearDown()
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_db_url_for_takes_precedence_over_db_url(self) -> None:
        """生产拓扑接线 `db_url_for` 优先于旧 `db_url`（按库类型 + 租户编码取串）。"""
        url = shared_platform_url()
        saved = get_case_providers()
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        def _for(kind: str, tenant: str) -> str:
            calls.add(f"{kind}:{tenant}")
            return url

        register_case_providers(
            CaseProviders(
                db_url=lambda kind: (_ for _ in ()).throw(AssertionError(kind)),
                db_url_for=_for,
                identity=lambda name: _async_noop(),
                config=lambda values: _fail_config(values),
                headers=lambda: ConcurrentStableFrozenDict(),
            )
        )
        try:

            class _Db(DbCase):
                db_tenant_code = "acme"

            case = _Db()
            case.nodeid = "t.py::db2"
            await case.asyncSetUp()
            try:
                assert list(calls) == ["platform:acme"]
            finally:
                await case.asyncTearDown()
        finally:
            if saved is not None:
                register_case_providers(saved)

    def test_service_base_url_requires_service_key(self) -> None:
        """未声明 `service_key` 时取服务基址直接报配置错误（不静默回落）。"""
        from bms_core.testing.case import Case

        case = Case()
        with pytest.raises(RuntimeError, match="service_key"):
            case.service_base_url()

    async def test_flow_case_exposes_base_url(self) -> None:
        """`FlowCase.system` 经运行清单基址访问器取真实服务地址（多服务编排入口）。"""
        saved = get_case_providers()
        register_case_providers(
            CaseProviders(
                db_url=lambda kind: (_ for _ in ()).throw(AssertionError(kind)),
                identity=lambda name: _async_noop(),
                config=lambda values: _fail_config(values),
                headers=lambda: ConcurrentStableFrozenDict(),
                service_url=lambda key: f"http://127.0.0.1:10/{key}",
            )
        )
        try:
            case = FlowCase()
            assert case.system.base_url("platform") == "http://127.0.0.1:10/platform"
            assert case.base_url("txn") == "http://127.0.0.1:10/txn"
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_flow_case_missing_service_url_reports_wiring_error(self) -> None:
        """`FlowCase` 未接线服务地址：`system` 与 `base_url` 均显式报错。"""
        saved = get_case_providers()
        register_case_providers(
            CaseProviders(
                db_url=lambda kind: (_ for _ in ()).throw(AssertionError(kind)),
                identity=lambda name: _async_noop(),
                config=lambda values: _fail_config(values),
                headers=lambda: ConcurrentStableFrozenDict(),
            )
        )
        try:
            case = FlowCase()
            with pytest.raises(RuntimeError, match="service_url"):
                _ = case.system
            with pytest.raises(RuntimeError, match="service_url"):
                case.base_url("platform")
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_api_case_missing_service_url_reports_wiring_error(self) -> None:
        """未提供 `service_url` 接线时声明 `service_key` 显式报错，不静默回落。"""
        saved = get_case_providers()

        class _Api(ApiCase):
            service_key = "platform"

        register_case_providers(
            CaseProviders(
                db_url=lambda kind: (_ for _ in ()).throw(AssertionError(kind)),
                identity=lambda name: _async_noop(),
                config=lambda values: _fail_config(values),
                headers=lambda: ConcurrentStableFrozenDict(),
            )
        )
        try:
            case = _Api()
            case.nodeid = "t.py::api-unwired"
            with pytest.raises(RuntimeError, match="service_url"):
                await case.asyncSetUp()
        finally:
            if saved is not None:
                register_case_providers(saved)


async def _async_noop() -> None:
    """异步空操作（测试接线用）。"""


@asynccontextmanager
async def _fail_config(values: ConcurrentStableFrozenDict[str, object]) -> AsyncGenerator[None]:
    """参数上下文替身：本组用例不声明 config，走到即失败。"""
    raise AssertionError(f"本用例不该改参数：{values}")
    yield  # pragma: no cover - 上句恒抛

    async def test_reset_case_providers_clears_wiring(self) -> None:
        """`reset_case_providers` 清空接线（用例隔离用；收尾由用例自己恢复）。"""
        saved = get_case_providers()
        try:
            reset_case_providers()
            assert get_case_providers() is None
        finally:
            if saved is not None:
                register_case_providers(saved)

    async def test_capability_layer_defaults(self) -> None:
        """能力层默认声明：根系不取库 / 不取应用；`DbCase` 默认平台库。"""
        assert Case.db_kind is None
        assert Case.service_key is None
        assert DbCase.db_kind == "platform"
        assert UnitCase.db_kind is None


class TestDeclarationMerge(UnitCase):
    """继承合并：类属性按 MRO 生效。"""

    async def test_subclass_overrides_and_inherits(self) -> None:
        """子类覆盖同名声明即替换，未覆盖即继承。"""

        class _Base(UnitCase):
            identity = "system_admin"

        class _Child(_Base):
            db_kind = "tenant"

        assert _Child.identity == "system_admin"
        assert _Child.db_kind == "tenant"
        assert _Base.db_kind is None

    async def test_workdir_requires_assembly(self) -> None:
        """`workdir`：未装配（`tmp_path` 未注入）显式报错，不静默回落当前目录。"""
        case = UnitCase()

        with pytest.raises(RuntimeError, match="未装配"):
            _ = case.workdir

    async def test_case_attributes_start_unset(self) -> None:
        """新建实例尚未装配：库 / 应用 / 客户端为空。"""
        case = UnitCase()

        assert case.db is None
        assert case.app is None
        assert case.client is None
        assert isinstance(self.workdir, Path)


class TestAssertionHelpers(UnitCase):
    """根系通用断言与输出助手委托（层内只做转调，判定在助手模块）。"""

    async def test_error_helpers(self) -> None:
        """`assert_error` / `assert_no_error` 可按响应字典断言。"""
        case = UnitCase()

        case.assert_error({"code": 10001}, code=10001)
        case.assert_no_error({"code": 0})

        with pytest.raises(AssertionError):
            case.assert_no_error({"code": 10001})

    async def test_output_helpers_and_cli(self) -> None:
        """`assert_output` / `stdout_text` / `run_cli` 都可用（读取是**累积**语义：同一用例内不丢先前输出）。"""
        case = UnitCase()

        print("root-helper")
        case.assert_output(self.capsys, contains="root-helper")
        print("root-helper")
        assert case.stdout_text(self.capsys).count("root-helper") == 2

        result = case.run_cli("-c", "print(1)")
        assert result.exit_code == 0
        assert result.stdout.strip() == "1"

    async def test_log_helpers(self) -> None:
        """`log_events` / `assert_logged` 委托给日志助手（同一解析口径）。"""
        case = UnitCase()

        print('{"event": "case.helper", "level": "info"}')
        case.assert_logged(self.capsys, event="case.helper", level="info")
        print('{"event": "case.helper", "level": "info"}')
        events: Any = case.log_events(self.capsys)
        assert [str(item["event"]) for item in events] == ["case.helper"]
