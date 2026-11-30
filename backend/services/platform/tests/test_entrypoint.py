"""平台入口模块（Kiwi 3071）：ASGI 模块级实例与 `python -m` 启动分支。

两个入口都只是「把工厂交给运行器」的薄壳：用例用替身承接工厂 / 启动器，不真起服务、不建应用。
"""

from __future__ import annotations

import importlib
import runpy
from types import SimpleNamespace
from typing import Any

import pytest

import bms_platform.asgi as asgi_module
from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.main import ApplicationFactory
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3071)


class _FactoryProbe:
    """应用工厂替身：只记录 `create` 的入参（不装配应用）。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化。"""
        self.options: object = "unset"

    def create(self, options: object = None) -> object:
        """返回哨兵应用对象。

        Args:
            options: 创建参数。

        Returns:
            object: 哨兵对象（带 `kind` 便于断言）。
        """
        self.options = options
        return SimpleNamespace(kind="asgi-app", options=options)


class TestEntrypoint(PlatformUnitCase):
    """ASGI 实例与模块启动分支。"""

    def test_asgi_exposes_module_level_app(self) -> None:
        """ASGI 模块级实例由应用工厂 `create(None)` 产出。"""
        probe = _FactoryProbe()

        def factory() -> _FactoryProbe:
            return probe

        self.monkeypatch.setattr("bms_platform.main.ApplicationFactory", factory)
        try:
            reloaded: Any = importlib.reload(asgi_module)
            app = reloaded.app
            assert app.kind == "asgi-app"
            assert app.options is None
            assert probe.options is None
        finally:
            self.monkeypatch.undo()
            importlib.reload(asgi_module)

    def test_module_entry_calls_runner(self) -> None:
        """`python -m bms_platform` 分支调用启动器，且传的就是应用工厂类。"""
        calls: ConcurrentStableList[object] = ConcurrentStableList()

        def fake_run_service(factory: object) -> None:
            calls.add(factory)

        self.monkeypatch.setattr("bms_core.core.run.run_service", fake_run_service)

        runpy.run_module("bms_platform", run_name="__main__")

        assert list(calls) == [ApplicationFactory]

    def test_importing_entry_module_does_not_start_service(self) -> None:
        """按包内模块名导入时不触发启动分支（`__name__` 非 `__main__`）。"""
        module = importlib.import_module("bms_platform.__main__")

        assert module.__name__ == "bms_platform.__main__"
