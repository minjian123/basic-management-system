"""系统参数读取端点契约（Kiwi 2697）：批量取参请求与「只含存在的键」的响应。

为什么钉住：这是内部服务读取系统参数的唯一入口，响应口径写的是「仅返回存在的键」——
调用方据此判断「参数未配置」（缺失即回落缺省），若实现把不存在的键也塞成空串返回，
调用方就再也分不清「没配」与「配成空」，回落逻辑会静默失效。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.config import ConfigResolveRequest, ConfigResolveResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2697)


class TestResolve(UnitCase):
    """请求 / 响应的集合形态与默认值。"""

    async def test_request_keys_default_empty(self) -> None:
        """未指定键时为空集合（不是 `None`，调用方不必判空）。"""
        request = ConfigResolveRequest()

        assert isinstance(request.keys, ConcurrentStableList)
        assert len(request.keys) == 0

    async def test_request_keeps_key_order(self) -> None:
        """键序列保持请求顺序（回读结果与请求顺序对齐，便于逐项比对）。"""
        request = ConfigResolveRequest(keys=["b", "a"])

        assert list(request.keys) == ["b", "a"]

    async def test_response_values_are_collection(self) -> None:
        """响应值映射落插入序映射类，JSON 输出对象。"""
        response = ConfigResolveResponse(values={"a": "1"})

        assert isinstance(response.values, ConcurrentStableDict)
        assert response.model_dump_json() == '{"values":{"a":"1"}}'

    async def test_response_defaults_empty(self) -> None:
        """一个键都不存在时返回空映射（调用方按缺失走缺省）。"""
        assert len(ConfigResolveResponse().values) == 0
