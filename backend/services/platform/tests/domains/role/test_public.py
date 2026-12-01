"""角色域公共出口（Kiwi 3144）：DTO、协议与白名单常量的再导出同源。

`public.py` 是唯一跨域引用面（D2）：只交不可变 DTO、领域协议与白名单常量，**实现类与 ORM 模型
不出本出口**。本用例守两件事——导出符号真实存在且与源模块同一对象；出口面不夹带实现类。
"""

from __future__ import annotations

import pytest

from bms_core.models.platform.role import (
    PERM_TYPE_FORM,
    PERM_TYPE_MENU,
    PERM_TYPE_PERMISSION,
    ROLE_TYPE_CUSTOM,
)
from bms_core.permission.field import DEFAULT_FIELD_PERMISSION_PROVIDER_KEY
from bms_platform.domains.role import dto, ports, public
from bms_platform.domains.role.permission import field_provider
from bms_platform.domains.role.services.role_assign import RoleAssignService
from bms_platform.domains.role.services.role_assignments import RoleAssignmentsService
from bms_platform.domains.role.services.role_grant import RoleGrantService
from bms_platform.domains.role.services.role_grant_reader import RoleGrantReader
from bms_platform.domains.role.services.role_query import RoleQueryService
from bms_platform.domains.role.services.role_reference import RoleReferenceService
from bms_platform.domains.role.services.separation import SeparationGuard
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3144)

_DTO_NAMES = (
    "AssignedUser",
    "RoleDataScopeEntry",
    "RoleDetailSnapshot",
    "RoleFieldGrant",
    "RolePermissionEntry",
    "RoleSummary",
)
_PORT_NAMES = ("RoleAssignmentPort", "RoleGrantPort", "RoleQueryPort", "RoleReferencePort", "SeparationPort")
_CONSTANT_NAMES = (
    "DEFAULT_FIELD_PERMISSION_PROVIDER_KEY",
    "PERM_TYPE_FORM",
    "PERM_TYPE_MENU",
    "PERM_TYPE_PERMISSION",
    "ROLE_TYPE_CUSTOM",
)


class TestRolePublicExports(PlatformUnitCase):
    """出口符号集合与同源性。"""

    async def test_all_matches_expected_surface(self) -> None:
        """`__all__` 恰好是六类 DTO + 五个协议 + 五个常量 + 两个字段权限符号。"""
        expected = (
            set(_DTO_NAMES)
            | set(_PORT_NAMES)
            | set(_CONSTANT_NAMES)
            | {"StaticFieldPermissionProvider", "build_static_field_provider"}
        )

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

    async def test_constants_are_same_values(self) -> None:
        """白名单常量与模型 / 基座同一取值（含授权类型与角色类型）。"""
        assert public.PERM_TYPE_MENU == PERM_TYPE_MENU
        assert public.PERM_TYPE_FORM == PERM_TYPE_FORM
        assert public.PERM_TYPE_PERMISSION == PERM_TYPE_PERMISSION
        assert public.ROLE_TYPE_CUSTOM == ROLE_TYPE_CUSTOM
        assert public.DEFAULT_FIELD_PERMISSION_PROVIDER_KEY == DEFAULT_FIELD_PERMISSION_PROVIDER_KEY

    async def test_field_provider_symbols_same_objects(self) -> None:
        """字段权限 provider 与其工厂与源模块同一对象，且 key 与白名单常量一致。"""
        assert public.StaticFieldPermissionProvider is field_provider.StaticFieldPermissionProvider
        assert public.build_static_field_provider is field_provider.build_static_field_provider
        assert public.StaticFieldPermissionProvider.key == DEFAULT_FIELD_PERMISSION_PROVIDER_KEY

    async def test_no_implementation_leaks(self) -> None:
        """实现类与仓储不出本出口（实现由装配面构造后注入）。"""
        leaked = (
            RoleQueryService,
            RoleAssignService,
            RoleAssignmentsService,
            RoleGrantService,
            RoleGrantReader,
            RoleReferenceService,
            SeparationGuard,
        )

        for implementation in leaked:
            assert implementation.__name__ not in public.__all__
