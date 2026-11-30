"""内置打印模板注册表与模板来源（Kiwi 3025）。

为什么钉住：内置模板来源是「不接模板库也能打印」的缺省实现，模板键是业务与模板来源之间唯一对接标识——
键重复或空键若不拒，会在构建期静默覆盖，打印出来的就是别人的版式。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import PrintTemplateNotFoundError
from bms_core.print import templates as print_templates
from bms_core.print.base import PrintTemplateInfo
from bms_core.print.templates import (
    BUILTIN_PRINT_TEMPLATES,
    DEFAULT_DOCUMENT_TEMPLATE_KEY,
    DEFAULT_LIST_TEMPLATE_KEY,
    BuiltinPrintTemplateProvider,
    BuiltinTemplateRegistry,
    register_builtin_template,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3025)


class TestBuiltinTemplates(UnitCase):
    """内置两条模板：通用单据 / 通用列表。"""

    def test_default_keys(self) -> None:
        """两条缺省模板键固定（单据打印与列表导出各一条）。"""
        assert DEFAULT_DOCUMENT_TEMPLATE_KEY == "generic_document"
        assert DEFAULT_LIST_TEMPLATE_KEY == "generic_list"
        assert [info.key for info in BUILTIN_PRINT_TEMPLATES] == ["generic_document", "generic_list"]
        assert [info.name for info in BUILTIN_PRINT_TEMPLATES] == ["通用单据", "通用列表"]

    def test_builtin_templates_have_no_variables(self) -> None:
        """内置模板不臆造变量清单（字段由调用方随单据数据传入）。"""
        assert all(len(info.variables) == 0 for info in BUILTIN_PRINT_TEMPLATES)


class TestRegistry(UnitCase):
    """进程内注册表：重名拒、空键拒、输出稳定。"""

    def test_registry_starts_with_two_templates(self) -> None:
        """新实例自带两条内置模板，按模板键排序输出。"""
        registry = BuiltinTemplateRegistry()

        assert [info.key for info in registry.all()] == ["generic_document", "generic_list"]

    def test_empty_key_is_rejected(self) -> None:
        """空模板键拒收（构建期 fail-fast）。"""
        registry = BuiltinTemplateRegistry()

        with pytest.raises(ValueError) as exc:
            registry.add(PrintTemplateInfo(key="   ", name="空"))

        assert "为空" in str(exc.value)

    def test_duplicate_key_is_rejected(self) -> None:
        """重名模板拒收（不静默覆盖）。"""
        registry = BuiltinTemplateRegistry()

        with pytest.raises(ValueError) as exc:
            registry.add(PrintTemplateInfo(key=DEFAULT_DOCUMENT_TEMPLATE_KEY, name="重复"))

        assert "重复" in str(exc.value)

    def test_add_returns_info_and_updates_listing(self) -> None:
        """追加成功后回显定义并按序进入清单。"""
        registry = BuiltinTemplateRegistry()

        added = registry.add(PrintTemplateInfo(key="a_extra", name="追加"))

        assert added.key == "a_extra"
        assert [info.key for info in registry.all()] == ["a_extra", "generic_document", "generic_list"]

    def test_missing_key_raises_not_found(self) -> None:
        """未命中模板键抛打印模板未找到（50201 / 404）。"""
        registry = BuiltinTemplateRegistry()

        with pytest.raises(PrintTemplateNotFoundError) as exc:
            registry.get("ghost")

        assert exc.value.code == 50201
        assert exc.value.http_status == 404


class TestGlobalRegistration(UnitCase):
    """全局登记入口：产品仓 / 后续阶段追加模板。"""

    def test_register_new_template(self) -> None:
        """登记成功后可被内置来源取到；用例结束撤掉本次登记。"""
        try:
            info = register_builtin_template(PrintTemplateInfo(key="b64_extra", name="用例模板"))

            assert info.key == "b64_extra"
            assert print_templates._REGISTRY.get("b64_extra").name == "用例模板"
        finally:
            print_templates._REGISTRY._templates.pop("b64_extra", None)

    def test_register_duplicate_is_rejected(self) -> None:
        """与内置模板重名拒收。"""
        with pytest.raises(ValueError):
            register_builtin_template(PrintTemplateInfo(key=DEFAULT_LIST_TEMPLATE_KEY, name="重复"))


class TestBuiltinProvider(UnitCase):
    """内置模板来源：清单与单模板定义取自注册表。"""

    async def test_list_returns_all_without_filter(self) -> None:
        """不传单据类型时返回全部内置模板。"""
        templates = await BuiltinPrintTemplateProvider().list()

        assert [info.key for info in templates] == ["generic_document", "generic_list"]

    async def test_list_filter_includes_unspecified_and_matching(self) -> None:
        """按单据类型过滤：未声明类型的模板恒包含，声明类型匹配的也包含。"""
        try:
            register_builtin_template(PrintTemplateInfo(key="b64_invoice", name="发票", biz_type="invoice"))

            provider = BuiltinPrintTemplateProvider()
            matched = await provider.list(biz_type="invoice")
            unmatched = await provider.list(biz_type="order")
        finally:
            print_templates._REGISTRY._templates.pop("b64_invoice", None)

        assert [info.key for info in matched] == ["b64_invoice", "generic_document", "generic_list"]
        assert [info.key for info in unmatched] == ["generic_document", "generic_list"]

    async def test_get_returns_definition(self) -> None:
        """按模板键取定义。"""
        info = await BuiltinPrintTemplateProvider().get(DEFAULT_LIST_TEMPLATE_KEY)

        assert info.name == "通用列表"

    async def test_get_missing_raises(self) -> None:
        """未命中抛打印模板未找到。"""
        with pytest.raises(PrintTemplateNotFoundError):
            await BuiltinPrintTemplateProvider().get("ghost")
