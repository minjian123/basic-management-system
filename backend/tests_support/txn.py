"""跨服务事务管理器（txn）测试支撑：账本造数 + 记录型业务端口替身。

口径（沿用第 78~82 批）：

- **只写自己的行**：`global_txn_id` / `caller_service` / `branch_id` 一律由用例命名空间派生，
  断言限定自己造的行；三表在**共享平台库**（`bms_test_pg`），故造数入参是平台库会话；
- **写入即提交**：协调器 / 恢复器 / 端点各自 `uow.begin()` 开会话，未提交的行它们看不到；
- **超期行靠 Core UPDATE**：`BaseModel` 的 `before_insert` / `before_update` 会把
  `created_at` / `updated_at` 强制刷成当前时刻，因此「终态且超期」只能插入后用
  `update()` 直改 `updated_at`（Core 批量更新不触发 ORM 审计事件，仍只碰自己的行）；
- **替身只落在业务端口**：分支驱动（`BranchDriver`）/ 分布式锁（`BaseDistributedLock`）/
  指标（`BaseMetrics`）三者按需注入，**不替换引擎与会话工厂**（G7 零基线）；
- **真链路优先**：服务间调用客户端经进程内路由可达，端到端用例不用替身（走 ASGI）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import update

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.db.session import DbSession
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT
from bms_core.lock.null import NullDistributedLock
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.transaction.base import BRANCH_ACTIVE, TXN_ACTIVE, build_branch_xid
from bms_txn.domains.txn.models.ledger import GlobalTxn, GlobalTxnBranch, GlobalTxnRecovery
from bms_txn.domains.txn.services.driver import BranchDriver

__all__ = [
    "ACTION_COMMIT",
    "ACTION_ROLLBACK",
    "ACTION_VERIFY",
    "RecordingBranchDriver",
    "RecordingMetrics",
    "RecordingServiceClient",
    "ScriptedLock",
    "create_branch_row",
    "create_recovery_row",
    "create_txn_row",
    "direct_request",
    "earlier",
    "later",
    "ledger_session_opener",
    "opener",
    "payload_of",
    "unique_branch_id",
    "utc_now",
]

ACTION_VERIFY = "verify"
"""分支驱动动作名：核验。"""

ACTION_COMMIT = "commit"
"""分支驱动动作名：提交。"""

ACTION_ROLLBACK = "rollback"
"""分支驱动动作名：回滚。"""


def utc_now() -> datetime:
    """当前 UTC 时间（naive，与库列口径一致）。

    Returns:
        datetime: UTC 时间（无时区）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def later(*, seconds: int = 300) -> datetime:
    """相对当前时刻的将来时间（截止时间造数用）。

    Args:
        seconds: 相对当前时刻的偏移秒数（正数向后）。

    Returns:
        datetime: 目标时刻（naive UTC）。
    """
    return utc_now() + timedelta(seconds=seconds)


def earlier(*, days: int = 0, seconds: int = 0) -> datetime:
    """相对当前时刻的过去时间（超期造数用）。

    Args:
        days: 向前偏移天数。
        seconds: 向前偏移秒数。

    Returns:
        datetime: 目标时刻（naive UTC）。
    """
    return utc_now() - timedelta(days=days, seconds=seconds)


async def create_txn_row(
    session: DbSession,
    *,
    global_txn_id: str,
    caller_service: str,
    state: str = TXN_ACTIVE,
    deadline_at: datetime | None = None,
    decided_at: datetime | None = None,
    age_days: int | None = None,
    commit: bool = True,
) -> GlobalTxn:
    """造一条全局事务主记录（`txn_global`）。

    Args:
        session: 平台库会话。
        global_txn_id: 全局事务标识（调用方按命名空间派生）。
        caller_service: 发起方服务键（恢复器 / 清理按它限定范围）。
        state: 状态机取值（`TXN_*`）。
        deadline_at: 提交决定截止时刻（缺省 300 秒后）。
        decided_at: 提交决定点时刻（缺省不设）。
        age_days: 给定时把 `updated_at` 改为该天数之前（清理类用例造「终态超期」行）。
        commit: 是否立即提交（服务侧新事务要读到就必须提交）。

    Returns:
        GlobalTxn: 已落库的事务行。
    """
    row = GlobalTxn(
        global_txn_id=global_txn_id,
        caller_service=caller_service,
        state=state,
        deadline_at=deadline_at or later(),
        decided_at=decided_at,
    )
    session.add(row)
    if commit:
        await session.commit()
    if age_days is not None:
        await session.execute(update(GlobalTxn).where(GlobalTxn.id == row.id).values(updated_at=earlier(days=age_days)))
        if commit:
            await session.commit()
        else:
            await session.flush()
        await session.refresh(row)
        if commit:
            await session.commit()
    return row


