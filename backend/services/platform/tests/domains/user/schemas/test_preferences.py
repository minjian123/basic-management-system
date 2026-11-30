"""内部偏好契约（Kiwi 3103）：键序列与取值字典默认值。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.user.schemas.preferences import (
    InternalPreferenceResolveRequest,
    InternalPreferenceResolveResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3103)


class TestInternalPreferenceContract(PlatformUnitCase):
    """内部偏好读写契约。"""

    async def test_request_keys_default_empty(self) -> None:
        """未给键时为空序列（服务侧按空清单返回空字典）。"""
        request = InternalPreferenceResolveRequest(user_id="1")

        assert request.user_id == "1"
        assert not request.keys
        assert list(InternalPreferenceResolveRequest(user_id="1", keys=ConcurrentStableList(("a.b",))).keys) == ["a.b"]

    async def test_response_carries_values_and_timezone(self) -> None:
        """响应同时给偏好值与用户时区；缺失键不出现。"""
        response = InternalPreferenceResolveResponse()

        assert not response.values
        assert response.timezone is None

        filled = InternalPreferenceResolveResponse(
            values=ConcurrentStableDict[str, object]({"ui.theme": "dark", "list.size": 20})
        )
        assert dict(filled.values) == {"ui.theme": "dark", "list.size": 20}
        assert filled.timezone is None

    async def test_response_timezone_passthrough(self) -> None:
        """时区按字符串原样回带。"""
        response = InternalPreferenceResolveResponse(timezone="Asia/Shanghai")

        assert response.timezone == "Asia/Shanghai"
