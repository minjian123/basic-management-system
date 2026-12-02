"""系统参数域公共出口（Kiwi 3216）：空出口与域内实现不导出。

本域当前无跨域使用方，出口保持**空占位**——形态与其它域一致（每域一个出口），便于未来按需显式增补。
空出口也要有护栏：一旦有人把实现类塞进来，跨域就会绕过装配面直接拿域内实现（D1 拦截的反面）。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3216)

_PUBLIC = "bms_platform.domains.platform_config.public"


def _public() -> ModuleType:
    return importlib.import_module(_PUBLIC)


class TestPlatformConfigPublic(PlatformUnitCase):
    """出口为空占位（只声明、不导出）。"""

    async def test_all_is_empty(self) -> None:
        """`__all__` 为空（当前无跨域引用面）。"""
        module = _public()

        assert list(module.__all__) == []

    async def test_does_not_export_domain_implementations(self) -> None:
        """不导出域内实现类（跨域必须经装配面，而不是模块级直连）。"""
        module = _public()
        for name in ("ConfigAdminService", "ConfigRepository", "ConfigItem", "router"):
            assert not hasattr(module, name), f"公共出口不应导出 {name}"