async def create_branch_row(
    session: DbSession,
    *,
    global_txn_id: str,
    branch_id: str,
    service: str,
    db_key: str = "platform",
    xid: str | None = None,
    state: str = BRANCH_ACTIVE,
    retry_count: int = 0,
    last_error: str | None = None,
    commit: bool = True,
) -> GlobalTxnBranch:
    """造一条参与方分支记录（`txn_global_branch`）。

    Args:
        session: 平台库会话。
        global_txn_id: 所属全局事务标识。
        branch_id: 分支标识。
        service: 参与方服务键。
        db_key: 不透明库键。
        xid: XA 事务标识（缺省按 `gtrid|bqual` 派生，与生产同源）。
        state: 分支状态（`BRANCH_*`）。
        retry_count: 驱动重试次数。
        last_error: 最近一次驱动失败原因。
        commit: 是否立即提交。

    Returns:
        GlobalTxnBranch: 已落库的分支行。
    """
    row = GlobalTxnBranch(
        global_txn_id=global_txn_id,
        branch_id=branch_id,
        service=service,
        db_key=db_key,
        xid=xid or build_branch_xid(global_txn_id, branch_id),
        state=state,
        retry_count=retry_count,
        last_error=last_error,
    )
    session.add(row)
    if commit:
        await session.commit()
    else:
        await session.flush()
    return row


async def create_recovery_row(
    session: DbSession,
    *,
    global_txn_id: str,
    caller_service: str | None = None,
    branch_id: str | None = None,
    detected_at: datetime | None = None,
    action: str = "drive_rollback",
    actor: str = "recoverer",
    conclusion: str | None = None,
    age_days: int | None = None,
    commit: bool = True,
) -> GlobalTxnRecovery:
    """造一条恢复 / 对账台账（`txn_global_recovery`）。

    Args:
        session: 平台库会话。
        global_txn_id: 被处置的全局事务标识。
        caller_service: 发起方服务键（清理按它限定范围）。
        branch_id: 被处置分支（空 = 整事务级）。
        detected_at: 发现时刻（缺省当前）。
        action: 处置动作（`drive_commit` / `drive_rollback` / `heuristic_rollback`）。
        actor: 处置方（`recoverer` / `operator`）。
        conclusion: 处置结论。
        age_days: 给定时把 `detected_at` 改为该天数之前（清理类用例造超期台账）。
        commit: 是否立即提交。

    Returns:
        GlobalTxnRecovery: 已落库的台账行。
    """
    row = GlobalTxnRecovery(
        global_txn_id=global_txn_id,
        caller_service=caller_service,
        branch_id=branch_id,
        detected_at=detected_at or earlier(days=age_days or 0),
        hung_seconds=None,
        action=action,
        actor=actor,
        handler=None,
        conclusion=conclusion,
    )
    session.add(row)
    if commit:
        await session.commit()
    else:
        await session.flush()
    return row


def payload_of(response: Any) -> ConcurrentStableDict[str, Any]:
    """把响应（httpx 响应 / starlette `JSONResponse` / 字典）解析为统一载荷。

    Args:
        response: 响应对象或已解析字典。

    Returns:
        ConcurrentStableDict[str, Any]: 统一响应体（`code` / `message` / `data`）。
    """
    import json

    raw = getattr(response, "body", None)
    if raw is not None:
        data: object = json.loads(raw)
    elif hasattr(response, "json"):
        data = response.json()
    else:
        data = response
    if not isinstance(data, dict):
        raise AssertionError(f"响应体非 JSON 对象：{data!r}")
    payload: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for key, value in cast("dict[str, Any]", data).items():
        payload.set(key, value)
    return payload


