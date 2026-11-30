"""请求语言解析（Kiwi 3074）：Accept-Language 匹配、清单能力域与作用域复位。

有语言清单能力域时按库内清单解析（新增语言即刻命中），无清单（纯函数口径）时回退种子常量。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request
from starlette.requests import Request as StarletteRequest

from bms_core.dict.base import current_dict_locale
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_platform.api.locale import accept_locale, locale_scope
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3074)


class _LocaleRegistryProbe:
    """语言清单能力域替身（只回答「匹配哪个语言 / 默认是哪个」，不连库）。"""

    auto_register = False

    def __init__(self, locale: str, default: str) -> None:
        """初始化。

        Args:
            locale: 无论请求头如何都解析成该语言。
            default: 系统默认语言。
        """
        self._locale = locale
        self._default = default

    def resolve_locale(self, raw: str) -> str:
        """返回固定语言（记录入参以便断言被调用）。

        Args:
            raw: 原始请求头。

        Returns:
            str: 固定语言。
        """
        assert isinstance(raw, str)
        return self._locale

    def default_locale(self) -> str:
        """系统默认语言。

        Returns:
            str: 默认语言。
        """
        return self._default


def _request(language: str | None = None, *, app: object | None = None) -> Request:
    """构造只带请求头（可选应用）的请求对象。

    Args:
        language: `Accept-Language` 值；None 表示不带该头。
        app: 作用域里的应用对象（`locale_scope` 从中取清单能力域）。

    Returns:
        Request: 请求对象。
    """
    headers = [] if language is None else [(b"accept-language", language.encode())]
    # bare-collections:allow - ASGI scope 由框架强制内置字典
    scope: dict[str, object] = {"type": "http", "headers": headers}
    if app is not None:
        scope["app"] = app
    return StarletteRequest(cast("Any", scope))


class TestAcceptLocale(PlatformUnitCase):
    """请求语言解析（无清单 / 有清单两态）。"""

    def test_header_without_registry_falls_back_to_seed_constants(self) -> None:
        """无清单能力域时按种子常量匹配：精确命中、主语言前缀命中、缺省默认语言。"""
        assert accept_locale(_request("zh-CN,en;q=0.8")) == "zh-CN"
        assert accept_locale(_request("en-US")) == "en-US"
        assert accept_locale(_request("en")) == "en-US"
        assert accept_locale(_request()) == DEFAULT_LOCALE

    def test_registry_takes_precedence(self) -> None:
        """有清单能力域时一律走清单解析（运行期扩语言无需改代码）。"""
        probe = cast("BaseLocaleRegistry", _LocaleRegistryProbe("ja-JP", "zh-CN"))

        assert accept_locale(_request("zh-CN"), probe) == "ja-JP"


class TestLocaleScope(PlatformUnitCase):
    """请求语言作用域（异步生成器：进入即生效、退出即复位）。"""

    async def test_scope_sets_and_resets_request_locale(self) -> None:
        """作用域内生效请求语言，退出后复位到进入前的值。"""
        before = current_dict_locale.get()
        request = _request("en-US", app=SimpleNamespace(state=SimpleNamespace(locale_registry=None)))
        scope = locale_scope(request)

        await anext(scope)
        assert current_dict_locale.get() == "en-US"
        await scope.aclose()

        assert current_dict_locale.get() == before

    async def test_scope_resets_on_exception(self) -> None:
        """作用域内抛错同样复位（异常路径不得漏掉还原）。"""
        before = current_dict_locale.get()
        request = _request("zh-CN", app=SimpleNamespace(state=SimpleNamespace(locale_registry=None)))
        scope = locale_scope(request)
        await anext(scope)

        with pytest.raises(RuntimeError):
            await scope.athrow(RuntimeError("用例内主动抛错"))

        assert current_dict_locale.get() == before

    async def test_scope_without_app_scope(self) -> None:
        """作用域里没有应用对象时退回种子常量解析（不进清单能力域分支）。"""
        scope = locale_scope(_request("en-US"))

        await anext(scope)
        assert current_dict_locale.get() == "en-US"
        await scope.aclose()

    async def test_scope_uses_registry_default_locale(self) -> None:
        """有清单能力域时默认语言取其默认标记（受支持语言集合）。"""
        registry = _LocaleRegistryProbe("ja-JP", "ja-JP")
        request = _request("ja-JP", app=SimpleNamespace(state=SimpleNamespace(locale_registry=registry)))
        scope = locale_scope(request)

        await anext(scope)
        assert current_dict_locale.get() == "ja-JP"
        await scope.aclose()
