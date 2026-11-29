"""代码校验路由契约（Kiwi 2695）：SQL / 表达式校验请求与诊断、试算结果响应。

为什么钉住：校验结论**只经本契约回给前端**——校验不通过不抛业务异常，而是在 `valid` + `issues` 里表达。
所以 `valid` / `issues` 的语义错位（比如把 warning 当 error、或把拦截写进 500）会让前端把「语法不合法」
显示成「服务异常」；`rows` / `cost_ms` / `truncated` 三个字段则决定预览表格怎么提示「只显示前 N 行」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.codecheck import (
    ExpressionContextPayload,
    ExpressionValidateRequest,
    ExpressionValidationResponse,
    SqlValidateRequest,
    SqlValidationResponse,
    ValidationColumnResponse,
    ValidationIssueResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2695)


class TestRequests(UnitCase):
    """校验请求：必填非空、上下文缺省。"""

    async def test_sql_request_requires_sql_text(self) -> None:
        """SQL 文本必填非空（空串会打到执行侧，报错信息对用户没有意义）。"""
        assert SqlValidateRequest(sql="select 1").datasource is None
        with pytest.raises(ValidationError):
            SqlValidateRequest(sql="")

    async def test_expression_context_defaults(self) -> None:
        """上下文缺省自定义场景、无可用字段与变量（场景侧不注入时按最严格处理）。"""
        context = ExpressionContextPayload()

        assert context.scope == "custom"
        assert isinstance(context.fields, ConcurrentStableList)
        assert len(context.fields) == 0
        assert len(context.variables) == 0

    async def test_expression_request_requires_expr(self) -> None:
        """表达式文本必填非空。"""
        request = ExpressionValidateRequest(expr="amount > 0", context={"scope": "report"})

        assert request.context is not None
        assert request.context.scope == "report"
        with pytest.raises(ValidationError):
            ExpressionValidateRequest(expr="")


class TestResponses(UnitCase):
    """校验结果响应：诊断明细、试算字段、预览行与耗时口径。"""

    async def test_issue_defaults_have_no_position(self) -> None:
        """诊断缺省无行 / 列号（解析器给不出位置时不编造位置）。"""
        issue = ValidationIssueResponse(level="error", kind="syntax", message="缺少括号")

        assert issue.line is None
        assert issue.column is None

    async def test_column_type_may_be_unknown(self) -> None:
        """试算字段类型可空（方言解析不出类型时前端按原始文本展示）。"""
        assert ValidationColumnResponse(name="amount").type is None

    async def test_sql_response_shape(self) -> None:
        """SQL 结果响应六字段齐全，预览行落集合类且保持插入序。"""
        response = SqlValidationResponse(
            valid=False,
            issues=[{"level": "error", "kind": "whitelist", "message": "不支持的语句", "line": 1, "column": 1}],
            columns=[{"name": "amount", "type": "decimal"}],
            rows=[ConcurrentStableDict[str, object]({"amount": 1})],
            cost_ms=12,
            truncated=True,
        )

        assert isinstance(response.issues[0], ValidationIssueResponse)
        assert isinstance(response.columns[0], ValidationColumnResponse)
        assert isinstance(response.rows[0], ConcurrentStableDict)
        assert '"valid":false' in response.model_dump_json()
        assert '"truncated":true' in response.model_dump_json()

    async def test_cost_ms_must_be_non_negative(self) -> None:
        """耗时不得为负（负值说明计时口径错了，不能当正常结果回给前端）。"""
        with pytest.raises(ValidationError):
            SqlValidationResponse(valid=True, issues=[], columns=[], rows=[], cost_ms=-1, truncated=False)

    async def test_expression_response_carries_issues(self) -> None:
        """表达式结果响应同样只承载诊断明细。"""
        response = ExpressionValidationResponse(valid=True, issues=[])

        assert response.valid is True
        assert len(response.issues) == 0
