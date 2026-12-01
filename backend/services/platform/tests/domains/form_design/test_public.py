"""表单定制域公共出口（Kiwi 3166）：DTO、协议与导入列派生协议的再导出同源。

`public.py` 是唯一跨域引用面（D2）：只交不可变 DTO 与领域协议，**实现类与仓储不出本出口**。
本用例守两件事——导出符号真实存在且与源模块同一对象；出口面不夹带实现类。
"""

from __future__ import annotations

import pytest

from bms_platform.domains.form_design import dto, ports, public
from bms_platform.domains.form_design.repositories.adapters import FieldPermissionAdapter, OptionSetAdapter
from bms_platform.domains.form_design.repositories.metadata import MetadataRepository
from bms_platform.domains.form_design.services.ddl import FormDdlExecutor
from bms_platform.domains.form_design.services.field_ext import ExtFieldService
from bms_platform.domains.form_design.services.layout import FormDesignService
from bms_platform.domains.form_design.services.validator import LocalFormValidator
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3166)

_DTO_NAMES = ("EffectiveLayoutView", "ExtFieldSummary", "FieldSpec", "ImportColumn")
_PORT_NAMES = ("FormMetadataPort", "OptionSetPort", "PermissionPort")


class TestFormDesignPublicExports(PlatformUnitCase):
    """出口符号集合与同源性。"""

    async def test_all_matches_expected_surface(self) -> None:
        """`__all__` 恰好是四类 DTO + 三个协议 + 导入列派生协议。"""
        expected = set(_DTO_NAMES) | set(_PORT_NAMES) | {"ImportColumnProvider"}

        assert set(public.__all__) == expected
        assert len(set(public.__all__)) == len(public.__all__)

    async def test_every_symbol_resolvable(self) -> None:
        """每个导出符号都能取到对象，且私有名不入出口。"""
        for symbol in public.__all__:
            assert getattr(public, symbol, None) is not None, symbol
            assert not symbol.startswith("_")

    async def test_dtos_are_same_objects(self) -> None:
        """DTO 与 `dto.py` 同一对象（出口不复制定义）。"""
        for name in _DTO_NAMES:
            assert getattr(public, name) is getattr(dto, name)

    async def test_ports_are_same_objects(self) -> None:
        """协议与 `ports.py` 同一对象。"""
        for name in _PORT_NAMES:
            assert getattr(public, name) is getattr(ports, name)

    async def test_import_column_provider_is_protocol(self) -> None:
        """导入列派生协议是 Protocol 且带协程方法 `layout_keys_and_specs`。"""
        provider = public.ImportColumnProvider

        assert "layout_keys_and_specs" in dir(provider)
        with pytest.raises(TypeError):
            provider()  # type: ignore[call-arg]

    async def test_no_implementation_leaks(self) -> None:
        """实现类、仓储与适配器不出本出口（实现由装配面构造后注入）。"""
        leaked = (
            FormDesignService,
            ExtFieldService,
            FormDdlExecutor,
            LocalFormValidator,
            MetadataRepository,
            OptionSetAdapter,
            FieldPermissionAdapter,
        )

        for implementation in leaked:
            assert implementation.__name__ not in public.__all__
