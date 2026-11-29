"""熔断契约与状态值域（Kiwi 2824）：三态 / 契约默认 / 依赖清单单向复用。

为什么钉住：熔断回答的是「**要不要发这次调用**」，与降级（失败后做什么）是两件事。三态取值写错
（比如把半开写成 `halfopen`）会让装配期契约校验放过、运行期判定恒假——表现为「依赖早断了还在狂发请求」。
依赖清单只单向复用降级域的 `DEPENDENCIES`（circuit → fallback），反向引用会让两个域互相拖累。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.circuit import base as circuit_base
from bms_core.circuit.base import (
    DEPENDENCIES,
    BaseCircuitBreaker,
    CircuitState,
    get_circuit_breaker,
)
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.fallback.base import DEPENDENCIES as FALLBACK_DEPENDENCIES
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2824)


class TestStateAndDependencies(UnitCase):
    """状态取值与依赖清单。"""

    async def test_states_are_lowercase_tokens(self) -> None:
        """三态取值与架构文档一致（闭合 / 断开 / 半开）。"""
        assert (CircuitState.CLOSED, CircuitState.OPEN, CircuitState.HALF_OPEN) == ("closed", "open", "half_open")
        assert CircuitState("open") is CircuitState.OPEN

    async def test_dependencies_are_shared_with_fallback(self) -> None:
        """依赖清单单向复用降级域声明（不另立一份）。"""
        assert DEPENDENCIES is FALLBACK_DEPENDENCIES
        assert DEPENDENCIES

    async def test_contract_defaults(self) -> None:
        """契约键名与实现名缺省就位。"""
        assert (BaseCircuitBreaker.key, BaseCircuitBreaker.plugin_key) == ("circuit_breaker", "circuit_breaker")
        assert BaseCircuitBreaker.plugin_name == "null"


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    async def test_resolves_by_configured_provider(self) -> None:
        """解析参数含能力域键、配置实现名与契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(circuit_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_circuit_breaker(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "circuit_breaker",
            settings.circuit_breaker.provider,
            BaseCircuitBreaker.contract_version,
        )
