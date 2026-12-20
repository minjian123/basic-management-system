"""受控 AST 解释器（02_03）：不调用 eval / exec / getattr，直接解释白名单语法树。

- 运行期重新做变量存在性、纯数据类型与函数参数校验；
- 每次求值带步骤预算与单调时钟耗时上限，病理表达式在限额内失败；
- 脚本语句在局部映射求值，成功后由调用方原子写回任务上下文。
"""

from __future__ import annotations

import ast
import time
from collections.abc import Callable, Mapping
from typing import Any, cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.expression.functions import call_function, runtime_kind
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError
from bms_workflow.domains.workflow.services.expression.limits import (
    DEFAULT_LIMITS,
    EXPRESSION_EVALUATION_ERROR,
    EXPRESSION_TIMEOUT,
    EXPRESSION_TOO_COMPLEX,
    EXPRESSION_TYPE_MISMATCH,
    ExpressionLimits,
)

__all__ = ["ExpressionEvaluator"]


class ExpressionEvaluator(BaseFrameworkObject):
    """单次求值解释器实例（不跨调用共享；调用方每个操作新建）。"""

    def __init__(
        self,
        *,
        values: ConcurrentStableDict[str, object],
        limits: ExpressionLimits = DEFAULT_LIMITS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """初始化解释器。

        Args:
            values: 求值上下文（变量名 → 运行期值）。
            limits: 上限配置。
            clock: 单调时钟（测试可注入替身）。
        """
        self._values = values
        self._limits = limits
        self._clock = clock
        self._started = clock()
        self._steps = 0

    def evaluate(self, tree: ast.Expression) -> object:
        """求值表达式树。

        Args:
            tree: 表达式语法树。

        Returns:
            object: 求值结果（纯数据类型）。
        """
        return self._eval(tree.body)

    def execute(self, tree: ast.Module) -> ConcurrentStableDict[str, object]:
        """执行受控脚本语句并返回赋值结果（调用方负责原子写回）。

        Args:
            tree: 脚本语法树。

        Returns:
            ConcurrentStableDict[str, object]: 赋值目标 → 结果值。
        """
        updates: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for statement in tree.body:
            self._tick()
            if isinstance(statement, ast.Assign):
                target = cast("ast.Name", statement.targets[0])
                value = self._eval(statement.value)
                self._values.set(target.id, value)
                updates.set(target.id, value)
            else:
                self._eval(cast("ast.Expr", statement).value)
        return updates

    def _tick(self) -> None:
        """计步并检查耗时上限。

        Raises:
            ExpressionError: 步数或耗时超限（`EXPRESSION_TOO_COMPLEX` / `EXPRESSION_TIMEOUT`）。
        """
        self._steps += 1
        if self._steps > self._limits.max_evaluation_steps:
            raise ExpressionError(EXPRESSION_TOO_COMPLEX, "表达式求值失败：求值步数超过上限")
        if self._clock() - self._started > self._limits.evaluation_timeout_seconds:
            raise ExpressionError(EXPRESSION_TIMEOUT, "表达式求值失败：求值超时")

    @staticmethod
    def _type_error(message: str) -> ExpressionError:
        """构造类型不兼容异常。

        Args:
            message: 详情。

        Returns:
            ExpressionError: 异常对象。
        """
        return ExpressionError(EXPRESSION_TYPE_MISMATCH, f"表达式求值失败：{message}")

    @staticmethod
    def _evaluation_error(message: str) -> ExpressionError:
        """构造求值失败异常。

        Args:
            message: 详情。

        Returns:
            ExpressionError: 异常对象。
        """
        return ExpressionError(EXPRESSION_EVALUATION_ERROR, f"表达式求值失败：{message}")

    @staticmethod
    def _is_number(value: object) -> bool:
        """判断是否为运行期数值（排除布尔）。

        Args:
            value: 运行期值。

        Returns:
            bool: 数值返回 True。
        """
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def _eval(self, node: ast.AST) -> object:
        """解释单个 AST 节点。

        Args:
            node: AST 节点。

        Returns:
            object: 求值结果。

        Raises:
            ExpressionError: 求值失败。
        """
        self._tick()
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in self._values:
                raise self._evaluation_error(f"变量未定义：{node.id}")
            return self._values.get(node.id)
        if isinstance(node, ast.Attribute):
            return self._eval_attribute(node)
        if isinstance(node, ast.Subscript):
            return self._eval_subscript(node)
        if isinstance(node, ast.UnaryOp):
            return self._eval_unary(node)
        if isinstance(node, ast.BoolOp):
            return self._eval_boolop(node)
        if isinstance(node, ast.BinOp):
            return self._eval_binop(node)
        if isinstance(node, ast.Compare):
            return self._eval_compare(node)
        if isinstance(node, ast.Call):
            return self._eval_call(node)
        if isinstance(node, (ast.List, ast.Tuple)):
            items: ConcurrentStableList[object] = ConcurrentStableList()
            for element in node.elts:
                items.add(self._eval(element))
            return items.to_list()
        raise self._evaluation_error(f"不支持的语法节点：{type(node).__name__}")  # pragma: no cover - 安全白名单已拦截

    def _eval_attribute(self, node: ast.Attribute) -> object:
        """解释字段访问（仅对映射按键读取）。

        Args:
            node: 属性节点。

        Returns:
            object: 字段值。

        Raises:
            ExpressionError: 目标不是对象或字段不存在。
        """
        base = self._eval(node.value)
        if not isinstance(base, Mapping):
            raise self._type_error(f"字段访问目标不是对象：{node.attr}")
        mapping = cast("Mapping[str, object]", base)
        if node.attr not in mapping:
            raise self._evaluation_error(f"字段不存在：{node.attr}")
        return mapping[node.attr]

    def _eval_subscript(self, node: ast.Subscript) -> object:
        """解释字面量下标访问。

        Args:
            node: 下标节点。

        Returns:
            object: 元素或字段值。

        Raises:
            ExpressionError: 下标类型或范围非法。
        """
        base = self._eval(node.value)
        index = self._eval(node.slice)
        if isinstance(base, Mapping):
            if not isinstance(index, str):
                raise self._type_error("对象下标仅支持字符串字段名")
            mapping = cast("Mapping[str, object]", base)
            if index not in mapping:
                raise self._evaluation_error(f"字段不存在：{index}")
            return mapping[index]
        if isinstance(base, (list, tuple)):
            if isinstance(index, bool) or not isinstance(index, int):
                raise self._type_error("列表下标仅支持整数")
            sequence = cast("list[object] | tuple[object, ...]", base)
            try:
                return sequence[index]
            except IndexError as exc:
                raise self._evaluation_error("列表下标越界") from exc
        if isinstance(base, str):
            if isinstance(index, bool) or not isinstance(index, int):
                raise self._type_error("字符串下标仅支持整数")
            try:
                return base[index]
            except IndexError as exc:
                raise self._evaluation_error("字符串下标越界") from exc
        raise self._type_error("目标不支持下标访问")

    def _eval_unary(self, node: ast.UnaryOp) -> object:
        """解释一元运算。

        Args:
            node: 一元运算节点。

        Returns:
            object: 运算结果。

        Raises:
            ExpressionError: 操作数类型不兼容。
        """
        operand = self._eval(node.operand)
        if isinstance(node.op, ast.Not):
            if not isinstance(operand, bool):
                raise self._type_error("not 操作数类型不兼容")
            return not operand
        if not self._is_number(operand):
            raise self._type_error("一元算术操作数类型不兼容")
        number = cast("float | int", operand)
        return -number if isinstance(node.op, ast.USub) else +number

    def _eval_boolop(self, node: ast.BoolOp) -> object:
        """解释短路逻辑运算。

        Args:
            node: 逻辑运算节点。

        Returns:
            bool: 逻辑结果。

        Raises:
            ExpressionError: 操作数类型不兼容。
        """
        is_and = isinstance(node.op, ast.And)
        for value_node in node.values:
            value = self._eval(value_node)
            if not isinstance(value, bool):
                raise self._type_error("逻辑运算操作数类型不兼容")
            if is_and and not value:
                return False
            if not is_and and value:
                return True
        return is_and

    def _eval_binop(self, node: ast.BinOp) -> object:
        """解释算术运算。

        Args:
            node: 二元运算节点。

        Returns:
            object: 运算结果。

        Raises:
            ExpressionError: 操作数类型不兼容或除数为零。
        """
        left = self._eval(node.left)
        right = self._eval(node.right)
        op = node.op
        if isinstance(op, ast.Add):
            if self._is_number(left) and self._is_number(right):
                return cast("float | int", left) + cast("float | int", right)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
            if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
                combined: ConcurrentStableList[object] = ConcurrentStableList()
                for item in cast("list[object] | tuple[object, ...]", left):
                    combined.add(item)
                for item in cast("list[object] | tuple[object, ...]", right):
                    combined.add(item)
                return combined.to_list()
            raise self._type_error("加法操作数类型不兼容")
        if not self._is_number(left) or not self._is_number(right):
            raise self._type_error("算术运算操作数类型不兼容")
        left_number = cast("float | int", left)
        right_number = cast("float | int", right)
        if isinstance(op, ast.Sub):
            return left_number - right_number
        if isinstance(op, ast.Mult):
            return left_number * right_number
        if isinstance(op, ast.Div):
            if right_number == 0:
                raise self._evaluation_error("除数不能为零")
            return left_number / right_number
        if isinstance(op, ast.FloorDiv):
            if right_number == 0:
                raise self._evaluation_error("除数不能为零")
            return left_number // right_number
        if right_number == 0:
            raise self._evaluation_error("除数不能为零")
        return left_number % right_number

    def _eval_compare(self, node: ast.Compare) -> object:
        """解释链式比较运算。

        Args:
            node: 比较节点。

        Returns:
            bool: 比较结果。

        Raises:
            ExpressionError: 类型不兼容。
        """
        left = self._eval(node.left)
        for index, op in enumerate(node.ops):
            right = self._eval(node.comparators[index])
            if not self._compare(op, left, right):
                return False
            left = right
        return True

    def _compare(self, op: ast.cmpop, left: object, right: object) -> bool:
        """执行单段比较（运行期动态类型检查）。

        Args:
            op: 比较运算符。
            left: 左值。
            right: 右值。

        Returns:
            bool: 比较结果。

        Raises:
            ExpressionError: 类型不兼容。
        """
        if isinstance(op, (ast.Eq, ast.NotEq)):
            left_kind = runtime_kind(left)
            right_kind = runtime_kind(right)
            if left_kind != right_kind and "none" not in (left_kind, right_kind):
                raise self._type_error("比较运算类型不兼容")
            result = left == right
            return result if isinstance(op, ast.Eq) else not result
        if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            if self._is_number(left) and self._is_number(right):
                left_number = cast("float | int", left)
                right_number = cast("float | int", right)
                if isinstance(op, ast.Lt):
                    return left_number < right_number
                if isinstance(op, ast.LtE):
                    return left_number <= right_number
                if isinstance(op, ast.Gt):
                    return left_number > right_number
                return left_number >= right_number
            if isinstance(left, str) and isinstance(right, str):
                if isinstance(op, ast.Lt):
                    return left < right
                if isinstance(op, ast.LtE):
                    return left <= right
                if isinstance(op, ast.Gt):
                    return left > right
                return left >= right
            raise self._type_error("大小比较类型不兼容")
        if isinstance(op, (ast.Is, ast.IsNot)):
            result = left is right
            return result if isinstance(op, ast.Is) else not result
        if isinstance(op, (ast.In, ast.NotIn)):
            if isinstance(right, str) and not isinstance(left, str):
                raise self._type_error("字符串成员判断左侧须为字符串")
            if not isinstance(right, (str, list, tuple, Mapping)):
                raise self._type_error("成员判断右侧类型不兼容")
            container = cast("Any", right)
            try:
                result = left in container
            except TypeError as exc:
                raise self._type_error("成员判断类型不兼容") from exc
            return result if isinstance(op, ast.In) else not result
        raise self._evaluation_error(f"不支持的比较运算：{type(op).__name__}")  # pragma: no cover - 安全白名单已拦截

    def _eval_call(self, node: ast.Call) -> object:
        """解释白名单函数调用。

        Args:
            node: 调用节点。

        Returns:
            object: 函数返回值。

        Raises:
            ExpressionError: 参数类型或数量不符。
        """
        func = cast("ast.Name", node.func)
        args: ConcurrentStableList[object] = ConcurrentStableList()
        for arg in node.args:
            args.add(self._eval(arg))
        return call_function(func.id, args)
