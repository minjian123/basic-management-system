"""跨服务数据契约基类（Kiwi 2712）：`ServiceDto` 复用统一序列化 / ID 字符串化 / 多余字段拒绝。

为什么钉住：服务间同步读只能经契约 DTO 或本地只读投影（禁止直接依赖他服务 ORM），
所以这个基类就是「跨服务数据面的唯一入口」。它必须和平台内响应契约同口径——雪花 ID 下发字符串、
多余字段一律拒绝（对方多下发一个字段不该静默塞进本地模型，那是隐式的契约漂移）。
"""

from __future__ import annotations

import pytest

from bms_core.schemas.service import ServiceDto
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2712)


class _UserDto(ServiceDto):
    """用户服务公开契约的消费侧 DTO（字段集由消费方按目标服务契约声明）。"""

    id: int
    name: str


class TestServiceDto(UnitCase):
    """跨服务 DTO：ID 字符串化与严格字段集。"""

    async def test_id_is_stringified_in_json(self) -> None:
        """跨服务链路上的雪花 ID 同样按字符串下发（避免经网关透传给前端时丢精度）。"""
        dto = _UserDto(id=9007199254740993, name="张三")

        assert dto.id == 9007199254740993
        assert '"id":"9007199254740993"' in dto.model_dump_json()

    async def test_extra_fields_are_rejected(self) -> None:
        """对端多下发的字段即报错（契约漂移要显式暴露，不能静默丢弃）。"""
        with pytest.raises(Exception, match="Extra inputs are not permitted"):
            _UserDto.model_validate({"id": 1, "name": "张三", "secret": "x"})

    async def test_from_attributes_supports_projections(self) -> None:
        """本地只读投影可直接校验（DTO 基类打开 `from_attributes`）。"""

        class _Row:
            def __init__(self) -> None:
                self.id = 2
                self.name = "投影"

        assert _UserDto.model_validate(_Row()).name == "投影"
