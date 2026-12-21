"""工作流错误码枚举、HTTP 映射与双语文案（05_02；Kiwi 3594）。

口径：
- 60001~60010 在全局 `ErrorCode` 中与 `bms_core.workflow.errors` 常量 / 异常类同名同值；
- HTTP 映射维持缺省 200（不占非 200 表），与异常类 `http_status=200` 双源一致；
- 中英双语文案与《详细设计》§5.1 逐字一致，并经 `MESSAGE_SEEDS` / `default_message` 可读。
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.exceptions import BizError
from bms_core.i18n.error_seed import ERROR_MESSAGES
from bms_core.i18n.seed import default_message
from bms_core.testing.case import UnitCase
from bms_core.workflow import errors as workflow_errors
from bms_core.workflow.errors import (
    WorkflowCountersignIncompleteError,
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowDefinitionReferencedError,
    WorkflowDefinitionStateError,
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)

pytestmark = pytest.mark.kiwi_id(3594)

_WORKFLOW_CODES: ConcurrentStableList[tuple[int, str, Callable[[], BizError], str, str]] = ConcurrentStableList(
    (
        (
            60001,
            "WORKFLOW_DEFINITION_NOT_FOUND",
            WorkflowDefinitionNotFoundError,
            "流程定义或流程实例不存在",
            "Workflow definition or instance not found",
        ),
        (
            60002,
            "WORKFLOW_INSTANCE_START_FAILED",
            WorkflowInstanceStartError,
            "流程实例启动失败",
            "Failed to start the workflow instance",
        ),
        (
            60003,
            "WORKFLOW_TASK_NOT_FOUND",
            WorkflowTaskNotFoundError,
            "审批任务不存在或无权操作",
            "Approval task not found or not permitted",
        ),
        (
            60004,
            "WORKFLOW_TASK_ACTION_INVALID",
            WorkflowTaskActionError,
            "当前状态不允许该操作或存在并发冲突",
            "The current state does not allow this action or a concurrent conflict occurred",
        ),
        (
            60005,
            "WORKFLOW_DUPLICATE_SUBMISSION",
            WorkflowDuplicateSubmissionError,
            "重复提交被拦截",
            "Duplicate submission intercepted",
        ),
        (
            60006,
            "WORKFLOW_DEFINITION_INVALID",
            WorkflowDefinitionInvalidError,
            "流程定义校验失败",
            "Workflow definition validation failed",
        ),
        (
            60007,
            "WORKFLOW_DEFINITION_REFERENCED",
            WorkflowDefinitionReferencedError,
            "流程定义已被实例引用，无法删除",
            "Workflow definition is referenced by instances and cannot be deleted",
        ),
        (
            60008,
            "WORKFLOW_COUNTERSIGN_INCOMPLETE",
            WorkflowCountersignIncompleteError,
            "会签尚未完成",
            "Countersign is not yet complete",
        ),
        (
            60009,
            "WORKFLOW_ENGINE_ERROR",
            WorkflowEngineError,
            "工作流引擎执行异常",
            "Workflow engine execution failed",
        ),
        (
            60010,
            "WORKFLOW_DEFINITION_STATE_INVALID",
            WorkflowDefinitionStateError,
            "流程定义状态冲突或不允许该操作",
            "Workflow definition state conflict or action not allowed",
        ),
    )
)


class TestWorkflowErrorEnum(UnitCase):
    """60001~60010 进入全局 ErrorCode 枚举并与异常常量同名同值。"""

    def test_enum_members_match_workflow_constants(self) -> None:
        """每个 WORKFLOW_* 成员码值与 workflow.errors 常量、异常类 code 一致。"""
        for code, name, exc_cls, _zh, _en in _WORKFLOW_CODES:
            member = getattr(ErrorCode, name)
            assert isinstance(member, ErrorCode)
            assert member.value == code
            assert int(member) == code
            assert getattr(workflow_errors, name) == code
            exc = exc_cls()
            assert type(exc).__module__ == "bms_core.workflow.errors"
            assert isinstance(exc, BizError)

    def test_workflow_segment_and_unique_values(self) -> None:
        """6xxxx 段位五位且成员不重复（无损并入既有枚举）。"""
        values = ConcurrentStableList(member.value for member in ErrorCode)
        assert len(values) == len(set(values))
        for code, _name, _exc, _zh, _en in _WORKFLOW_CODES:
            assert 60001 <= code <= 69999
            assert len(str(code)) == 5
            assert ErrorCode(code).value == code
            assert sum(1 for value in values if value == code) == 1


class TestWorkflowErrorHttpAndMessages(UnitCase):
    """HTTP 状态维持 200；双语文案与种子读写一致。"""

    def test_exception_defaults_and_http_status(self) -> None:
        """异常缺省 message=error.<code>、http_status=200 且与状态表缺省一致。"""
        for code, _name, exc_cls, _zh, _en in _WORKFLOW_CODES:
            exc = exc_cls()
            assert exc.code == code
            assert str(exc) == f"error.{code}"
            assert exc.http_status == 200
            assert ErrorCode(code) not in ERROR_CODE_HTTP_STATUS
            assert ERROR_CODE_HTTP_STATUS.get(ErrorCode(code), 200) == 200

    def test_bilingual_seed_messages_exact(self) -> None:
        """ERROR_MESSAGES 中 10 条中英文逐字一致、非空且互不相同。"""
        messages = {code: (zh, en) for code, zh, en in ERROR_MESSAGES}
        for code, _name, _exc, zh, en in _WORKFLOW_CODES:
            assert messages.get(code) == (zh, en)
            assert zh.strip() and en.strip()
            assert zh != en
            assert default_message(f"error.{code}", "zh-CN") == zh
            assert default_message(f"error.{code}", "en-US") == en
