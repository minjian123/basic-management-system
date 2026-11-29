"""翻译契约与默认语言解析（Kiwi 2902）。

为什么钉住：`get_default_locale` 读的是**请求作用域**的默认语言（租户可切换系统默认语言），
不是写死的常量——后台作业 / 纯函数读到的是出厂兜底值。若有人把它改成直接返回 `DEFAULT_LOCALE`，
i18n 附表的回退目标会在租户切换默认语言后失效（附表回退到错误语言）。提供者同理：
必须把配置选定的实现名与契约版本原样交给解析器，不能自己拼插件键。

`resolve_plugin` 用替身注入：本用例只验证「传了什么」，真实注册表状态归第 58 批口径（不依赖注册表状态）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.i18n import base as base_module
from bms_core.i18n.base import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    BaseTranslator,
    current_default_locale,
    get_default_locale,
    get_translator,
)
from bms_core.i18n.null import NullTranslator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2902)


def _request() -> Any:
    """构造只读装配配置的请求对象（提供者只读 `app.state.settings`）。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestDefaults(UnitCase):
    """出厂默认语言与种子清单。"""

    def test_default_locale_is_zh_cn(self) -> None:
        """出厂默认语言为简体中文。"""
        assert DEFAULT_LOCALE == "zh-CN"

    def test_supported_locales_are_seeded(self) -> None:
        """种子清单含中英两语言（插入序）。"""
        assert list(SUPPORTED_LOCALES) == ["zh-CN", "en-US"]


class TestDefaultLocaleContext(UnitCase):
    """请求作用域默认语言：设置生效、空值回退出厂值、复位还原。"""

    def test_outside_request_falls_back(self) -> None:
        """无请求上下文时读出出厂默认语言。"""
        assert get_default_locale() == DEFAULT_LOCALE

    def test_request_scope_value_wins(self) -> None:
        """请求作用域写入后以其为准（租户可切换默认语言）。"""
        token = current_default_locale.set("en-US")

        try:
            assert get_default_locale() == "en-US"
        finally:
            current_default_locale.reset(token)

        assert get_default_locale() == DEFAULT_LOCALE

    def test_empty_value_falls_back(self) -> None:
        """空串按未设置处理（不把空语言当默认语言下发）。"""
        token = current_default_locale.set("")

        try:
            assert get_default_locale() == DEFAULT_LOCALE
        finally:
            current_default_locale.reset(token)


class TestTranslatorContract(UnitCase):
    """翻译契约的键与契约版本（装配期按它校验实现兼容性）。"""

    def test_contract_keys(self) -> None:
        """插件键 / 实现名 / 契约版本固定。"""
        assert (BaseTranslator.key, BaseTranslator.plugin_key) == ("translator", "translator")
        assert BaseTranslator.plugin_name == "null"
        assert BaseTranslator.contract_version

    def test_null_translator_satisfies_contract(self) -> None:
        """缺省实现满足契约（可被提供者返回）。"""
        assert isinstance(NullTranslator(), BaseTranslator)


class TestGetTranslator(UnitCase):
    """依赖注入提供者：按配置选实现并校验契约版本。"""

    def test_passes_provider_and_contract_version(self) -> None:
        """把配置的实现名与契约版本原样交给解析器，返回其实现。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        sentinel = NullTranslator()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_translator(_request())

        assert resolved is sentinel
        assert list(calls) == [("translator", Settings().translator.provider, BaseTranslator.contract_version)]
