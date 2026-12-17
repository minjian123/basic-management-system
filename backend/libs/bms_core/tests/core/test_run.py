"""服务启动入口（Kiwi 2604）：hypercorn 配置、信号摘流、启动编排。

为什么把信号与强退单独立测：这两条路径正常运行时几乎不执行，一旦写错，表现是「停机时
在途请求被硬切」或「第二次 Ctrl-C 不生效」；用替身把首次摘流、二次强退与处理器恢复钉住。
"""

from __future__ import annotations

import asyncio
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI

from bms_core.core import run as run_module
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.core.run import (
    SIGNAL_NAMES,
    _SignalController,  # pyright: ignore[reportPrivateUsage]  # 私有控制器：摘流语义单测入口
    build_config,
    run_service,
    serve_service,
)
from bms_core.core.service import ServiceIdentity, ServiceRuntime
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2604)


def _ignore_signal(sig: int) -> None:
    """忽略信号（只验证安装与恢复，不关心处理器行为）。

    Args:
        sig: 信号编号。
    """
    del sig


class _Logger:
    """日志替身：记录事件名与字段。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        """记录 info 事件。

        Args:
            event: 事件名。
            **fields: 结构化字段。
        """
        self.events.add((event, fields))

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning 事件。

        Args:
            event: 事件名。
            **fields: 结构化字段。
        """
        self.events.add((event, fields))


class _FakeLoop:
    """事件循环替身：可切换「支持 / 不支持」信号处理器两种形态。"""

    def __init__(self, *, support_signals: bool) -> None:
        self.support_signals = support_signals
        self.added: ConcurrentStableList[tuple[int, Any]] = ConcurrentStableList()
        self.removed: ConcurrentStableList[int] = ConcurrentStableList()
        self.forwarded: ConcurrentStableList[tuple[Any, int]] = ConcurrentStableList()

    def add_signal_handler(self, sig: int, handler: Any, *args: object) -> None:
        """登记信号处理器（不支持时按 Windows 口径抛 NotImplementedError）。

        Args:
            sig: 信号编号。
            handler: 处理器。
            *args: 处理器附加参数。
        """
        if not self.support_signals:
            raise NotImplementedError
        self.added.add((sig, handler))

    def remove_signal_handler(self, sig: int) -> bool:
        """移除信号处理器。

        Args:
            sig: 信号编号。

        Returns:
            bool: 是否移除成功。
        """
        self.removed.add(sig)
        return True

    def call_soon_threadsafe(self, handler: Any, sig: int) -> None:
        """线程安全转发（记录后立即执行）。

        Args:
            handler: 处理器。
            sig: 信号编号。
        """
        self.forwarded.add((handler, sig))
        handler(sig)


def _settings(**overrides: Any) -> Any:
    """构造只含 `[server]` / `[log]` 的配置替身。

    Args:
        **overrides: 覆盖的 server 字段。

    Returns:
        Any: 配置替身。
    """
    server: ConcurrentStableDict[str, Any] = ConcurrentStableDict[str, Any](
        {
            "host": "127.0.0.1",
            "port": 8080,
            "certfile": "",
            "keyfile": "",
            "graceful_timeout_seconds": 15,
            "h2_max_concurrent_streams": 50,
            "h2_max_header_list_size": 8192,
            "keep_alive_timeout_seconds": 7,
            "keep_alive_max_requests": 100,
        }
    )
    server.update(overrides)
    return cast(
        "Any",
        SimpleNamespace(server=SimpleNamespace(**cast("Any", server)), log=SimpleNamespace(level="INFO")),
    )


