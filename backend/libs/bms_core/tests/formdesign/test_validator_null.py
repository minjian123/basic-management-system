"""表单动态校验占位实现恒定通过（Kiwi 3013）。

为什么钉住：缺省 `null` 校验器的语义是「不配置就不校验」——一旦它开始报错，未配置表单定制的租户会在
每个新增 / 编辑接口上凭空失败；占位实现与真实实现混放还会让「占位落专属模块」的护栏失效。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.formdesign.validator import FORM_VALIDATOR_PLUGIN_KEY
from bms_core.formdesign.validator_null import NullFormValidator
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3013)


class TestNullFormValidator(UnitCase):
    """占位校验器：恒定通过、无副作用。"""

    async def test_validate_always_passes(self) -> None:
        """无视入参一律通过（表单码 / 值 / 语言 / 跳过键全部忽略）。"""
        result = await NullFormValidator().validate(
            "demo_form",
            ConcurrentStableDict({"a": 1}),
            locale="zh-CN",
            skip_required_keys=ConcurrentStableFrozenList(("a",)),
        )

        assert result.valid is True
        assert list(result.errors) == []

    def test_describe(self) -> None:
        """元信息描述点明占位语义（配置核对时一眼可辨）。"""
        assert "占位实现" in NullFormValidator().describe()

    def test_plugin_identity(self) -> None:
        """插件名为 null、能力键继承契约（装配按实现名解析）。"""
        validator = NullFormValidator()

        assert validator.plugin_name == "null"
        assert validator.key == FORM_VALIDATOR_PLUGIN_KEY
