"""测试基座插件（Kiwi 2590）：系统 / 库就绪校验、本地临时宿主兜底与唯一驱动。

重写口径（15_07）：插件不再装配服务应用，也不在每个 worker 建库——需要系统的用例经运行清单
访问全局已启动系统；纯库用例按需经初始化通道确保生产库拓扑就绪；本地单进程无外部宿主时自动起停临时宿主。
"""

# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportArgumentType=false, reportAttributeAccessIssue=false, reportUnnecessaryCast=false

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import plugin
from bms_core.testing.case import ApiCase, DbCase, FlowCase, UnitCase

pytestmark = [pytest.mark.kiwi_id(2590)]


def _item(cls: type[Any]) -> SimpleNamespace:
    """构造带 `cls` 的收集条目替身。

    Args:
        cls: 用例类。

    Returns:
        SimpleNamespace: 条目替身。
    """
    return SimpleNamespace(cls=cls)


class TestCollectionClassification(UnitCase):
    """用例需求分类：系统 / 库 / 非 Case 条目。"""

    async def test_needs_system_and_db(self) -> None:
        """`service_key` / `FlowCase` 判需系统；`db_kind` 判需库；非 Case 不命中。"""

        class _Api(ApiCase):
            service_key = "platform"

        class _Flow(FlowCase):
            pass

        class _Db(DbCase):
            pass

        class _Plain(UnitCase):
            pass

        assert plugin._needs_system_class(_Api) is True  # pyright: ignore[reportPrivateUsage]
        assert plugin._needs_system_class(_Flow) is True  # pyright: ignore[reportPrivateUsage]
        assert plugin._needs_system_class(_Db) is False  # pyright: ignore[reportPrivateUsage]
        assert plugin._needs_system_class(SimpleNamespace) is False  # pyright: ignore[reportPrivateUsage]

        assert plugin._case_needs_system([_item(_Api)]) is True  # pyright: ignore[reportPrivateUsage]
        assert plugin._case_needs_system([_item(_Plain)]) is False  # pyright: ignore[reportPrivateUsage]
        assert plugin._case_needs_system([SimpleNamespace(cls=None)]) is False  # pyright: ignore[reportPrivateUsage]
        assert plugin._case_needs_db([_item(_Db)]) is True  # pyright: ignore[reportPrivateUsage]
        assert plugin._case_needs_db([_item(_Plain)]) is False  # pyright: ignore[reportPrivateUsage]
        assert plugin._case_needs_db([SimpleNamespace(cls=None)]) is False  # pyright: ignore[reportPrivateUsage]


class TestManifestReadiness(UnitCase):
    """外部运行清单就绪校验。"""

    async def test_missing_manifest_required_and_optional(self) -> None:
        """无清单：可选放行；必需抛 UsageError 并给启动命令。"""
        self.monkeypatch.delenv("BMS_TEST_SYSTEM_MANIFEST", raising=False)

        plugin._ensure_external_manifest_ready(required=False)  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(pytest.UsageError, match="缺少全局已启动系统运行清单"):
            plugin._ensure_external_manifest_ready(required=True)  # pyright: ignore[reportPrivateUsage]

    async def test_manifest_healthy_unhealthy_and_error(self) -> None:
        """有清单：健康放行；不健康列服务；读取异常转 UsageError。"""
        self.monkeypatch.setenv("BMS_TEST_SYSTEM_MANIFEST", "D:/tmp/runtime.json")
        manifest = SimpleNamespace(run_id="r")
        from tests_support import system_manifest as manifest_module

        self.monkeypatch.setattr(manifest_module, "read_manifest", lambda: manifest)
        self.monkeypatch.setattr(manifest_module, "validate_manifest_ready", lambda item: {})

        plugin._ensure_external_manifest_ready(required=True)  # pyright: ignore[reportPrivateUsage]

        self.monkeypatch.setattr(manifest_module, "validate_manifest_ready", lambda item: {"txn": "/readyz 503"})
        with pytest.raises(pytest.UsageError, match="txn"):
            plugin._ensure_external_manifest_ready(required=True)  # pyright: ignore[reportPrivateUsage]

        def _boom() -> Any:
            raise RuntimeError("清单非法")

        self.monkeypatch.setattr(manifest_module, "read_manifest", _boom)
        with pytest.raises(pytest.UsageError, match="清单非法"):
            plugin._ensure_external_manifest_ready(required=True)  # pyright: ignore[reportPrivateUsage]


