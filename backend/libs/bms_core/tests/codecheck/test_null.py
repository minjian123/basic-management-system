"""代码校验占位实现（Kiwi 2952）。

为什么钉住：未接入报表 BI / 工作流阶段时，`NullCodeValidator` 就是线上实现：
① 两方法恒「通过」且诊断 / 字段 / 预览行为空——占位不得伪造校验结论之外的任何数据；
② 不连从库、不解析 SQL、不校验白名单（占位不产生副作用）；
③ 表达式校验忽略场景上下文，恒定通过。
"""

from __future__ import annotations

import pytest

from bms_core.codecheck.base import ExpressionContext, SqlValidationResult
from bms_core.codecheck.null import NullCodeValidator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2952)


class TestNullCodeValidator(UnitCase):
    """占位校验器：恒定通过。"""

    async def test_validate_sql_returns_pass_without_probe_data(self) -> None:
        """SQL 校验恒通过：无诊断 / 字段 / 预览行、耗时 0、未截断。"""
        result = await NullCodeValidator().validate_sql("select 1", datasource="biz")

        assert isinstance(result, SqlValidationResult)
        assert result.valid is True
        assert not result.issues
        assert not result.columns
        assert not result.rows
        assert result.cost_ms == 0
        assert result.truncated is False

    async def test_validate_expression_returns_pass_without_diagnostics(self) -> None:
        """表达式校验恒通过，忽略场景上下文。"""
        result = await NullCodeValidator().validate_expression(
            "amount > 0 and @current_dept",
            context=ExpressionContext(scope="data_scope"),
        )

        assert result.valid is True
        assert not result.issues

    async def test_validate_expression_tolerates_missing_context(self) -> None:
        """未给上下文同样恒通过（缺省自定义场景）。"""
        result = await NullCodeValidator().validate_expression("true")

        assert result.valid is True

    def test_null_validator_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullCodeValidator().plugin_name == "null"
