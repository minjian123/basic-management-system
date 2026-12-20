"""脚本任务受控安全表达式校验端口与 02_02 最小实现（决策 6）。

- `ScriptExpressionChecker`：可注入端口，返回违规说明列表（空列表表示通过）；
- `ControlledScriptExpressionChecker`：02_02 最小受控校验：仅允许字面量、变量名、算术 / 比较 /
  逻辑运算与括号，以及单变量名赋值 / 纯表达式语句；拒绝 import、属性 / 下标穿越、调用、推导式、
  任意控制流语句与危险内建。只做 AST 判定，不执行脚本；02_03 以统一安全表达式引擎替换 / 扩展。
"""

from __future__ import annotations

import ast
from typing import Protocol

from bms_core.core.concurrent import ConcurrentStableFrozenSet, ConcurrentStableList
from bms_core.core.roots import BaseFrameworkObject

__all__ = [
    "ControlledScriptExpressionChecker",
    "ScriptExpressionChecker",
]

_ALLOWED_NODES: ConcurrentStableFrozenSet[type[ast.AST]] = ConcurrentStableFrozenSet(
    {
        ast.Module,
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
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.FloorDiv,
        ast.Mod,
        ast.USub,
        ast.UAdd,
        ast.And,
        ast.Or,
        ast.Not,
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
"""受控脚本表达式允许的 AST 节点（无调用 / 属性 / 下标 / 导入 / 控制流 / 推导式）。"""


class ScriptExpressionChecker(Protocol):
    """脚本表达式校验协议（02_03 以完整安全表达式引擎替换 / 扩展）。"""

    def validate(self, script: str) -> ConcurrentStableList[str]:
        """校验脚本任务正文是否为受控安全表达式。

        Args:
            script: 脚本任务 `<bpmn:script>` 文本。

        Returns:
            ConcurrentStableList[str]: 违规说明清单（空表示通过）。
        """
        ...


class ControlledScriptExpressionChecker(BaseFrameworkObject):
    """02_02 最小受控脚本表达式校验实现（纯 AST 判定，不执行脚本）。"""

    def validate(self, script: str) -> ConcurrentStableList[str]:
        """校验脚本正文语法子集与赋值形态。

        Args:
            script: 脚本任务正文。

        Returns:
            ConcurrentStableList[str]: 违规说明清单（空表示通过）。
        """
        violations: ConcurrentStableList[str] = ConcurrentStableList()
        try:
            tree = ast.parse(script, mode="exec")
        except SyntaxError as exc:
            violations.add(f"脚本语法非法：{exc.msg}")
            return violations
        for node in ast.walk(tree):
            if type(node) not in _ALLOWED_NODES:
                violations.add(f"脚本包含不允许的语法：{type(node).__name__}")
                return violations
        for statement in tree.body:
            if isinstance(statement, ast.Assign) and len(statement.targets) != 1:
                violations.add("脚本赋值仅允许单变量名目标")
                return violations
        return violations