class TestDatabasesReadiness(UnitCase):
    """纯库用例按需初始化库（不启动宿主）。"""

    async def test_skips_without_db_case(self) -> None:
        """无用库用例：不调用初始化通道。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()
        from tests_support import system_init

        self.monkeypatch.setattr(system_init, "prepare_system_databases", lambda run_id: calls.add(run_id))
        plugin._ensure_databases_ready([_item(UnitCase)])  # pyright: ignore[reportPrivateUsage]
        assert calls == []

    async def test_initializes_when_db_case_present(self) -> None:
        """有用库用例：调初始化通道（run_id 缺省自动生成）。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()
        from tests_support import system_init

        self.monkeypatch.delenv("BMS_TEST_RUN_ID", raising=False)
        self.monkeypatch.setattr(system_init, "prepare_system_databases", lambda run_id: calls.add(run_id))
        plugin._ensure_databases_ready([_item(DbCase)])  # pyright: ignore[reportPrivateUsage]
        assert len(calls) == 1

    async def test_initialization_failure_reports_usage_error(self) -> None:
        """初始化失败：转 UsageError 并带错误。"""
        from tests_support import system_init

        def _boom(run_id: str) -> Any:
            raise RuntimeError(f"建库失败 {run_id}")

        self.monkeypatch.setattr(system_init, "prepare_system_databases", _boom)
        with pytest.raises(pytest.UsageError, match="建库失败"):
            plugin._ensure_databases_ready([_item(DbCase)])  # pyright: ignore[reportPrivateUsage]


