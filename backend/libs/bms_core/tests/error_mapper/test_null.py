"""错误码覆盖占位实现（Kiwi 2970）。

为什么钉住：未配置产品码覆盖时 `NullErrorMapper` 就是渲染单点实际使用的实现：
① 原样返回**同一异常对象**（不改码、不改状态、不清 data）——未接入产品的行为必须逐字节不变；
② 占位不读视图、不解析插件、无副作用。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import BizError
from bms_core.error_mapper.null import NullErrorMapper
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2970)


class TestNullErrorMapper(UnitCase):
    """占位覆盖器：原样返回。"""

    def test_map_returns_same_exception_object(self) -> None:
        """返回传入对象本身（身份不变，渲染结果与接入前一致）。"""
        original = BizError(80002, "租户已停用", http_status=400, data={"tenant": "1"})

        assert NullErrorMapper().map(original) is original

    def test_map_does_not_touch_code_message_or_data(self) -> None:
        """码 / 消息 / 状态 / 数据全部原样保留。"""
        original = BizError(30021, "偏好键非法", http_status=400, data={"key": "bad"})

        mapped = NullErrorMapper().map(original)

        assert mapped.code == 30021
        assert mapped.message == "偏好键非法"
        assert mapped.http_status == 400
        assert mapped.data == {"key": "bad"}

    def test_null_mapper_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullErrorMapper().plugin_name == "null"
