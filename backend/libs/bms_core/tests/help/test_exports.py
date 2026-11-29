"""帮助域出口与契约符号（Kiwi 2913）。

为什么钉住：`bms_core.help` 是帮助域的**唯一公开面**（锚点校验 / 值域 / 内容端口 / 五级解析 /
索引 / 覆盖率台账引擎）。包根用「显式导入 + `__all__`」而非通配导入：
若 `__all__` 与真实属性漂移，下游 `from bms_core.help import …` 会在导入期 `ImportError`，
或更糟——导出一个已改名符号的旧别名，调用方拿到 `None` 后在请求期才炸。本用例把两处对齐钉死。
"""

from __future__ import annotations

import pytest

import bms_core.help as help_pkg
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2913)


class TestHelpExports(UnitCase):
    """包出口：`__all__` 与真实属性一致，关键符号可用。"""

    def test_all_entries_exist(self) -> None:
        """`__all__` 里每个名字都能在包上取到（无悬空声明）。"""
        missing = [name for name in help_pkg.__all__ if not hasattr(help_pkg, name)]

        assert not missing

    def test_all_has_no_duplicates(self) -> None:
        """`__all__` 无重复项（重复会掩盖漏导出）。"""
        assert len(help_pkg.__all__) == len(set(help_pkg.__all__))

    def test_anchor_symbols(self) -> None:
        """锚点常量与校验函数经包根可用。"""
        assert help_pkg.HELP_KEY_SEGMENT_COUNT == 5
        assert help_pkg.HELP_KEY_MAX_LENGTH == 255
        assert help_pkg.HELP_KEY_MAX_SEGMENT_LENGTH == 64
        assert help_pkg.PLATFORM_PRODUCT_KEY == "platform"
        assert list(help_pkg.HELP_KEY_SEGMENT_NAMES) == ["product", "module", "form", "field", "action"]
        assert help_pkg.HelpAnchorKind.FIELD == "field"
        assert callable(help_pkg.validate_help_key)
        assert callable(help_pkg.normalize_help_key)
        assert help_pkg.ANCHOR_TABLES[help_pkg.HelpAnchorKind.MENU] == "sys_menu"

    def test_content_and_context_symbols(self) -> None:
        """内容端口与解析链经包根可用。"""
        assert help_pkg.HELP_CONTENT_PLUGIN_KEY == "help_content"
        assert callable(help_pkg.build_help_candidates)
        assert callable(help_pkg.resolve_help_context)
        assert help_pkg.HelpLevel.GLOBAL == "global"
        assert help_pkg.HelpContentResult().matched is False

    def test_index_and_coverage_symbols(self) -> None:
        """索引与覆盖率台账引擎经包根可用。"""
        assert help_pkg.HELP_CACHE_DOMAIN == "help"
        assert callable(help_pkg.encode_help_anchor_index)
        assert callable(help_pkg.load_cached_help_anchor_index)
        assert help_pkg.HELP_COVERAGE_SCHEMA_VERSION == 1
        assert callable(help_pkg.build_help_coverage_ledger)
        for renderer in (help_pkg.render_json, help_pkg.render_text, help_pkg.render_markdown):
            assert callable(renderer)
