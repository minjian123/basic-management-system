"""工作流表达式校验接口契约模型（02_03）。

请求 / 响应字段口径见详细设计 §8.2 / §8.3；数组字段使用 `CONTRACT_COLLECTION` 并发集合。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema

__all__ = [
    "EXPRESSION_KIND_CONDITION",
    "EXPRESSION_KIND_NUMERIC",
    "EXPRESSION_KIND_SCRIPT",
    "ExpressionContextRequest",
    "ExpressionContextResponse",
    "ExpressionFunctionView",
    "ExpressionIssueView",
    "ExpressionLimitsView",
    "ExpressionValidateRequest",
    "ExpressionValidateResponse",
    "ExpressionVariableView",
]

EXPRESSION_KIND_CONDITION = "condition"
"""校验类型：条件表达式（结果须为 boolean）。"""

EXPRESSION_KIND_NUMERIC = "numeric"
"""校验类型：数值表达式（结果须为 number，用于循环基数 / 最大次数等）。"""

EXPRESSION_KIND_SCRIPT = "script"
"""校验类型：脚本任务正文（受控赋值 / 表达式语句）。"""


class ExpressionValidateRequest(BaseSchema):
    """条件 / 数值表达式或脚本正文校验请求。"""

    expression: str = Field(max_length=8000, description="待校验表达式或脚本正文")
    kind: Literal["condition", "numeric", "script"] = Field(
        description="校验类型：condition（条件）/ numeric（数值）/ script（脚本）"
    )
    bpmn_xml: str | None = Field(
        default=None,
        description="当前草稿 BPMN XML（提供时优先于 definition_key，用于未保存草稿同源校验）",
    )
    definition_key: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]{0,63}$",
        max_length=64,
        description="流程标识（无 bpmn_xml 时读取已保存定义提取变量 schema）",
    )
    definition_version: int | None = Field(default=None, ge=1, description="流程版本号（仅 definition_key 来源生效）")


class ExpressionIssueView(BaseSchema):
    """表达式问题明细（含定位与可选变量 / 函数名）。"""

    code: str = Field(description="稳定问题码（EXPRESSION_*）")
    message: str = Field(description="中文可读错误文案")
    line: int | None = Field(default=None, description="1 起行号")
    column: int | None = Field(default=None, description="1 起字符列号")
    offset: int | None = Field(default=None, description="0 起字符偏移")
    length: int | None = Field(default=None, description="问题片段长度（字符）")
    variable: str | None = Field(default=None, description="相关变量 / 函数名（适用时）")


class ExpressionValidateResponse(BaseSchema):
    """表达式校验结果。"""

    valid: bool = Field(description="是否合规（无问题时为 true）")
    kind: str = Field(description="回显请求的校验类型")
    errors: Annotated[ConcurrentStableList[ExpressionIssueView], CONTRACT_COLLECTION] = Field(
        description="问题明细列表（最多 20 条，按位置稳定排序）"
    )


class ExpressionContextRequest(BaseSchema):
    """表达式上下文目录请求（变量提示 / 白名单函数 / 上限）。"""

    bpmn_xml: str | None = Field(default=None, description="当前草稿 BPMN XML（提供时优先于 definition_key）")
    definition_key: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]{0,63}$",
        max_length=64,
        description="流程标识（无 bpmn_xml 时读取已保存定义）",
    )
    definition_version: int | None = Field(default=None, ge=1, description="流程版本号（仅 definition_key 来源生效）")


class ExpressionVariableView(BaseSchema):
    """可用变量提示。"""

    name: str = Field(description='变量或字段路径（如 business_type / amount / order.dept / form["a-b"]）')
    type: str = Field(description="类型名（string / number / boolean / list / object / any）")
    source: str = Field(description="来源（context / declared / form）")
    readonly: bool = Field(description="是否只读")


class ExpressionFunctionView(BaseSchema):
    """白名单函数目录条目。"""

    name: str = Field(description="函数名")
    signature: str = Field(description="可读签名")
    return_type: str = Field(description="返回类型")
    description: str = Field(description="中文说明")


class ExpressionLimitsView(BaseSchema):
    """表达式引擎上限摘要（与后端常量同源）。"""

    max_expression_length: int = Field(description="条件 / 数值表达式长度上限")
    max_script_length: int = Field(description="脚本正文长度上限")
    max_script_statements: int = Field(description="脚本语句数上限")
    max_ast_nodes: int = Field(description="语法树节点数上限")
    max_nesting_depth: int = Field(description="嵌套深度上限")
    max_evaluation_steps: int = Field(description="单次求值步数上限")
    max_evaluation_timeout_seconds: float = Field(description="单次求值耗时上限（秒）")
    max_variables_json_length: int = Field(description="bms:variables 属性长度上限")


class ExpressionContextResponse(BaseSchema):
    """表达式上下文目录响应。"""

    variables: Annotated[ConcurrentStableList[ExpressionVariableView], CONTRACT_COLLECTION] = Field(
        description="可用变量提示（内置上下文 → 声明变量 → 表单字段）"
    )
    functions: Annotated[ConcurrentStableList[ExpressionFunctionView], CONTRACT_COLLECTION] = Field(
        description="白名单函数目录"
    )
    limits: ExpressionLimitsView = Field(description="表达式引擎上限")
