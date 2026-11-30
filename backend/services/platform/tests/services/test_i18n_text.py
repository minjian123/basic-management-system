"""多语言文案助手（Kiwi 3081）：空白剔除、必填语言校验、默认文案派生与出参回填。

平台内「主表默认文案 + `*_i18n` 附表」的资源共用同一套口径：入参只收多语言映射，主表默认文案由
服务端派生；出参给完整映射、必填语言缺失时以主表文案回填（不改写存储）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import MenuI18nRequiredError
from bms_core.dict.base import current_dict_locale
from bms_core.i18n.base import DEFAULT_LOCALE, current_default_locale
from bms_platform.services.i18n_text import (
    clean_i18n,
    default_locale,
    derive_default_name,
    i18n_out,
    request_locale,
    require_i18n_name,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3081)


def _names(**pairs: str) -> ConcurrentStableDict[str, str]:
    """构造多语言映射。

    Args:
        **pairs: 语言标识 → 文案（下划线不能在语言标识里，故用位置参数列表更直观；此处语言用短名）。

    Returns:
        ConcurrentStableDict[str, str]: 映射。
    """
    names: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in pairs.items():
        names.set(key.replace("_", "-"), value)
    return names


class TestLocaleGetters(PlatformUnitCase):
    """默认语言与请求语言。"""

    def test_default_locale_uses_registry_marker(self) -> None:
        """无请求上下文时取出厂默认语言；设置有默认标记时取标记值。"""
        assert default_locale() == DEFAULT_LOCALE

        token = current_default_locale.set("en-US")
        try:
            assert default_locale() == "en-US"
        finally:
            current_default_locale.reset(token)

    def test_request_locale_falls_back_to_default(self) -> None:
        """无请求语言时回退默认语言；有请求语言时用请求语言。"""
        assert request_locale() == DEFAULT_LOCALE

        token = current_dict_locale.set("en-US")
        try:
            assert request_locale() == "en-US"
        finally:
            current_dict_locale.reset(token)


class TestNameRules(PlatformUnitCase):
    """文案归一、必填校验与默认文案派生。"""

    def test_clean_drops_blank_values(self) -> None:
        """空白值剔除；有值语言全部保留（停用语言存量值不改）。"""
        cleaned = clean_i18n(_names(zh_CN="  名称  ", en_US="", ja_JP="   "))

        assert dict(cleaned) == {"zh-CN": "名称"}

    def test_require_rejects_missing_required_locale(self) -> None:
        """必填语言缺文案即拒（40208）。"""
        with pytest.raises(MenuI18nRequiredError):
            require_i18n_name(_names(zh_CN="名称"), locale="en-US")

        require_i18n_name(_names(zh_CN="名称", en_US="name"), locale="en-US")

    def test_derive_prefers_default_then_required_then_first(self) -> None:
        """默认语言 → 必填语言 → 首个有值语言 三级派生。"""
        assert derive_default_name(_names(zh_CN="名称", en_US="name"), required_locale="en-US") == "名称"
        assert derive_default_name(_names(en_US="name", ja_JP="名前"), required_locale="en-US") == "name"
        assert derive_default_name(_names(ja_JP="名前"), required_locale="en-US") == "名前"

    def test_derive_rejects_empty_mapping(self) -> None:
        """全部语言皆无文案即拒（不落空默认文案）。"""
        with pytest.raises(MenuI18nRequiredError):
            derive_default_name(ConcurrentStableDict(), required_locale="zh-CN")

    def test_derive_skips_blank_values_in_loop(self) -> None:
        """兜底循环跳过空值项；只有空值时仍拒绝（不拿空白当文案）。"""
        with pytest.raises(MenuI18nRequiredError):
            derive_default_name(_names(ja_JP=""), required_locale="en-US")


class TestI18nOut(PlatformUnitCase):
    """出参映射口径。"""

    def test_backfills_required_locale_from_main_name(self) -> None:
        """必填语言缺失时以主表默认文案回填，其余语言原样带出。"""
        out = i18n_out(_names(en_US="name"), name="名称", locale="zh-CN")

        assert dict(out) == {"en-US": "name", "zh-CN": "名称"}

    def test_keeps_existing_required_locale(self) -> None:
        """已有多语言文案时不被主表文案覆盖。"""
        out = i18n_out(_names(zh_CN="正式名称"), name="名称", locale="zh-CN")

        assert out.get("zh-CN") == "正式名称"

    def test_none_mapping_only_has_required_locale(self) -> None:
        """没有任何多语言附表行时，出参只有必填语言一项。"""
        out = i18n_out(None, name="名称", locale="zh-CN")

        assert dict(out) == {"zh-CN": "名称"}
