"""系统参数规则表（Kiwi 2764）：键格式 / 值类型推断 / 值校验 / 参数依赖 / 敏感前缀。

为什么钉住：这四条规则同时被种子、读路径与管理面复用——键格式放宽会让 `sys_config.code`
唯一约束被绕过，类型推断放宽会让 `true` 被当文本存成 `True`，依赖表漏一行就会放过
`ai.auto_approve=true` 而 `ai.auto_execute=false` 的危险组合。
"""

from __future__ import annotations

import pytest

from bms_core.config.rules import (
    CONFIG_DEPENDS,
    CONFIG_KEY_MAX_LENGTH,
    CONFIG_VALUE_MAX_LENGTH,
    SENSITIVE_PREFIXES,
    infer_value_kind,
    is_config_key_valid,
    is_sensitive_key,
    is_value_valid,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2764)


class TestKeyValidation(UnitCase):
    """键格式与长度。"""

    def test_accepts_dotted_and_single_segment_keys(self) -> None:
        """点分小写与单段键都合法（单段键用于 `role.code_pattern` 形态）。"""
        assert is_config_key_valid("captcha.scene.login.required") is True
        assert is_config_key_valid("role.code_pattern") is True
        assert is_config_key_valid("password2") is True

    def test_rejects_empty_uppercase_and_bad_shape(self) -> None:
        """空串 / 大写 / 首字符非字母 / 结尾点 / 连字符都不合法。"""
        for key in ("", "Password.min", "1password.x", "a.", "a..b", "a-b.c", "a.b C"):
            assert is_config_key_valid(key) is False, key

    def test_rejects_overlong_key(self) -> None:
        """超过列宽（128）即不合法。"""
        assert is_config_key_valid("a" * CONFIG_KEY_MAX_LENGTH) is True
        assert is_config_key_valid("a" * (CONFIG_KEY_MAX_LENGTH + 1)) is False


class TestSensitiveKeys(UnitCase):
    """敏感前缀。"""

    def test_prefixes_mark_sensitive(self) -> None:
        """四个安全敏感前缀命中即敏感。"""
        for prefix in SENSITIVE_PREFIXES:
            assert is_sensitive_key(f"{prefix}anything") is True, prefix
        assert is_sensitive_key("file.upload.max_size") is False


class TestValueKind(UnitCase):
    """值类型推断。"""

    def test_infers_bool_int_and_text(self) -> None:
        """`true/false` → bool、纯整数 → int、其余 → text。"""
        assert infer_value_kind("true") == "bool"
        assert infer_value_kind(" FALSE ") == "bool"
        assert infer_value_kind("-12") == "int"
        assert infer_value_kind("1.5") == "text"
        assert infer_value_kind("abc") == "text"

    def test_missing_default_means_tenant_defined_text(self) -> None:
        """清单无该项（租户自建键）不做类型推断。"""
        assert infer_value_kind(None) == "text"


class TestValueValidation(UnitCase):
    """值校验（长度 + 类型形态）。"""

    def test_bool_kind_only_accepts_boolean_literals(self) -> None:
        """bool 类型只接受 true / false。"""
        assert is_value_valid("true", kind="bool") is True
        assert is_value_valid(" No ", kind="bool") is False

    def test_int_kind_only_accepts_integers(self) -> None:
        """int 类型只接受整数形态。"""
        assert is_value_valid("20971520", kind="int") is True
        assert is_value_valid("-3", kind="int") is True
        assert is_value_valid("2.5", kind="int") is False

    def test_text_kind_only_checks_length(self) -> None:
        """text 类型只校验长度。"""
        assert is_value_valid("任意文本", kind="text") is True
        assert is_value_valid("x" * CONFIG_VALUE_MAX_LENGTH, kind="text") is True
        assert is_value_valid("x" * (CONFIG_VALUE_MAX_LENGTH + 1), kind="text") is False
        assert is_value_valid("x" * (CONFIG_VALUE_MAX_LENGTH + 1), kind="bool") is False


class TestDependencies(UnitCase):
    """参数依赖表。"""

    def test_auto_approve_depends_on_auto_execute(self) -> None:
        """`ai.auto_approve` 依赖 `ai.auto_execute=true`。"""
        dependency = CONFIG_DEPENDS.get("ai.auto_approve")

        assert dependency is not None
        assert (dependency.config_key, dependency.depends_on, dependency.expected) == (
            "ai.auto_approve",
            "ai.auto_execute",
            "true",
        )
        assert CONFIG_DEPENDS.get("ai.auto_execute") is None
