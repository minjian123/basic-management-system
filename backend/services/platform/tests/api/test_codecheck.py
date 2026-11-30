"""代码校验端点（Kiwi 3072）：SQL 限流配额、诊断映射与表达式上下文。

口径：SQL 校验是重操作，先经限流基座按 IP 维度判配额再委托校验器；校验不通过以**结果契约**表达
（非异常），供前端内联标注。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import httpx
import pytest
from starlette.requests import Request as StarletteRequest

from bms_core.codecheck.base import (
    ExpressionContext,
    ExpressionValidationResult,
    SqlValidationResult,
    ValidationColumn,
    ValidationIssue,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.schemas.codecheck import ExpressionContextPayload, ExpressionValidateRequest, SqlValidateRequest
from bms_platform.api.codecheck import _require_sql_quota, validate_expression, validate_sql
from tests_support.cases import PlatformCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3072)

_API = "/api/v1/code"


class _ValidatorProbe:
    """代码校验基座替身：返回带诊断与字段的结果（占位实现恒通过，覆盖不到映射分支）。"""

    auto_register = False

    async def validate_sql(self, sql: str, *, datasource: str | None = None) -> SqlValidationResult:
        """返回含一条诊断、一列、一行与耗时截断的结果。

        Args:
            sql: SQL 文本。
            datasource: 目标数据源。

        Returns:
            SqlValidationResult: 校验结果。
        """
        assert sql and datasource == "ds-1"
        return SqlValidationResult(
            valid=False,
            issues=ConcurrentStableList((ValidationIssue(kind="syntax", message="语法错误", line=2, column=5),)),
            columns=ConcurrentStableList((ValidationColumn(name="id", type="bigint"),)),
            rows=ConcurrentStableList((ConcurrentStableDict({"id": 1}),)),
            cost_ms=12,
            truncated=True,
        )

    async def validate_expression(
        self, expr: str, *, context: ExpressionContext | None = None
    ) -> ExpressionValidationResult:
        """返回含一条诊断的表达式结果（并记录上下文是否传入）。

        Args:
            expr: 表达式文本。
            context: 校验上下文。

        Returns:
            ExpressionValidationResult: 校验结果。
        """
        issues = ConcurrentStableList((ValidationIssue(kind="field", message=f"未知字段（{expr}）"),))
        assert context is not None and context.scope == "data_scope"
        return ExpressionValidationResult(valid=False, issues=issues)


def _request(*, with_client: bool = True) -> StarletteRequest:
    """构造最小请求对象。

    Args:
        with_client: 是否带客户端地址（限流目标的取法分支）。

    Returns:
        StarletteRequest: 请求对象。
    """
    scope: dict[str, object] = {"type": "http", "headers": []}  # bare-collections:allow - ASGI scope 由框架强制内置字典
    if with_client:
        scope["client"] = ("10.0.0.9", 4321)
    return StarletteRequest(cast("Any", scope))


class TestCodeCheckApi(PlatformCase):
    """端点层（占位校验器恒通过）。"""

    async def test_validate_sql_passes(self) -> None:
        """SQL 校验成功：结论通过、诊断与字段为空、无截断。"""
        response = await self.http.post(f"{_API}/validate-sql", json={"sql": "select 1"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["valid"] is True
        assert data["issues"] == []
        assert data["columns"] == []
        assert data["truncated"] is False

    async def test_validate_expression_passes(self) -> None:
        """表达式校验成功（带上下文与不带上下文两态都放行）。"""
        plain = await self.http.post(f"{_API}/validate-expression", json={"expr": "amount > 0"})
        with_context = await self.http.post(
            f"{_API}/validate-expression",
            json={"expr": "amount > 0", "context": {"scope": "data_scope", "fields": ["amount"], "variables": []}},
        )

        assert plain.json()["data"]["valid"] is True
        assert with_context.json()["data"]["valid"] is True

    async def test_requires_login(self) -> None:
        """未登录一律 401（设计期操作也要登录态）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
            response = await anonymous.post(f"{_API}/validate-expression", json={"expr": "1"})

        assert response.status_code == 401


class TestCodeCheckMapping(PlatformUnitCase):
    """诊断 / 字段映射与限流目标取法（替身注入，绕开占位实现）。"""

    async def test_sql_result_fields_mapped(self) -> None:
        """结果四段映射：诊断、字段、预览行、耗时与截断逐项对齐。"""
        response = await validate_sql(
            _request(),
            cast("Any", _ValidatorProbe()),
            NullRateLimiter(),
            None,
            SqlValidateRequest(sql="select * from t", datasource="ds-1"),
        )
        data = response.data

        assert data is not None
        assert data.valid is False
        assert [issue.model_dump() for issue in data.issues] == [
            {"level": "error", "kind": "syntax", "message": "语法错误", "line": 2, "column": 5}
        ]
        assert [column.model_dump() for column in data.columns] == [{"name": "id", "type": "bigint"}]
        assert [dict(row) for row in data.rows] == [{"id": 1}]
        assert data.cost_ms == 12
        assert data.truncated is True

    async def test_expression_result_mapped_with_context(self) -> None:
        """表达式校验把路由上下文转成能力域上下文。"""
        response = await validate_expression(
            cast("Any", _ValidatorProbe()),
            ExpressionValidateRequest(
                expr="amount",
                context=ExpressionContextPayload(
                    scope="data_scope",
                    fields=ConcurrentStableList(("amount",)),
                    variables=ConcurrentStableList(),
                ),
            ),
        )
        data = response.data

        assert data is not None
        assert data.valid is False
        assert data.issues[0].message == "未知字段（amount）"

    async def test_quota_target_falls_back_to_global_scope(self) -> None:
        """无客户端地址时限流目标退化为全局位（不因取不到 IP 跳过配额）。"""
        await _require_sql_quota(_request(with_client=False), NullRateLimiter(), None)

    async def test_quota_uses_client_host(self) -> None:
        """有客户端地址时按 IP 维度判配额。"""
        await _require_sql_quota(_request(), NullRateLimiter(), None)
