"""transaction 能力域 XA 实现（强一致专项 05_07）。

- `XaTransactionManager`：**调用方门面**——经服务间调用契约（`service_client`）调 TM 服务
  `txn` 的 `/api/v1/txn/global*`；`caller_service` 以**服务身份令牌**为准（参数仅作契约占位）。
- `XaTransactionParticipant`：**参与方分支执行**——走**分支专用同步引擎**（两阶段仅同步引擎可用），
  单请求内 `XA_START → 业务写 → XA_END → XA_PREPARE`，**连接随请求释放**。

**关键落地要点（2026-10-18 真库实测修正 / 2026-12-09 硬化）**：SQLAlchemy 的 `TwoPhaseTransaction`
继承 `RootTransaction`，`prepare()` 后 `is_active` 仍为真；`Connection.detach()` **只把底层连接从池摘除、
并不清 `_transaction`**，直接 `Connection.close()` 仍会经方言 `do_rollback_twophase` **回滚已 PREPARE 的分支**
（MySQL / PostgreSQL 实测：`XA_RECOVER` 随即为空、业务写入永不落地）。故 `prepare()` 后必须让连接**离开
SQLAlchemy 的事务记账并丢弃**：定稿用公开 API `Connection.invalidate()`（标记失效应、关闭底层 DBAPI 连接、
`_dbapi_connection` 置空且不回池）——连接一断，服务器侧已 PREPARE 分支保留，且 `close()` 阶段**不会再尝试**
`XA_ROLLBACK`；提交 / 回滚由**新连接**经 `dialect.do_*_twophase(..., recover=True)` 完成。

**失败清理顺序（2026-12-08 mjbk 实测修正）**：handler 抛异常时，连接上的 XA 分支必须**当场终止**，
不能等 `Connection.close()` 兜底——内层 `session.close()` 只回滚 SAVEPOINT，随后对已变状态的连接调
`Connection.rollback()` 可能不真正发出 `XA END / XA ROLLBACK`；带残留 XA 状态的连接一旦回池，后续
`XA RECOVER` 会报 `1401 XAER_RMERR`，TM 的 `branch_state` 全线 503、已 PREPARE 分支无人回收（实测：
种子连续失败并留下 9 条悬挂分支）。故固定顺序为：

1. 会话先 `rollback()`（只释放 SAVEPOINT，不动外层两阶段事务）；
2. 显式 `TwoPhaseTransaction.rollback()`（未准备态由方言发 `XA END` + `XA ROLLBACK`）；
3. 任一步失败 ⇒ 判定连接不可信，`invalidate()` **丢弃不回池**；
4. 连接释放后用**新连接**按 `XA RECOVER` 对账，仍列出本分支则驱动回滚并复核（有限次重试）；
5. 清理结果不影响原始异常上抛。

**TM 回滚端点同口径**：`rollback_branch` 在状态查询 / 驱动失败时走同一套「列举 → 驱动 → 复核」，
仍清理不掉才上抛（交 TM 恢复器继续对账），不把「查不了」当成「已回滚」。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Protocol, cast

from sqlalchemy import Engine
from sqlalchemy.engine.default import DefaultDialect

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import ServiceUnavailableError, TransactionUnavailableError
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.db.registry import PLATFORM_DB_KEY
from bms_core.db.sync import SyncSession
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.transaction.base import (
    BRANCH_ACTIVE,
    BRANCH_COMMITTED,
    BRANCH_PREPARED,
    BRANCH_REJECTED,
    BRANCH_ROLLED_BACK,
    TM_SERVICE_NAME,
    BaseTransactionManager,
    BaseTransactionParticipant,
    BranchHandler,
    BranchHandlerRegistry,
    BranchOp,
    BranchRef,
    BranchSpec,
    BranchStats,
    GlobalTransaction,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = [
    "BRANCH_CLEANUP_ATTEMPTS",
    "XA_PLUGIN_NAME",
    "StatsProbe",
    "XaTransactionManager",
    "XaTransactionManagerFactory",
    "XaTransactionParticipant",
    "XaTransactionParticipantFactory",
]

_LOGGER = get_logger("bms_core.transaction")
"""分支失败清理日志（绑定失败 / 悬挂分支对账）。"""

XA_PLUGIN_NAME = "xa"
"""真实提供者名（`[transaction_manager].provider = "xa"`）。"""

BRANCH_CLEANUP_ATTEMPTS = 3
"""失败清理时「驱动回滚」的尝试次数上限（每次驱动后复核一次，共 `attempts + 1` 次列举）。"""

TM_SERVICE = TM_SERVICE_NAME
"""TM 服务键（账本与协调器所在服务）。"""

GLOBAL_TXN_PATH = "/api/v1/txn/global"
"""TM 全局事务端点基路径。"""


def _response_data(response: ServiceResponse, *, action: str) -> ConcurrentStableDict[str, object]:
    """校验服务间调用响应并取 `data`（非 2xx / 业务非 0 即失败）。

    Args:
        response: 服务间调用响应。
        action: 动作名（错误文案）。

    Returns:
        ConcurrentStableDict[str, object]: 响应 `data`。

    Raises:
        ServiceUnavailableError: 传输失败 / 业务失败（10007 / 503）。
        TransactionUnavailableError: 响应结构非法（10013 / 503）。
    """
    if response.status_code // 100 != 2:
        raise ServiceUnavailableError(f"TM {action} 失败：HTTP {response.status_code}")
    payload = response.payload()
    if not isinstance(payload, dict):
        raise TransactionUnavailableError(f"TM {action} 响应非法（非 JSON 对象）")
    body = cast("dict[str, object]", payload)
    if body.get("code") != 0:
        raise ServiceUnavailableError(f"TM {action} 业务失败：{body.get('message')}")
    data = body.get("data")
    if not isinstance(data, dict):
        raise TransactionUnavailableError(f"TM {action} 响应缺少 data")
    return ConcurrentStableDict(cast("dict[str, object]", data))


def _to_snapshot(data: ConcurrentStableDict[str, object]) -> GlobalTransaction:
    """响应 `data` → 全局事务快照。

    Args:
        data: 响应 `data`。

    Returns:
        GlobalTransaction: 全局事务快照。

    Raises:
        TransactionUnavailableError: 关键字段缺失（10013 / 503）。
    """
    global_txn_id = data.get("global_txn_id")
    state = data.get("state")
    caller_service = data.get("caller_service")
    if not isinstance(global_txn_id, str) or not isinstance(state, str):
        raise TransactionUnavailableError("TM 响应缺少全局事务标识 / 状态")
    refs: ConcurrentStableList[BranchRef] = ConcurrentStableList()
    raw_branches = data.get("branches")
    if isinstance(raw_branches, list):
        for item in cast("list[object]", raw_branches):
            if not isinstance(item, dict):
                continue
            row = cast("dict[str, object]", item)
            refs.add(
                BranchRef(
                    branch_id=str(row.get("branch_id", "")),
                    service=str(row.get("service", "")),
                    db_key=str(row.get("db_key", "")),
                    xid=str(row.get("xid", "")),
                    state=str(row.get("state", "")),
                    retry_count=int(cast("int", row.get("retry_count") or 0)),
                )
            )
    return GlobalTransaction(
        global_txn_id=global_txn_id,
        caller_service=caller_service if isinstance(caller_service, str) else "",
        state=state,
        deadline_at=None,
        decided_at=None,
        branches=ConcurrentStableFrozenList(refs),
    )


class XaTransactionManager(BaseTransactionManager):
    """TM 调用方门面（经服务间调用契约直连 TM 服务）。"""

    plugin_name: str = XA_PLUGIN_NAME

    def __init__(self, client: BaseServiceClient) -> None:
        """初始化。

        Args:
            client: 服务间调用客户端（经 `[service_client]` 装配）。
        """
        self._client = client

    @property
    def enabled(self) -> bool:
        """恒定真（已启用强一致）。"""
        return True

    async def begin(
        self, *, caller_service: str, branches: ConcurrentStableList[BranchSpec], timeout_seconds: float | None = None
    ) -> GlobalTransaction:
        """开启全局事务（`POST /api/v1/txn/global`）。

        Args:
            caller_service: 发起方服务键（**占位**：TM 以服务身份令牌为准）。
            branches: 分支声明清单。
            timeout_seconds: 全局提交截止（秒）。

        Returns:
            GlobalTransaction: 全局事务快照。
        """
        del caller_service
        items: ConcurrentStableList[object] = ConcurrentStableList()
        for spec in branches:
            items.add(
                ConcurrentStableDict[str, object](
                    {"branch_id": spec.branch_id, "service": spec.service, "db_key": spec.db_key}
                )
            )
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict({"branches": list(items)})
        if timeout_seconds is not None:
            body.set("timeout_seconds", timeout_seconds)
        response = await self._client.call(
            ServiceRequest(
                service=TM_SERVICE,
                method="POST",
                path=GLOBAL_TXN_PATH,
                json_body=ConcurrentStableFrozenDict(body),
            )
        )
        return _to_snapshot(_response_data(response, action="开启全局事务"))

    async def commit(self, global_txn_id: str) -> GlobalTransaction:
        """请求提交（`POST /api/v1/txn/global/{id}/commit`）。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 提交后的快照。
        """
        response = await self._client.call(
            ServiceRequest(service=TM_SERVICE, method="POST", path=f"{GLOBAL_TXN_PATH}/{global_txn_id}/commit")
        )
        return _to_snapshot(_response_data(response, action="提交全局事务"))

    async def rollback(self, global_txn_id: str) -> GlobalTransaction:
        """请求回滚（`DELETE /api/v1/txn/global/{id}`）。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 回滚后的快照。
        """
        response = await self._client.call(
            ServiceRequest(service=TM_SERVICE, method="DELETE", path=f"{GLOBAL_TXN_PATH}/{global_txn_id}")
        )
        return _to_snapshot(_response_data(response, action="回滚全局事务"))

    async def status(self, global_txn_id: str) -> GlobalTransaction:
        """查询全局事务（`GET /api/v1/txn/global/{id}`）。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 当前快照。
        """
        response = await self._client.call(
            ServiceRequest(service=TM_SERVICE, method="GET", path=f"{GLOBAL_TXN_PATH}/{global_txn_id}")
        )
        return _to_snapshot(_response_data(response, action="查询全局事务"))


class XaTransactionParticipant(BaseTransactionParticipant):
    """参与方 XA 分支执行（分支专用同步引擎；单请求内 `prepare` 后释放连接）。"""

    plugin_name: str = XA_PLUGIN_NAME

    def __init__(self, engines: SyncEngineProvider, handlers: BranchHandlerRegistry) -> None:
        """初始化。

        Args:
            engines: 同步引擎提供者（按 `db_key` 取同步引擎；生产为 `EngineRegistry`）。
            handlers: 分支业务处理器注册表（`op` → 本服务已有服务层方法）。
        """
        self._engines = engines
        self._handlers = handlers
        self._stats_probes: ConcurrentStableDict[str, StatsProbe] = ConcurrentStableDict()

    @property
    def enabled(self) -> bool:
        """恒定真（本服务具备两阶段能力）。"""
        return True

    async def execute_branch(self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]) -> str:
        """执行分支：`XA_START → 业务写（按序多个 op）→ XA_END → XA_PREPARE`（单请求内、连接随请求释放）。

        Args:
            xid: 分支事务标识（TM 分配）。
            db_key: 目标库键（不透明；按本服务引擎注册表解析）。
            ops: 分支操作清单（按序执行；任一 `op` 未登记即**整体否决**，不触碰引擎）。

        Returns:
            str: 分支状态（`prepared` / `rejected`）。
        """
        state, _stats = await self._execute(xid=xid, db_key=db_key, ops=ops, probe=None)
        return state

    async def execute_branch_with_stats(
        self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]
    ) -> tuple[str, BranchStats]:
        """执行分支并返回逐项统计（**分支连接内**采集；详设 §3.10）。

        统计口径：handler 执行**前后**在同一分支连接上查目标表——同一连接能看到本分支未提交的
        写入，故统计准确；分支外采集只能算「本批净增」且失败时恒为 0。

        **采集范围**：只有**单 op 且该 op 的处理器登记了统计探针**时才采集（种子编排场景）；
        其余情形（多 op / 未登记探针）返回零统计，不影响既有调用方。

        Args:
            xid: 分支事务标识（TM 分配）。
            db_key: 目标库键。
            ops: 分支操作清单。

        Returns:
            tuple[str, BranchStats]: （分支状态, 逐项统计）。
        """
        probe = self._stats_probes.get(ops[0].op) if len(ops) == 1 else None
        return await self._execute(xid=xid, db_key=db_key, ops=ops, probe=probe)

    async def _execute(
        self,
        *,
        xid: str,
        db_key: str,
        ops: ConcurrentStableList[BranchOp],
        probe: StatsProbe | None,
    ) -> tuple[str, BranchStats]:
        """分支执行**唯一实现**：`XA_START → 业务写 → XA_END → XA_PREPARE`（可选统计探针）。

        统计探针在 handler 执行**前后**于同一连接上各取一次快照（详设 §3.10）。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。
            ops: 分支操作清单。
            probe: 统计探针（None 表示不采集统计）。

        Returns:
            tuple[str, BranchStats]: （分支状态, 逐项统计）。
        """
        resolved: ConcurrentStableList[BranchHandler] = ConcurrentStableList()
        for item in ops:
            handler = self._handlers.resolve(item.op)
            if handler is None:
                return BRANCH_REJECTED, BranchStats()
            resolved.add(handler)
        engine = await self._engines.get_sync(db_key)
        connection = await asyncio.to_thread(engine.connect)
        stats = BranchStats()
        txn: Any = None
        session: SyncSession | None = None
        try:
            txn = await asyncio.to_thread(connection.begin_twophase, xid)
            session = SyncSession(engine, bind=connection)
            before = None if probe is None else await asyncio.to_thread(probe.snapshot, connection)
            for handler, item in zip(resolved, ops, strict=True):
                await handler(session, item.args)
            # 提交**会话级 SAVEPOINT**：处理器自行提交的部分已释放，未提交的部分在此并入分支——
            # 否则 `session.close()`（savepoint 模式）会静默回滚未提交写入（真库实测：分支空）
            await session.flush()
            await session.commit()
            if probe is not None:
                after = await asyncio.to_thread(probe.snapshot, connection)
                stats = probe.diff(before, after)
            # 先关会话再 PREPARE：会话只持有 SAVEPOINT，关闭不影响外层两阶段事务
            await session.close()
            session = None
            await asyncio.to_thread(txn.prepare)
            # 已 PREPARE：丢弃连接（失效不回池），服务端分支保留、收尾不再尝试 XA_ROLLBACK
            await self._release_prepared(connection)
        except Exception:
            await self._abort_branch(db_key=db_key, xid=xid, connection=connection, txn=txn, session=session)
            raise
        finally:
            await self._safe_close(connection)
        return BRANCH_PREPARED, stats

    def register_stats_probe(self, op: str, probe: StatsProbe) -> None:
        """登记统计探针（种子编排用：`op` → 目标表与采集方式）。

        Args:
            op: 分支操作名。
            probe: 统计探针。
        """
        self._stats_probes.set(op, probe)

    async def commit_branch(self, *, xid: str, db_key: str) -> str:
        """提交分支（TM 驱动；新连接经方言 `do_commit_twophase` 驱动已 PREPARE 分支）。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。

        Returns:
            str: 分支状态（`committed`）。
        """
        await self._drive(db_key=db_key, xid=xid, commit=True)
        return BRANCH_COMMITTED

    async def rollback_branch(self, *, xid: str, db_key: str) -> str:
        """回滚分支（TM 驱动；**幂等**：未 `PREPARED` / 已回收的分支直接成功，不视作失败）。

        详设 §3.1：「未 `PREPARED` 者按幂等忽略」——决定点前某分支否决 / 分支执行中断时，
        该分支在数据库侧**不存在**，驱动回滚不得因此判失败（否则整笔事务会滞留在 `rolling_back`）。

        **自愈口径（2026-12-08）**：状态查询 / 驱动失败（如连接池里残留过坏 XA 会话）时，
        按「`XA RECOVER` 列举 → 驱动回滚 → 复核」有限次重试；确认本分支已不在悬挂清单才回
        `rolled_back`，仍清理不掉则**原样上抛**交 TM 恢复器继续对账（不把「查不了」当「已回滚」）。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。

        Returns:
            str: 分支状态（`rolled_back`）。

        Raises:
            Exception: 状态查询与自愈重试均失败时原样上抛（由 TM 记录并退避重驱动）。
        """
        try:
            if await self.branch_state(xid=xid, db_key=db_key) != BRANCH_PREPARED:
                return BRANCH_ROLLED_BACK
            await self._drive(db_key=db_key, xid=xid, commit=False)
        except Exception:
            if not await self._clear_dangling(db_key=db_key, xid=xid):
                raise
        return BRANCH_ROLLED_BACK

    async def branch_state(self, *, xid: str, db_key: str) -> str:
        """查询分支状态：以数据库侧**悬挂分支列举**为准（`prepared` 可见，否则 `active`）。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。

        Returns:
            str: 分支状态（`prepared` / `active`）。
        """
        engine = await self._engines.get_sync(db_key)
        dialect = _twophase_dialect(engine)
        connection = await asyncio.to_thread(engine.connect)
        try:
            recovered = await asyncio.to_thread(dialect.do_recover_twophase, connection)
        finally:
            await self._safe_close(connection)
        prepared = any(_matches_recovered(engine, xid, item) for item in recovered)
        return BRANCH_PREPARED if prepared else BRANCH_ACTIVE

    async def recover_branches(self, *, db_key: str) -> ConcurrentStableList[str]:
        """列举本库悬挂分支（`XA_RECOVER` 对账用）。

        Args:
            db_key: 目标库键。

        Returns:
            tuple[str, ...]: 悬挂分支的可回放文本形态（无悬挂为空元组）。
        """
        engine = await self._engines.get_sync(db_key)
        dialect = _twophase_dialect(engine)
        connection = await asyncio.to_thread(engine.connect)
        try:
            recovered = await asyncio.to_thread(dialect.do_recover_twophase, connection)
        finally:
            await self._safe_close(connection)
        texts: ConcurrentStableList[str] = ConcurrentStableList()
        for item in recovered:
            texts.add(_recovered_text(item))
        return ConcurrentStableList(texts)

    async def _drive(self, *, db_key: str, xid: str, commit: bool) -> None:
        """驱动已 PREPARE 分支到终态（新连接 + 方言两阶段 API；`recover=True` 表明非本会话事务）。

        Args:
            db_key: 目标库键。
            xid: 分支事务标识。
            commit: True 提交 / False 回滚。
        """
        engine = await self._engines.get_sync(db_key)
        dialect = _twophase_dialect(engine)
        connection = await asyncio.to_thread(engine.connect)
        try:
            if commit:
                await asyncio.to_thread(dialect.do_commit_twophase, connection, xid, True, True)
            else:
                await asyncio.to_thread(dialect.do_rollback_twophase, connection, xid, True, True)
        finally:
            await self._safe_close(connection)

    @staticmethod
    async def _release_prepared(connection: Any) -> None:
        """释放**已 PREPARE 分支**的连接（真库实测口径，见模块头注）。

        为什么用 `Connection.invalidate()` 而不是「`detach()` + 直接关 DBAPI」：后者依赖
        「关闭已关连接必然抛错、且被 `_safe_close` 吞掉」这一偶然事实——`detach()` **不清**
        `_transaction`，随后 `Connection.close()` 仍会触发方言 `do_rollback_twophase`；一旦某个
        驱动的 `close()` 是空操作或可重连，就会把刚 PREPARE 的分支悄悄回滚。`invalidate()` 是公开 API：
        它关闭底层 DBAPI 连接、把 `Connection._dbapi_connection` 置空（不回池），`close()` 因此**不会**
        再尝试两阶段回滚——服务端已 PREPARE 分支保留，提交 / 回滚由新连接完成。

        Args:
            connection: 分支连接（SQLAlchemy 同步连接）。
        """
        await asyncio.to_thread(connection.invalidate)

    @staticmethod
    async def _invalidate(connection: Any) -> None:
        """让连接失效（**不还池**：残留 XA 会话的连接不得被下一个请求复用）。

        Args:
            connection: SQLAlchemy 连接。
        """
        try:
            await asyncio.to_thread(connection.invalidate)
        except Exception:
            return

    @staticmethod
    async def _safe_close_session(session: SyncSession) -> None:
        """尽力关闭会话（清理阶段失败不掩盖原始异常）。

        Args:
            session: 同步会话门面。
        """
        try:
            await session.close()
        except Exception:
            return

    async def _abort_branch(
        self,
        *,
        db_key: str,
        xid: str,
        connection: Any,
        txn: Any,
        session: SyncSession | None,
    ) -> None:
        """失败清理**唯一实现**（顺序见模块头注「失败清理顺序」）。

        清理阶段的任何失败都不向上传播——原始异常必须原样上抛；本方法只做两件事：
        让数据库侧的分支终止（必要时断连丢弃连接），再以**新连接**复核悬挂清单。

        Args:
            db_key: 目标库键。
            xid: 分支事务标识。
            connection: 分支连接（始终非空：由 `_execute` 建连后传入）。
            txn: 两阶段事务（`begin_twophase` 即失败时为 None）。
            session: 分支会话（`begin_twophase` 即失败时为 None）。
        """
        trusted = True
        try:
            if session is not None:
                try:
                    await session.rollback()
                except Exception:
                    trusted = False
            if txn is not None:
                try:
                    await asyncio.to_thread(txn.rollback)
                except Exception as exc:
                    trusted = False
                    _LOGGER.warning("xa_branch_rollback_failed", xid=xid, db_key=db_key, detail=repr(exc))
        finally:
            if session is not None:
                await self._safe_close_session(session)
            if not trusted:
                await self._invalidate(connection)
            await self._safe_close(connection)
        if not await self._clear_dangling(db_key=db_key, xid=xid):
            _LOGGER.error("xa_branch_dangling", xid=xid, db_key=db_key)

    async def _clear_dangling(self, *, db_key: str, xid: str) -> bool:
        """按悬挂清单复核并驱动回滚（有限次重试；确认无本分支返回 True）。

        为什么以**新连接**为准：失败清理同连接的回滚未必真正发出 `XA ROLLBACK`（方言 / 连接状态
        差异），只有 `XA RECOVER` 列举是跨会话可验证的事实；列举不到即视为分支已终止（未 PREPARE
        的 `active` 分支断开连接后由服务器自动回滚，同样不可见）。

        Args:
            db_key: 目标库键。
            xid: 分支事务标识。

        Returns:
            bool: 复核通过（本分支已不在悬挂清单）为 True。
        """
        for attempt in range(BRANCH_CLEANUP_ATTEMPTS + 1):
            try:
                if await self.branch_state(xid=xid, db_key=db_key) != BRANCH_PREPARED:
                    return True
                if attempt < BRANCH_CLEANUP_ATTEMPTS:
                    await self._drive(db_key=db_key, xid=xid, commit=False)
            except Exception as exc:
                _LOGGER.warning(
                    "xa_branch_cleanup_retry", xid=xid, db_key=db_key, attempt=attempt + 1, detail=repr(exc)
                )
        return False

    @staticmethod
    async def _safe_close(connection: Any) -> None:
        """尽力关闭连接（收尾阶段的关闭失败不向上传播）。

        Args:
            connection: SQLAlchemy 连接。
        """
        try:
            await asyncio.to_thread(connection.close)
        except Exception:
            return


class StatsProbe(Protocol):
    """分支统计探针（种子编排用）：在**分支连接**上采集目标表快照并求差。"""

    def snapshot(self, connection: object) -> object:
        """取目标表快照（同步；供 `asyncio.to_thread` 调用）。

        Args:
            connection: 分支连接（同步 SQLAlchemy 连接）。

        Returns:
            object: 不透明快照（交给 `diff` 解释）。
        """
        ...

    def diff(self, before: object, after: object) -> BranchStats:
        """比对前后快照得出逐项统计。

        Args:
            before: 执行前快照。
            after: 执行后快照。

        Returns:
            BranchStats: 逐项统计。
        """
        ...


class SyncEngineProvider(Protocol):
    """同步引擎提供者（结构化契约：`EngineRegistry` 与测试替身均可满足）。"""

    async def get_sync(self, db_key: str = PLATFORM_DB_KEY, *, read_only: bool = False) -> Engine:
        """取 / 建同步引擎。

        Args:
            db_key: 数据源键。
            read_only: 是否只读。

        Returns:
            Engine: 同步引擎。
        """
        ...


def _twophase_dialect(engine: Engine) -> DefaultDialect:
    """取同步引擎的两阶段方言（`do_*_twophase` 定义在 `DefaultDialect`）。

    Args:
        engine: 同步引擎。

    Returns:
        DefaultDialect: 方言实例。
    """
    return cast("DefaultDialect", engine.dialect)


def _recovered_text(item: object) -> str:
    """悬挂分支列举项的**文本形态**（各方言表示不同，统一为可读文本）。

    MySQL 的 `XA RECOVER` 经 SQLAlchemy 返回 `gtrid` 的 **bytes**；PostgreSQL 返回 `gid` 字符串；
    达梦返回可回放载体（`gtrid|bqual` 十六进制串，其 `str()` 即文本形态）。

    Args:
        item: 方言列举项。

    Returns:
        str: 文本形态（bytes 按 UTF-8 解码，非法字节以替换字符呈现，仅用于展示与对账）。
    """
    if isinstance(item, bytes | bytearray):
        return bytes(item).decode("utf-8", errors="replace")
    return str(item)


def _matches_recovered(engine: Engine, xid: str, item: object) -> bool:
    """判定列举项是否即给定 `xid` 对应的分支（**方言感知**比较）。

    - 达梦：经方言 `matches_recovered_xid`（`xid` 先派生为 `gtrid|bqual` 再比对可回放载体）；
    - MySQL：列举项为 `xid` 的 bytes 形态，按字节比较；
    - PostgreSQL：列举项为 `pid` 的 `gid` 字符串，按文本比较。

    Args:
        engine: 同步引擎（取方言）。
        xid: 分支 `xid`（TM 分配）。
        item: 方言列举项。

    Returns:
        bool: 对应同一分支为 True。
    """
    matcher = getattr(engine.dialect, "matches_recovered_xid", None)
    if callable(matcher):
        return bool(matcher(xid, item))
    if isinstance(item, bytes | bytearray):
        return bytes(item) == xid.encode("utf-8")
    return str(item) == xid


class XaTransactionManagerFactory(BasePluginFactory[XaTransactionManager]):
    """`transaction_manager` × `xa` 工厂（经应用 state 取服务间调用客户端）。"""

    plugin_key: str = "transaction_manager"
    plugin_name: str = XA_PLUGIN_NAME

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化。

        Args:
            settings: 应用配置（占位：保留工厂签名一致）。
            app: 应用实例（取 `state.service_client`）。
        """
        self._settings = settings
        self._app = app

    def create(self, options: None = None) -> XaTransactionManager:
        """构造管理器（服务间客户端**延迟取用**：装配期可能尚未就绪）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            XaTransactionManager: 管理器实例。
        """
        del options
        return XaTransactionManager(_ClientAdapter(self._app))


