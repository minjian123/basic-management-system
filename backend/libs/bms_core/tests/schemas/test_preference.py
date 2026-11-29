"""用户偏好契约（Kiwi 2709）：任意 JSON 值写入与 `{key, value}` 回读。

为什么钉住：偏好值刻意声明为「任意 JSON 结构」（列宽、筛选记忆、页面布局都是它），所以契约不能对它
加类型约束；但**键**必须是 `域.键` 形态的必填字符串——键错了偏好就写进无人读取的角落，
不报错、只表现为「设置没保存」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.preference import PreferenceResponse, PreferenceValueRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2709)


class TestPreference(UnitCase):
    """写入请求与回读响应。"""

    async def test_value_accepts_any_json_shape(self) -> None:
        """任意 JSON 结构均可承载（标量 / 对象 / 数组）。"""
        assert PreferenceValueRequest(value=1).value == 1
        assert PreferenceValueRequest(value="x").value == "x"
        assert PreferenceValueRequest(value=ConcurrentStableList[object]([1, 2])).value is not None

    async def test_value_defaults_to_none(self) -> None:
        """未给值时为空（清空偏好与「未设置」在契约层同形，由实现侧按段处理）。"""
        assert PreferenceValueRequest().value is None

    async def test_response_requires_key(self) -> None:
        """回读必须带键（无键的偏好值无法被消费方定位）。"""
        response = PreferenceResponse(key="list.user_form", value={"page": 2})

        assert response.key == "list.user_form"
        assert response.value == {"page": 2}
        with pytest.raises(ValidationError):
            PreferenceResponse.model_validate({"value": 1})
