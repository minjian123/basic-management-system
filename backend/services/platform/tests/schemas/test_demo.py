"""demo 请求响应契约（Kiwi 3086）：名称长度约束、响应字段与雪花标识序列化。

契约层口径：整型标识在内部是 `int`，**只有 JSON 输出转字符串**（超出前端安全整数范围）。
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from bms_platform.schemas.demo import DemoCreateRequest, DemoResponse, DemoUpdateRequest
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3086)


class TestDemoContracts(PlatformUnitCase):
    """demo 三个契约。"""

    def test_name_length_boundaries(self) -> None:
        """名称空串与超长都拒绝（1~64），边界值放行。"""
        assert DemoCreateRequest(name="a").name == "a"
        assert DemoUpdateRequest(name="x" * 64).name == "x" * 64

        with pytest.raises(ValidationError):
            DemoCreateRequest(name="")
        with pytest.raises(ValidationError):
            DemoUpdateRequest(name="x" * 65)

    def test_id_is_int_inside_and_string_in_json(self) -> None:
        """标识内部保持 `int`，导出（含 `model_dump`）统一转字符串（前端不丢精度）。"""
        response = DemoResponse(id=1234567890123456789, name="demo")

        assert response.id == 1234567890123456789
        assert response.model_dump()["id"] == "1234567890123456789"
        assert json.loads(response.model_dump_json())["id"] == "1234567890123456789"

    def test_string_id_accepted_on_validation(self) -> None:
        """按 lax 模式接受数字字符串（请求体兼容前端传字符串 ID）。"""
        assert DemoResponse.model_validate({"id": "42", "name": "demo"}).id == 42

    def test_response_rejects_missing_fields(self) -> None:
        """响应必填字段缺失即拒。"""
        with pytest.raises(ValidationError):
            DemoResponse.model_validate({"name": "demo"})
