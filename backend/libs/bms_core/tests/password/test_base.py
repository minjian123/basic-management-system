"""密码策略契约与依赖注入提供者（Kiwi 2861）。

为什么钉住：违规原因码表是「后端判违规、前端映射提示文案」的唯一契约——多一个码少一个码都会让提示文案
落空；历史条数缺省值是调用方决定保留 / 比对范围的依据，改动即影响改密链；提供者读错配置段则真实策略
永不生效（守卫静默退回占位实现）。三者在此一次钉死。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.password import base as base_module
from bms_core.password.base import (
    PASSWORD_HISTORY_COUNT,
    PASSWORD_VIOLATIONS,
    BasePasswordPolicy,
    get_password_policy,
)
from bms_core.password.null import NullPasswordPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2861)


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求对象。
    """
    scope: dict[str, Any] = {  # bare-collections:allow - ASGI scope 由框架强制为内置 dict
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
        "state": ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }
    return Request(scope)


class TestContractShape(UnitCase):
    """契约形状：能力域键 / 原因码表 / 历史条数缺省。"""

    def test_capability_key(self) -> None:
        """能力域键为 `password_policy`。"""
        assert (BasePasswordPolicy.key, BasePasswordPolicy.plugin_key) == ("password_policy", "password_policy")
        assert BasePasswordPolicy.plugin_name == "null"
        assert BasePasswordPolicy.contract_version == DEFAULT_CONTRACT_VERSION

    def test_violation_codes(self) -> None:
        """违规原因码表固定七项（前端提示文案按此映射）。"""
        assert list(PASSWORD_VIOLATIONS) == [
            "too_short",
            "too_long",
            "need_upper",
            "need_lower",
            "need_digit",
            "need_symbol",
            "username_included",
        ]

    def test_history_count_default(self) -> None:
        """历史条数缺省为 5，且派生方法对既有实现向后兼容。"""
        assert PASSWORD_HISTORY_COUNT == 5

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BasePasswordPolicy)()

    async def test_default_history_count_is_available_to_implementations(self) -> None:
        """未覆写 `history_count` 的实现直接取平台缺省。"""
        assert await NullPasswordPolicy().history_count() == PASSWORD_HISTORY_COUNT


class TestProvider(UnitCase):
    """提供者：取 `[password_policy].provider` 并解析。"""

    def test_reads_its_own_section(self) -> None:
        """提供者读的是密码策略段（不是口令哈希段）。"""
        settings = Settings.model_validate({"password_policy": {"provider": "default"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = object()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_password_policy(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("password_policy", "default", DEFAULT_CONTRACT_VERSION)]