class XaTransactionParticipantFactory(BasePluginFactory[XaTransactionParticipant]):
    """`transaction_participant` × `xa` 工厂（经应用 state 取引擎注册表与分支处理器）。"""

    plugin_key: str = "transaction_participant"
    plugin_name: str = XA_PLUGIN_NAME

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化。

        Args:
            settings: 应用配置（占位：保留工厂签名一致）。
            app: 应用实例（取 `state.engine_registry`）。
        """
        self._settings = settings
        self._app = app

    def create(self, options: None = None) -> XaTransactionParticipant:
        """构造参与方（引擎注册表延迟取用；分支处理器经应用 state 注入）。

        Args:
            options: 未使用（零参口径）。

        Returns:
            XaTransactionParticipant: 参与方实例。
        """
        del options
        handlers = getattr(self._app.state, "branch_handlers", None)
        registry = handlers if isinstance(handlers, BranchHandlerRegistry) else BranchHandlerRegistry()
        return XaTransactionParticipant(_LazyEngineRegistry(self._app), registry)


class _ClientAdapter(BaseServiceClient):
    """把「延迟取用」的代理适配为 `BaseServiceClient`（仅覆写 `call`）。"""

    plugin_name: str = XA_PLUGIN_NAME

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例。
        """
        self._app = app

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """转发调用到应用装配的客户端。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 调用响应。
        """
        client: BaseServiceClient = self._app.state.service_client
        return await client.call(request)


class _LazyEngineRegistry(SyncEngineProvider):
    """引擎注册表代理：取用时从应用 state 取真实注册表。"""

    def __init__(self, app: FastAPI) -> None:
        """初始化。

        Args:
            app: 应用实例。
        """
        self._app = app

    async def get_sync(self, db_key: str = PLATFORM_DB_KEY, *, read_only: bool = False) -> Engine:
        """取同步引擎（转发到应用装配的注册表）。

        Args:
            db_key: 数据源键。
            read_only: 是否只读。

        Returns:
            Engine: 同步引擎。
        """
        registry = cast("SyncEngineProvider", self._app.state.engine_registry)
        return await registry.get_sync(db_key, read_only=read_only)
