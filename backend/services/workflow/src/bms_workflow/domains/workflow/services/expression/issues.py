"""表达式校验问题明细与运行期异常（02_03）。

- `ExpressionIssue`：静态校验 / 运行期错误的问题值对象（问题码、中文消息、位置与可选变量 / 函数名）；
- `ExpressionError`：运行期求值与脚本执行异常（继承 `ValueError`，兼容 SpiffWorkflow 与既有环境异常约定），
  携带问题码与位置信息，供引擎异常分类映射为明确原因。
"""

from __future__ import annotations

from dataclasses import dataclass

from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject

__all__ = ["ExpressionError", "ExpressionIssue"]


@dataclass(frozen=True)
class ExpressionIssue(BaseValueObject):
    """单条表达式问题明细（值对象）。"""

    code: str
    """稳定大写蛇形机器码（`EXPRESSION_*`）。"""

    message: str
    """中文可读错误文案（有界，不含变量值与表达式全文）。"""

    line: int | None = None
    """1 起行号（可定位时）。"""

    column: int | None = None
    """1 起字符列号（Unicode 字符口径）。"""

    offset: int | None = None
    """0 起字符偏移（可定位时）。"""

    length: int | None = None
    """问题片段长度（字符，可定位时）。"""

    variable: str | None = None
    """相关变量 / 函数名（适用时）。"""


class ExpressionError(ValueError, BaseFrameworkObject):
    """表达式运行期求值 / 脚本执行异常（继承 ValueError）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        line: int | None = None,
        column: int | None = None,
        offset: int | None = None,
        length: int | None = None,
        variable: str | None = None,
    ) -> None:
        """初始化表达式异常。

        Args:
            code: 问题码（`EXPRESSION_*`）。
            message: 中文可读消息。
            line: 1 起行号。
            column: 1 起字符列号。
            offset: 0 起字符偏移。
            length: 问题片段长度。
            variable: 相关变量 / 函数名。
        """
        super().__init__(message)
        self.code = code
        self.message = message
        self.line = line
        self.column = column
        self.offset = offset
        self.length = length
        self.variable = variable
