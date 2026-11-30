"""表单定制域包出口与符号一致性（Kiwi 3007）。

为什么钉住：表单定制域是「布局 / 属性 / 标识符 / 校验 / 导入列」五个能力的唯一入口，包出口漏导出会让
消费方改按子模块路径硬连（跨域 import 扩散），装配期也就拿不到校验器契约——这类错误只在某次请求时才炸。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3007)

_EXPECTED_EXPORTS = (
    "FORM_VALIDATOR_PLUGIN_KEY",
    "BaseFormValidator",
    "FieldError",
    "NullFormValidator",
    "ValidationResult",
    "build_validation_error_payload",
    "get_form_validator",
)


class TestFormDesignPackage(UnitCase):
    """包级出口：域说明、导出符号与子模块可导入。"""

    def test_package_has_domain_docstring(self) -> None:
        """包模块带域说明（装配排障时据此确认域身份）。"""
        module = importlib.import_module("bms_core.formdesign")

        assert module.__doc__ is not None
        assert "表单定制领域纯函数" in module.__doc__

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与模块实际导出符号一一对应（不多不少）。"""
        module = importlib.import_module("bms_core.formdesign")

        assert tuple(module.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(module, name) is not None

    def test_submodules_are_importable(self) -> None:
        """六个子模块按包路径可导入（布局 / 属性 / 标识符 / 契约 / 占位 / 导入列）。"""
        for name in ("layout", "attrs", "identifier", "validator", "validator_null", "import_columns"):
            module = importlib.import_module(f"bms_core.formdesign.{name}")

            assert module.__name__ == f"bms_core.formdesign.{name}"

    def test_package_exports_usable_validator(self) -> None:
        """包出口取到的占位校验器可直接实例化（装配面只经包出口取用）。"""
        module = importlib.import_module("bms_core.formdesign")

        validator = module.NullFormValidator()

        assert validator.plugin_name == "null"
