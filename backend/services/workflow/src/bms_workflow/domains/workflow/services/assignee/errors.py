"""审批人解析失败原因常量与异常（工作流审批人解析域）。"""

from __future__ import annotations

from bms_core.core.roots import BaseFrameworkObject

__all__ = [
    "ASSIGNEE_REASON_INVALID_CONFIG",
    "ASSIGNEE_REASON_LIMIT_EXCEEDED",
    "ASSIGNEE_REASON_MISSING",
    "ASSIGNEE_REASON_SOURCE_UNAVAILABLE",
    "AssigneeResolutionError",
]

ASSIGNEE_REASON_MISSING = "assignee_missing"
"""解析语法合法但无有效审批人（对象不存在 / 停用 / 无成员 / 变量为空 / 全部无效）。"""

ASSIGNEE_REASON_INVALID_CONFIG = "assignee_invalid_config"
"""节点审批人配置非法（未知来源 / 缺少冒号 / 非法键 / 非法变量类型等）。"""

ASSIGNEE_REASON_LIMIT_EXCEEDED = "assignee_limit_exceeded"
"""候选审批人或最终结果超过单节点上限。"""

ASSIGNEE_REASON_SOURCE_UNAVAILABLE = "assignee_source_unavailable"
"""跨服务能力取用失败 / 调用异常 / 非 2xx / 统一响应 code != 0 / 响应契约非法。"""


class AssigneeResolutionError(Exception, BaseFrameworkObject):
    """审批人解析异常（携带原因分类，由服务层映射 60002 / 60009）。"""

    def __init__(self, reason: str, message: str = "") -> None:
        """初始化解析异常。

        Args:
            reason: 失败原因分类（`ASSIGNEE_REASON_*`）。
            message: 可读描述（缺省与原因同名）。
        """
        self.reason = reason
        self.message = message or reason
        super().__init__(self.message)
