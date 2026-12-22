# pyright: reportAbstractUsage=false
"""角色域领域服务协议（Kiwi 3143）：五个 Protocol 的方法集合、签名与实现一致性。

`ports.py` 是纯声明模块（跨域消费方只依赖协议），故按「声明形态护栏」覆盖：方法集合、异步语义、
不可实例化，以及每个实现类确实提供了同签名方法（协议与实现不脱节）。

文件头关掉 `reportAbstractUsage`：本用例**故意**实例化协议以断言其不可实例化（Protocol 契约）。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_platform.domains.role import ports
from bms_platform.domains.role.services.role_assignment import RoleAssignmentService
from bms_platform.domains.role.services.role_grant_reader import RoleGrantReader
from bms_platform.domains.role.services.role_query import RoleQueryService
from bms_platform.domains.role.services.role_reference import RoleReferenceService
from bms_platform.domains.role.services.separation import SeparationGuard
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3143)

_EXPECTED: ConcurrentStableFrozenList[tuple[type, ConcurrentStableFrozenList[str]]] = ConcurrentStableFrozenList(
    (
        (ports.RoleQueryPort, ConcurrentStableFrozenList(("get", "list_by_ids", "list_by_code"))),
        (
            ports.RoleAssignmentPort,
            ConcurrentStableFrozenList(
                (
                    "list_role_ids_of_user",
                    "count_by_user",
                    "list_roles_of_user",
                    "set_user_roles",
                    "list_user_ids_of_role",
                )
            ),
        ),
        (
            ports.RoleGrantPort,
            ConcurrentStableFrozenList(("list_role_types", "list_permission_grants", "list_data_scopes")),
        ),
        (ports.RoleReferencePort, ConcurrentStableFrozenList(("list_options",))),
        (ports.SeparationPort, ConcurrentStableFrozenList(("ensure_user_roles_exclusive",))),
    )
)
_IMPLEMENTATIONS: ConcurrentStableFrozenList[tuple[type, type]] = ConcurrentStableFrozenList(
    (
        (ports.RoleQueryPort, RoleQueryService),
        (ports.RoleAssignmentPort, RoleAssignmentService),
        (ports.RoleGrantPort, RoleGrantReader),
        (ports.RoleReferencePort, RoleReferenceService),
        (ports.SeparationPort, SeparationGuard),
    )
)


def _public_methods(protocol: type) -> ConcurrentStableList[str]:
    """取协议声明的公开方法名。

    Args:
        protocol: 协议类。

    Returns:
        ConcurrentStableList[str]: 方法名清单（去掉 `_` 开头）。
    """
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for name, _member in inspect.getmembers(protocol, predicate=inspect.isfunction):
        if not name.startswith("_"):
            names.add(name)
    return names


def _params_without_self(method: Callable[..., Any]) -> ConcurrentStableList[str]:
    """取方法参数名（去掉 `self` / `cls`）。

    Args:
        method: 函数对象。

    Returns:
        ConcurrentStableList[str]: 参数名清单。
    """
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for name in inspect.signature(method).parameters:
        if name not in {"self", "cls"}:
            names.add(name)
    return names


class TestRoleProtocols(PlatformUnitCase):
    """五个协议的声明形态。"""

    async def test_protocols_declare_expected_methods(self) -> None:
        """每个协议恰好声明约定的方法集合（增删都要改协议，不得静默扩出口面）。"""
        for protocol, methods in _EXPECTED:
            assert sorted(_public_methods(protocol)) == sorted(methods)

    async def test_protocols_are_not_instantiable(self) -> None:
        """协议本身不可实例化（消费方只能持协议、拿实现）。"""
        for protocol, _ in _EXPECTED:
            with pytest.raises(TypeError):
                protocol()

    async def test_protocol_methods_are_coroutines(self) -> None:
        """协议方法一律异步（与实现类的 async def 对齐）。"""
        for protocol, methods in _EXPECTED:
            for name in methods:
                assert inspect.iscoroutinefunction(getattr(protocol, name)), f"{protocol.__name__}.{name}"

    async def test_protocols_declare_all(self) -> None:
        """`ports.__all__` 覆盖全部五个协议且无多余符号。"""
        assert sorted(ports.__all__) == sorted(protocol.__name__ for protocol, _ in _EXPECTED)


class TestRoleProtocolImplementations(PlatformUnitCase):
    """实现类与协议不脱节。"""

    async def test_implementations_provide_same_signature(self) -> None:
        """实现类提供同参数名、同为异步的方法。"""
        for protocol, implementation in _IMPLEMENTATIONS:
            for name in _public_methods(protocol):
                method = getattr(implementation, name, None)
                assert method is not None, f"{implementation.__name__} 缺 {name}"
                assert inspect.iscoroutinefunction(method), f"{implementation.__name__}.{name} 非异步"
                assert _params_without_self(method) == _params_without_self(getattr(protocol, name))

    async def test_implementations_are_not_protocols(self) -> None:
        """实现类不是协议本身（协议只做声明，实现留在域内）。

        不用 `issubclass`：非 `@runtime_checkable` 的 Protocol 在类检查时抛 `TypeError`，
        故直接看 MRO 是否包含协议对象。
        """
        for protocol, implementation in _IMPLEMENTATIONS:
            assert implementation is not protocol
            assert not any(base is protocol for base in implementation.__mro__)
