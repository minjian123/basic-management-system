"""个人偏好契约（Kiwi 3104）：部分更新字段与响应必填项。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.user.schemas.profile import (
    ProfilePreferenceRequest,
    ProfilePreferenceResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3104)


class TestProfilePreferenceContract(PlatformUnitCase):
    """个人中心偏好契约的部分更新语义。"""

    async def test_request_field_set_tracks_only_provided_keys(self) -> None:
        """`model_fields_set` 只含请求里出现的键——服务据此判定「不改」与「清空」。"""
        only_locale = ProfilePreferenceRequest(locale="zh-CN")

        assert only_locale.model_fields_set == {"locale"}
        assert only_locale.timezone is None
        cleared = ProfilePreferenceRequest(locale=None, timezone=None)
        assert cleared.model_fields_set == {"locale", "timezone"}

    async def test_request_length_limits(self) -> None:
        """语言与时区都有长度上限。"""
        with pytest.raises(ValidationError):
            ProfilePreferenceRequest(locale="x" * 17)
        with pytest.raises(ValidationError):
            ProfilePreferenceRequest(timezone="x" * 65)

    async def test_response_requires_effective_values(self) -> None:
        """生效语言 / 时区为必填；存值可空。"""
        response = ProfilePreferenceResponse(effective_locale="zh-CN", effective_timezone="Asia/Shanghai")

        assert response.locale is None
        assert response.timezone is None
        with pytest.raises(ValidationError):
            ProfilePreferenceResponse(effective_locale="zh-CN")  # pyright: ignore[reportCallIssue]
