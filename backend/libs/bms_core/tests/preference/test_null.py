"""偏好占位实现（Kiwi 2977）。

为什么钉住：未接入通用能力阶段时偏好存储走占位，占位行为即线上行为：
① 读恒回退调用方给的 `default`（不臆造偏好值）；
② 写与重置是空操作 / 恒 False（不落库、不连缓存）；
③ 占位不校验键——键规范由规则层统一拦截，占位不重复实现。
"""

from __future__ import annotations

import pytest

from bms_core.preference.null import NullPreferenceStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2977)


class TestNullPreferenceStore(UnitCase):
    """占位偏好存储。"""

    async def test_get_returns_default(self) -> None:
        """读取恒回退调用方给的默认值。"""
        store = NullPreferenceStore()

        assert await store.get("ui.theme", default="light") == "light"

    async def test_get_without_default_returns_none(self) -> None:
        """未给默认值时返回 None。"""
        assert await NullPreferenceStore().get("ui.theme") is None

    async def test_set_is_noop(self) -> None:
        """写入空操作，随后读取仍是默认值。"""
        store = NullPreferenceStore()

        assert await store.set("ui.theme", "dark") is None
        assert await store.get("ui.theme", default="light") == "light"

    async def test_reset_reports_false(self) -> None:
        """重置恒报告「无既有键」。"""
        assert await NullPreferenceStore().reset("ui.theme") is False

    def test_null_store_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullPreferenceStore().plugin_name == "null"
