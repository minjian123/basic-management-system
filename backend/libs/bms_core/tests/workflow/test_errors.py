"""工作流引擎异常族与错误码（Kiwi 3567）。

口径（01_02 详细设计 §9）：
- `WorkflowError` 及其叶子异常继承统一异常基类 `BizError`，段位 `6xxxx`；
- 码位固定 60001 / 60002 / 60003 / 60004 / 60005 / 60006 / 60008 / 60009，缺省消息为 `error.<code>`；
- 不修改全局 `ErrorCode` 枚举 / 文案种子 / HTTP 映射（归 05_02）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import BizError
from bms_core.testing.case import UnitCase
from bms_core.workflow.errors import (
    WORKFLOW_COUNTERSIGN_INCOMPLETE,
    WORKFLOW_DEFINITION_INVALID,
    WORKFLOW_DEFINITION_NOT_FOUND,
    WORKFLOW_DUPLICATE_SUBMISSION,
    WORKFLOW_ENGINE_ERROR,
    WORKFLOW_INSTANCE_START_FAILED,
    WORKFLOW_TASK_ACTION_INVALID,
    WORKFLOW_TASK_NOT_FOUND,
    WorkflowCountersignIncompleteError,
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowEngineError,
    WorkflowError,
    WorkflowInstanceStartError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)

pytestmark = pytest.mark.kiwi_id(3567)

_LEAVES = (
    (WorkflowDefinitionNotFoundError, 60001),
    (WorkflowInstanceStartError, 60002),
    (WorkflowTaskNotFoundError, 60003),
    (WorkflowTaskActionError, 60004),
    (WorkflowDuplicateSubmissionError, 60005),
    (WorkflowDefinitionInvalidError, 60006),
    (WorkflowCountersignIncompleteError, 60008),
    (WorkflowEngineError, 60009),
)


class TestCodesAndInheritance(UnitCase):
    """码位常量、继承链与全局枚举边界。"""

    async def test_code_constants(self) -> None:
        """本任务预置的工作流段码位固定且位于 6xxxx 工作流段。"""
        codes = (
            WORKFLOW_DEFINITION_NOT_FOUND,
            WORKFLOW_INSTANCE_START_FAILED,
            WORKFLOW_TASK_NOT_FOUND,
            WORKFLOW_TASK_ACTION_INVALID,
            WORKFLOW_DUPLICATE_SUBMISSION,
            WORKFLOW_DEFINITION_INVALID,
            WORKFLOW_COUNTERSIGN_INCOMPLETE,
            WORKFLOW_ENGINE_ERROR,
        )

        assert codes == (60001, 60002, 60003, 60004, 60005, 60006, 60008, 60009)
        assert all(code // 10_000 == 6 for code in codes)

    async def test_leaf_inherits_workflow_and_biz_error(self) -> None:
        """全部叶子异常继承工作流段位基与统一异常基类 `BizError`。"""
        assert issubclass(WorkflowError, BizError)
        for error_cls, _code in _LEAVES:
            assert issubclass(error_cls, WorkflowError)
            assert issubclass(error_cls, BizError)

    async def test_global_error_code_enum_registered(self) -> None:
        """05_02 起全局 `ErrorCode` 已登记工作流码位，与常量同值。"""
        declared = {int(member) for member in ErrorCode}

        assert WORKFLOW_ENGINE_ERROR in declared
        assert all(code in declared for _cls, code in _LEAVES)
        assert ErrorCode(60003) is ErrorCode.WORKFLOW_TASK_NOT_FOUND
        assert ErrorCode(60009) is ErrorCode.WORKFLOW_ENGINE_ERROR

    async def test_leaf_default_message_and_code(self) -> None:
        """无消息时 `str` 为 `error.<code>`，默认业务失败 HTTP 200、data 为空。"""
        for error_cls, code in _LEAVES:
            error = error_cls()

            assert error.code == code
            assert error.message is None
            assert str(error) == f"error.{code}"
            assert error.http_status == 200
            assert error.data is None

    async def test_leaf_custom_message_and_data(self) -> None:
        """自定义消息、随附数据与异常捕获按类型保留。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        payload.set("reason", "missing")
        error = WorkflowEngineError("引擎故障", data=payload)

        with pytest.raises(WorkflowEngineError) as caught:
            raise error
        assert caught.value is error
        assert str(caught.value) == "引擎故障"
        assert caught.value.data is payload
        assert isinstance(caught.value, BizError)
