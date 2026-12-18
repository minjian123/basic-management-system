"""服务运行时（Kiwi 2599）：身份解析与回写、日志上下文绑定、停机摘流幂等。

为什么单测而不走装配：本域只做「服务是谁、怎么摘流」，与服务内容无关；用最小应用载体
（空 FastAPI）即可验证 state 落点与幂等，装配链路由 services 层用例覆盖。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest
import structlog
from fastapi import FastAPI

from bms_core.core import service as service_module
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.service import ServiceIdentity, ServiceRuntime, attach_service, bind_service_identity
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2599)


class _Logger:
    """日志门面替身：记录事件名与字段（避免用例往 stdout 打日志）。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        """记录一条 info 事件。

        Args:
            event: 事件名。
            **fields: 结构化字段。
        """
        self.events.add((event, fields))


def _settings(service: str) -> Any:
    """构造只含 `app.service` 的配置替身。

    Args:
        service: `[app].service` 取值。

    Returns:
        Any: 配置替身。
    """
    return cast(
        "Any",
        SimpleNamespace(
            app=SimpleNamespace(service=service),
            redis=SimpleNamespace(key_prefix="bms"),
        ),
    )


class TestServiceIdentity(UnitCase):
    """身份值对象：默认值与不可变语义。"""

    async def test_defaults(self) -> None:
        """`title` 可空、契约版本缺省 0.1.0。"""
        identity = ServiceIdentity(name="platform", version="1.2.3")

        assert identity.title == ""
        assert identity.contract_version == "0.1.0"

    async def test_is_frozen(self) -> None:
        """值对象不可变（身份在进程内是常量，不允许就地改）。"""
        identity = ServiceIdentity(name="platform", version="1.2.3")

        with pytest.raises(FrozenInstanceError):
            identity.name = "other"  # pyright: ignore[reportAttributeAccessIssue]


class TestBindServiceIdentity(UnitCase):
    """日志上下文绑定：进程级 `service` / `service_version`。"""

    async def test_binds_contextvars(self) -> None:
        """绑定后同一上下文内可取到服务名与版本。"""
        try:
            bind_service_identity(ServiceIdentity(name="platform", version="1.2.3"))
            bound = structlog.contextvars.get_contextvars()
        finally:
            structlog.contextvars.clear_contextvars()

        assert bound["service"] == "platform"
        assert bound["service_version"] == "1.2.3"


class TestServiceRuntime(UnitCase):
    """运行时：state 落点、身份读取、摘流幂等。"""

    def _runtime(self, logger: _Logger) -> tuple[FastAPI, ServiceRuntime]:
        """构造载有运行时的最小应用。

        Args:
            logger: 日志替身。

        Returns:
            tuple[FastAPI, ServiceRuntime]: 应用与运行时。
        """
        self.monkeypatch.setattr(service_module, "get_logger", lambda _name="bms": logger)
        app = FastAPI()
        return app, ServiceRuntime(app, ServiceIdentity(name="platform", version="1.2.3"))

    async def test_registers_state_on_app(self) -> None:
        """构造即落 `app.state`：运行时 / 身份 / 未摘流标记。"""
        app, runtime = self._runtime(_Logger())

        assert app.state.service_runtime is runtime
        assert app.state.service_identity == ServiceIdentity(name="platform", version="1.2.3")
        assert app.state.draining is False
        assert runtime.identity.name == "platform"
        assert runtime.draining is False

    async def test_start_drain_sets_flags_and_logs_once(self) -> None:
        """摘流：置 draining 与取消就绪；重复调用不再记日志（幂等）。"""
        logger = _Logger()
        app, runtime = self._runtime(logger)

        runtime.start_drain()

        assert runtime.draining is True
        assert getattr(app.state, "startup_complete", "missing") is False
        assert [event for event, _ in logger.events] == ["service_shutdown_started"]
        fields = logger.events[0][1]
        assert fields["service"] == "platform"
        assert fields["version"] == "1.2.3"

        runtime.start_drain()

        assert len(logger.events) == 1


class TestAttachService(UnitCase):
    """接入助手：配置优先、缺省回写服务名。"""

    async def test_uses_configured_service_name(self) -> None:
        """`[app].service` 非空：以配置为准，不改写配置。"""
        self.monkeypatch.setattr(service_module, "get_logger", lambda _name="bms": _Logger())
        app = FastAPI()
        settings = _settings("platform")

        try:
            runtime = attach_service(app, declared_name="fallback", version="1.2.3", settings=settings)
            bound = structlog.contextvars.get_contextvars()
        finally:
            structlog.contextvars.clear_contextvars()

        assert runtime.identity.name == "platform"
        assert settings.app.service == "platform"
        assert bound["service"] == "platform"
        assert app.state.service_runtime is runtime

    async def test_falls_back_to_declared_name_and_writes_back(self) -> None:
        """配置为空：以服务包声明为准并回写（连接池与租户库模板据此取服务名）。"""
        self.monkeypatch.setattr(service_module, "get_logger", lambda _name="bms": _Logger())
        app = FastAPI()
        settings = _settings("  ")

        try:
            runtime = attach_service(
                app,
                declared_name="tenant",
                version="0.9.0",
                title="租户服务",
                contract_version="1.0.0",
                settings=settings,
            )
        finally:
            structlog.contextvars.clear_contextvars()

        assert runtime.identity == ServiceIdentity(
            name="tenant", version="0.9.0", title="租户服务", contract_version="1.0.0"
        )
        assert settings.app.service == "tenant"
