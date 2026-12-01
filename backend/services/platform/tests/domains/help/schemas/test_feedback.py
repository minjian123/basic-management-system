"""帮助反馈契约（Kiwi 3126）：请求类型与评论上限、结果两侧计数与是否改变。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.help.constants import MAX_FEEDBACK_COMMENT_LENGTH
from bms_platform.domains.help.schemas.feedback import HelpFeedbackRequest, HelpFeedbackResult
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3126)


class TestFeedbackRequest(PlatformUnitCase):
    """反馈请求。"""

    async def test_type_required(self) -> None:
        """反馈类型必填。"""
        with pytest.raises(ValidationError):
            HelpFeedbackRequest()

    async def test_comment_optional(self) -> None:
        """评论可空，传空串归一为空串（服务侧再判空）。"""
        payload = HelpFeedbackRequest(feedback="helpful")

        assert payload.comment is None
        assert HelpFeedbackRequest(feedback="helpful", comment="").comment == ""

    async def test_comment_length_limit_from_constant(self) -> None:
        """评论上限取自常量（与列宽一致）。"""
        assert (
            len(HelpFeedbackRequest(feedback="helpful", comment="字" * MAX_FEEDBACK_COMMENT_LENGTH).comment or "") > 0
        )
        with pytest.raises(ValidationError):
            HelpFeedbackRequest(feedback="helpful", comment="字" * (MAX_FEEDBACK_COMMENT_LENGTH + 1))

    async def test_feedback_type_bounds(self) -> None:
        """反馈类型长度受限（值域由服务侧判定）。"""
        with pytest.raises(ValidationError):
            HelpFeedbackRequest(feedback="")


class TestFeedbackResult(PlatformUnitCase):
    """反馈结果。"""

    async def test_required_and_optional_fields(self) -> None:
        """类型与两侧计数必填，评论可空，是否改变为布尔。"""
        result = HelpFeedbackResult(feedback="unhelpful", helpful_count=1, unhelpful_count=2, changed=True)

        assert result.comment is None
        assert result.changed is True

    async def test_negative_counter_rejected(self) -> None:
        """计数不接受负数。"""
        with pytest.raises(ValidationError):
            HelpFeedbackResult(feedback="helpful", helpful_count=-1, unhelpful_count=0, changed=False)