class TestBuildConfig(UnitCase):
    """按 `[server]` 构造 hypercorn 配置：单进程、日志关闭、TLS 成对。"""

    async def test_maps_server_settings(self) -> None:
        """基本字段落到 hypercorn 配置：bind、单进程、access/error 日志关闭、连接层参数。"""
        config = build_config(_settings())

        assert config.bind == ["127.0.0.1:8080"]
        assert config.workers == 1
        assert config.accesslog is None
        assert config.errorlog is None
        assert config.loglevel == "INFO"
        assert config.graceful_timeout == 15.0
        assert config.h2_max_concurrent_streams == 50
        assert config.h2_max_header_list_size == 8192
        assert config.keep_alive_timeout == 7.0
        assert config.keep_alive_max_requests == 100
        assert config.certfile is None
        assert config.keyfile is None

    async def test_tls_requires_both_files(self) -> None:
        """只给证书或只给私钥：拒启（半配置无法建立 TLS）。"""
        with pytest.raises(ConfigError, match="必须同时配置"):
            build_config(_settings(certfile="/tmp/cert.pem"))

        with pytest.raises(ConfigError, match="必须同时配置"):
            build_config(_settings(keyfile="/tmp/key.pem"))

    async def test_tls_rejects_missing_files(self) -> None:
        """路径不存在或不是文件：拒启（不做「启动时才发现」）。"""
        with pytest.raises(ConfigError, match="不存在或不是文件"):
            build_config(_settings(certfile="/nonexistent/cert.pem", keyfile="/nonexistent/key.pem"))

    async def test_tls_enabled_with_existing_files(self) -> None:
        """证书与私钥都存在：落到配置，SSL 生效。"""
        tmp = cast("Path", self.tmp_path)
        cert = tmp / "cert.pem"
        key = tmp / "key.pem"
        cert.write_text("cert", encoding="utf-8")
        key.write_text("key", encoding="utf-8")

        config = build_config(_settings(certfile=str(cert), keyfile=str(key)))

        assert config.certfile == str(cert)
        assert config.keyfile == str(key)
        assert config.ssl_enabled is True


class TestSignalController(UnitCase):
    """信号控制器：首次摘流停机、二次强退。"""

    def _controller(
        self, logger: _Logger, *, with_drain: bool
    ) -> tuple[_SignalController, asyncio.Event, ConcurrentStableList[str]]:
        """构造控制器与替身。

        Args:
            logger: 日志替身。
            with_drain: 是否带停机回调。

        Returns:
            tuple: 控制器 / 停机事件 / 摘流调用记录。
        """
        self.monkeypatch.setattr(run_module, "get_logger", lambda _name="bms": logger)
        drained = ConcurrentStableList[str]()
        on_drain = None
        if with_drain:
            on_drain = cast("Any", SimpleNamespace(start_drain=lambda: drained.add("drain")))
        event = asyncio.Event()
        return _SignalController(shutdown_event=event, on_drain=on_drain), event, drained

    async def test_first_signal_drains_and_sets_event(self) -> None:
        """第一次信号：先摘流再置停机事件。"""
        controller, event, drained = self._controller(_Logger(), with_drain=True)

        controller.handle(signal.SIGTERM)

        assert list(drained) == ["drain"]
        assert event.is_set() is True

    async def test_first_signal_without_drain_still_stops(self) -> None:
        """未提供停机回调：仅正常停机（不摘流）。"""
        controller, event, drained = self._controller(_Logger(), with_drain=False)

        controller.handle(signal.SIGINT)

        assert list(drained) == []
        assert event.is_set() is True

    async def test_second_signal_forces_exit(self) -> None:
        """第二次信号：记警告并强退（不等待在途请求）。"""
        logger = _Logger()
        controller, _, _ = self._controller(logger, with_drain=True)
        exits = ConcurrentStableList[int]()

        def _exit(status: int) -> None:
            exits.add(status)

        self.monkeypatch.setattr(run_module, "os", cast("Any", SimpleNamespace(_exit=_exit)))

        controller.handle(signal.SIGTERM)
        controller.handle(signal.SIGTERM)

        assert list(exits) == [1]
        assert logger.events[-1][0] == "service_force_exit"
        assert logger.events[-1][1]["signal_count"] == 2


