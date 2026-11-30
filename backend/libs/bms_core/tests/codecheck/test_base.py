"""代码校验契约与提供者（Kiwi 2951）。

为什么钉住：SQL 只读试算与表达式校验是报表 / 工作流场景的入口，契约面决定前端能否内联标注：
① 诊断级别 / 类别 / 表达式场景三组取值集合是前端渲染与后端诊断的共同词典；
② 行上限与限流配额是「只读试算不得打爆从库」的硬边界，缺省值改动等于放开风险；
③ 校验不通过不是异常——结果契约必须能表达 `valid=False` + 多条诊断；
④ 提供者按 `[code_validator].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.codecheck import base as codecheck_base
from bms_core.codecheck.base import (
    DEFAULT_EXPRESSION_SCOPE,
    DEFAULT_SQL_TIMEOUT_MS,
    EXPRESSION_SCOPES,
    SQL_ROW_LIMIT,
    SQL_VALIDATE_RATE_LIMIT,
    VALIDATION_ISSUE_KINDS,
    VALIDATION_LEVELS,
    BaseCodeValidator,
    ExpressionContext,
    ExpressionValidationResult,
    SqlValidationResult,
    ValidationColumn,
    ValidationIssue,
    get_code_validator,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2951)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestCodecheckConstants(UnitCase):
    """取值集合与口径常量。"""

    def test_validation_levels_and_issue_kinds(self) -> None:
        """诊断级别二值、诊断类别五值固定且插入序稳定。"""
        assert list(VALIDATION_LEVELS) == ["error", "warning"]
        assert list(VALIDATION_ISSUE_KINDS) == ["syntax", "whitelist", "field", "variable", "other"]

    def test_expression_scopes_cover_four_scenarios(self) -> None:
        """表达式场景四值固定，缺省按自定义（不臆断业务场景）。"""
        assert list(EXPRESSION_SCOPES) == ["data_scope", "workflow_condition", "report", "custom"]
        assert DEFAULT_EXPRESSION_SCOPE == "custom"

    def test_row_limit_timeout_and_rate_limit_are_pinned(self) -> None:
        """试算行上限 / 超时 / 限流配额是硬边界。"""
        assert SQL_ROW_LIMIT == 200
        assert DEFAULT_SQL_TIMEOUT_MS == 5000
        assert SQL_VALIDATE_RATE_LIMIT == 30


class TestCodecheckSchemas(UnitCase):
    """数据契约的缺省值。"""

    def test_issue_defaults_to_error_other_without_position(self) -> None:
        """诊断明细缺省错误级、其他类别、无位置。"""
        issue = ValidationIssue(message="未知字段")

        assert issue.level == "error"
        assert issue.kind == "other"
        assert issue.line is None
        assert issue.column is None

    def test_column_defaults_to_unknown_type(self) -> None:
        """试算字段缺省类型未知。"""
        column = ValidationColumn(name="amount")

        assert column.type is None

    def test_sql_result_defaults_to_valid_and_empty(self) -> None:
        """SQL 结果缺省通过、无诊断 / 字段 / 预览行、耗时 0、未截断。"""
        result = SqlValidationResult()

        assert result.valid is True
        assert not result.issues
        assert not result.columns
        assert not result.rows
        assert result.cost_ms == 0
        assert result.truncated is False

    def test_expression_context_defaults_to_custom_scope(self) -> None:
        """表达式上下文缺省自定义场景、无字段与变量。"""
        context = ExpressionContext()

        assert context.scope == "custom"
        assert not context.fields
        assert not context.variables

    def test_expression_result_defaults_to_valid(self) -> None:
        """表达式结果缺省通过、无诊断。"""
        result = ExpressionValidationResult()

        assert result.valid is True
        assert not result.issues

    def test_results_hold_diagnostics_in_insertion_order(self) -> None:
        """诊断按插入序保留，供前端逐条标注。"""
        result = SqlValidationResult(
            valid=False,
            issues=ConcurrentStableList(
                (
                    ValidationIssue(kind="syntax", message="缺少 FROM", line=1, column=9),
                    ValidationIssue(level="warning", kind="whitelist", message="未登记表"),
                )
            ),
        )

        assert result.valid is False
        assert [item.kind for item in result.issues] == ["syntax", "whitelist"]


class TestCodecheckContract(UnitCase):
    """插件端口的键、版本与抽象性。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseCodeValidator.key == "code_validator"
        assert BaseCodeValidator.plugin_key == "code_validator"
        assert BaseCodeValidator.plugin_name == "null"
        assert BaseCodeValidator.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化。"""
        with pytest.raises(TypeError):
            BaseCodeValidator()


class TestCodecheckProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[code_validator].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "validator"

        self.monkeypatch.setattr(codecheck_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"code_validator": {"provider": "sql"}})

        assert get_code_validator(_request(settings)) == "validator"
        assert list(calls) == [("code_validator", "sql", BaseCodeValidator.contract_version)]

    def test_provider_passes_empty_name_when_unset(self) -> None:
        """未配置实现时传空串，由解析层回落 `null`。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "null"

        self.monkeypatch.setattr(codecheck_base, "resolve_plugin", _resolve)

        get_code_validator(_request(Settings()))

        assert next(iter(calls))[1] == ""
