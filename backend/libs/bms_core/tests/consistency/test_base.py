"""一致性屏障契约与键口径（Kiwi 2995）。

为什么钉住：屏障键是「写方推进 / 执行方等待」两侧唯一的对接面——键口径漂移（少了租户位或多一段前缀）
会让等待方永远等不到收敛，表现为超时而非报错，排障成本极高；默认超时与轮询值决定业务可接受的等待上界。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.consistency import base as consistency_base
from bms_core.consistency.base import (
    CONSISTENCY_KEY_PREFIX,
    DEFAULT_BARRIER_POLL_MS,
    DEFAULT_BARRIER_TIMEOUT_MS,
    GLOBAL_CONSISTENCY_SCOPE,
    BaseConsistencyBarrier,
    build_consistency_key,
    get_consistency_barrier,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2995)


class TestConstants(UnitCase):
    """键前缀、全局作用域位与默认等待参数。"""

    def test_constants(self) -> None:
        """前缀与缓存 / 锁 / 幂等键同源，全局作用域位固定 `global`。"""
        assert CONSISTENCY_KEY_PREFIX == "bms"
        assert GLOBAL_CONSISTENCY_SCOPE == "global"
        assert DEFAULT_BARRIER_TIMEOUT_MS == 3000
        assert DEFAULT_BARRIER_POLL_MS == 100


class TestBuildKey(UnitCase):
    """键拼接：租户键与全局键。"""

    def test_key_with_tenant(self) -> None:
        """有租户时落租户位。"""
        assert build_consistency_key(scope="perm", tenant="10086") == "bms:10086:consistency:perm"

    def test_key_without_tenant_uses_global(self) -> None:
        """无租户落全局位（平台级收敛）。"""
        assert build_consistency_key(scope="dept") == "bms:global:consistency:dept"


class TestContract(UnitCase):
    """契约：抽象三入口与插件身份。"""

    def test_contract_is_abstract(self) -> None:
        """三入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseConsistencyBarrier)()

    def test_plugin_identity(self) -> None:
        """契约键与插件键一致，占位实现名为 null。"""
        assert BaseConsistencyBarrier.key == "consistency_barrier"
        assert BaseConsistencyBarrier.plugin_key == "consistency_barrier"
        assert BaseConsistencyBarrier.plugin_name == "null"
        assert BaseConsistencyBarrier.contract_version


class TestProvider(UnitCase):
    """依赖注入提供者：按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        """取应用装配的屏障，并按契约版本校验。"""
        sentinel = SimpleNamespace(name="barrier")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(consistency_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_consistency_barrier(cast("Any", request)) is sentinel
        assert list(calls) == [
            ("consistency_barrier", settings.consistency_barrier.provider, BaseConsistencyBarrier.contract_version)
        ]
