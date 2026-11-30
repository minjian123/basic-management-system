"""富文本域包出口与符号一致性（Kiwi 3030）。

为什么钉住：公告与帮助中心共用同一套清洗口径，包出口漏导出会让消费方各自按子模块路径取用，
白名单与上限常量就从「一处维护」退化成多份副本。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3030)

_EXPECTED_EXPORTS = (
    "MAX_NOTICE_CONTENT_BYTES",
    "MAX_NOTICE_TITLE_LENGTH",
    "html_text_length",
    "sanitize_html",
)


class TestRichtextPackage(UnitCase):
    """包级出口：导出符号与子模块可导入。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且每个符号都能取到。"""
        package = importlib.import_module("bms_core.richtext")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_sanitize_module_is_importable(self) -> None:
        """清洗实现按包路径可导入。"""
        module = importlib.import_module("bms_core.richtext.sanitize")

        assert module.__name__ == "bms_core.richtext.sanitize"

    def test_package_docstring_mentions_scope(self) -> None:
        """包说明点明公告 / 帮助中心共用（域身份可辨）。"""
        package = importlib.import_module("bms_core.richtext")

        assert package.__doc__ is not None
        assert "帮助中心" in package.__doc__
