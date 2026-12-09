"""跨库两阶段真库用例的探针表与分支处理器（只存在于测试库，生产不建）。

口径：
- **探针表只由测试支撑建**（用例文件不写 DDL，符合「结构变更只归初始化通道」的口径）；
- **引擎只经 `tests_support.shared_access.shared_sync_engine` 取**（本模块不自己 `create_engine`）；
- **达梦串归一为 `dmxa`**：两阶段必须走自定义 XA 方言（`db/sync.py::twophase_url`，与运行期同源）。
"""

from __future__ import annotations

import asyncio
import os

from sqlalchemy import Column, Engine, MetaData, String, Table, func, select
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.db.bootstrap import apply_metadata_schema
from bms_core.db.sync import DbSession, is_sync_only_url, twophase_url
from tests_support.shared_access import shared_dialect_session, shared_sync_engine

__all__ = [
    "DIALECT_ENV",
    "PROBE_TABLE",
    "ProbeEngineProvider",
    "dialect_url",
    "ensure_probe_table",
    "probe_row_count",
    "write_probe_row",
    "write_probe_row_then_fail",
]

PROBE_TABLE = "probe_xa_branch"
"""两阶段探针表名（三库各一份；随 job 的空库重建，不落生产）。"""

DIALECT_ENV: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "mysql": "BMS_TEST_MYSQL_URL",
        "postgres": "BMS_TEST_PG_URL",
        "dm8": "BMS_TEST_DM_URL",
    }
)
"""方言 → 真库连接串环境变量（txn-2pc 档注入）。"""

_METADATA = MetaData()
_PROBE = Table(
    PROBE_TABLE,
    _METADATA,
    Column("xid", String(96), primary_key=True),
    Column("note", String(32)),
)
"""探针表结构（主键 `xid`：同一分支重复写即冲突，便于断言只落一次）。"""


def dialect_url(dialect: str) -> str:
    """取某方言真库连接串（未配置返回空串，由用例跳过整档）。

    Args:
        dialect: 方言名（`mysql` / `postgres` / `dm8`）。

    Returns:
        str: 连接串（可能为空）。
    """
    return os.environ.get(DIALECT_ENV[dialect], "").strip()


def ensure_probe_table(url: str) -> None:
    """在目标库建探针表（幂等；方言无关，达梦走同步路径并切模式）。

    **并发档容错**：多个 worker 同时 `setup_layer` 会一起建同一张表，PostgreSQL 在系统目录上
    报唯一冲突（`pg_type_typname_nsp_index`）、达梦报「对象已存在」；这属于「另一个 worker 抢先
    建好」，不是失败——真存在性由后续插入 / 查询暴露。

    Args:
        url: 真库连接串（可为异步驱动串 / 达梦同步驱动串）。
    """
    try:
        apply_metadata_schema(twophase_url(url), _METADATA, target=f"test_{PROBE_TABLE}")
    except (IntegrityError, ProgrammingError) as exc:
        print(f"[xa_probe] 探针表已由并发 worker 建好：{type(exc).__name__}", flush=True)


async def write_probe_row(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """分支业务处理器：把一行写进探针表（随 XA 分支 `prepare` / `commit` 生效）。

    Args:
        session: 分支会话（同步门面或异步会话）。
        args: 分支载荷（`xid` / `note`）。
    """
    await session.execute(_PROBE.insert().values(xid=str(args["xid"]), note=str(args["note"])))


async def write_probe_row_then_fail(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """失败分支处理器：先写一行再抛异常（验证分支异常清理不留中间态）。

    Args:
        session: 分支会话（同步门面或异步会话）。
        args: 分支载荷（`xid` / `note`）。

    Raises:
        RuntimeError: 恒定抛出（模拟种子处理器业务失败）。
    """
    await write_probe_row(session, args)
    raise RuntimeError("分支处理器故意失败")


async def probe_row_count(url: str, *, xid: str) -> int:
    """数探针表里某 `xid` 的行数（分支提交后才应为 1）。

    读路径按方言分流：仅同步方言（达梦）走 `shared_dialect_session`（顺带切模式）；
    其余方言用同步引擎读（tz-2pc 档注入的 MySQL 串是同步驱动 `pymysql`，async 引擎会拒）。

    Args:
        url: 真库连接串。
        xid: 分支事务标识。

    Returns:
        int: 行数。
    """
    statement = select(func.count()).select_from(_PROBE).where(_PROBE.c.xid == xid)
    if is_sync_only_url(twophase_url(url)):
        async with shared_dialect_session(twophase_url(url)) as session:
            return int((await session.execute(statement)).scalar() or 0)
    engine = shared_sync_engine(twophase_url(url), poolclass=NullPool)

    def _count() -> int:
        with Session(engine) as session:
            return int(session.execute(statement).scalar() or 0)

    try:
        return await asyncio.to_thread(_count)
    finally:
        engine.dispose()


class ProbeEngineProvider:
    """同步引擎提供者（**真引擎**，只做库键寻址：`SyncEngineProvider` 结构化契约）。"""

    def __init__(self, urls: ConcurrentStableDict[str, str]) -> None:
        """初始化。

        Args:
            urls: 库键 → 真库连接串。
        """
        self._urls = urls
        self._engines: ConcurrentStableDict[str, Engine] = ConcurrentStableDict()

    async def get_sync(self, db_key: str = "platform", *, read_only: bool = False) -> Engine:
        """取 / 建该库键的同步引擎（达梦串归一为 `dmxa`）。

        Args:
            db_key: 库键（本模块里直接是方言名）。
            read_only: 只读标记（本用例集不分主副，忽略）。

        Returns:
            Engine: 同步引擎。
        """
        del read_only
        engine = self._engines.get(db_key)
        if engine is None:
            engine = shared_sync_engine(twophase_url(self._urls[db_key]))
            self._engines.set(db_key, engine)
        return engine

    def dispose(self) -> None:
        """释放全部引擎（用例清理调用）。"""
        for engine in self._engines.values():
            engine.dispose()
