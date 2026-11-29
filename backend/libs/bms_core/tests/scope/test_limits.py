"""数据范围阈值读取（Kiwi 2718）：唯一口径 + 装配期定型。

为什么钉住：`in` 元素上限被**两处**消费——运行期护栏（`scope/rbac.py`）与配置期校验（角色授权写入口）。
两处各写一份读取就会漂移：一处改了配置、另一处还按旧阈值放行，表现为「配置页存得下、读时却整条永假」。
阈值键名与缺省值因此必须固定，且读取失败一律回落缺省（不因配置缺项把范围收成永假）。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import Settings
from bms_core.scope.limits import DEFAULT_MAX_IN_VALUES, OPTION_MAX_IN_VALUES, data_scope_max_in_values
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2718)


def _settings(options: object) -> Settings:
    """构造带 `[data_scope].options` 的配置。

    Args:
        options: 选项映射。

    Returns:
        Settings: 应用配置。
    """
    return Settings.model_validate({"data_scope": {"options": options}})


class TestThreshold(UnitCase):
    """阈值常量与读取口径。"""

    async def test_constants(self) -> None:
        """缺省 1000、键名 `max_in_values`（配置页与两处消费方共用这套名字）。"""
        assert DEFAULT_MAX_IN_VALUES == 1000
        assert OPTION_MAX_IN_VALUES == "max_in_values"

    async def test_reads_configured_value(self) -> None:
        """按配置读取（装配期定型，改配置需重启重建缓存仓）。"""
        assert data_scope_max_in_values(_settings({"max_in_values": 5})) == 5

    async def test_zero_means_unlimited(self) -> None:
        """`<= 0` 是显式「不限制」取值，必须原样读出（不能被回落成缺省）。"""
        assert data_scope_max_in_values(_settings({"max_in_values": 0})) == 0

    async def test_missing_option_falls_back(self) -> None:
        """缺项与非法类型回落缺省（配置坏掉不该把可见范围收没）。"""
        assert data_scope_max_in_values(Settings()) == DEFAULT_MAX_IN_VALUES
        assert data_scope_max_in_values(_settings({"max_in_values": True})) == DEFAULT_MAX_IN_VALUES
        assert data_scope_max_in_values(_settings({"max_in_values": "5"})) == DEFAULT_MAX_IN_VALUES
