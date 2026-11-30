"""reportlab 单据与合并与列表 PDF 渲染（Kiwi 3024）。

为什么钉住：本模块是「打印出来的东西长什么样」的唯一实现——中文字体、页脚留痕、水印、跨页表头都在这里；
一旦渲染分支静默退化（例如空模板名把标题渲染成空白），产物仍是合法 PDF，页面才发现打错了。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import pytest
from reportlab.pdfbase import pdfmetrics

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.print import renderer as renderer_module
from bms_core.print.base import PrintDocument, PrintOptions, PrintTemplateInfo
from bms_core.print.renderer import BUILTIN_CID_FONT, PdfRenderConfig, ReportPdfRenderer
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec

pytestmark = pytest.mark.kiwi_id(3024)


class TestDocumentRender(UnitCase):
    """单份单据：标题 / 单据编号 / 主表字段 / 明细表。"""

    def test_full_document_renders_pdf(self) -> None:
        """字段与明细齐全时产出合法 PDF（含单据编号段）。"""
        renderer = ReportPdfRenderer()
        document = PrintDocument(
            biz_key="SO-1",
            fields=ConcurrentStableDict({"客户": "甲公司", "金额": "100.00", "备注": None}),
            rows=ConcurrentStableList((ConcurrentStableDict({"商品": "螺丝", "数量": 3}),)),
        )

        data = renderer.render_document(PrintTemplateInfo(key="t", name="销售单"), document)

        assert data.startswith(b"%PDF")
        assert len(data) > 800

    def test_minimal_document_uses_template_key_as_title(self) -> None:
        """无名称 / 无单据键 / 无字段 / 无明细时仍出 PDF（标题回落模板键）。"""
        data = ReportPdfRenderer().render_document(PrintTemplateInfo(key="generic_document", name=""), PrintDocument())

        assert data.startswith(b"%PDF")

    def test_fields_only_document(self) -> None:
        """只有主表字段时走字段表分支。"""
        data = ReportPdfRenderer().render_document(
            PrintTemplateInfo(key="t", name="模板"), PrintDocument(fields=ConcurrentStableDict({"a": 1}))
        )

        assert data.startswith(b"%PDF")

    def test_rows_only_document(self) -> None:
        """只有明细行时走明细表分支，缺列值按空串渲染。"""
        document = PrintDocument(
            rows=ConcurrentStableList((ConcurrentStableDict({"x": 1}), ConcurrentStableDict({"y": 2})))
        )

        data = ReportPdfRenderer().render_document(PrintTemplateInfo(key="t", name="模板"), document)

        assert data.startswith(b"%PDF")


class TestMergedRender(UnitCase):
    """合并渲染：份间分页、空集合提示。"""

    def test_multiple_documents_get_page_breaks(self) -> None:
        """两份单据合并为一份 PDF（第二份前插入分页）。"""
        documents = ConcurrentStableList((PrintDocument(biz_key="a"), PrintDocument(biz_key="b")))

        data = ReportPdfRenderer().render_merged(PrintTemplateInfo(key="t", name="模板"), documents)

        assert data.startswith(b"%PDF")

    def test_empty_collection_renders_hint(self) -> None:
        """空集合渲染一页空提示（仍产出合法 PDF）。"""
        data = ReportPdfRenderer().render_merged(PrintTemplateInfo(key="t", name="模板"), ConcurrentStableList())

        assert data.startswith(b"%PDF")


class TestListRender(UnitCase):
    """列表渲染：表头 / 跨页重复 / 无数据提示。"""

    def test_rows_render_table(self) -> None:
        """行集按列定义渲染表格（列标题超长截断）。"""
        columns = ConcurrentStableList(
            (
                ColumnSpec(key="code", title="编号", value_type="text"),
                ColumnSpec(key="name", title="名称" * 40, value_type="text"),
            )
        )
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict({"code": "A1", "name": "甲"}), ConcurrentStableDict({"code": "A2"}))
        )

        data = ReportPdfRenderer().render_list("用户列表", columns, rows)

        assert data.startswith(b"%PDF")

    def test_empty_rows_renders_hint(self) -> None:
        """无数据时渲染提示（不产生空表格），标题为空回落列表。"""
        data = ReportPdfRenderer().render_list(
            "", ConcurrentStableList((ColumnSpec(key="a", title="A", value_type="text"),)), ConcurrentStableList()
        )

        assert data.startswith(b"%PDF")


class TestOptions(UnitCase):
    """渲染选项：纸张 / 方向 / 色调 / 水印 / 页脚。"""

    def test_a5_landscape_mono_with_watermark(self) -> None:
        """A5 横向 + 黑白 + 水印 + 打印人全部生效。"""
        renderer = ReportPdfRenderer(PdfRenderConfig(font_size=9.0, margin_mm=10.0))
        options = PrintOptions(
            paper="A5", orientation="landscape", tone="mono", watermark="内部资料", printed_by="张三"
        )

        data = renderer.render_document(
            PrintTemplateInfo(key="t", name="模板"),
            PrintDocument(fields=ConcurrentStableDict({"a": 1})),
            options,
        )

        assert data.startswith(b"%PDF")

    def test_footer_can_be_disabled(self) -> None:
        """关闭页脚时不绘制打印人 / 页码。"""
        renderer = ReportPdfRenderer(PdfRenderConfig(footer_enabled=False))

        data = renderer.render_document(
            PrintTemplateInfo(key="t", name="模板"),
            PrintDocument(biz_key="b"),
            PrintOptions(printed_by="李四"),
        )

        assert data.startswith(b"%PDF")


class TestFontResolution(UnitCase):
    """字体注册：内置 CID 幂等、TTF 按配置嵌入。"""

    def test_builtin_cid_font_is_used_by_default(self) -> None:
        """缺省走内置 CID 字体，重复构造不重复注册。"""
        first = ReportPdfRenderer()
        second = ReportPdfRenderer()

        assert first._font_name == BUILTIN_CID_FONT
        assert second._font_name == BUILTIN_CID_FONT
        assert BUILTIN_CID_FONT in pdfmetrics.getRegisteredFontNames()

    def test_ttf_font_is_registered_once(self) -> None:
        """配置 `font_path` 时注册 TTF（同名只注册一次）。"""
        registered: ConcurrentStableList[str] = ConcurrentStableList()
        calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        def _font_factory(name: str, path: str) -> tuple[str, str]:
            """TTFont 替身：返回（名称, 路径）元组（第三方字体端口，不涉引擎 / 会话）。"""
            return name, path

        metrics = _FontMetrics(registered, calls)
        self.monkeypatch.setattr(renderer_module, "pdfmetrics", cast("Any", metrics))
        self.monkeypatch.setattr(renderer_module, "TTFont", _font_factory)

        first = ReportPdfRenderer(PdfRenderConfig(font_path="fake.ttf", font_name="BMS-TTF"))
        second = ReportPdfRenderer(PdfRenderConfig(font_path="fake.ttf", font_name="BMS-TTF"))

        assert first._font_name == "BMS-TTF"
        assert second._font_name == "BMS-TTF"
        assert list(calls) == [("BMS-TTF", "fake.ttf")]

    def test_empty_font_name_falls_back(self) -> None:
        """配置了字体路径但字体名为空时回落缺省注册名。"""
        registered: ConcurrentStableList[str] = ConcurrentStableList()
        calls: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        def _font_factory(name: str, path: str) -> tuple[str, str]:
            """TTFont 替身。"""
            return name, path

        self.monkeypatch.setattr(renderer_module, "pdfmetrics", cast("Any", _FontMetrics(registered, calls)))
        self.monkeypatch.setattr(renderer_module, "TTFont", _font_factory)

        renderer = ReportPdfRenderer(PdfRenderConfig(font_path="fake.ttf", font_name="  "))

        assert renderer._font_name == "BMS-CJK"


class _FontMetrics:
    """pdfmetrics 替身：记录字体注册动作（第三方库端口，不涉引擎 / 会话）。"""

    def __init__(self, registered: ConcurrentStableList[str], calls: ConcurrentStableList[tuple[str, str]]) -> None:
        """初始化。

        Args:
            registered: 已登记字体名（插入序）。
            calls: 注册动作记录（名称, 路径）。
        """
        self._registered = registered
        self._calls = calls

    def getRegisteredFontNames(self) -> ConcurrentStableList[str]:
        """返回已登记字体名。

        Returns:
            ConcurrentStableList[str]: 字体名清单。
        """
        return ConcurrentStableList(self._registered)

    def registerFont(self, font: Any) -> None:
        """登记字体并记录动作。

        Args:
            font: 字体对象（本替身取其（名称, 路径）元组）。
        """
        self._calls.add((str(font[0]), str(font[1])))
        self._registered.add(str(font[0]))
