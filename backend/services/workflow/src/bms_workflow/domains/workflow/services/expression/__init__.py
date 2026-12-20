"""统一安全表达式引擎服务包（02_03）。

对外导出引擎门面、变量 schema、问题 / 异常、上限配置与校验接口业务服务。
"""

from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine
from bms_workflow.domains.workflow.services.expression.evaluator import ExpressionEvaluator
from bms_workflow.domains.workflow.services.expression.functions import (
    FUNCTION_NAMES,
    FUNCTION_SPECS,
    FunctionSpec,
    call_function,
)
from bms_workflow.domains.workflow.services.expression.issues import ExpressionError, ExpressionIssue
from bms_workflow.domains.workflow.services.expression.limits import (
    DEFAULT_LIMITS,
    EXPRESSION_EVALUATION_ERROR,
    EXPRESSION_FORBIDDEN_SYNTAX,
    EXPRESSION_INVALID_ASSIGNMENT,
    EXPRESSION_SYNTAX_ERROR,
    EXPRESSION_TIMEOUT,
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
    BUILTIN_VARIABLES,
    FORM_NAMESPACE,
    RESERVED_NAMES,
    ExpressionType,
    VariableDeclarationResult,
    VariableHint,
    VariableSchema,
    VariableValueCheckResult,
    build_variable_schema,
    empty_variable_schema,
    parse_variables_attribute,
    validate_variable_values,
)
from bms_workflow.domains.workflow.services.expression.service import ExpressionService
from bms_workflow.domains.workflow.services.expression.syntax import (
    ParsedExpression,
    ParsedScript,
    analyze_condition,
    analyze_numeric,
    analyze_script,
    parse_expression_text,
    parse_script_text,
)
from bms_workflow.domains.workflow.services.expression.xml_schema import (
    ProcessSchemaResult,
    XmlSchemaResult,
    extract_process_schema,
    extract_schema_from_xml,
)

__all__ = [
    "BUILTIN_VARIABLES",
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
    "FORM_NAMESPACE",
    "FUNCTION_NAMES",
    "FUNCTION_SPECS",
    "RESERVED_NAMES",
    "ExpressionError",
    "ExpressionEvaluator",
    "ExpressionIssue",
    "ExpressionLimits",
    "ExpressionService",
    "ExpressionType",
    "FunctionSpec",
    "ParsedExpression",
    "ParsedScript",
    "ProcessSchemaResult",
    "SafeExpressionEngine",
    "VariableDeclarationResult",
    "VariableHint",
    "VariableSchema",
    "VariableValueCheckResult",
    "XmlSchemaResult",
    "analyze_condition",
    "analyze_numeric",
    "analyze_script",
    "build_variable_schema",
    "call_function",
    "empty_variable_schema",
    "extract_process_schema",
    "extract_schema_from_xml",
    "parse_expression_text",
    "parse_script_text",
    "parse_variables_attribute",
    "validate_variable_values",
]