class TestSignalHandlers(UnitCase):
    """信号处理器安装与恢复：事件循环托管与 Windows 回退两条路径。"""

    async def test_installs_via_event_loop(self) -> None:
        """循环支持时用 `add_signal_handler`；恢复时逐个移除。"""
        loop = _FakeLoop(support_signals=True)
        installed = run_module._install_signal_handlers(cast("Any", loop), _ignore_signal)  # pyright: ignore[reportPrivateUsage]

        assert len(installed) == len([name for name in SIGNAL_NAMES if getattr(signal, name, None) is not None])
        assert all(previous is None for _, previous in installed)

        run_module._restore_signal_handlers(cast("Any", loop), installed)  # pyright: ignore[reportPrivateUsage]
        assert len(loop.removed) == len(installed)

    async def test_falls_back_to_signal_signal(self) -> None:
        """循环不支持（Windows）：改用 `signal.signal` 并保留原处理器供恢复。"""
        original = signal.getsignal(signal.SIGTERM)
        loop = _FakeLoop(support_signals=False)
        received = ConcurrentStableList[int]()

        def _record_signal(sig: int) -> None:
            received.add(sig)

        installed = run_module._install_signal_handlers(  # pyright: ignore[reportPrivateUsage]
            cast("Any", loop), _record_signal
        )
        try:
            forwarder = signal.getsignal(signal.SIGTERM)
            assert callable(forwarder)
            forwarder(signal.SIGTERM, None)  # pyright: ignore[reportCallIssue, reportArgumentType]
            assert list(received) == [signal.SIGTERM]
            assert all(previous is not None for _, previous in installed)
        finally:
            signal.signal(signal.SIGTERM, original)

    async def test_skips_signal_names_absent_on_platform(self) -> None:
        """信号名在当前平台不存在：跳过（如部分平台无 SIGBREAK）。"""
        fake_signal = SimpleNamespace(SIGTERM=signal.SIGTERM, SIGINT=signal.SIGINT)
        self.monkeypatch.setattr(run_module, "signal", cast("Any", fake_signal))
        loop = _FakeLoop(support_signals=True)

        installed = run_module._install_signal_handlers(  # pyright: ignore[reportPrivateUsage]
            cast("Any", loop), _ignore_signal
        )

        assert len(installed) == 2

    async def test_restore_reinstalls_previous_handler(self) -> None:
        """回退安装的原处理器在恢复时被重新装回（测试可重复、进程不残留改道）。"""
        original = signal.getsignal(signal.SIGTERM)
        loop = _FakeLoop(support_signals=False)
        installed = run_module._install_signal_handlers(  # pyright: ignore[reportPrivateUsage]
            cast("Any", loop), _ignore_signal
        )
        try:
            run_module._restore_signal_handlers(cast("Any", loop), installed)  # pyright: ignore[reportPrivateUsage]
            assert signal.getsignal(signal.SIGTERM) is original
        finally:
            signal.signal(signal.SIGTERM, original)

    async def test_restore_tolerates_runtime_error(self) -> None:
        """恢复时循环已关闭：静默跳过（不因收尾失败盖住原始异常）。"""

        class _ClosedLoop(_FakeLoop):
            def remove_signal_handler(self, sig: int) -> bool:
                """模拟循环已关闭。

                Args:
                    sig: 信号编号。

                Raises:
                    RuntimeError: 恒抛。
                """
                raise RuntimeError("loop closed")

        loop = _ClosedLoop(support_signals=True)
        installed = run_module._install_signal_handlers(cast("Any", loop), _ignore_signal)  # pyright: ignore[reportPrivateUsage]

        run_module._restore_signal_handlers(cast("Any", loop), installed)  # pyright: ignore[reportPrivateUsage]


class TestServeService(UnitCase):
    """启动编排：构造配置、安装信号、调用 hypercorn、收尾恢复。"""

    async def test_delegates_to_hypercorn_with_shutdown_trigger(self) -> None:
        """serve 收到应用与配置；停机触发器可被控制器置位。"""
        logger = _Logger()
        self.monkeypatch.setattr(run_module, "get_logger", lambda _name="bms": logger)
        installed_token = cast("Any", object())
        restored = ConcurrentStableList[Any]()

        def _install(loop: Any, handler: Any) -> Any:
            del loop, handler
            return installed_token

        def _restore(loop: Any, installed: Any) -> None:
            del loop
            restored.add(installed)

        self.monkeypatch.setattr(run_module, "_install_signal_handlers", _install)
        self.monkeypatch.setattr(run_module, "_restore_signal_handlers", _restore)
        captured: ConcurrentStableList[tuple[Any, Any, Any]] = ConcurrentStableList()

        async def _fake_serve(app: Any, config: Any, *, shutdown_trigger: Any) -> None:
            captured.add((app, config, shutdown_trigger))

        self.monkeypatch.setattr(run_module, "serve", _fake_serve)
        app = FastAPI()
        settings = _settings()

        await serve_service(app, settings)

        assert len(captured) == 1
        served_app, config, shutdown_trigger = captured[0]
        assert served_app is app
        assert config.bind == ["127.0.0.1:8080"]
        assert callable(shutdown_trigger)
        assert list(restored) == [installed_token]
        assert logger.events[0][0] == "service_listening"
        assert logger.events[0][1]["port"] == 8080

    async def test_external_stop_request_triggers_drain_and_shutdown(self) -> None:
        """进程外停机请求：轮询谓词返回真时先摘流再触发优雅停机。"""
        logger = _Logger()
        self.monkeypatch.setattr(run_module, "get_logger", lambda _name="bms": logger)

        def _install(loop: Any, handler: Any) -> Any:
            del loop, handler
            return object()

        def _restore(loop: Any, installed: Any) -> None:
            del loop, installed

        self.monkeypatch.setattr(run_module, "_install_signal_handlers", _install)
        self.monkeypatch.setattr(run_module, "_restore_signal_handlers", _restore)
        flag: ConcurrentStableList[bool] = ConcurrentStableList([False])
        drained: ConcurrentStableList[str] = ConcurrentStableList()

        class _Runtime:
            def start_drain(self) -> None:
                drained.add("drain")

        async def _fake_serve(app: Any, config: Any, *, shutdown_trigger: Any) -> None:
            del app, config
            flag.clear()
            flag.add(True)
            await shutdown_trigger()

        self.monkeypatch.setattr(run_module, "serve", _fake_serve)
        app = FastAPI()
        settings = _settings()

        await serve_service(app, settings, on_drain=cast("Any", _Runtime()), stop_requested=lambda: flag[0])

        assert list(drained) == ["drain"]

    async def test_external_stop_watcher_cancelled_when_service_returns_first(self) -> None:
        """服务先退出（谓词恒假）：停机轮询任务在收尾取消，不泄漏后台任务。"""

        async def _fake_serve(app: Any, config: Any, *, shutdown_trigger: Any) -> None:
            del app, config, shutdown_trigger

        self.monkeypatch.setattr(run_module, "get_logger", lambda _name="bms": _Logger())

        def _install(loop: Any, handler: Any) -> Any:
            del loop, handler
            return object()

        def _restore(loop: Any, installed: Any) -> None:
            del loop, installed

        self.monkeypatch.setattr(run_module, "_install_signal_handlers", _install)
        self.monkeypatch.setattr(run_module, "_restore_signal_handlers", _restore)
        self.monkeypatch.setattr(run_module, "serve", _fake_serve)

        await serve_service(FastAPI(), _settings(), stop_requested=lambda: False)
        assert len(asyncio.all_tasks()) == 1


