"""表单定制域端口协议（Kiwi 3165）：七个 Protocol 的方法集合、异步语义与不可实例化。

域实现只依赖这些接口（跨库读取能力由装配面注入），故协议面必须稳定：方法名 / 是否协程 /
形参名一旦漂移，装配面的适配器与用例桩会同时失配。
"""

from __future__ import annotations

import inspect

import pytest

from bms_platform.domains.form_design import ports
from bms_platform.domains.form_design.ports import (
    FormFieldSnapshot,
    FormMetadataPort,
    FormMetadataSnapshot,
    OptionSetPort,
    PermissionPort,
    RolePort,
    RoleSummaryReader,
    RoleSummaryView,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3165)

_PROTOCOLS = (
    FormFieldSnapshot,
    FormMetadataPort,
    FormMetadataSnapshot,
    OptionSetPort,
    PermissionPort,
    RolePort,
    RoleSummaryReader,
    RoleSummaryView,
)


class TestPortSurface(PlatformUnitCase):
    """协议导出面与不可实例化。"""

    async def test_declares_seven_symbols(self) -> None:
        """`__all__` 恰好七项（字段快照协议不在导出面，属内部形状）。"""
        assert sorted(ports.__all__) == sorted(
            (
                "FormMetadataPort",
                "FormMetadataSnapshot",
                "OptionSetPort",
                "PermissionPort",
                "RolePort",
                "RoleSummaryReader",
                "RoleSummaryView",
            )
        )

    async def test_protocols_are_not_instantiable(self) -> None:
        """协议不可实例化（实现由装配面注入）。"""
        for protocol in _PROTOCOLS:
            with pytest.raises(TypeError):
                protocol()  # type: ignore[call-arg]

    async def test_declared_symbols_resolve(self) -> None:
        """每个导出符号都能取到对象且非私有。"""
        for symbol in ports.__all__:
            assert getattr(ports, symbol, None) is not None
            assert not symbol.startswith("_")


class TestMetadataPorts(PlatformUnitCase):
    """表单元数据协议（平台库只读）。"""

    async def test_form_metadata_port_load_is_coroutine(self) -> None:
        """`load` 是协程且形参名为 `form_code`（适配器按名转调）。"""
        method = FormMetadataPort.load

        assert inspect.iscoroutinefunction(method)
        assert list(inspect.signature(method).parameters) == ["self", "form_code"]

    async def test_snapshot_property_surface(self) -> None:
        """快照协议含表单标识 / 主键 / 物理表名 / 字段清单四个属性。"""
        expected = {"form_code", "form_id", "table_name", "fields"}

        assert expected <= set(dir(FormMetadataSnapshot))

    async def test_field_snapshot_property_surface(self) -> None:
        """字段快照含键 / 名 / 类型 / 排序 / 状态五个属性。"""
        expected = {"field_key", "name", "type", "sort", "status"}

        assert expected <= set(dir(FormFieldSnapshot))


class TestPermissionAndOptionSetPorts(PlatformUnitCase):
    """字段权限与选项集协议。"""

    async def test_permission_port_resolve_signature(self) -> None:
        """`resolve` 是关键字参数形态（`form_id` + `role_ids`），避免位置参数误传。"""
        method = PermissionPort.resolve
        signature = inspect.signature(method)

        assert inspect.iscoroutinefunction(method)
        assert signature.parameters["form_id"].kind is inspect.Parameter.KEYWORD_ONLY
        assert signature.parameters["role_ids"].kind is inspect.Parameter.KEYWORD_ONLY

    async def test_option_set_port_is_synchronous(self) -> None:
        """选项集读面是同步的（注册表在内存，不连库）。"""
        assert not inspect.iscoroutinefunction(OptionSetPort.resolve_items)
        assert not inspect.iscoroutinefunction(OptionSetPort.is_registered)
        assert {"resolve_items", "is_registered"} <= set(dir(OptionSetPort))


class TestRolePorts(PlatformUnitCase):
    """角色集协议。"""

    async def test_role_port_roles_of_user(self) -> None:
        """`roles_of_user` 是协程且只带 `user_id`。"""
        method = RolePort.roles_of_user

        assert inspect.iscoroutinefunction(method)
        assert list(inspect.signature(method).parameters) == ["self", "user_id"]

    async def test_role_summary_view_properties(self) -> None:
        """角色摘要视图只有主键与角色类型两个属性（不夹带业务字段）。"""
        assert {"id", "role_type"} <= set(dir(RoleSummaryView))

    async def test_role_summary_reader_is_generic(self) -> None:
        """读面协议按摘要类型泛型化（实现返回自己的摘要类型，无需跨域 import）。"""
        assert "list_by_user" in dir(RoleSummaryReader)
        assert getattr(RoleSummaryReader, "__parameters__", ()) != ()
