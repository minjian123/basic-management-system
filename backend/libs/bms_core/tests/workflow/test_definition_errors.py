"""流程定义异常族与错误码（Kiwi 3568）。

口径（02_01 详细设计 §8）：
- 新增 `WORKFLOW_DEFINITION_REFERENCED=60007` 与 `WORKFLOW_DEFINITION_STATE_INVALID=60010`；
- `WorkflowDefinitionReferencedError` / `WorkflowDefinitionStateError` 继承 `WorkflowError` 与 `BizError`，
  默认消息为 `error.<code>`、HTTP 200、`data` 透传；
- 不修改全局 `ErrorCode` 枚举（全局登记 / 文案种子归 05_02）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import BizError
from bms_core.testing.case import UnitCase
from bms_core.workflow.errors import (
    WORKFLOW_DEFINITION_REFERENCED,
    WORKFLOW_DEFINITION_STATE_INVALID,
    WorkflowDefinitionReferencedError,
    WorkflowDefinitionStateError,
    WorkflowError,
)

pytestmark = pytest.mark.kiwi_id(3568)

_LEAVES = (
    (WorkflowDefinitionReferencedError, 60007),
    (WorkflowDefinitionStateError, 60010),
)


class TestDefinitionErrorCodes(UnitCase):
    """新增错误码常量、继承链与默认响应口径。"""

    async def test_constants_and_segment(self) -> None:
        """60007 / 60010 位于工作流 6xxxx 段且取值固定。"""
        assert (WORKFLOW_DEFINITION_REFERENCED, WORKFLOW_DEFINITION_STATE_INVALID) == (60007, 60010)
        assert WORKFLOW_DEFINITION_REFERENCED // 10_000 == 6
        assert WORKFLOW_DEFINITION_STATE_INVALID // 10_000 == 6

    async def test_leaf_inheritance(self) -> None:
        """叶子异常继承工作流段基类与统一异常基类。"""
        assert issubclass(WorkflowError, BizError)
        for error_cls, _code in _LEAVES:
            assert issubclass(error_cls, WorkflowError)
            assert issubclass(error_cls, BizError)

    async def test_global_enum_registered(self) -> None:
        """05_02 起全局 `ErrorCode` 枚举已登记 60007 / 60010，与常量同值。"""
        declared = {int(member) for member in ErrorCode}

        assert WORKFLOW_DEFINITION_REFERENCED == ErrorCode.WORKFLOW_DEFINITION_REFERENCED == 60007
        assert WORKFLOW_DEFINITION_STATE_INVALID == ErrorCode.WORKFLOW_DEFINITION_STATE_INVALID == 60010
        assert WORKFLOW_DEFINITION_REFERENCED in declared
        assert WORKFLOW_DEFINITION_STATE_INVALID in declared

    async def test_default_message_and_status(self) -> None:
        """无消息时 `str` 为 `error.<code>`、默认 HTTP 200、data 为空。"""
        for error_cls, code in _LEAVES:
            error = error_cls()

            assert error.code == code
            assert error.message is None
            assert str(error) == f"error.{code}"
            assert error.http_status == 200
            assert error.data is None

    async def test_custom_message_data_and_catch(self) -> None:
        """自定义消息与随附数据保留，可按类型捕获。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        payload.set("reason", "referenced")
        error = WorkflowDefinitionReferencedError("定义被引用", data=payload)

        with pytest.raises(WorkflowDefinitionReferencedError) as caught:
            raise error
        assert caught.value is error
        assert str(caught.value) == "定义被引用"
        assert caught.value.data is payload
        assert isinstance(caught.value, BizError)

        state_error = WorkflowDefinitionStateError(
            "状态冲突",
            data=ConcurrentStableDict({"reason": "concurrent_conflict"}),
        )
        assert state_error.code == 60010
        assert state_error.data == {"reason": "concurrent_conflict"}
