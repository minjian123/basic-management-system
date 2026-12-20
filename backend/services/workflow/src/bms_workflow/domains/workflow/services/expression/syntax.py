"""安全表达式 AST 解析、白名单校验与静态类型检查（02_03）。

- `parse_expression_text` / `parse_script_text`：长度 / 语法 / 节点数 / 嵌套深度 / 安全白名单检查，
  返回解析树或问题明细；只做检查与解析，不执行任何表达式；
- `analyze_condition` / `analyze_numeric` / `analyze_script`：在解析通过后按变量 schema 做变量路径、
  函数签名与静态类型检查，条件 / 数值位置约束结果类型，脚本约束赋值目标与类型兼容；
- 错误定位口径：行号 1 起、列号为 Unicode 字符列（由 Python AST 的 UTF-8 字节列换算）、偏移 0 起。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, cast

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.expression.functions import FUNCTION_NAMES, FUNCTION_SPECS
from bms_workflow.domains.workflow.services.expression.issues import ExpressionIssue
from bms_workflow.domains.workflow.services.expression.limits import (
    DEFAULT_LIMITS,
    EXPRESSION_FORBIDDEN_SYNTAX,
    EXPRESSION_INVALID_ASSIGNMENT,
    EXPRESSION_SYNTAX_ERROR,
    EXPRESSION_TOO_COMPLEX,
    EXPRESSION_TOO_DEEP,
    EXPRESSION_TOO_LONG,
    EXPRESSION_TYPE_MISMATCH,
    EXPRESSION_UNKNOWN_FUNCTION,
    EXPRESSION_UNKNOWN_VARIABLE,
    EXPRESSION_UNSAFE,
    ExpressionLimits,
)
from bms_workflow.domains.workflow.services.expression.schema import (
    ANY_TYPE,
    BOOLEAN_TYPE,
    LIST_TYPE,
    NUMBER_TYPE,
    OBJECT_TYPE,
    RESERVED_NAMES,
    STRING_TYPE,
    TYPE_ANY,
    TYPE_BOOLEAN,
    TYPE_LIST,
    TYPE_NUMBER,
    TYPE_OBJECT,
    TYPE_STRING,
    ExpressionType,
    VariableSchema,
)

__all__ = [
    "ParsedExpression",
    "ParsedScript",
    "analyze_condition",
    "analyze_numeric",
    "analyze_script",
    "parse_expression_text",
    "parse_script_text",
]

_ALLOWED_NODE_TYPES: ConcurrentStableFrozenSet[type[ast.AST]] = ConcurrentStableFrozenSet(
    {
        ast.Module,
        ast.Expression,
        ast.Assign,
        ast.Expr,
        ast.Name,
        ast.Load,
        ast.Store,
        ast.Constant,
        ast.BinOp,
        ast.UnaryOp,
        ast.BoolOp,
        ast.Compare,
        ast.Call,
        ast.Attribute,
        ast.Subscript,
        ast.List,
        ast.Tuple,
        ast.And,
        ast.Or,
        ast.Not,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.UAdd,
        ast.USub,
        ast.Eq,
        ast.NotEq,
        ast.Lt,
        ast.LtE,
        ast.Gt,
        ast.GtE,
        ast.Is,
        ast.IsNot,
        ast.In,
        ast.NotIn,
    }
)

_RESULT_TYPES: ConcurrentStableFrozenDict[str, ExpressionType] = ConcurrentStableFrozenDict(
    {
        TYPE_STRING: STRING_TYPE,
        TYPE_NUMBER: NUMBER_TYPE,
        TYPE_BOOLEAN: BOOLEAN_TYPE,
        TYPE_LIST: LIST_TYPE,
        TYPE_OBJECT: OBJECT_TYPE,
        TYPE_ANY: ANY_TYPE,
    }
)


@dataclass(frozen=True)
class ParsedExpression(BaseValueObject):
    """表达式解析结果（解析树或问题列表二选一）。"""

    tree: ast.Expression | None
    """解析后的表达式树（无问题时有值）。"""

    issues: ConcurrentStableFrozenList[ExpressionIssue]
    """问题明细（空表示通过）。"""


@dataclass(frozen=True)
class ParsedScript(BaseValueObject):
    """脚本解析结果（语法树或问题列表二选一）。"""

    tree: ast.Module | None
    """解析后的脚本语法树（无问题时有值）。"""

    issues: ConcurrentStableFrozenList[ExpressionIssue]
    """问题明细（空表示通过）。"""


def _frozen_issues(issues: ConcurrentStableList[ExpressionIssue]) -> ConcurrentStableFrozenList[ExpressionIssue]:
    """冻结问题列表（问题条数上限由收集器 / 类型检查器保证）。

    Args:
        issues: 问题收集列表。

    Returns:
        ConcurrentStableFrozenList[ExpressionIssue]: 冻结问题列表。
    """
    return ConcurrentStableFrozenList(issues)


def _line_start_offset(source: str, line: int) -> int:
    """计算指定行（1 起）首字符在全文中的 0 起偏移。

    Args:
        source: 原文。
        line: 行号（1 起）。

    Returns:
        int: 行首偏移。
    """
    lines = source.splitlines()
    return sum(len(item) for item in lines[: line - 1])


def _char_column(line_text: str, byte_offset: int) -> int:
    """把 Python AST 的 UTF-8 字节列偏移换算为 0 起字符列索引。

    Args:
        line_text: 行文本。
        byte_offset: UTF-8 字节偏移。

    Returns:
        int: 0 起字符列索引。
    """
    return len(line_text.encode("utf-8")[:byte_offset].decode("utf-8", errors="ignore"))


def _issue_at(
    code: str,
    message: str,
    source: str,
    node: ast.AST,
    *,
    variable: str | None = None,
) -> ExpressionIssue:
    """按 AST 节点位置构造问题明细。

    Args:
        code: 问题码。
        message: 中文消息。
        source: 原文。
        node: AST 节点。
        variable: 变量 / 函数名（可选）。

    Returns:
        ExpressionIssue: 问题明细。
    """
    line = getattr(node, "lineno", 1)
    byte_col = getattr(node, "col_offset", 0)
    lines = source.splitlines()
    line_text = lines[line - 1] if 0 < line <= len(lines) else ""
    start_index = _char_column(line_text, byte_col)
    end_byte = getattr(node, "end_col_offset", None)
    end_line = getattr(node, "end_lineno", None)
    if isinstance(end_byte, int) and end_line == line:
        length = max(1, _char_column(line_text, end_byte) - start_index)
    else:
        length = 1
    return ExpressionIssue(
        code=code,
        message=message,
        line=line,
        column=start_index + 1,
        offset=_line_start_offset(source, line) + start_index,
        length=length,
        variable=variable,
    )


def _syntax_issue(source: str, exc: SyntaxError) -> ExpressionIssue:
    """把语法异常转换为问题明细。

    Args:
        source: 原文。
        exc: 语法异常。

    Returns:
        ExpressionIssue: 问题明细。
    """
    line = exc.lineno or 1
    column = exc.offset or 1
    return ExpressionIssue(
        code=EXPRESSION_SYNTAX_ERROR,
        message=f"表达式语法非法：{exc.msg}",
        line=line,
        column=column,
        offset=_line_start_offset(source, line) + column - 1,
        length=1,
    )


def _max_depth(tree: ast.AST) -> int:
    """计算语法树最大嵌套深度（节点层级）。

    Args:
        tree: 语法树。

    Returns:
        int: 最大深度（根为 1）。
    """
    stack: ConcurrentStableList[tuple[ast.AST, int]] = ConcurrentStableList(((tree, 1),))
    maximum = 0
    while len(stack) > 0:
        node, depth = stack.pop()
        if depth > maximum:
            maximum = depth
        for child in ast.iter_child_nodes(node):
            stack.add((child, depth + 1))
    return maximum


def _check_safety(tree: ast.AST, source: str) -> ExpressionIssue | None:
    """执行安全白名单与结构检查（返回首个问题）。

    Args:
        tree: 语法树。
        source: 原文（用于定位）。

    Returns:
        ExpressionIssue | None: 问题明细；None 表示通过。
    """
    for node in ast.walk(tree):
        if type(node) not in _ALLOWED_NODE_TYPES:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                return _issue_at(EXPRESSION_UNSAFE, "表达式包含不允许的语法：禁止导入", source, node)
            return _issue_at(
                EXPRESSION_FORBIDDEN_SYNTAX,
                f"表达式包含不允许的语法：{type(node).__name__}",
                source,
                node,
            )
        if isinstance(node, ast.Name):
            if node.id.startswith("_"):
                return _issue_at(EXPRESSION_UNSAFE, f"表达式包含不允许的语法：禁止访问私有名称 {node.id}", source, node)
        elif isinstance(node, ast.Constant):
            if node.value is not None and not isinstance(node.value, (str, int, float, bool)):
                return _issue_at(EXPRESSION_FORBIDDEN_SYNTAX, "表达式包含不允许的字面量类型", source, node)
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                return _issue_at(
                    EXPRESSION_UNSAFE, f"表达式包含不允许的语法：禁止访问私有字段 {node.attr}", source, node
                )
        elif isinstance(node, ast.Subscript):
            slice_issue = _check_subscript_slice(node.slice, source, node)
            if slice_issue is not None:
                return slice_issue
        elif isinstance(node, ast.Call):
            call_issue = _check_call(node, source)
            if call_issue is not None:
                return call_issue
        elif isinstance(node, ast.Compare):
            compare_issue = _check_compare_syntax(node, source)
            if compare_issue is not None:
                return compare_issue
    return None


def _check_subscript_slice(slice_node: ast.AST, source: str, node: ast.Subscript) -> ExpressionIssue | None:
    """检查下标是否仅由字符串或整数字面量构成。

    Args:
        slice_node: 下标 AST。
        source: 原文。
        node: 下标表达式节点（定位用）。

    Returns:
        ExpressionIssue | None: 问题明细；None 表示合法。
    """
    if isinstance(slice_node, ast.Constant) and (
        isinstance(slice_node.value, str)
        or (isinstance(slice_node.value, int) and not isinstance(slice_node.value, bool))
    ):
        return None
    if (
        isinstance(slice_node, ast.UnaryOp)
        and isinstance(slice_node.op, ast.USub)
        and isinstance(slice_node.operand, ast.Constant)
        and isinstance(slice_node.operand.value, int)
        and not isinstance(slice_node.operand.value, bool)
    ):
        return None
    return _issue_at(EXPRESSION_FORBIDDEN_SYNTAX, "表达式包含不允许的语法：下标仅支持字符串或整数字面量", source, node)


def _check_call(node: ast.Call, source: str) -> ExpressionIssue | None:
    """检查函数调用是否仅使用直接白名单函数名与位置参数。

    Args:
        node: 调用节点。
        source: 原文。

    Returns:
        ExpressionIssue | None: 问题明细；None 表示合法。
    """
    if not isinstance(node.func, ast.Name):
        return _issue_at(EXPRESSION_UNSAFE, "表达式包含不允许的语法：仅允许直接调用白名单函数", source, node)
    if len(node.keywords) > 0:
        return _issue_at(EXPRESSION_FORBIDDEN_SYNTAX, "表达式包含不允许的语法：函数调用不支持关键字参数", source, node)
    for arg in node.args:
        if isinstance(arg, ast.Starred):
            return _issue_at(
                EXPRESSION_FORBIDDEN_SYNTAX, "表达式包含不允许的语法：函数调用不支持星号展开", source, node
            )
    if node.func.id not in FUNCTION_NAMES:
        return _issue_at(
            EXPRESSION_UNKNOWN_FUNCTION,
            f"表达式包含不允许的语法：未登记函数 {node.func.id}",
            source,
            node,
            variable=node.func.id,
        )
    return None


def _check_compare_syntax(node: ast.Compare, source: str) -> ExpressionIssue | None:
    """检查 `is` / `is not` 仅与 None 字面量比较。

    Args:
        node: 比较节点。
        source: 原文。

    Returns:
        ExpressionIssue | None: 问题明细；None 表示合法。
    """
    operands: ConcurrentStableList[ast.AST] = ConcurrentStableList((node.left,))
    for comparator in node.comparators:
        operands.add(comparator)
    for index, op in enumerate(node.ops):
        if isinstance(op, (ast.Is, ast.IsNot)):
            left = operands[index]
            right = operands[index + 1]
            if not (_is_none_literal(left) or _is_none_literal(right)):
                return _issue_at(
                    EXPRESSION_FORBIDDEN_SYNTAX,
                    "表达式包含不允许的语法：is / is not 仅支持与 None 比较",
                    source,
                    node,
                )
    return None


def _is_none_literal(node: ast.AST) -> bool:
    """判定节点是否为 `None` 字面量。

    Args:
        node: AST 节点。

    Returns:
        bool: 是 None 字面量返回 True。
    """
    return isinstance(node, ast.Constant) and node.value is None


def _parse_common(
    text: str,
    *,
    mode: str,
    max_length: int,
    limits: ExpressionLimits,
    max_statements: int | None = None,
) -> tuple[ast.AST | None, ConcurrentStableList[ExpressionIssue]]:
    """公共解析流程（长度 / 语法 / 节点数 / 深度 / 安全 / 脚本语句数）。

    Args:
        text: 文本。
        mode: `eval` 或 `exec`。
        max_length: 允许的最大字符数。
        limits: 上限配置。
        max_statements: 脚本语句数上限（表达式为 None）。

    Returns:
        tuple[ast.AST | None, ConcurrentStableList[ExpressionIssue]]: 解析树与问题列表。
    """
    issues: ConcurrentStableList[ExpressionIssue] = ConcurrentStableList()
    if len(text) > max_length:
        issues.add(
            ExpressionIssue(
                code=EXPRESSION_TOO_LONG,
                message=f"表达式长度超过 {max_length} 字符上限",
            )
        )
        return None, issues
    if not text.strip():
        issues.add(
            ExpressionIssue(
                code=EXPRESSION_SYNTAX_ERROR,
                message="表达式语法非法：表达式不能为空",
                line=1,
                column=1,
                offset=0,
                length=0,
            )
        )
        return None, issues
    try:
        tree = ast.parse(text, mode=mode)
    except SyntaxError as exc:
        issues.add(_syntax_issue(text, exc))
        return None, issues
    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > limits.max_ast_nodes:
        issues.add(
            ExpressionIssue(
                code=EXPRESSION_TOO_COMPLEX,
                message=f"表达式语法树节点数超过 {limits.max_ast_nodes} 上限",
            )
        )
        return None, issues
    if _max_depth(tree) > limits.max_nesting_depth:
        issues.add(
            ExpressionIssue(
                code=EXPRESSION_TOO_DEEP,
                message=f"表达式嵌套深度超过 {limits.max_nesting_depth} 上限",
            )
        )
        return None, issues
    if max_statements is not None:
        body = cast("ast.Module", tree).body
        if len(body) > max_statements:
            issues.add(
                ExpressionIssue(
                    code=EXPRESSION_TOO_COMPLEX,
                    message=f"脚本语句数超过 {max_statements} 上限",
                )
            )
            return None, issues
    safety = _check_safety(tree, text)
    if safety is not None:
        issues.add(safety)
        return None, issues
    return tree, issues


def parse_expression_text(text: str, *, limits: ExpressionLimits = DEFAULT_LIMITS) -> ParsedExpression:
    """解析并安全检查表达式文本（不执行）。

    Args:
        text: 表达式文本。
        limits: 上限配置。

    Returns:
        ParsedExpression: 解析结果。
    """
    tree, issues = _parse_common(text, mode="eval", max_length=limits.max_expression_length, limits=limits)
    return ParsedExpression(
        tree=cast("ast.Expression | None", tree),
        issues=_frozen_issues(issues),
    )


def parse_script_text(text: str, *, limits: ExpressionLimits = DEFAULT_LIMITS) -> ParsedScript:
    """解析并安全检查脚本正文（不执行）。

    Args:
        text: 脚本正文。
        limits: 上限配置。

    Returns:
        ParsedScript: 解析结果。
    """
    tree, issues = _parse_common(
        text,
        mode="exec",
        max_length=limits.max_script_length,
        limits=limits,
        max_statements=limits.max_script_statements,
    )
    if tree is None:
        return ParsedScript(tree=None, issues=_frozen_issues(issues))
    module = cast("ast.Module", tree)
    for statement in module.body:
        if isinstance(statement, ast.Assign):
            if len(statement.targets) != 1 or not isinstance(statement.targets[0], ast.Name):
                issues.add(
                    _issue_at(
                        EXPRESSION_INVALID_ASSIGNMENT,
                        "脚本仅允许单变量简单名赋值",
                        text,
                        statement.targets[0],
                    )
                )
                return ParsedScript(tree=None, issues=_frozen_issues(issues))
            target = statement.targets[0].id
            if target in RESERVED_NAMES:
                issues.add(
                    _issue_at(
                        EXPRESSION_INVALID_ASSIGNMENT,
                        f"脚本赋值目标不得为保留名：{target}",
                        text,
                        statement.targets[0],
                        variable=target,
                    )
                )
                return ParsedScript(tree=None, issues=_frozen_issues(issues))
    return ParsedScript(tree=module, issues=ConcurrentStableFrozenList())


class _TypeChecker(BaseFrameworkObject):
    """表达式 / 脚本静态类型检查器（单次分析实例，不跨调用共享）。"""

    def __init__(
        self,
        *,
        schema: VariableSchema,
        source: str,
        max_issues: int,
    ) -> None:
        self._schema = schema
        self._source = source
        self._max_issues = max_issues
        self._issues: ConcurrentStableList[ExpressionIssue] = ConcurrentStableList()

    @property
    def issues(self) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """当前问题清单（冻结）。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        return _frozen_issues(self._issues)

    def _add(self, code: str, message: str, node: ast.AST, *, variable: str | None = None) -> None:
        """追加一条问题（达到上限后不再追加）。

        Args:
            code: 问题码。
            message: 中文消息。
            node: 定位节点。
            variable: 变量 / 函数名（可选）。
        """
        if len(self._issues) < self._max_issues:
            self._issues.add(_issue_at(code, message, self._source, node, variable=variable))

    def check_condition(self, tree: ast.Expression) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """检查条件表达式（结果须为 boolean）。

        Args:
            tree: 表达式树。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        result_type = self._infer(tree.body)
        self._require_result(result_type, TYPE_BOOLEAN, "条件表达式", tree.body)
        return self.issues

    def check_numeric(self, tree: ast.Expression) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """检查数值表达式（结果须为 number）。

        Args:
            tree: 表达式树。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        result_type = self._infer(tree.body)
        self._require_result(result_type, TYPE_NUMBER, "数值表达式", tree.body)
        return self.issues

    def _require_result(self, result_type: ExpressionType, expected: str, label: str, node: ast.AST) -> None:
        """校验表达式结果类型。

        Args:
            result_type: 推断结果类型。
            expected: 期望类型名。
            label: 位置名称（中文）。
            node: 定位节点。
        """
        if result_type.kind not in (expected, TYPE_ANY):
            self._add(
                EXPRESSION_TYPE_MISMATCH,
                f"{label}结果类型必须为 {expected}，实际为 {result_type.kind}",
                node,
            )

    def check_script(self, tree: ast.Module) -> ConcurrentStableFrozenList[ExpressionIssue]:
        """检查脚本语句（赋值目标须已声明且类型兼容）。

        Args:
            tree: 脚本语法树。

        Returns:
            ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
        """
        for statement in tree.body:
            if isinstance(statement, ast.Assign):
                target = cast("ast.Name", statement.targets[0])
                name = target.id
                if not self._schema.declares(name):
                    self._add(
                        EXPRESSION_INVALID_ASSIGNMENT,
                        f"脚本赋值目标未在 bms:variables 中声明：{name}",
                        target,
                        variable=name,
                    )
                    self._infer(statement.value)
                    continue
                value_type = self._infer(statement.value)
                target_type = self._schema.declared[name]
                if not _assignable(value_type, target_type):
                    self._add(
                        EXPRESSION_TYPE_MISMATCH,
                        f"脚本赋值类型不兼容：{name} 期望 {target_type.kind}，实际为 {value_type.kind}",
                        statement.value,
                        variable=name,
                    )
            else:
                self._infer(cast("ast.Expr", statement).value)
        return self.issues

    def _infer(self, node: ast.AST) -> ExpressionType:
        """推断表达式节点类型并收集问题。

        Args:
            node: AST 节点。

        Returns:
            ExpressionType: 推断类型（出错时返回 `any` 以避免级联误报）。
        """
        if isinstance(node, ast.Constant):
            return self._infer_constant(node)
        if isinstance(node, ast.Name):
            resolved = self._schema.resolve(node.id)
            if resolved is None:
                self._add(
                    EXPRESSION_UNKNOWN_VARIABLE,
                    f"表达式引用了未声明的变量：{node.id}",
                    node,
                    variable=node.id,
                )
                return ANY_TYPE
            return resolved
        if isinstance(node, ast.Attribute):
            return self._infer_attribute(node)
        if isinstance(node, ast.Subscript):
            return self._infer_subscript(node)
        if isinstance(node, ast.UnaryOp):
            return self._infer_unary(node)
        if isinstance(node, ast.BoolOp):
            return self._infer_boolop(node)
        if isinstance(node, ast.BinOp):
            return self._infer_binop(node)
        if isinstance(node, ast.Compare):
            return self._infer_compare(node)
        if isinstance(node, ast.Call):
            return self._infer_call(node)
        if isinstance(node, (ast.List, ast.Tuple)):
            return self._infer_sequence(node)
        return ANY_TYPE  # pragma: no cover - 安全白名单已拦截其他表达式节点

    def _infer_constant(self, node: ast.Constant) -> ExpressionType:
        """推断字面量类型。

        Args:
            node: 常量节点。

        Returns:
            ExpressionType: 类型。
        """
        if isinstance(node.value, bool):
            return BOOLEAN_TYPE
        if isinstance(node.value, (int, float)):
            return NUMBER_TYPE
        if isinstance(node.value, str):
            return STRING_TYPE
        return ANY_TYPE

    def _infer_attribute(self, node: ast.Attribute) -> ExpressionType:
        """推断字段访问类型。

        Args:
            node: 属性节点。

        Returns:
            ExpressionType: 字段类型或 `any`。
        """
        base = self._infer(node.value)
        if base.kind == TYPE_ANY:
            return ANY_TYPE
        if base.kind != TYPE_OBJECT:
            self._add(EXPRESSION_TYPE_MISMATCH, f"类型 {base.kind} 不支持字段访问：{node.attr}", node)
            return ANY_TYPE
        if base.fields is None:
            return ANY_TYPE
        field_type = base.fields.get(node.attr)
        if field_type is None:
            self._add(EXPRESSION_UNKNOWN_VARIABLE, f"对象不存在字段：{node.attr}", node, variable=node.attr)
            return ANY_TYPE
        return field_type

    def _infer_subscript(self, node: ast.Subscript) -> ExpressionType:
        """推断下标访问类型（仅字符串 / 整数字面量下标）。

        Args:
            node: 下标节点。

        Returns:
            ExpressionType: 元素类型或 `any`。
        """
        base = self._infer(node.value)
        key_is_string, key_text = _literal_key(node.slice)
        if base.kind == TYPE_ANY:
            return ANY_TYPE
        if base.kind == TYPE_OBJECT:
            if not key_is_string:
                self._add(EXPRESSION_TYPE_MISMATCH, "对象下标仅支持字符串字段名", node)
                return ANY_TYPE
            if base.fields is None:
                return ANY_TYPE
            field_type = base.fields.get(key_text)
            if field_type is None:
                self._add(EXPRESSION_UNKNOWN_VARIABLE, f"对象不存在字段：{key_text}", node, variable=key_text)
                return ANY_TYPE
            return field_type
        if base.kind == TYPE_LIST:
            if key_is_string:
                self._add(EXPRESSION_TYPE_MISMATCH, "列表下标仅支持整数", node)
                return ANY_TYPE
            return base.item if base.item is not None else ANY_TYPE
        if base.kind == TYPE_STRING:
            if key_is_string:
                self._add(EXPRESSION_TYPE_MISMATCH, "字符串下标仅支持整数", node)
                return ANY_TYPE
            return STRING_TYPE
        self._add(EXPRESSION_TYPE_MISMATCH, f"类型 {base.kind} 不支持下标访问", node)
        return ANY_TYPE

    def _infer_unary(self, node: ast.UnaryOp) -> ExpressionType:
        """推断一元运算类型。

        Args:
            node: 一元运算节点。

        Returns:
            ExpressionType: 运算结果类型。
        """
        operand = self._infer(node.operand)
        if isinstance(node.op, ast.Not):
            self._require_operand(operand, TYPE_BOOLEAN, "not", node)
            return BOOLEAN_TYPE
        self._require_operand(operand, TYPE_NUMBER, "一元算术", node)
        return NUMBER_TYPE

    def _require_operand(
        self,
        actual: ExpressionType,
        allowed_kind: str,
        label: str,
        node: ast.AST,
    ) -> None:
        """校验操作数类型（`any` 放行）。

        Args:
            actual: 实际类型。
            allowed_kind: 允许类型名。
            label: 运算符中文说明。
            node: 定位节点。
        """
        if actual.kind not in (TYPE_ANY, allowed_kind):
            self._add(
                EXPRESSION_TYPE_MISMATCH,
                f"{label} 操作数类型不兼容：{actual.kind}",
                node,
            )

    def _infer_boolop(self, node: ast.BoolOp) -> ExpressionType:
        """推断逻辑运算类型（操作数须为 boolean）。

        Args:
            node: 逻辑运算节点。

        Returns:
            ExpressionType: boolean。
        """
        label = "and" if isinstance(node.op, ast.And) else "or"
        for value in node.values:
            operand = self._infer(value)
            self._require_operand(operand, TYPE_BOOLEAN, label, value)
        return BOOLEAN_TYPE

    def _infer_binop(self, node: ast.BinOp) -> ExpressionType:
        """推断算术运算类型。

        Args:
            node: 二元运算节点。

        Returns:
            ExpressionType: 结果类型。
        """
        left = self._infer(node.left)
        right = self._infer(node.right)
        if isinstance(node.op, ast.Add):
            return self._infer_add(left, right, node)
        self._require_operand(left, TYPE_NUMBER, "算术运算", node)
        self._require_operand(right, TYPE_NUMBER, "算术运算", node)
        return NUMBER_TYPE

    def _infer_add(self, left: ExpressionType, right: ExpressionType, node: ast.BinOp) -> ExpressionType:
        """推断 `+` 运算类型（同型 number / string / list 或含 any 放行）。

        Args:
            left: 左类型。
            right: 右类型。
            node: 定位节点。

        Returns:
            ExpressionType: 结果类型。
        """
        arith_kinds = (TYPE_NUMBER, TYPE_STRING, TYPE_LIST)
        if left.kind == TYPE_ANY and right.kind == TYPE_ANY:
            return ANY_TYPE
        if left.kind == TYPE_ANY:
            if right.kind in arith_kinds:
                return right
        elif right.kind == TYPE_ANY:
            if left.kind in arith_kinds:
                return left
        elif left.kind == right.kind and left.kind in arith_kinds:
            return left
        self._add(EXPRESSION_TYPE_MISMATCH, f"加法操作数类型不兼容：{left.kind} 与 {right.kind}", node)
        return ANY_TYPE

    def _infer_compare(self, node: ast.Compare) -> ExpressionType:
        """推断比较运算类型（逐段检查链式比较）。

        Args:
            node: 比较节点。

        Returns:
            ExpressionType: boolean。
        """
        left = self._infer(node.left)
        for index, op in enumerate(node.ops):
            right = self._infer(node.comparators[index])
            self._check_compare_pair(op, left, right, node)
            left = right
        return BOOLEAN_TYPE

    def _check_compare_pair(self, op: ast.cmpop, left: ExpressionType, right: ExpressionType, node: ast.AST) -> None:
        """检查单段比较类型兼容性。

        Args:
            op: 比较运算符。
            left: 左类型。
            right: 右类型。
            node: 定位节点。
        """
        if isinstance(op, (ast.Eq, ast.NotEq)):
            if left.kind != TYPE_ANY and right.kind != TYPE_ANY and left.kind != right.kind:
                self._add(
                    EXPRESSION_TYPE_MISMATCH,
                    f"比较运算类型不兼容：{left.kind} 与 {right.kind}",
                    node,
                )
            return
        if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
            if left.kind == TYPE_ANY or right.kind == TYPE_ANY:
                return
            if left.kind == right.kind and left.kind in (TYPE_NUMBER, TYPE_STRING):
                return
            self._add(
                EXPRESSION_TYPE_MISMATCH,
                f"大小比较类型不兼容：{left.kind} 与 {right.kind}",
                node,
            )
            return
        if isinstance(op, (ast.In, ast.NotIn)):
            self._check_membership_types(left, right, node)
            return
        # is / is not 已由安全白名单限定为与 None 比较，无需再做类型约束

    def _check_membership_types(self, left: ExpressionType, right: ExpressionType, node: ast.AST) -> None:
        """检查 `in` / `not in` 类型兼容性。

        Args:
            left: 元素类型。
            right: 容器类型。
            node: 定位节点。
        """
        if right.kind == TYPE_ANY:
            return
        if right.kind == TYPE_STRING:
            if left.kind not in (TYPE_STRING, TYPE_ANY):
                self._add(EXPRESSION_TYPE_MISMATCH, "字符串成员判断左侧须为字符串", node)
            return
        if right.kind == TYPE_LIST:
            if left.kind == TYPE_ANY or right.item is None or right.item.kind == TYPE_ANY:
                return
            if left.kind != right.item.kind:
                self._add(
                    EXPRESSION_TYPE_MISMATCH,
                    f"列表成员判断类型不兼容：{left.kind} 与 {right.item.kind}",
                    node,
                )
            return
        if right.kind == TYPE_OBJECT:
            return
        self._add(EXPRESSION_TYPE_MISMATCH, f"类型 {right.kind} 不支持成员判断", node)

    def _infer_call(self, node: ast.Call) -> ExpressionType:
        """推断白名单函数调用类型（已由安全白名单确认函数名）。

        Args:
            node: 调用节点。

        Returns:
            ExpressionType: 返回类型。
        """
        func = cast("ast.Name", node.func)
        spec = FUNCTION_SPECS[func.id]
        args: ConcurrentStableList[ExpressionType] = ConcurrentStableList()
        for arg in node.args:
            args.add(self._infer(arg))
        count = len(args)
        if count < spec.min_args or (spec.variadic is None and count > len(spec.arg_types)):
            self._add(
                EXPRESSION_TYPE_MISMATCH,
                f"函数 {func.id} 参数数量不符",
                node,
                variable=func.id,
            )
            return _RESULT_TYPES[spec.return_type]
        for index, arg_type in enumerate(args):
            allowed = spec.arg_types[index] if index < len(spec.arg_types) else spec.variadic
            assert allowed is not None  # 数量校验已确保超出固定参数时必有变参
            if arg_type.kind != TYPE_ANY and arg_type.kind not in allowed and "any" not in allowed:
                self._add(
                    EXPRESSION_TYPE_MISMATCH,
                    f"函数 {func.id} 第 {index + 1} 个参数类型不兼容",
                    node,
                    variable=func.id,
                )
        return _RESULT_TYPES[spec.return_type]

    def _infer_sequence(self, node: ast.expr) -> ExpressionType:
        """推断列表 / 元组字面量类型。

        Args:
            node: 列表 / 元组节点。

        Returns:
            ExpressionType: 列表类型（同型元素保留元素类型，否则 `any`）。
        """
        elements = cast("Any", node).elts
        if len(elements) == 0:
            return LIST_TYPE
        first = self._infer(elements[0])
        item_type = first if first.kind != TYPE_ANY else None
        for element in elements[1:]:
            element_type = self._infer(element)
            if item_type is not None and element_type.kind != item_type.kind:
                item_type = None
        if item_type is None:
            return LIST_TYPE
        return ExpressionType(kind=TYPE_LIST, item=item_type)


