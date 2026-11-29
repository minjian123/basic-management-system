"""测试期建表容错（04-6-2）：并发 worker 建同一张表撞 `table ... already exists` 时按幂等吞掉。

问题：`MetaData.create_all(checkfirst=True)` 的存在性判断查的是已提交的库目录，**看不到**他人尚未
提交的建表事务。多个 worker 同时首次建同一张表时，双方 `has_table` 都为假 → 都发 `CREATE TABLE`
→ 后提交的一方收到 `table ... already exists`。

为什么挂在 `MetaData.create_all` 上：用例侧 `create_all` 有 80+ 处（fixture 补表、种子准备），逐处
换实现既改不完也易漏。

口径（2026-11-27 拍板）：**不再有跨进程测试锁**——串行 / 并发一律交给数据库（并行档 PostgreSQL 的
事务隔离与行锁，串行档单 worker 无竞争）。本模块只做「按存在性逐表重判 + `already exists` 幂等」，
不得在任何位置恢复锁逻辑（`file_lock` 已退场）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import MetaData, inspect
from sqlalchemy.exc import OperationalError

_ALREADY_EXISTS = "already exists"
"""并发建表的幂等信号（`table ... already exists`）。"""

_ORIGINAL_CREATE_ALL = MetaData.create_all


def _locked_create_all(
    self: MetaData,
    bind: Any,
    tables: Any = None,
    checkfirst: bool = True,
) -> None:
    """`MetaData.create_all` 的容错包装（按存在性逐表重判，并吞掉并发同名建表）。

    为什么不能把 `tables` / `checkfirst` 直接透传：服务启动的自动建表（`bms_core.db.bootstrap`）
    会先算出缺失集，再以 `checkfirst=False` 建表；多方手里是进函数前算好的清单，照样发 `CREATE`
    撞 `already exists`。故这里逐表重判存在性，并对同名建表做幂等容错。

    Args:
        self: 元数据。
        bind: 连接或引擎。
        tables: 建表集（None 表示全部，按依赖序）。
        checkfirst: 调用方原语义（本包装一律按存在性重判，保留参数以对齐 `create_all` 签名）。
    """
    del checkfirst
    targets = list(tables) if tables is not None else list(self.sorted_tables)
    inspector = inspect(bind)
    for table in targets:
        if inspector.has_table(table.name):
            continue
        try:
            _ORIGINAL_CREATE_ALL(self, bind, tables=[table], checkfirst=False)
        except OperationalError as exc:
            if _ALREADY_EXISTS not in str(exc.orig):
                raise


def serialize_ddl() -> None:
    """安装建表容错（幂等：已装着直接返回）。"""
    if MetaData.create_all is _locked_create_all:
        return
    MetaData.create_all = _locked_create_all  # type: ignore[method-assign]
