"""工作流引擎能力域异常族：工作流段（`6xxxx`）统一异常基类与叶子异常。

口径（01_02 详细设计 §9、02_01 详细设计 §8）：
- 与 `BaseWorkflowEngine` 契约同域（`bms_core.workflow`），占位实现与真实实现抛同一套异常；
- 码位段为 `60001 / 60002 / 60003 / 60004 / 60005 / 60006 / 60007 / 60008 / 60009 / 60010`（02_01 增 60007
  引用保护、60010 定义状态 / 并发冲突；03_01 增 60005 重复提交；03_04 补 60008 会签未完成保留），**不修改**全局
  `bms_core.core.error_codes.ErrorCode` 枚举、中英文文案种子与 HTTP 状态映射（统一登记归 05_02）；
- 默认消息为空时 `str(exc)` 为 `error.<code>`，由前端按错误码映射文案；`data` 只承载实例 /
  任务标识与原因分类，不放流程变量等敏感内容。
"""

from __future__ import annotations

from bms_core.core.exceptions import BizError

__all__ = [
    "WORKFLOW_COUNTERSIGN_INCOMPLETE",
    "WORKFLOW_DEFINITION_INVALID",
    "WORKFLOW_DEFINITION_NOT_FOUND",
    "WORKFLOW_DEFINITION_REFERENCED",
    "WORKFLOW_DEFINITION_STATE_INVALID",
    "WORKFLOW_DUPLICATE_SUBMISSION",
    "WORKFLOW_ENGINE_ERROR",
    "WORKFLOW_INSTANCE_START_FAILED",
    "WORKFLOW_TASK_ACTION_INVALID",
    "WORKFLOW_TASK_NOT_FOUND",
    "WorkflowCountersignIncompleteError",
    "WorkflowDefinitionInvalidError",
    "WorkflowDefinitionNotFoundError",
    "WorkflowDefinitionReferencedError",
    "WorkflowDefinitionStateError",
    "WorkflowDuplicateSubmissionError",
    "WorkflowEngineError",
    "WorkflowError",
    "WorkflowInstanceStartError",
    "WorkflowTaskActionError",
    "WorkflowTaskNotFoundError",
]

WORKFLOW_DEFINITION_NOT_FOUND = 60001
"""流程定义不存在或未发布（01_02 设计 §9；05_02 登记全局枚举与文案）。"""

WORKFLOW_INSTANCE_START_FAILED = 60002
"""流程实例启动失败（重复运行中实例 / 缺当前用户 / 无审批人 / 引擎启动异常，业务侧回滚）。"""

WORKFLOW_TASK_NOT_FOUND = 60003
"""任务不存在（或不属于可操作实例）。"""

WORKFLOW_TASK_ACTION_INVALID = 60004
"""任务 / 实例状态不允许该动作、转办暂不支持、并发乐观锁冲突或非法变量。"""

WORKFLOW_DUPLICATE_SUBMISSION = 60005
"""重复提交被拦截（03_01 增启动幂等处理中 / 键冲突；03_04 扩展全部写接口信封前置去重与首次结果回放）。"""

WORKFLOW_DEFINITION_INVALID = 60006
"""BPMN XML 非法或 SpiffWorkflow 解析失败（部署 / 保存校验）。"""

WORKFLOW_DEFINITION_REFERENCED = 60007
"""已发布或下架流程定义被实例引用，不可删除（02_01 设计 §6.4）。"""

WORKFLOW_COUNTERSIGN_INCOMPLETE = 60008
"""会签节点未全部完成（03_04 补齐常量保留；正常部分同意按等待成功返回，暂不主动抛出）。"""

WORKFLOW_ENGINE_ERROR = 60009
"""引擎执行异常、线程池超时、运行态快照缺失 / 损坏 / 版本不兼容。"""

WORKFLOW_DEFINITION_STATE_INVALID = 60010
"""流程定义状态不允许该操作，或保存 / 发布 / 下架 / 删除发生并发冲突（02_01 设计 §8）。"""


