"""共用测试入口的护栏：装配态还原（13_12 platform 批）。

为什么单独成文件：13_12 把「装配态还原」收敛到 `tests_support/app_state.py` 一处。本文件守
「用例内就地改配置段，退出上下文后回到进入前的快照」，避免各子目录各写一份清理、后跑的用例
吃到前一条的残留（P5 静态护栏不允许用例写 `dependency_overrides` 等装配结果，故用替身对象验
配置快照这一支）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from bms_core.core.concurrent import ConcurrentStableDict
from tests_support.app_state import restore_assembled_app, restore_settings
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3528)


class _FakeSection(BaseModel):
    """替身配置段（就地改字段的还原对象）。"""

    value: str = "assembled"
    count: int = 0


class _FakeSettings(BaseModel):
    """替身配置（只含一个可快照的段）。"""

    section: _FakeSection = _FakeSection()


class _FakeApp:
    """替身应用：只提供还原入口读取的两处结构。"""

    dependency_overrides: ConcurrentStableDict[object, object] = ConcurrentStableDict()

    def __init__(self, config: _FakeSettings) -> None:
        """保存配置段。

        Args:
            config: 替身配置对象。
        """
        self.state = SimpleNamespace(settings=config)


class TestRestoreAssembledApp(PlatformUnitCase):
    """共用还原入口：配置段在退出后回到进入前的快照。"""

    async def test_settings_restored(self) -> None:
        """用例内就地改配置段字段，退出上下文后还原。"""
        config = _FakeSettings()
        with restore_settings(config):
            config.section.value = "changed"
            config.section.count = 9
            assert config.section.value == "changed"
        assert config.section.value == "assembled"
        assert config.section.count == 0

    async def test_assembled_app_restores_settings(self) -> None:
        """`restore_assembled_app` 对替身应用同样还原配置段。"""
        config = _FakeSettings()
        app = _FakeApp(config)
        with restore_assembled_app(cast("FastAPI", app)):
            config.section.value = "changed"
        assert config.section.value == "assembled"