def direct_request(
    driver: object,
    *,
    settings: object = None,
    metrics: object = None,
    path: str = "/api/v1/txn/global",
    method: str = "POST",
) -> Any:
    """构造只带 `app.state` 的最小请求对象（直调端点用，**不写装配态 app 状态**）。

    为什么需要：端点成功路径要注入记录型驱动替身，而装配态应用的 `branch_driver` 属
    「改 app 状态」（P5 禁止）；这里给端点一个独立的最小 app 对象，只放它真正读的三件状态。

    Args:
        driver: 分支驱动（记录型替身或真实实现）。
        settings: 应用配置（None 取当前配置）。
        metrics: 指标出口（None 不上报）。
        path: 请求路径。
        method: HTTP 方法。

    Returns:
        Any: `starlette.requests.Request` 实例。
    """
    from types import SimpleNamespace

    from starlette.requests import Request

    from bms_core.core.config import get_settings

    state = SimpleNamespace(
        branch_driver=driver,
        settings=get_settings() if settings is None else settings,
        metrics=metrics,
    )
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
        "app": SimpleNamespace(state=state),
        "state": {},
    }
    return Request(scope)


@asynccontextmanager
async def ledger_session_opener() -> AsyncGenerator[DbSession]:
    """账本会话开启器（每轮新建；供 `PollTransactionRecovery.sessions` 注入）。

    为什么单独开一条会话：恢复器每轮自带事务边界，与用例的造数会话相互独立
    （用例先提交造数，恢复器才能读到）；只连共享平台库，不自建库、不改会话工厂。

    Yields:
        DbSession: 新的平台库会话（退出关会话与引擎）。
    """
    from tests_support.shared_access import shared_platform_url, shared_session

    async with shared_session(shared_platform_url(), read_only=False) as session:
        yield session


def opener() -> AbstractAsyncContextManager[DbSession]:
    """取一个会话开启器（`sessions` 形参要求零参可调用）。

    Returns:
        AbstractAsyncContextManager[DbSession]: 会话上下文。
    """
    return ledger_session_opener()


class RecordingBranchDriver(BranchDriver):
    """记录型分支驱动替身：按脚本给出返回值 / 抛错，并逐次记录调用。

    为什么需要：参与端点 `build_branch_router()` 本仓无人挂载（实测真链路一律 404），
    而协调器的「全票 prepared → 提交」「否决 → 回滚」「驱动失败不落终态」必须能真跑；
    故成功路径用本替身注入协调器，失败路径仍由 ASGI 真链路覆盖。
    """

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(
        self,
        *,
        verify_state: str = "prepared",
        fail_actions: Iterable[str] = (),
        fail_once: Iterable[str] = (),
        error_message: str = "",
    ) -> None:
        """初始化。

        Args:
            verify_state: 核验返回的分支状态（默认全票 `prepared`）。
            fail_actions: 恒定抛错的动作者集合（`verify` / `commit` / `rollback`）。
            fail_once: 首次抛错、之后成功的动作集合（驱动重试类用例）。
            error_message: 失败文案（空则按动作名生成；超长文案用于验证落库截断）。
        """
        self.verify_state = verify_state
        self._fail_actions: ConcurrentStableSet[str] = ConcurrentStableSet(fail_actions)
        self._fail_once: ConcurrentStableSet[str] = ConcurrentStableSet(fail_once)
        self.error_message = error_message
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, str]] = ConcurrentStableList()

    def actions(self) -> ConcurrentStableList[str]:
        """已发生的动作名清单（按发生顺序）。

        Returns:
            ConcurrentStableList[str]: 动作名清单。
        """
        return ConcurrentStableList(str(call.get("action", "")) for call in self.calls)

    def _record(self, action: str, *, service: str, db_key: str, xid: str) -> None:
        """记录一次调用并按脚本决定是否抛错。

        Args:
            action: 动作名。
            service: 参与方服务键。
            db_key: 库键。
            xid: 分支事务标识。

        Raises:
            ServiceUnavailableError: 脚本要求本次失败（10007 / 503）。
        """
        self.calls.add(ConcurrentStableDict({"action": action, "service": service, "db_key": db_key, "xid": xid}))
        if action in self._fail_actions:
            raise ServiceUnavailableError(self.error_message or f"{action} 失败（脚本注入）")
        if action in self._fail_once:
            self._fail_once.discard(action)
            raise ServiceUnavailableError(self.error_message or f"{action} 首次失败（脚本注入）")

    async def verify(self, *, service: str, db_key: str, xid: str) -> str:
        """核验分支并返回脚本状态。

        Args:
            service: 参与方服务键。
            db_key: 库键。
            xid: 分支事务标识。

        Returns:
            str: 脚本给定的分支状态。
        """
        self._record(ACTION_VERIFY, service=service, db_key=db_key, xid=xid)
        return self.verify_state

    async def commit(self, *, service: str, db_key: str, xid: str) -> str:
        """提交分支。

        Args:
            service: 参与方服务键。
            db_key: 库键。
            xid: 分支事务标识。

        Returns:
            str: 恒 `committed`。
        """
        self._record(ACTION_COMMIT, service=service, db_key=db_key, xid=xid)
        return "committed"

    async def rollback(self, *, service: str, db_key: str, xid: str) -> str:
        """回滚分支。

        Args:
            service: 参与方服务键。
            db_key: 库键。
            xid: 分支事务标识。

        Returns:
            str: 恒 `rolled_back`。
        """
        self._record(ACTION_ROLLBACK, service=service, db_key=db_key, xid=xid)
        return "rolled_back"


