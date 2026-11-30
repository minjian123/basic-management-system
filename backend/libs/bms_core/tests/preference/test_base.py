"""偏好键规范与读写契约（Kiwi 2975）。

为什么钉住：偏好键是**跨端口契约**（桌面 / 移动 / 通用接口都按 `{域}.{键}` 读写）：
① 键规范（首段字母开头、点分至少两段、各段小写字母 / 数字 / 下划线）是防脏数据的第一道闸；
② 三类上限（键长 / 值字节 / 单用户键数）是存储与性能边界；
③ `domain_of` 供分域缓存与日志取域名，无分隔符时回落原串（不抛错）；
④ 提供者按 `[preference].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.preference import base as preference_base
from bms_core.preference.base import (
    PREF_KEY_MAX_LENGTH,
    PREF_KEY_SEPARATOR,
    PREF_MAX_KEYS,
    PREF_VALUE_MAX_BYTES,
    BasePreferenceStore,
    domain_of,
    get_preference_store,
    is_valid_pref_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2975)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestPreferenceConstants(UnitCase):
    """键规范与上限常量。"""

    def test_separator_and_limits_are_pinned(self) -> None:
        """分隔符与三类上限对齐概要设计默认值。"""
        assert PREF_KEY_SEPARATOR == "."
        assert PREF_KEY_MAX_LENGTH == 128
        assert PREF_VALUE_MAX_BYTES == 65536
        assert PREF_MAX_KEYS == 200


class TestPreferenceKeyRules(UnitCase):
    """`is_valid_pref_key` 的边界。"""

    def test_valid_keys(self) -> None:
        """点分多段、各段小写即合法（列表偏好第二段可用下划线）。"""
        for key in ("ui.theme", "list.user_form", "notify.channels", "dashboard.layout", "wizard.step_1"):
            assert is_valid_pref_key(key) is True

    def test_empty_key_is_invalid(self) -> None:
        """空串直接判非法。"""
        assert is_valid_pref_key("") is False

    def test_over_length_key_is_invalid(self) -> None:
        """超长键判非法。"""
        assert is_valid_pref_key("ui." + "a" * PREF_KEY_MAX_LENGTH) is False

    def test_single_segment_key_is_invalid(self) -> None:
        """单段键不合法（必须至少两段）。"""
        assert is_valid_pref_key("ui") is False

    def test_bad_segments_are_invalid(self) -> None:
        """首段非字母 / 大写 / 连字符 / 空段都不合法。"""
        for key in ("1ui.theme", "ui.Theme", "ui.the-me", "ui.", "UI.theme"):
            assert is_valid_pref_key(key) is False


class TestPreferenceDomain(UnitCase):
    """域名提取。"""

    def test_domain_of_returns_first_segment(self) -> None:
        """点分键取首段。"""
        assert domain_of("notify.dnd") == "notify"
        assert domain_of("list.user_form") == "list"

    def test_domain_of_without_separator_returns_raw(self) -> None:
        """无分隔符时回落原串（不抛错）。"""
        assert domain_of("ui") == "ui"


class TestPreferenceContract(UnitCase):
    """插件端口的键、版本与抽象性。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BasePreferenceStore.key == "preference"
        assert BasePreferenceStore.plugin_key == "preference"
        assert BasePreferenceStore.plugin_name == "null"
        assert BasePreferenceStore.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化（读 / 写 / 重置均为抽象）。"""
        with pytest.raises(TypeError):
            BasePreferenceStore()


class TestPreferenceProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[preference].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "store"

        self.monkeypatch.setattr(preference_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"preference": {"provider": "sql"}})

        assert get_preference_store(_request(settings)) == "store"
        assert list(calls) == [("preference", "sql", BasePreferenceStore.contract_version)]
