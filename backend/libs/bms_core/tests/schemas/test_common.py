"""统一响应模型（Kiwi 2696）：`{code, message, data}` 三字段、成功构造与 ID 字符串化透传。

为什么钉住：`ApiResponse` 是全部接口的**外层信封**，前端统一拦截器按 `code` 分流、按 `data` 取数。
信封字段名或成功码一旦改动，所有接口的错误处理同时失效；而 `data` 里的雪花 ID 若绕过本基类序列化，
前端仍然会丢精度——所以这里既断言信封三字段，也断言 `data` 内部仍走统一 ID 口径。
"""

from __future__ import annotations

import pytest

from bms_core.schemas.base import BaseSchema
from bms_core.schemas.common import ApiResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2696)


class _User(BaseSchema):
    """`data` 载荷：一张带雪花 ID 的普通响应契约。"""

    id: int
    name: str


class TestEnvelope(UnitCase):
    """信封默认值与成功构造。"""

    async def test_defaults(self) -> None:
        """缺省即成功：`code=0`、`message="ok"`、`data=None`（失败态各服务显式写码）。"""
        response: ApiResponse[object] = ApiResponse()

        assert response.code == 0
        assert response.message == "ok"
        assert response.data is None

    async def test_ok_factory_fills_data(self) -> None:
        """`ok(data)` 一行构造成功响应（业务侧不重复写 0 / ok）。"""
        response = ApiResponse[int].ok(7)

        assert (response.code, response.message, response.data) == (0, "ok", 7)

    async def test_business_error_code_passes_through(self) -> None:
        """业务失败码原样承载（信封不重写码值，错误码段由各域负责）。"""
        response: ApiResponse[object] = ApiResponse(code=20101, message="验证码校验不通过")

        assert response.code == 20101
        assert response.data is None


class TestSerialization(UnitCase):
    """序列化：三字段固定输出，`data` 内部沿用统一 ID 字符串化口径。"""

    async def test_json_keeps_three_fields(self) -> None:
        """JSON 恒输出 `code` / `message` / `data` 三字段（前端拦截器按字段名取值）。"""
        assert ApiResponse[int].ok(1).model_dump_json() == '{"code":0,"message":"ok","data":1}'

    async def test_nested_id_is_stringified(self) -> None:
        """`data` 内的 `id` 走基类序列化器（信封不阻断下层的 ID 字符串化）。"""
        response = ApiResponse[_User].ok(_User(id=12, name="x"))

        assert response.model_dump_json() == '{"code":0,"message":"ok","data":{"id":"12","name":"x"}}'