def _factory_for(app: FastAPI) -> Any:
    """构造返回预置应用的工厂类（`run_service` 会无参实例化它）。

    Args:
        app: 应用实例。

    Returns:
        Any: 工厂类。
    """

    class _Factory:
        def create(self, options: Any) -> FastAPI:
            """返回预置应用。

            Args:
                options: 未使用。

            Returns:
                FastAPI: 应用。
            """
            del options
            return app

    return _Factory


class TestRunService(UnitCase):
    """入口主流程：取配置 → 初始化日志 → 建应用 → 取停机回调 → 启动。"""

    def _patch(self) -> tuple[ConcurrentStableList[Any], ConcurrentStableList[Any], Any]:
        """替换入口依赖（配置 / 日志 / 启动 / 事件循环）。

        Returns:
            tuple: 调用记录 / 日志初始化记录 / 配置替身。
        """
        settings = _settings()
        self.monkeypatch.setattr(run_module, "get_settings", lambda: settings)
        logged = ConcurrentStableList[Any]()

        def _configure(value: Any) -> None:
            logged.add(value)

        self.monkeypatch.setattr(run_module, "configure_logging", _configure)
        calls = ConcurrentStableList[Any]()

        def _fake_serve(app: Any, settings_: Any, *, on_drain: Any = None, stop_requested: Any = None) -> str:
            calls.add((app, settings_, on_drain, stop_requested))
            return "serve-coroutine"

        def _fake_run(coro: Any) -> None:
            calls.add(("run", coro))

        self.monkeypatch.setattr(run_module, "serve_service", _fake_serve)
        self.monkeypatch.setattr(run_module.asyncio, "run", _fake_run)
        return calls, logged, settings

    async def test_passes_runtime_as_drain_hook(self) -> None:
        """应用挂了运行时：作为停机回调传入（信号先摘流）。"""
        app = FastAPI()
        runtime = ServiceRuntime(app, ServiceIdentity(name="platform", version="1.2.3"))
        calls, logged, settings = self._patch()

        run_service(_factory_for(app))

        assert list(logged) == [settings]
        assert calls[0] == (app, settings, runtime, None)
        assert list(calls[1]) == ["run", "serve-coroutine"]

    async def test_without_runtime_uses_no_drain_hook(self) -> None:
        """应用未挂运行时：不传停机回调（仅正常停机）。"""
        app = FastAPI()
        calls, _, _ = self._patch()

        run_service(_factory_for(app))

        assert calls[0][2] is None

    async def test_passes_external_stop_request_predicate(self) -> None:
        """进程外停机请求谓词透传给 serve_service（测试宿主包装器通道）。"""
        app = FastAPI()
        calls, _, _ = self._patch()
        requested = lambda: True  # noqa: E731 - 测试谓词

        run_service(_factory_for(app), stop_requested=requested)

        assert calls[0][3] is requested
