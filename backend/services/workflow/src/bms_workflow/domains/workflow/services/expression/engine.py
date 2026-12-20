"""统一安全表达式引擎门面（02_03）：静态校验、运行期求值与脚本执行同源。

- `SafeExpressionEngine.validate_condition` / `validate_numeric` / `validate_script`：纯静态检查，
  供 60006 校验与 `/api/v1/wf/expressions/validate` 共用；
- `evaluate` / `execute_script`：运行期受控解释执行，供 SpiffWorkflow 条件求值、网关与脚本任务复用；
- 引擎无状态（仅上限与时钟配置不可变），可跨线程 / 并发请求共享。
"""

from __future__ import annotations

import ast
import time
from collections.abc import Callable, Mapping, MutableMapping
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.expression.evaluator import ExpressionEvaluator
from bms_workflow.domains.workflow.services.expression.functions import runtime_kind
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError, ExpressionIssue
from bms_workflow.domains.workflow.services.expression.limits import (
    DEFAULT_LIMITS,
    EXPRESSION_EVALUATION_ERROR,
    EXPRESSION_TYPE_MISMATCH,
    ExpressionLimits,
)
from bms_workflow.domains.workflow.services.expression.schema import TYPE_ANY, VariableSchema
from bms_workflow.domains.workflow.services.expression.syntax import (
    analyze_condition,
    analyze_numeric,
    analyze_script,
    parse_expression_text,
    parse_script_text,
)

__all__ = ["SafeExpressionEngine"]


class SafeExpressionEngine(BaseFrameworkObject):
    """统一安全表达式引擎（静态校验 + 受控解释执行）。"""

    def __init__(
        self,
        *,
        limits: ExpressionLimits = DEFAULT_LIMITS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """初始化引擎。

        Args:
            limits: 上限配置（默认推荐口径）。
            clock: 单调时钟（测试可注入替身）。
        """
        self._limits = limits
        self._clock = clock

    @property
    def limits(self) -> ExpressionLimits:
        """当前上限配置。

        Returns:
            ExpressionLimits: 上限配置。
        """
        return self._limits

    def validate_condition(
        self, expression: str, schema: VariableSchema
    ) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """静态校验条件表达式（结果须为 boolean）。

        Args:
            expression: 表达式文本。
            schema: 变量 schema。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        return analyze_condition(expression, schema, limits=self._limits)

    def validate_numeric(self, expression: str, schema: VariableSchema) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """静态校验数值表达式（结果须为 number）。

        Args:
            expression: 表达式文本。
            schema: 变量 schema。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        return analyze_numeric(expression, schema, limits=self._limits)

    def validate_script(self, script: str, schema: VariableSchema) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """静态校验脚本任务正文（受控赋值 / 表达式语句）。

        Args:
            script: 脚本正文。
            schema: 变量 schema。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        return analyze_script(script, schema, limits=self._limits)

    def evaluate(self, expression: str, context: object, *, expected_type: str | None = None) -> object:
        """受控求值表达式。

        Args:
            expression: 表达式文本。
            context: 运行期上下文（映射）。
            expected_type: 期望结果类型（None 不约束；`any` 不约束）。

        Returns:
            object: 求值结果。

        Raises:
            ExpressionError: 语法 / 安全 / 类型 / 求值失败。
        """
        parsed = parse_expression_text(expression, limits=self._limits)
        if parsed.issues:
            self._raise_first(parsed.issues)
        values = _context_values(context)
        evaluator = ExpressionEvaluator(values=values, limits=self._limits, clock=self._clock)
        result = evaluator.evaluate(cast("ast.Expression", parsed.tree))  # type: ignore[union-attr]
        if expected_type is not None and expected_type != TYPE_ANY and expected_type != runtime_kind(result):
            raise ExpressionError(
                EXPRESSION_TYPE_MISMATCH,
                f"表达式求值失败：结果类型不匹配（期望 {expected_type}）",
            )
        return result

    def execute_script(self, script: str, context: object, external_context: object = None) -> bool:
        """受控执行脚本（局部求值成功后再原子写回上下文）。

        Args:
            script: 脚本正文。
            context: 任务上下文（可写映射）。
            external_context: 外部数据对象上下文（只读参考，可选）。

        Returns:
            bool: 固定返回 True（与 Spiff 脚本环境约定一致）。

        Raises:
            ExpressionError: 语法 / 安全 / 变量 / 类型 / 求值失败。
        """
        if not isinstance(context, (ConcurrentStableDict, MutableMapping)):
            raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：脚本上下文不可写")
        parsed = parse_script_text(script, limits=self._limits)
        if parsed.issues:
            self._raise_first(parsed.issues)
        values = _context_values(external_context)
        for key, value in cast("Mapping[str, object]", context).items():
            values.set(str(key), value)
        evaluator = ExpressionEvaluator(values=values, limits=self._limits, clock=self._clock)
        updates = evaluator.execute(cast("ast.Module", parsed.tree))  # type: ignore[union-attr]
        if isinstance(context, ConcurrentStableDict):
            stable_context = cast("ConcurrentStableDict[str, object]", context)
            for key, value in updates.items():
                stable_context.set(key, value)
        else:
            target = cast("MutableMapping[str, object]", context)
            for key, value in updates.items():
                target[key] = value
        return True

    @staticmethod
    def _raise_first(issues: ConcurrentStableFrozenList[ExpressionIssue]) -> None:
        """把首个静态问题转换为运行期异常抛出。

        Args:
            issues: 问题列表。

        Raises:
            ExpressionError: 携带首个问题码与位置。
        """
        first = issues.to_list()[0]
        raise ExpressionError(
            first.code,
            first.message,
            line=first.line,
            column=first.column,
            offset=first.offset,
            length=first.length,
            variable=first.variable,
        )


def _context_values(context: object) -> ConcurrentStableDict[str, object]:
    """把任意映射上下文规整为引擎内部可变映射副本。

    Args:
        context: 运行期上下文（映射或 None）。

    Returns:
        ConcurrentStableDict[str, object]: 上下文副本。

    Raises:
        ExpressionError: 上下文不是映射（`EXPRESSION_EVALUATION_ERROR`）。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if context is None:
        return values
    if not isinstance(context, Mapping):
        raise ExpressionError(EXPRESSION_EVALUATION_ERROR, "表达式求值失败：上下文类型非法")
    for key, value in cast("Mapping[str, object]", context).items():
        values.set(str(key), value)
    return values
