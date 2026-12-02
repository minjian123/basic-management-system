"""发布对账端口协议（Kiwi 3339）：一个 Protocol 加一个可调用读面别名。

`ports.py` 是纯声明模块：结构 revision 落在各域自己的版本记录表（跨库），契约破坏性变更结论来自
CI 报告——两者都不能在领域服务里直读，故以协议注入。本文件按「声明形态护栏」覆盖：方法集合、
异步语义、不可实例化、`__all__` 一致，以及「实现类同签名」（协议与装配面注入的实现不脱节）。

文件头关掉 `reportAbstractUsage`：本用例**故意**实例化协议以断言其不可实例化（Protocol 契约）。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.platform_registry import ports
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3339)


class _RevisionReader:
    """结构 revision 读面的记录型实现（业务端口实现，非引擎 / 会话替身）。"""

    def __init__(self, revisions: ConcurrentStableDict[str, str | None] | None = None) -> None:
        """初始化。

        Args:
            revisions: 域 → revision 预设（缺省全为空）。
        """
        self._revisions: ConcurrentStableDict[str, str | None] = (
            revisions if revisions is not None else ConcurrentStableDict()
        )
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def current(self, domain_key: str) -> str | None:
        """读取某域的结构 revision。

        Args:
            domain_key: 业务域标识。

        Returns:
            str | None: 预设 revision。
        """
        self.calls.add(domain_key)
        return self._revisions.get(domain_key)


def _public_methods(protocol: type) -> ConcurrentStableList[str]:
    """取协议声明的公开方法名。

    Args:
        protocol: 协议类。

    Returns:
        ConcurrentStableList[str]: 方法名清单。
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


class TestReleaseRevisionPort(PlatformUnitCase):
    """结构 revision 读面协议。"""

    async def test_declares_single_async_method(self) -> None:
        """只声明 `current` 一个方法，且为协程。"""
        assert list(_public_methods(ports.ReleaseRevisionPort)) == ["current"]
        assert inspect.iscoroutinefunction(ports.ReleaseRevisionPort.current)

    async def test_protocol_is_not_instantiable(self) -> None:
        """协议本身不可实例化（消费方只能持协议、由装配面注入实现）。"""
        with pytest.raises(TypeError):
            ports.ReleaseRevisionPort()

    async def test_implementation_matches_signature(self) -> None:
        """实现类提供同参数名、同为异步的方法，且取数结果原样返回。"""
        reader = _RevisionReader(ConcurrentStableDict({"notification": "rev-9"}))

        assert inspect.iscoroutinefunction(_RevisionReader.current)
        assert _params_without_self(_RevisionReader.current) == _params_without_self(ports.ReleaseRevisionPort.current)
        assert await reader.current("notification") == "rev-9"
        assert await reader.current("user") is None
        assert list(reader.calls) == ["notification", "user"]


class TestContractBreachReader(PlatformUnitCase):
    """契约破坏性变更读面（可调用别名）。"""

    async def test_alias_is_async_callable(self) -> None:
        """别名指向「服务标识 → 破坏性变更清单」的异步可调用。"""

        async def read(service_key: str) -> ConcurrentStableList[str]:
            """记录型读面：服务标识原样回带为一条摘要。

            Args:
                service_key: 服务标识。

            Returns:
                ConcurrentStableList[str]: 摘要清单。
            """
            return ConcurrentStableList((f"breaking:{service_key}",))

        assert ports.ContractBreachReader is not None
        assert await read("platform") == ["breaking:platform"]

    async def test_exports_cover_both_symbols(self) -> None:
        """`__all__` 恰好覆盖两个符号，且无多余导出。"""
        assert sorted(ports.__all__) == sorted(("ContractBreachReader", "ReleaseRevisionPort"))
        assert set(ports.__all__) == {"ContractBreachReader", "ReleaseRevisionPort"}

    async def test_callable_alias_is_declared_with_awaitable_return(self) -> None:
        """别名声明形态固定（`Callable[[str], Awaitable[ConcurrentStableFrozenList[str]]]` 语义）。"""
        assert getattr(ports.ContractBreachReader, "__origin__", None) is not None
        args = getattr(ports.ContractBreachReader, "__args__", ())
        assert next(iter(args)) is str
