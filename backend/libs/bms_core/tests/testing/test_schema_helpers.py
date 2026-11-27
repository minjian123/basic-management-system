"""`ensure_tables` 幂等建表口径（Kiwi 2400）。

被测对象是并发建表的**容错口径**：撞「已存在」视为成功，其它 `OperationalError` 必须照抛。
重写口径：四条用例都用 `Table.create` 替身，**不真的写库**（连 DDL 都不发）——引擎只当
`begin()` 的接收者（内存库，不落文件），建表动作由替身拦下。
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.sqlite import create_async_engine
from bms_core.models.base import Base
from bms_core.testing.case import UnitCase
from bms_core.testing.schema import ensure_tables

pytestmark = pytest.mark.kiwi_id(2400)

_TABLE = cast("Table", SysConfig.__table__)
"""任取一张已登记的表（建表动作由替身拦下，不落库）。"""


def _raising(message: str) -> object:
    """构造一个「建表即抛」的替身。

    Args:
        message: 驱动错误信息片段。

    Returns:
        object: 可直接 `monkeypatch.setattr(Table, "create", ...)` 的函数。
    """

    def _create(self: Table, bind: object, **kwargs: object) -> None:
        del self, bind, kwargs
        raise OperationalError("CREATE TABLE t", {}, RuntimeError(message))

    return _create


class TestEnsureTables(UnitCase):
    """幂等建表：吞「已存在」、其它照抛、缺省全量、任一可迭代。"""

    def _engine(self) -> AsyncEngine:
        """内存引擎（只接收 `begin()`；建表被替身拦下，不产生任何 DDL）。"""
        return create_async_engine("sqlite+aiosqlite://")

    async def test_swallows_already_exists(self) -> None:
        """并发建表撞「已存在」：视为成功，不抛出。"""
        self.monkeypatch.setattr(Table, "create", _raising("table t already exists"))
        engine = self._engine()
        try:
            await ensure_tables(engine, ConcurrentStableList((_TABLE,)))
        finally:
            await engine.dispose()

    async def test_reraises_other_operational_errors(self) -> None:
        """非「已存在」的 `OperationalError`：照抛，不静默降级为成功。"""
        self.monkeypatch.setattr(Table, "create", _raising("database or disk is full"))
        engine = self._engine()
        try:
            with pytest.raises(OperationalError, match="disk is full"):
                await ensure_tables(engine, ConcurrentStableList((_TABLE,)))
        finally:
            await engine.dispose()

    async def test_defaults_to_full_metadata(self) -> None:
        """入参缺省：按 `Base.metadata` 全量并集遍历（判据是「被建的表集合」，不是「没报错」）。"""
        touched: ConcurrentStableList[str] = ConcurrentStableList()

        def _record(self: Table, bind: object, **kwargs: object) -> None:
            del bind, kwargs
            touched.add(self.name)

        self.monkeypatch.setattr(Table, "create", _record)
        engine = self._engine()
        try:
            await ensure_tables(engine)
        finally:
            await engine.dispose()

        expected = ConcurrentStableList(table.name for table in Base.metadata.sorted_tables)
        assert set(touched) == set(expected)

    async def test_accepts_any_iterable(self) -> None:
        """入参是「任一可迭代」：元组 / 生成器都接受。"""
        touched: ConcurrentStableList[str] = ConcurrentStableList()

        def _record(self: Table, bind: object, **kwargs: object) -> None:
            del bind, kwargs
            touched.add(self.name)

        self.monkeypatch.setattr(Table, "create", _record)
        engine = self._engine()
        try:
            await ensure_tables(engine, (_TABLE,))
            await ensure_tables(engine, (table for table in (_TABLE,)))
        finally:
            await engine.dispose()

        assert set(touched) == {_TABLE.name}