class WorkflowError(BizError):
    """工作流段（`6xxxx`）异常基类：子类构造预置码位，缺省业务失败 HTTP 200。"""


class WorkflowDefinitionNotFoundError(WorkflowError):
    """流程定义不存在或未发布（`60001`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化流程定义不存在异常。

        Args:
            message: 提示信息（缺省按 `error.60001` 由前端映射）。
            data: 随附数据（流程标识等，不含敏感内容）。
        """
        super().__init__(WORKFLOW_DEFINITION_NOT_FOUND, message, http_status=200, data=data)


class WorkflowInstanceStartError(WorkflowError):
    """流程实例启动失败（`60002`）：重复运行中实例、缺失当前用户 / 审批人、引擎启动异常。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化实例启动失败异常。

        Args:
            message: 提示信息。
            data: 随附数据。
        """
        super().__init__(WORKFLOW_INSTANCE_START_FAILED, message, http_status=200, data=data)


class WorkflowTaskNotFoundError(WorkflowError):
    """任务不存在（`60003`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化任务不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（任务标识）。
        """
        super().__init__(WORKFLOW_TASK_NOT_FOUND, message, http_status=200, data=data)


class WorkflowTaskActionError(WorkflowError):
    """任务 / 实例状态不允许该动作（`60004`），含转办暂不支持与并发冲突。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化动作状态非法异常。

        Args:
            message: 提示信息。
            data: 随附数据。
        """
        super().__init__(WORKFLOW_TASK_ACTION_INVALID, message, http_status=200, data=data)


class WorkflowDuplicateSubmissionError(WorkflowError):
    """重复提交被拦截（`60005`）：幂等键处理中或同键冲突。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化重复提交异常。

        Args:
            message: 提示信息（缺省按 `error.60005` 由前端映射）。
            data: 随附数据（原因分类与标识，不含敏感内容）。
        """
        super().__init__(WORKFLOW_DUPLICATE_SUBMISSION, message, http_status=200, data=data)


class WorkflowDefinitionInvalidError(WorkflowError):
    """BPMN 定义非法或引擎解析失败（`60006`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化流程定义非法异常。

        Args:
            message: 提示信息。
            data: 随附数据。
        """
        super().__init__(WORKFLOW_DEFINITION_INVALID, message, http_status=200, data=data)


class WorkflowDefinitionReferencedError(WorkflowError):
    """流程定义被流程实例引用，不可删除（`60007`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化定义被引用异常。

        Args:
            message: 提示信息。
            data: 随附数据（定义标识、版本与引用实例标识，不含敏感内容）。
        """
        super().__init__(WORKFLOW_DEFINITION_REFERENCED, message, http_status=200, data=data)


class WorkflowCountersignIncompleteError(WorkflowError):
    """会签节点未全部完成（`60008`；保留异常类，正常部分同意不主动抛出）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化会签未完成异常。

        Args:
            message: 提示信息（缺省按 `error.60008` 由前端映射）。
            data: 随附数据（节点 / 任务标识与原因，不含敏感内容）。
        """
        super().__init__(WORKFLOW_COUNTERSIGN_INCOMPLETE, message, http_status=200, data=data)


class WorkflowEngineError(WorkflowError):
    """引擎执行 / 快照 / 超时异常（`60009`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化引擎执行异常。

        Args:
            message: 提示信息。
            data: 随附数据（`reason` 分类与实例 / 任务标识）。
        """
        super().__init__(WORKFLOW_ENGINE_ERROR, message, http_status=200, data=data)


class WorkflowDefinitionStateError(WorkflowError):
    """流程定义状态不允许该操作或并发冲突（`60010`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化定义状态 / 并发冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（`reason` 分类与定义标识，不含敏感内容）。
        """
        super().__init__(WORKFLOW_DEFINITION_STATE_INVALID, message, http_status=200, data=data)