def _literal_key(node: ast.AST) -> tuple[bool, str]:
    """提取字面量下标键（返回是否为字符串键与键文本）。

    Args:
        node: 下标 AST。

    Returns:
        tuple[bool, str]: （是否字符串键，键文本）。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True, node.value
    return False, ""


def _assignable(actual: ExpressionType, target: ExpressionType) -> bool:
    """判定赋值右侧类型是否兼容目标声明类型（`any` 渐进放行）。

    Args:
        actual: 右侧类型。
        target: 目标类型。

    Returns:
        bool: 兼容返回 True。
    """
    if actual.kind == TYPE_ANY or target.kind == TYPE_ANY:
        return True
    return actual.kind == target.kind


def analyze_condition(
    text: str,
    schema: VariableSchema,
    *,
    limits: ExpressionLimits = DEFAULT_LIMITS,
) -> ConcurrentStableFrozenList[ExpressionIssue]:
    """静态校验条件表达式（语法 / 安全 / 变量 / 类型，结果须为 boolean）。

    Args:
        text: 表达式文本。
        schema: 变量 schema。
        limits: 上限配置。

    Returns:
        ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
    """
    parsed = parse_expression_text(text, limits=limits)
    if parsed.issues:
        return parsed.issues
    checker = _TypeChecker(schema=schema, source=text, max_issues=limits.max_issues)
    return checker.check_condition(cast("ast.Expression", parsed.tree))


def analyze_numeric(
    text: str,
    schema: VariableSchema,
    *,
    limits: ExpressionLimits = DEFAULT_LIMITS,
) -> ConcurrentStableFrozenList[ExpressionIssue]:
    """静态校验数值表达式（结果须为 number）。

    Args:
        text: 表达式文本。
        schema: 变量 schema。
        limits: 上限配置。

    Returns:
        ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
    """
    parsed = parse_expression_text(text, limits=limits)
    if parsed.issues:
        return parsed.issues
    checker = _TypeChecker(schema=schema, source=text, max_issues=limits.max_issues)
    return checker.check_numeric(cast("ast.Expression", parsed.tree))


def analyze_script(
    text: str,
    schema: VariableSchema,
    *,
    limits: ExpressionLimits = DEFAULT_LIMITS,
) -> ConcurrentStableFrozenList[ExpressionIssue]:
    """静态校验脚本任务正文（受控赋值 / 表达式语句 + 变量声明与类型）。

    Args:
        text: 脚本正文。
        schema: 变量 schema。
        limits: 上限配置。

    Returns:
        ConcurrentStableFrozenList[ExpressionIssue]: 问题清单。
    """
    parsed = parse_script_text(text, limits=limits)
    if parsed.issues:
        return parsed.issues
    checker = _TypeChecker(schema=schema, source=text, max_issues=limits.max_issues)
    return checker.check_script(cast("ast.Module", parsed.tree))
