"""会话存取契约与键口径（Kiwi 2816）：键规范 / 契约默认 / 提供者。

为什么钉住：会话标记键是「踢出即时生效」的落点——验签通过后要再查一次 `bms:{租户}:sess:{会话 id}`
是否存在，键拼错（租户位丢失 / 前缀不一致）会让被踢出的令牌继续可用，且**只有安全审计才能发现**。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.session import base as session_base
from bms_core.session.base import (
    DEFAULT_SESSION_TTL,
    SESSION_KEY_PREFIX,
    BaseSessionStore,
    build_session_key,
    get_session_store,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2816)


class TestKeyRules(UnitCase):
    """键口径与契约默认值。"""

    async def test_global_and_tenant_keys(self) -> None:
        """无租户位落 `global`，有租户位原样落。"""
        assert build_session_key("s-1") == "bms:global:sess:s-1"
        assert build_session_key("s-1", tenant="t1") == "bms:t1:sess:s-1"

    async def test_constants_and_contract_defaults(self) -> None:
        """前缀 / 默认 TTL（14 天，与 refresh 对齐）/ 契约键名就位。"""
        assert SESSION_KEY_PREFIX == "bms"
        assert DEFAULT_SESSION_TTL == 1209600
        assert (BaseSessionStore.key, BaseSessionStore.plugin_key) == ("session_store", "session_store")


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    async def test_resolves_by_configured_provider(self) -> None:
        """解析参数含能力域键、配置实现名与契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.set("args", (plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(session_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_session_store(cast("Any", request)) is sentinel
        assert calls.get("args") == (
            "session_store",
            settings.session_store.provider,
            BaseSessionStore.contract_version,
        )