class RecordingServiceClient(BaseServiceClient):
    """记录型服务间调用客户端替身：记录请求并按脚本回响应（驱动层四类响应校验用）。

    为什么需要：驱动层要把「非 2xx / 非 JSON 对象 / 业务码非 0 / 缺 data」四条失败分支逐个跑到，
    而这些响应形态无法让真实参与端点稳定产出；真链路仍由端到端用例覆盖（参与端点未挂 = 404）。
    """

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self, *, status_code: int = 200, payload: object = None, raw: bytes | None = None) -> None:
        """初始化。

        Args:
            status_code: 回应状态码。
            payload: 回应 JSON 载荷（按稳定 JSON 编码）。
            raw: 原始响应体（给出时优先于 `payload`，用于构造非 JSON 响应）。
        """
        self.status_code = status_code
        self.payload_value = payload
        self.raw = raw
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    def respond(self, *, status_code: int = 200, payload: object = None, raw: bytes | None = None) -> None:
        """改写下一次响应（同一替身可逐次切换形态）。

        Args:
            status_code: 回应状态码。
            payload: 回应 JSON 载荷。
            raw: 原始响应体。
        """
        self.status_code = status_code
        self.payload_value = payload
        self.raw = raw

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并按当前脚本返回响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 脚本响应。
        """
        import json as json_module

        from bms_core.core.serialization import normalize_collections

        self.requests.add(request)
        content = self.raw
        if content is None:
            content = json_module.dumps(normalize_collections(self.payload_value), ensure_ascii=False).encode("utf-8")
        return ServiceResponse(status_code=self.status_code, content=content)


class RecordingMetrics(BaseMetrics):
    """记录型指标替身：把 counter / gauge 调用逐条记下（断言指标名与标签）。"""

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self) -> None:
        """初始化三条调用记录清单。"""
        self.counters: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.gauges: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录一次计数器调用。

        Args:
            name: 指标名。
            value: 增量。
            labels: 标签集。
        """
        self.counters.add(
            ConcurrentStableDict({"name": name, "value": value, "labels": ConcurrentStableDict(labels or {})})
        )

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录一次瞬时值调用。

        Args:
            name: 指标名。
            value: 当前值。
            labels: 标签集。
        """
        self.gauges.add(
            ConcurrentStableDict({"name": name, "value": value, "labels": ConcurrentStableDict(labels or {})})
        )

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """记录一次直方图调用。

        Args:
            name: 指标名。
            value: 观测值。
            labels: 标签集。
        """
        self.histograms.add(
            ConcurrentStableDict({"name": name, "value": value, "labels": ConcurrentStableDict(labels or {})})
        )

    def counter_names(self) -> ConcurrentStableList[str]:
        """已记录的计数器指标名（按发生顺序）。

        Returns:
            ConcurrentStableList[str]: 指标名清单。
        """
        return ConcurrentStableList(str(item.get("name", "")) for item in self.counters)

    def counter_labels(self, name: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """取某计数器指标的全部标签集。

        Args:
            name: 指标名。

        Returns:
            ConcurrentStableList[ConcurrentStableDict[str, object]]: 标签集清单。
        """
        result: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        for item in self.counters:
            if item.get("name") != name:
                continue
            labels = item.get("labels")
            if isinstance(labels, ConcurrentStableDict):
                result.add(cast("ConcurrentStableDict[str, object]", labels))
        return result

    def gauge_names(self) -> ConcurrentStableList[str]:
        """已记录的瞬时值指标名（按发生顺序）。

        Returns:
            ConcurrentStableList[str]: 指标名清单。
        """
        return ConcurrentStableList(str(item.get("name", "")) for item in self.gauges)


class ScriptedLock(NullDistributedLock):
    """脚本化分布式锁替身：按序给出取锁结果、可注入续租 / 释放异常。

    为什么需要：装配态锁是 `NullDistributedLock`（`acquire` 恒 `None`），只能覆盖「非 leader 跳过」；
    领导者取得、续租、续租失败重竞争、释放失败兜底这四条分支必须由替身驱动。
    """

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(
        self,
        *,
        tokens: Iterable[str | None] = ("lease-token",),
        extend_result: bool = True,
        fail_actions: Iterable[str] = (),
    ) -> None:
        """初始化。

        Args:
            tokens: `acquire` 依次返回的令牌（耗尽后回落最后一个）。
            extend_result: `extend` 的返回值（续租是否成功）。
            fail_actions: 恒定抛错的动作者集合（`acquire` / `extend` / `release`）。
        """
        self._tokens: ConcurrentStableList[str | None] = ConcurrentStableList(tokens)
        self.extend_result = extend_result
        self._fail_actions: ConcurrentStableSet[str] = ConcurrentStableSet(fail_actions)
        self.acquires: ConcurrentStableList[str] = ConcurrentStableList()
        self.extends: ConcurrentStableList[str] = ConcurrentStableList()
        self.releases: ConcurrentStableList[str] = ConcurrentStableList()

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """按脚本取锁。

        Args:
            key: 锁 key。
            ttl: 锁 TTL。
            wait: 等待时长。

        Returns:
            str | None: 脚本给定的令牌。

        Raises:
            RuntimeError: 脚本要求本次失败（模拟锁服务不可用）。
        """
        del ttl, wait
        self.acquires.add(key)
        if "acquire" in self._fail_actions:
            raise RuntimeError("锁服务不可用（脚本注入）")
        if not self._tokens:
            return None
        if len(self._tokens) > 1:
            return self._tokens.pop(0)
        return self._tokens[0]

    async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
        """按脚本续租。

        Args:
            key: 锁 key。
            token: 锁令牌。
            ttl: 新 TTL。

        Returns:
            bool: 脚本给定的续租结果。

        Raises:
            RuntimeError: 脚本要求本次失败（模拟锁服务不可用）。
        """
        del ttl
        self.extends.add(token)
        if "extend" in self._fail_actions:
            raise RuntimeError("锁服务不可用（脚本注入）")
        return self.extend_result

    async def release(self, key: str, token: str) -> bool:
        """按脚本释放。

        Args:
            key: 锁 key。
            token: 锁令牌。

        Returns:
            bool: 恒 True。

        Raises:
            RuntimeError: 脚本要求本次释放失败。
        """
        del key
        self.releases.add(token)
        if "release" in self._fail_actions:
            raise RuntimeError("锁服务不可用（脚本注入）")
        return True


def unique_branch_id() -> str:
    """派生一个短分支标识（≤16 字符，满足 XA `bqual` 长度约束）。

    Returns:
        str: 形如 `b1a2b3c4` 的分支标识。
    """
    return f"b{uuid.uuid4().hex[:8]}"
