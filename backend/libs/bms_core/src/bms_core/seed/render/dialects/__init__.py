"""方言注册表（16-4）：已实现方言 + 预留扩展位。

首批只实现 PostgreSQL / SQLite；MySQL / 达梦登记为**扩展位**（`PLANNED_DIALECTS`），
指定即明确报错并列出已支持方言，不产出半套文件。新增方言只需在此登记实现类，不改渲染器。
"""

from __future__ import annotations

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ConfigError
from bms_core.seed.render.dialects.base import BaseDialect
from bms_core.seed.render.dialects.postgres import PostgresDialect
from bms_core.seed.render.dialects.sqlite import SqliteDialect

__all__ = [
    "IMPLEMENTED_DIALECTS",
    "PLANNED_DIALECTS",
    "BaseDialect",
    "DialectNotImplementedError",
    "UnknownDialectError",
    "get_dialect",
    "supported_dialects",
]

_IMPLEMENTATIONS: ConcurrentStableFrozenDict[str, type[BaseDialect]] = ConcurrentStableFrozenDict(
    {"postgres": PostgresDialect, "sqlite": SqliteDialect}
)
"""已实现方言（名称 → 实现类）。"""

PLANNED_DIALECTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(["mysql", "dm"])
"""已登记扩展位（未实现；指定即报错，待真库实测后补齐）。"""

IMPLEMENTED_DIALECTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(_IMPLEMENTATIONS)


class UnknownDialectError(ConfigError):
    """未知方言名（用法错误，退出码 `64`）。"""

    def __init__(self, name: str) -> None:
        """初始化。

        Args:
            name: 传入的方言名。
        """
        supported = "、".join(supported_dialects())
        super().__init__(f"未知方言：{name}（已支持：{supported}）")


class DialectNotImplementedError(ConfigError):
    """已登记但未实现的方言（前置错误，退出码 `3`）。"""

    def __init__(self, name: str) -> None:
        """初始化。

        Args:
            name: 传入的方言名。
        """
        supported = "、".join(IMPLEMENTED_DIALECTS)
        super().__init__(f"方言 {name} 已登记扩展位但尚未实现（当前已支持：{supported}）")


def supported_dialects() -> ConcurrentStableFrozenList[str]:
    """返回已实现方言名（声明顺序）。

    Returns:
        ConcurrentStableFrozenList[str]: 方言名。
    """
    return ConcurrentStableFrozenList(IMPLEMENTED_DIALECTS)


def get_dialect(name: str) -> BaseDialect:
    """按名称取方言实现。

    Args:
        name: 方言名。

    Returns:
        BaseDialect: 方言实例。

    Raises:
        DialectNotImplementedError: 已登记扩展位但未实现。
        UnknownDialectError: 未知方言名。
    """
    factory = _IMPLEMENTATIONS.get(name)
    if factory is not None:
        return factory()
    if name in PLANNED_DIALECTS:
        raise DialectNotImplementedError(name)
    raise UnknownDialectError(name)
