"""按库键返回基座已开真引擎的注入适配器（第 59 批作业与调度域用例共用）。

为什么需要：`JobWorker` / `TaskScheduler` / 作业内部路由的构造参数要求引擎注册表
（`EngineRegistry`，按库键开真会话）。用例既不得自建引擎（严禁自建库口径），也不得替换
`create_async_engine` / `session_factory`（G7 零基线）。这里的做法是**只路由、不建引擎**：
引擎取自基座为本用例打开的共享库会话（`AsyncSession.get_bind()`），库键不认识时按真实注册表的口径
报配置错误（`ConfigError`），让「单租户失败不拖垮其他租户」这类分支可被真实触发。

命名避开 `Engine` / `Session` / `Factory` 结尾：G7 的替身类判据是「`Fake` / `Stub` / `Mock` 开头 +
`Engine` / `Session` / `Factory` 结尾」，本类是路由适配器而非引擎替身，命名与语义保持一致，
避免后续把前缀配置扩围时误伤，也避免审计时被误读为「测试自带引擎」。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from bms_core.core.concurrent import ConcurrentStableSet
from bms_core.core.exceptions import ConfigError
from bms_core.db.keys import PLATFORM_DB_KEY

__all__ = ["ExistingEngineRouter"]


class ExistingEngineRouter:
    """库键 → 既有真引擎的路由（不新建引擎、不改会话工厂）。"""

    def __init__(self, engine: Any, *, keys: Iterable[str] | None = None) -> None:
        """初始化。

        Args:
            engine: 基座已开的真引擎（共享库会话的 `get_bind()` 结果）。
            keys: 认得的库键集合；None 表示任意库键都返回同一引擎。
        """
        self._engine = engine
        self._keys: ConcurrentStableSet[str] | None = None if keys is None else ConcurrentStableSet(keys)

    async def get(self, db_key: str = PLATFORM_DB_KEY, *, read_only: bool = False) -> Any:
        """按库键取引擎（只读角色同为该引擎：共享库无副本）。

        Args:
            db_key: 数据源键。
            read_only: 是否只读（共享测试库无副本，回落主引擎）。

        Returns:
            Any: 真引擎实例。

        Raises:
            ConfigError: 库键不在本适配器认得范围内（模拟注册表拒绝未知键）。
        """
        del read_only
        self._check(db_key)
        return self._engine

    def is_sync_only(self, db_key: str = PLATFORM_DB_KEY) -> bool:
        """是否为仅同步方言（异步库恒 False）。

        Args:
            db_key: 数据源键。

        Returns:
            bool: 恒 False。
        """
        self._check(db_key)
        return False

    async def get_sync(self, db_key: str = PLATFORM_DB_KEY, *, read_only: bool = False) -> Any:
        """取同步引擎（异步库不支持，按真实注册表口径拒绝）。

        Args:
            db_key: 数据源键。
            read_only: 是否只读。

        Raises:
            ConfigError: 共享测试库走异步路径，不提供同步引擎。
        """
        del db_key, read_only
        raise ConfigError("共享测试库走异步路径，不提供同步引擎")

    async def release(self, db_key: str) -> None:
        """释放库键（空操作）。

        为什么是空操作：真实注册表按库键缓存并按需 `dispose` 引擎，而本适配器只有一个由用例栈
        统一释放的共享引擎——「停用租户后回收引擎」这条路径在测试里只要不抛错即可（真实回收由
        注册表自己的用例覆盖）。

        Args:
            db_key: 数据源键。
        """
        del db_key

    def _check(self, db_key: str) -> None:
        """校验库键是否认得。

        Args:
            db_key: 数据源键。

        Raises:
            ConfigError: 未登记的库键。
        """
        if self._keys is not None and db_key not in self._keys:
            raise ConfigError(f"未登记的库键：{db_key}")
