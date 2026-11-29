"""语言清单条目与 Accept-Language 匹配（Kiwi 2903）。

为什么钉住：`match_locale` 是请求语言解析的纯函数内核，两处口径错了会让用户「界面语言跳回中文」——
① 匹配必须**大小写不敏感**但返回值取清单原始形态（`zh-cn` 不能把清单里的 `zh-CN` 改写成小写）；
② 必须支持**主语言前缀降级**（客户端发 `en-GB` 时要命中支持清单里的 `en-US`），但只在精确命中
全部落空后才降级——按客户端优先级逐个标签推进，任一标签命中即返回。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.i18n.locale import LOCALE_DISABLED, LOCALE_ENABLED, LocaleInfo, match_locale
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2903)

_SUPPORTED: ConcurrentStableList[str] = ConcurrentStableList(("zh-CN", "en-US", "ar-SA"))


class TestLocaleInfo(UnitCase):
    """语言清单条目：只读值对象与启用判定。"""

    def test_enabled_by_default(self) -> None:
        """缺省状态为启用（种子里清单全部启用）。"""
        info = LocaleInfo(code="zh-CN")

        assert info.status == LOCALE_ENABLED
        assert info.enabled is True
        assert (info.name, info.rtl, info.is_default, info.sort) == ("", False, False, 0)

    def test_disabled_status(self) -> None:
        """停用状态不参与语言解析。"""
        assert LocaleInfo(code="en-US", status=LOCALE_DISABLED).enabled is False


class TestMatchLocale(UnitCase):
    """Accept-Language 匹配：精确 → 主语言前缀 → 默认。"""

    def test_exact_match_keeps_list_form(self) -> None:
        """精确命中大小写不敏感，返回值取清单原始形态。"""
        assert match_locale("zh-cn", _SUPPORTED, "en-US") == "zh-CN"

    def test_multi_tag_uses_client_priority(self) -> None:
        """多标签按客户端优先级逐个推进，首个命中即返回。"""
        assert match_locale("fr-FR, en-US;q=0.9, zh-CN;q=0.8", _SUPPORTED, "zh-CN") == "en-US"

    def test_quality_value_stripped(self) -> None:
        """`;q=` 权重段被剥离（不参与标签比较）。"""
        assert match_locale("en-US;q=0.9", _SUPPORTED, "zh-CN") == "en-US"

    def test_primary_language_prefix_fallback(self) -> None:
        """精确全落空时按主语言前缀降级（`en-GB` → `en-US`）。"""
        assert match_locale("en-GB", _SUPPORTED, "zh-CN") == "en-US"

    def test_empty_tags_are_skipped(self) -> None:
        """空标签（连续逗号 / 纯空白）跳过，继续下一个标签。"""
        assert match_locale(" , , en-US", _SUPPORTED, "zh-CN") == "en-US"

    def test_missing_header_falls_back_to_default(self) -> None:
        """头部为空返回默认语言。"""
        assert match_locale(None, _SUPPORTED, "zh-CN") == "zh-CN"
        assert match_locale("", _SUPPORTED, "zh-CN") == "zh-CN"

    def test_unknown_language_falls_back_to_default(self) -> None:
        """不支持的语言返回默认语言（不回显客户端值）。"""
        assert match_locale("ja-JP", _SUPPORTED, "zh-CN") == "zh-CN"

    def test_empty_supported_list_falls_back_to_default(self) -> None:
        """空支持清单直接返回默认语言。"""
        assert match_locale("en-US", ConcurrentStableList(), "zh-CN") == "zh-CN"
