"""表单动态校验契约与提供者与错误明细（Kiwi 3012）。

为什么钉住：动态校验被各业务模块的新增 / 编辑接口复用，契约键或版本校验一旦漂移，装配期就取不到实现；
错误明细载荷的字段名（`field_key` / `rule` / `message`）是前端逐字段标红的唯一对接面。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.formdesign import validator as validator_module
from bms_core.formdesign.validator import (
    EMPTY_KEYS,
    FORM_VALIDATOR_PLUGIN_KEY,
    BaseFormValidator,
    FieldError,
    ValidationResult,
    build_validation_error_payload,
    get_form_validator,
)
from bms_core.formdesign.validator_null import NullFormValidator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3012)


class _ConcreteValidator(BaseFormValidator):
    """用例内的具体校验器（只为验证基类默认实现，不参与注册）。"""

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 固定说明。
        """
        return "用例校验器"

    async def validate(
        self,
        form_code: str,
        values: ConcurrentStableDict[str, object],
        *,
        locale: str | None = None,
        skip_required_keys: ConcurrentStableFrozenList[str] = EMPTY_KEYS,
    ) -> ValidationResult:
        """固定返回空结果（本类只用于覆盖基类默认实现）。

        Args:
            form_code: 表单标识。
            values: 待校验值。
            locale: 当前语言。
            skip_required_keys: 跳过必填的字段键。

        Returns:
            ValidationResult: 空结果。
        """
        del form_code, values, locale, skip_required_keys

        return ValidationResult()


class TestValueObjects(UnitCase):
    """`FieldError` 与 `ValidationResult` 的语义。"""

    def test_error_fields(self) -> None:
        """字段级错误带字段键 / 规则 / 可选说明。"""
        error = FieldError(field_key="code", rule="required")

        assert (error.field_key, error.rule, error.message) == ("code", "required", None)

    def test_result_valid_when_no_errors(self) -> None:
        """无错误即通过。"""
        assert ValidationResult().valid is True

    def test_result_invalid_when_errors(self) -> None:
        """有错误即不通过（`valid` 与 `errors` 恒一致）。"""
        result = ValidationResult(errors=ConcurrentStableFrozenList((FieldError(field_key="a", rule="length"),)))

        assert result.valid is False

    def test_empty_keys_is_frozen_singleton(self) -> None:
        """默认跳过键为模块级冻结单例（不在默认参数里构造）。"""
        assert list(EMPTY_KEYS) == []


class TestContract(UnitCase):
    """能力契约：抽象入口、插件身份与基类默认实现。"""

    def test_contract_is_abstract(self) -> None:
        """三入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseFormValidator)()

    def test_plugin_identity(self) -> None:
        """能力键与插件键一致，缺省实现名为 null，契约版本非空。"""
        assert FORM_VALIDATOR_PLUGIN_KEY == "form_validator"
        assert BaseFormValidator.plugin_key == FORM_VALIDATOR_PLUGIN_KEY
        assert BaseFormValidator.plugin_name == "null"
        assert BaseFormValidator.contract_version

    def test_key_property_returns_plugin_key(self) -> None:
        """实例上的 `key` 只读属性恒返回能力键（依赖注入按它查表）。"""
        assert _ConcreteValidator().key == FORM_VALIDATOR_PLUGIN_KEY

    async def test_concrete_validator_can_run(self) -> None:
        """具体实现可执行校验入口（基类默认实现不被破坏）。"""
        assert (await _ConcreteValidator().validate("demo", ConcurrentStableDict())).valid is True


class TestProvider(UnitCase):
    """依赖注入提供者：按装配配置解析并按契约版本校验。"""

    def test_provider_resolves_with_contract_version(self) -> None:
        """取应用装配的校验器，参数为（插件键, 配置实现名, 契约版本）。"""
        sentinel = SimpleNamespace(name="validator")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(validator_module, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_form_validator(cast("Any", request)) is sentinel
        assert list(calls) == [
            (FORM_VALIDATOR_PLUGIN_KEY, settings.form_validator.provider, BaseFormValidator.contract_version)
        ]


class TestErrorPayload(UnitCase):
    """错误明细载荷：`data.errors[]`。"""

    def test_payload_lists_each_error(self) -> None:
        """逐条列出字段键 / 规则 / 说明。"""
        payload = build_validation_error_payload(
            ValidationResult(
                errors=ConcurrentStableFrozenList(
                    (
                        FieldError(field_key="code", rule="required"),
                        FieldError(field_key="name", rule="length", message="太长"),
                    )
                )
            )
        )

        errors = list(cast("Any", payload["errors"]))
        assert [dict(item) for item in errors] == [
            {"field_key": "code", "rule": "required", "message": None},
            {"field_key": "name", "rule": "length", "message": "太长"},
        ]

    def test_payload_empty_when_valid(self) -> None:
        """通过时明细为空数组。"""
        assert list(cast("Any", build_validation_error_payload(ValidationResult())["errors"])) == []


class TestLegacyExport(UnitCase):
    """向后兼容导出：`NullFormValidator` 惰性转发。"""

    def test_null_validator_is_forwarded(self) -> None:
        """经旧路径取到的占位类与专属模块同一对象。"""
        assert validator_module.NullFormValidator is NullFormValidator

    def test_unknown_attribute_raises(self) -> None:
        """未知属性仍按模块口径报属性错误（不做静默兜底）。"""
        missing = "no_such_export"
        with pytest.raises(AttributeError) as exc:
            _ = getattr(validator_module, missing)

        assert "no_such_export" in str(exc.value)
