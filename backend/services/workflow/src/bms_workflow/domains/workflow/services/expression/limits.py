"""安全表达式引擎上限、错误码与运行配置（02_03 单一来源）。

所有常量集中在 `limits.py`，由表达式引擎、BPMN 校验器与校验接口共用，
保证保存 / 发布校验、接口提示与运行期求值使用同一套限制口径。
"""

from __future__ import annotations

from dataclasses import dataclass

from bms_core.core.objects import BaseValueObject

__all__ = [
    "DEFAULT_LIMITS",
    "EXPRESSION_EVALUATION_ERROR",
    "EXPRESSION_FORBIDDEN_SYNTAX",
    "EXPRESSION_INVALID_ASSIGNMENT",
    "EXPRESSION_SYNTAX_ERROR",
    "EXPRESSION_TIMEOUT",
    "EXPRESSION_TOO_COMPLEX",
    "EXPRESSION_TOO_DEEP",
    "EXPRESSION_TOO_LONG",
    "EXPRESSION_TYPE_MISMATCH",
    "EXPRESSION_UNKNOWN_FUNCTION",
    "EXPRESSION_UNKNOWN_VARIABLE",
    "EXPRESSION_UNSAFE",
    "MAX_AST_NODES",
    "MAX_DECLARED_VARIABLES",
    "MAX_EVALUATION_STEPS",
    "MAX_EVALUATION_TIMEOUT_SECONDS",
    "MAX_EXPRESSION_LENGTH",
    "MAX_ISSUES_PER_EXPRESSION",
    "MAX_NESTING_DEPTH",
    "MAX_SCRIPT_LENGTH",
    "MAX_SCRIPT_STATEMENTS",
    "MAX_VARIABLES_JSON_LENGTH",
    "ExpressionLimits",
]

EXPRESSION_TOO_LONG = "EXPRESSION_TOO_LONG"
"""表达式或脚本文本超过长度上限。"""

EXPRESSION_TOO_COMPLEX = "EXPRESSION_TOO_COMPLEX"
"""语法树节点数 / 脚本语句数 / 求值步数超过上限。"""

EXPRESSION_TOO_DEEP = "EXPRESSION_TOO_DEEP"
"""表达式嵌套深度超过上限。"""

EXPRESSION_SYNTAX_ERROR = "EXPRESSION_SYNTAX_ERROR"
"""表达式语法非法或为空。"""

EXPRESSION_UNSAFE = "EXPRESSION_UNSAFE"
"""命中禁止构造（导入、内省、危险调用、私有字段等）。"""

EXPRESSION_FORBIDDEN_SYNTAX = "EXPRESSION_FORBIDDEN_SYNTAX"
"""语法结构不在允许子集内（语句、推导式、lambda、f-string 等）。"""

EXPRESSION_UNKNOWN_VARIABLE = "EXPRESSION_UNKNOWN_VARIABLE"
"""引用未声明变量 / 未知字段 / 未知表单字段。"""

EXPRESSION_UNKNOWN_FUNCTION = "EXPRESSION_UNKNOWN_FUNCTION"
"""调用非白名单函数。"""

EXPRESSION_TYPE_MISMATCH = "EXPRESSION_TYPE_MISMATCH"
"""类型不兼容或结果类型不符合位置期望。"""

EXPRESSION_INVALID_ASSIGNMENT = "EXPRESSION_INVALID_ASSIGNMENT"
"""脚本任务赋值目标非法或未声明。"""

EXPRESSION_EVALUATION_ERROR = "EXPRESSION_EVALUATION_ERROR"
"""运行期求值失败（缺变量、越界、除零、值类型不符等）。"""

EXPRESSION_TIMEOUT = "EXPRESSION_TIMEOUT"
"""单次求值超过耗时上限。"""

MAX_EXPRESSION_LENGTH = 2000
"""条件 / 数值表达式文本长度上限（字符）。"""

MAX_SCRIPT_LENGTH = 8000
"""脚本任务正文长度上限（字符）。"""

MAX_SCRIPT_STATEMENTS = 50
"""脚本任务语句数上限。"""

MAX_AST_NODES = 200
"""解析后语法树节点总数上限。"""

MAX_NESTING_DEPTH = 16
"""表达式嵌套深度上限。"""

MAX_EVALUATION_STEPS = 1000
"""解释器单次求值步骤上限。"""

MAX_EVALUATION_TIMEOUT_SECONDS = 0.5
"""解释器单次求值耗时上限（秒）。"""

MAX_ISSUES_PER_EXPRESSION = 20
"""单表达式校验最多返回的问题条数。"""

MAX_VARIABLES_JSON_LENGTH = 4000
"""`bms:variables` 属性文本长度上限（字符）。"""

MAX_DECLARED_VARIABLES = 100
"""单个流程最多声明的变量数。"""


@dataclass(frozen=True)
class ExpressionLimits(BaseValueObject):
    """表达式引擎上限配置（默认取推荐口径；测试 / 后续配置可注入覆盖）。"""

    max_expression_length: int = MAX_EXPRESSION_LENGTH
    """条件 / 数值表达式长度上限。"""

    max_script_length: int = MAX_SCRIPT_LENGTH
    """脚本正文长度上限。"""

    max_script_statements: int = MAX_SCRIPT_STATEMENTS
    """脚本语句数上限。"""

    max_ast_nodes: int = MAX_AST_NODES
    """语法树节点总数上限。"""

    max_nesting_depth: int = MAX_NESTING_DEPTH
    """嵌套深度上限。"""

    max_evaluation_steps: int = MAX_EVALUATION_STEPS
    """单次求值步骤上限。"""

    evaluation_timeout_seconds: float = MAX_EVALUATION_TIMEOUT_SECONDS
    """单次求值耗时上限（秒）。"""

    max_issues: int = MAX_ISSUES_PER_EXPRESSION
    """单表达式最多返回问题条数。"""

    max_variables_json_length: int = MAX_VARIABLES_JSON_LENGTH
    """`bms:variables` 属性文本长度上限。"""

    max_declared_variables: int = MAX_DECLARED_VARIABLES
    """单个流程最多声明变量数。"""


DEFAULT_LIMITS = ExpressionLimits()
"""默认上限配置。"""
