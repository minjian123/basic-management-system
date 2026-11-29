"""security 安全原语契约与依赖注入提供者（Kiwi 2856）。

为什么钉住：口令哈希 / 令牌编解码 / 会话安全是认证链的三块原语，三者的插件键与契约版本决定装配期能否
解析到实现；三个提供者若读错配置段（或读错实现名），运行期就会拿到别的实现，而错误只在登录 / 验签时
才暴露。此处把「键位 + 版本 + 读取的是自己那一段」一次钉死。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.security import base as base_module
from bms_core.security.base import (
    BasePasswordHasher,
    BaseSecurity,
    BaseSessionSecurity,
    BaseTokenCodec,
    get_password_hasher,
    get_session_security,
    get_token_codec,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2856)


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象（提供者只读 `app.state.settings`）。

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
    """契约形状：能力域键、实现名缺省与契约版本。"""

    def test_capability_keys(self) -> None:
        """三个能力域各占一个插件键，安全域自身也带域键。"""
        assert (BaseSecurity.key, BaseSecurity.plugin_key) == ("security", "security")
        assert (BasePasswordHasher.key, BasePasswordHasher.plugin_key) == ("password_hasher", "password_hasher")
        assert (BaseTokenCodec.key, BaseTokenCodec.plugin_key) == ("token_codec", "token_codec")
        assert (BaseSessionSecurity.key, BaseSessionSecurity.plugin_key) == ("session_security", "session_security")

    def test_default_implementation_name_is_null(self) -> None:
        """未声明实现名时登记为 null（配置空串回落到它）。"""
        for contract in (BasePasswordHasher, BaseTokenCodec, BaseSessionSecurity):
            assert contract.plugin_name == "null"
            assert contract.contract_version == DEFAULT_CONTRACT_VERSION

    def test_contracts_are_abstract(self) -> None:
        """契约不可直接实例化（缺实现即装配期失败，不留半成品）。"""
        for contract in (BasePasswordHasher, BaseTokenCodec, BaseSessionSecurity):
            with pytest.raises(TypeError):
                cast("Any", contract)()


class TestProviders(UnitCase):
    """提供者：读自己那一段的实现名并解析（解析结果原样返回）。"""

    def _install(self, instance: object, recorded: ConcurrentStableList[tuple[str, str, str]]) -> None:
        """把模块内的解析函数换成记录器（返回给定实现，不碰注册表状态）。

        Args:
            instance: 解析应返回的实现。
            recorded: 调用记录（键 / 实现名 / 期望版本）。
        """

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return instance

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

    def test_password_hasher_reads_its_section(self) -> None:
        """口令哈希提供者取 `[password_hasher].provider`。"""
        settings = Settings.model_validate({"password_hasher": {"provider": "pbkdf2"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = object()
        self._install(sentinel, recorded)

        resolved = get_password_hasher(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("password_hasher", "pbkdf2", DEFAULT_CONTRACT_VERSION)]

    def test_token_codec_reads_its_section(self) -> None:
        """令牌编解码提供者取 `[token_codec].provider`。"""
        settings = Settings.model_validate({"token_codec": {"provider": "jwt"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = object()
        self._install(sentinel, recorded)

        resolved = get_token_codec(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("token_codec", "jwt", DEFAULT_CONTRACT_VERSION)]

    def test_session_security_reads_its_section(self) -> None:
        """会话安全提供者取 `[session_security].provider`。"""
        settings = Settings.model_validate({"session_security": {"provider": "default"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = object()
        self._install(sentinel, recorded)

        resolved = get_session_security(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("session_security", "default", DEFAULT_CONTRACT_VERSION)]
