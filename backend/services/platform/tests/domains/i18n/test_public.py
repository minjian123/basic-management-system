"""国际化域公共出口（Kiwi 3224）：空出口与域内实现不导出。

语言清单与语言包的**读**由各服务经能力域（`BaseLocaleRegistry` / `BaseTranslator`）或公开契约获取，不依赖
本域出口——故出口保持空占位。空出口也要有护栏：一旦有人把实现类塞进来，跨域就会绕过装配面直连域内实现。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3224)

_PUBLIC = "bms_platform.domains.i18n.public"


def _public() -> ModuleType:
    return importlib.import_module(_PUBLIC)


class TestI18nPublic(PlatformUnitCase):
    """出口为空占位（只声明、不导出）。"""

    async def test_all_is_empty(self) -> None:
        """`__all__` 为空（读路径都走能力域，不需要跨域引用面）。"""
        module = _public()

        assert list(module.__all__) == []

    async def test_does_not_export_domain_implementations(self) -> None:
        """不导出域内实现类（跨域必须经能力域或装配面）。"""
        module = _public()
        for name in ("LocaleAdminService", "MessageAdminService", "LocaleRepository", "MessageRepository", "router"):
            assert not hasattr(module, name), f"公共出口不应导出 {name}"
