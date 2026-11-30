"""富文本 HTML 白名单清洗与可见长度（Kiwi 3031）。

为什么钉住：后端清洗是权威口径（接口直写也必须净化后入库）——白名单一旦放松，脚本与外链协议就能
随公告正文进库并在页面上执行；可见长度决定「只有空标签的正文」是否被判为空内容。
"""

from __future__ import annotations

import pytest

from bms_core.richtext.sanitize import (
    ALLOWED_ATTRIBUTES,
    ALLOWED_TAGS,
    ALLOWED_URL_SCHEMES,
    MAX_NOTICE_CONTENT_BYTES,
    MAX_NOTICE_TITLE_LENGTH,
    STYLE_PROPERTIES,
    html_text_length,
    sanitize_html,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3031)


class TestConstants(UnitCase):
    """白名单与上限口径。"""

    def test_limits(self) -> None:
        """标题 256 字符、正文 60000 字节（为 MySQL TEXT 留余量）。"""
        assert MAX_NOTICE_TITLE_LENGTH == 256
        assert MAX_NOTICE_CONTENT_BYTES == 60000

    def test_tag_and_attribute_whitelists(self) -> None:
        """允许标签含常用排版，危险标签不在白名单；属性按标签收窄。"""
        for tag in ("p", "strong", "a", "img", "table", "code", "span"):
            assert tag in ALLOWED_TAGS
        for tag in ("script", "style", "iframe", "object", "form", "input", "video", "svg"):
            assert tag not in ALLOWED_TAGS
        assert ALLOWED_ATTRIBUTES.get("a") == frozenset({"href", "title", "target"})
        paragraph_attrs = ALLOWED_ATTRIBUTES.get("p")
        assert paragraph_attrs is not None
        assert "onclick" not in paragraph_attrs

    def test_url_schemes_and_styles(self) -> None:
        """URL 只放 http / https / mailto（相对路径另行放行）；样式属性收窄到五项。"""
        assert frozenset({"http", "https", "mailto"}) == ALLOWED_URL_SCHEMES
        assert frozenset({"text-align", "text-indent", "width", "height", "max-width"}) == STYLE_PROPERTIES


class TestSanitizeHtml(UnitCase):
    """清洗：危险内容剥离、白名单保留。"""

    def test_empty_input_returns_empty(self) -> None:
        """空串与纯空白返回空串（不产出空壳标签）。"""
        assert sanitize_html("") == ""
        assert sanitize_html("   ") == ""

    def test_safe_markup_is_kept(self) -> None:
        """常用排版标签与文本保留。"""
        cleaned = sanitize_html("<p>你好<strong>世界</strong></p>")

        assert cleaned == "<p>你好<strong>世界</strong></p>"

    def test_script_and_event_handlers_are_stripped(self) -> None:
        """脚本标签与事件属性剥离（标签保留、属性丢弃）。"""
        cleaned = sanitize_html('<p onclick="alert(1)">x</p><script>alert(1)</script>')

        assert "onclick" not in cleaned
        assert "script" not in cleaned
        assert "<p>x</p>" in cleaned

    def test_dangerous_url_schemes_are_stripped(self) -> None:
        """javascript / data 协议剥离，http 与相对路径保留。"""
        cleaned = sanitize_html(
            '<a href="javascript:alert(1)">a</a><img src="data:image/png;base64,AAA"><a href="https://a.test/x">b</a>'
        )

        assert "javascript:" not in cleaned
        assert "data:image" not in cleaned
        assert 'href="https://a.test/x"' in cleaned

    def test_external_link_gets_rel(self) -> None:
        """外链自动补 `rel="noopener noreferrer"`（防反向窗口劫持）。"""
        cleaned = sanitize_html('<a href="https://a.test">a</a>')

        assert 'rel="noopener noreferrer"' in cleaned

    def test_comments_are_removed(self) -> None:
        """注释剥离（不留可注入的 HTML 注释）。"""
        assert "<!--" not in sanitize_html("<p>a</p><!-- 注释 -->")

    def test_style_properties_are_filtered(self) -> None:
        """样式属性按白名单保留，`url()` 等危险值剥离。"""
        kept = sanitize_html('<p style="text-align:center">a</p>')
        stripped = sanitize_html('<p style="background:url(http://evil.test/x)">a</p>')

        assert "text-align:center" in kept.replace(" ", "")
        assert "url(" not in stripped

    def test_table_and_image_attributes_are_kept(self) -> None:
        """表格跨列与图片尺寸等白名单属性保留。"""
        cleaned = sanitize_html(
            '<table><tr><td colspan="2">a</td></tr></table><img src="/a.png" width="10" height="10">'
        )

        assert 'colspan="2"' in cleaned
        assert 'width="10"' in cleaned


class TestHtmlTextLength(UnitCase):
    """可见文本长度：保守去标签，用于空内容判定。"""

    def test_empty_returns_zero(self) -> None:
        """空值返回 0。"""
        assert html_text_length("") == 0

    def test_tags_are_stripped(self) -> None:
        """标签不计入长度，实体空格按一个字符计。"""
        assert html_text_length("<p>你好</p>") == 2
        assert html_text_length("<p>&nbsp;你好&nbsp;</p>") == 2

    def test_whitespace_only_is_zero(self) -> None:
        """只有空白与空标签时长度为 0（服务层据此判 70205 空内容）。"""
        assert html_text_length("<p>   </p>") == 0