class TestLocalHostFallback(UnitCase):
    """本地无外部宿主时自动起停临时宿主。"""

    async def test_starts_and_stops_local_host(self) -> None:
        """启动成功记 run_id / 环境变量；会话结束调用 stop_host。"""
        from tests_support import system_manifest as manifest_module
        from tests_support import test_system_host as host

        self.monkeypatch.delenv("BMS_TEST_SYSTEM_MANIFEST", raising=False)
        self.monkeypatch.delenv("BMS_TEST_RUN_ID", raising=False)
        self.monkeypatch.delenv("BMS_TEST_SYSTEM_SECRETS", raising=False)
        self.monkeypatch.setattr(host, "new_run_id", lambda: "run-local")
        self.monkeypatch.setattr(host, "start_host", lambda run_id, wait_seconds: None)
        stopped: ConcurrentStableList[str] = ConcurrentStableList()
        self.monkeypatch.setattr(host, "stop_host", lambda timeout, flush_timeout: stopped.add(str(timeout)))

        plugin._ensure_local_host_started()  # pyright: ignore[reportPrivateUsage]
        assert plugin._auto_host_run_id == "run-local"  # pyright: ignore[reportPrivateUsage]
        assert os.environ["BMS_TEST_SYSTEM_MANIFEST"] == str(manifest_module.default_manifest_path())
        assert os.environ["BMS_TEST_RUN_ID"] == "run-local"
        assert Path(os.environ["BMS_TEST_SYSTEM_SECRETS"]).parts[-2:] == ("run-local", "secrets.json")

        plugin.pytest_sessionfinish(cast("Any", None), 0)
        assert plugin._auto_host_run_id is None  # pyright: ignore[reportPrivateUsage]
        assert stopped == ["30.0"]

    async def test_start_failure_reports_usage_error(self) -> None:
        """启动失败：转 UsageError。"""
        from tests_support import test_system_host as host

        self.monkeypatch.setattr(host, "new_run_id", lambda: "run-fail")

        def _fail(run_id: str, wait_seconds: float) -> None:
            raise RuntimeError("起不来")

        self.monkeypatch.setattr(host, "start_host", _fail)
        with pytest.raises(pytest.UsageError, match="自动启动全局测试宿主失败"):
            plugin._ensure_local_host_started()  # pyright: ignore[reportPrivateUsage]

    async def test_missing_host_module_reports_usage_error(self) -> None:
        """宿主实现缺失：显式 UsageError（不静默回落）。"""
        import sys

        import tests_support

        self.monkeypatch.delattr(tests_support, "test_system_host", raising=False)
        self.monkeypatch.setitem(sys.modules, "tests_support.test_system_host", None)
        with pytest.raises(pytest.UsageError, match="未找到测试宿主实现"):
            plugin._ensure_local_host_started()  # pyright: ignore[reportPrivateUsage]

    async def test_sessionfinish_without_auto_host_is_noop_and_error_printed(self) -> None:
        """未自动起宿主：结束不做事；停止抛错：打印诊断不改变退出码。"""
        plugin.pytest_sessionfinish(cast("Any", None), 0)

        from tests_support import test_system_host as host

        plugin._auto_host_run_id = "run-err"  # pyright: ignore[reportPrivateUsage]

        def _stop_fail(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("停不下去")

        self.monkeypatch.setattr(host, "stop_host", _stop_fail)
        plugin.pytest_sessionfinish(cast("Any", None), 0)
        assert "自动停止测试宿主失败" in self.capsys.readouterr().out


class TestHooksAndConfigure(UnitCase):
    """配置钩子 / 收集钩子 / 会话钩子 / 驱动夹具分支。"""

    async def test_configure_branches(self) -> None:
        """配置：无 basetemp 分支、xdist worker 判定与雪花 WorkerId 错开。"""
        from bms_core.core.id import id_generator

        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        assert plugin._worker_id_for_snowflake() == 0  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")
        assert plugin._worker_id_for_snowflake() == 4  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "bad")
        assert plugin._worker_id_for_snowflake() == 0  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        config = SimpleNamespace(option=SimpleNamespace(basetemp=""))

        def _get_plugin(name: str) -> object:
            del name
            return object()

        config.pluginmanager = SimpleNamespace(get_plugin=_get_plugin)
        plugin.pytest_configure(cast("Any", config))
        assert getattr(id_generator, "_worker_id", 0) == 0
        assert plugin._is_xdist_worker(cast("Any", config)) is False  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        assert plugin._is_xdist_worker(cast("Any", config)) is True  # pyright: ignore[reportPrivateUsage]

    async def test_selector_loop_platform_branches(self) -> None:
        """非 Windows 直接返回；Windows 设置 Selector 策略。"""
        self.monkeypatch.setattr(plugin.sys, "platform", "linux")
        plugin._ensure_selector_event_loop()  # pyright: ignore[reportPrivateUsage]

        import asyncio
        import warnings

        calls: ConcurrentStableList[str] = ConcurrentStableList()

        class _Policy:
            def __init__(self) -> None:
                calls.add("init")

        self.monkeypatch.setattr(plugin.sys, "platform", "win32")
        # Linux 上 `asyncio.WindowsSelectorEventLoopPolicy` 不存在，直接 setattr 会触发
        # `asyncio.__getattr__` 访问未导入的 `windows_events`（NameError）；写模块字典绕过探测。
        self.monkeypatch.setitem(asyncio.__dict__, "WindowsSelectorEventLoopPolicy", _Policy)
        self.monkeypatch.setattr(asyncio, "set_event_loop_policy", lambda policy: calls.add(type(policy).__name__))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            plugin._ensure_selector_event_loop()  # pyright: ignore[reportPrivateUsage]
        assert tuple(calls) == ("init", "_Policy")

    async def test_collection_modifyitems_branches(self) -> None:
        """收集钩子：worker 需系统/不需系统、单进程起宿主/复用清单、纯库初始化。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()
        self.monkeypatch.setattr(
            plugin, "_ensure_external_manifest_ready", lambda required: calls.add(f"ext:{required}")
        )
        self.monkeypatch.setattr(plugin, "_ensure_local_host_started", lambda: calls.add("local"))
        self.monkeypatch.setattr(plugin, "_ensure_databases_ready", lambda items: calls.add("db"))

        class _Api(ApiCase):
            service_key = "platform"

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        plugin.pytest_collection_modifyitems(cast("Any", None), [_item(_Api)])
        assert tuple(calls) == ("ext:True", "db")

        calls.clear()
        plugin.pytest_collection_modifyitems(cast("Any", None), [])
        assert tuple(calls) == ("ext:False", "db")

        calls.clear()
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        self.monkeypatch.delenv("BMS_TEST_SYSTEM_MANIFEST", raising=False)
        plugin.pytest_collection_modifyitems(cast("Any", None), [_item(_Api)])
        assert tuple(calls) == ("local", "db")

        calls.clear()
        self.monkeypatch.setenv("BMS_TEST_SYSTEM_MANIFEST", "D:/tmp/runtime.json")
        plugin.pytest_collection_modifyitems(cast("Any", None), [_item(_Api)])
        assert tuple(calls) == ("ext:False", "db")

    async def test_sessionstart_branches(self) -> None:
        """会话开始：控制器本地兜底只看无清单 / 非 collectonly / 非 0 并发。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()
        self.monkeypatch.setattr(plugin, "_ensure_local_host_started", lambda: calls.add("local"))
        self.monkeypatch.delenv("BMS_TEST_SYSTEM_MANIFEST", raising=False)
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)

        def _session(collectonly: bool = False, numprocesses: Any = "auto") -> Any:
            option = SimpleNamespace(dist=None, collectonly=collectonly, numprocesses=numprocesses)
            return SimpleNamespace(config=SimpleNamespace(option=option))

        worker = _session()
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        plugin.pytest_sessionstart(cast("Any", worker))
        assert worker.config.option.dist == "loadgroup"
        assert calls == []

        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        plugin.pytest_sessionstart(cast("Any", _session(collectonly=True)))
        plugin.pytest_sessionstart(cast("Any", _session(numprocesses=0)))
        assert calls == []

        plugin.pytest_sessionstart(cast("Any", _session()))
        assert calls == ["local"]

    async def test_case_lifecycle_passes_through_non_case(self) -> None:
        """驱动夹具遇到非 Case 实例：直接放行。"""
        request = SimpleNamespace(instance=None)
        body: Any = plugin.case_lifecycle.__wrapped__  # pyright: ignore[attr-defined]
        generator = cast("AsyncIterator[None]", body(request, self.workdir, self.capsys, self.monkeypatch))
        assert await anext(generator) is None
        with pytest.raises(StopAsyncIteration):
            await anext(generator)

    async def test_case_lifecycle_runs_drive_case_and_teardown(self) -> None:
        """驱动夹具对 Case：调 drive_case 并保证 asyncTearDown。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        case = UnitCase()

        async def _teardown() -> None:
            calls.add("teardown")

        case.asyncTearDown = _teardown  # type: ignore[method-assign]

        async def _drive(target: Any, *, nodeid: str, tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
            calls.add(f"drive:{nodeid}")

        self.monkeypatch.setattr("bms_core.testing.case.drive_case", _drive)
        request = SimpleNamespace(instance=case, node=SimpleNamespace(nodeid="t.py::case"))
        body: Any = plugin.case_lifecycle.__wrapped__  # pyright: ignore[attr-defined]
        generator = cast("AsyncIterator[None]", body(request, self.workdir, self.capsys, self.monkeypatch))
        assert await anext(generator) is None
        with pytest.raises(StopAsyncIteration):
            await anext(generator)
        assert tuple(calls) == ("drive:t.py::case", "teardown")
