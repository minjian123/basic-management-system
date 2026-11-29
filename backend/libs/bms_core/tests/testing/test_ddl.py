"""测试期建表容错（Kiwi 2582）：存在性重判、`already exists` 幂等、其它错误照抛、安装幂等。

重写口径（2026-11-28 业主拍板）：跨进程测试锁（`file_lock`）**已退场**，本文件不再验「谁在等锁」，
也不再真建库 / 建表——建表目标用假 `inspect` 与记录的 `create_all` 替身，断言的是「按存在性逐表
重判 + 只吞并发同名建表」这一条真实职责。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Column, Integer, MetaData, Table
from sqlalchemy.exc import OperationalError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import ddl
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2582)


class _StubInspector:
    """`inspect(bind)` 替身：按预置集合报「表是否存在」。"""

    def __init__(self, present: ConcurrentStableList[str]) -> None:
        """初始化。

        Args:
            present: 已存在的表名。
        """
        self._present = present

    def has_table(self, name: str) -> bool:
        """判断表是否存在。

        Args:
            name: 表名。

        Returns:
            bool: 在预置集合内为 True。
        """
        return name in self._present


def _metadata(*names: str) -> MetaData:
    """构造只含主键列的多表元数据（纯对象，不建库）。

    Args:
        *names: 表名。

    Returns:
        MetaData: 元数据。
    """
    metadata = MetaData()
    for name in names:
        Table(name, metadata, Column("id", Integer, primary_key=True))
    return metadata


class TestSerializeDdl(UnitCase):
    """建表容错包装：安装幂等与逐表重判。"""

    async def setup_layer(self) -> None:
        """记录原始 `create_all`（用例会整体替换，收尾还原）。"""
        await super().setup_layer()
        self._saved_create_all = MetaData.create_all

    async def cleanup_layer(self) -> None:
        """还原 `MetaData.create_all` 与记录器。"""
        MetaData.create_all = self._saved_create_all  # type: ignore[method-assign]
        await super().cleanup_layer()

    def _record(self) -> ConcurrentStableList[ConcurrentStableList[str]]:
        """把 `_ORIGINAL_CREATE_ALL` 换成记录器。

        Returns:
            ConcurrentStableList[ConcurrentStableList[str]]: 每次调用建了哪些表。
        """
        calls: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList()

        def _fake(self: MetaData, bind: object, tables: Any = None, checkfirst: bool = True) -> None:
            del self, bind, checkfirst
            calls.add(ConcurrentStableList(str(table.name) for table in tables or ()))

        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _fake)
        return calls

    def _patch_inspect(self, present: ConcurrentStableList[str]) -> None:
        """替换 `ddl.inspect`（不碰真实库）。

        Args:
            present: 视为已存在的表名。
        """
        inspector = _StubInspector(present)

        def _stub_inspect(bind: object) -> _StubInspector:
            """返回假检查器（不碰真实库）。

            Args:
                bind: 绑定对象（未使用）。

            Returns:
                _StubInspector: 假检查器。
            """
            del bind
            return inspector

        self.monkeypatch.setattr(ddl, "inspect", _stub_inspect)

    async def test_install_is_idempotent(self) -> None:
        """安装幂等：已装即返回，未装则装上（不再产生任何锁文件）。"""
        ddl.serialize_ddl()
        assert MetaData.create_all is ddl._locked_create_all
        ddl.serialize_ddl()
        assert MetaData.create_all is ddl._locked_create_all

    async def test_skips_existing_tables(self) -> None:
        """已存在的表跳过，只建缺失表（不依赖方言 `checkfirst`）。"""
        calls = self._record()
        self._patch_inspect(ConcurrentStableList(["probe_a"]))
        metadata = _metadata("probe_a", "probe_b")

        ddl._locked_create_all(metadata, object(), checkfirst=False)

        assert calls == ConcurrentStableList([ConcurrentStableList(["probe_b"])])

    async def test_defaults_to_sorted_tables(self) -> None:
        """`tables=None` 时按依赖序取全量表（不传清单的调用方同样受容错保护）。"""
        calls = self._record()
        self._patch_inspect(ConcurrentStableList())
        metadata = _metadata("probe_a", "probe_b")

        ddl._locked_create_all(metadata, object())

        assert calls == ConcurrentStableList([ConcurrentStableList(["probe_a"]), ConcurrentStableList(["probe_b"])])

    async def test_tolerates_concurrent_already_exists(self) -> None:
        """并发下同名建表撞 `already exists`：视为幂等成功，不向上抛。"""
        self._patch_inspect(ConcurrentStableList())

        def _boom(self: MetaData, bind: object, tables: Any = None, checkfirst: bool = True) -> None:
            del self, bind, checkfirst, tables
            raise OperationalError("CREATE TABLE probe_a", {}, Exception("table probe_a already exists"))

        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _boom)

        ddl._locked_create_all(_metadata("probe_a"), object())

    async def test_reraises_other_operational_error(self) -> None:
        """非 `already exists` 的库错误照抛（不能把真实故障吞成「建好了」）。"""
        self._patch_inspect(ConcurrentStableList())

        def _boom(self: MetaData, bind: object, tables: Any = None, checkfirst: bool = True) -> None:
            del self, bind, checkfirst, tables
            raise OperationalError("CREATE TABLE probe_a", {}, Exception("disk I/O error"))

        self.monkeypatch.setattr(ddl, "_ORIGINAL_CREATE_ALL", _boom)

        with pytest.raises(OperationalError, match="disk I/O error"):
            ddl._locked_create_all(_metadata("probe_a"), cast("Any", object()))
