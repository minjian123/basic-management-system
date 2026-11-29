"""导出契约与依赖注入提供者（Kiwi 2837）：插件键、契约版本与按配置解析。

为什么钉住：导出器由插件注册表按配置名解析——提供者取错配置位（如误取导入器）会在装配套件
不完整时静默回落到占位实现，表现为「导出成功但文件为空」。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME
from bms_core.testing.case import UnitCase
from bms_core.transfer.exporter import BaseExporter, get_exporter

pytestmark = pytest.mark.kiwi_id(2837)


class TestExporterContract(UnitCase):
    """导出契约的插件身份与抽象性。"""

    def test_plugin_identity(self) -> None:
        """插件键与契约版本与插件基座同口径，缺省实现名为占位。"""
        assert (BaseExporter.key, BaseExporter.plugin_key) == ("exporter", "exporter")
        assert BaseExporter.plugin_name == NULL_PLUGIN_NAME
        assert BaseExporter.contract_version == DEFAULT_CONTRACT_VERSION

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（流式写出必须由实现给出）。"""
        with pytest.raises(TypeError):
            BaseExporter()  # type: ignore[abstract]


class TestGetExporter(UnitCase):
    """依赖注入提供者：按应用配置的实现名解析插件。"""

    def test_resolves_configured_provider_with_contract_version(self) -> None:
        """取配置的导出器实现名解析，并带上契约版本做兼容校验。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr("bms_core.transfer.exporter.resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_exporter(cast("Any", request)) is sentinel
        assert calls.get("args") == ("exporter", settings.exporter.provider, BaseExporter.contract_version)
