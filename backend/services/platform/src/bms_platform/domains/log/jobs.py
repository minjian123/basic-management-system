"""审计链消费组声明（`audit-chain`）：审计事件 → 分片表链式落库（06_01 / 06_02 / 03_02）。

- 组名 `audit-chain`（装载时补 `[event_consumer].group_prefix` 前缀）；
- `ordered=True`：全组串行（架构 16 §5「强有序组退化为全组串行」），保证同租户 `prev_hash` 衔接不乱序；
- 四类审计事件（操作 / 登录 / 字段级变更 / 开放接口调用）各一条订阅声明，同组消费、链键 `租户:事件类型`；
- 处理器每次启动构造独立实例；写库用平台库短事务（`PLATFORM_DB_KEY`）；
- 哈希链实现按 `[hash_chain].provider` 解析（平台服务缺省置 `sha256`，测试可注入）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import cast

from bms_core.audit.events import DATA_CHANGED_EVENT, LOGIN_LOG_EVENT, OPEN_CALL_EVENT, OPERATION_LOG_EVENT
from bms_core.audit.hashchain import BaseHashChain
from bms_core.audit.sha256 import Sha256HashChain  # 导入即登记 sha256 链插件（零参类自动收集）
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.plugin import resolve_plugin
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import SessionFactory, session_scope
from bms_core.events.base import BatchConsumeOutcome, EventConsumer, EventEnvelope, observe_batch_phase
from bms_core.events.consumer_records import EventConsumerRecord
from bms_core.metrics.base import BaseMetrics
from bms_platform.domains.log.services.writer import AuditLogWriter

__all__ = [
    "AUDIT_CHAIN_GROUP",
    "AuditLogConsumer",
    "event_consumer_records",
    "reset_audit_registry",
]

AUDIT_CHAIN_GROUP = "audit-chain"
"""消费组名（装载时补前缀，如 `bms-audit-chain`）。"""

_AUDIT_EVENTS = (OPERATION_LOG_EVENT, LOGIN_LOG_EVENT, DATA_CHANGED_EVENT, OPEN_CALL_EVENT)
"""审计链组订阅的事件（四类审计日志）。"""

_registry_cache: EngineRegistry | None = None
"""懒建平台库引擎注册表（消费处理器无请求态，与作业监控同口径）。"""

_chain_cache: BaseHashChain | None = None
"""哈希链实例缓存（进程内单例）。"""

_metrics_cache: BaseMetrics | None = None
"""指标器缓存（进程内单例；provider 为空时保持 None）。"""

_metrics_resolved = False
"""指标器是否已解析（区分「未解析」与「解析为空」）。"""


def _audit_registry() -> EngineRegistry:
    """取（懒建）平台库引擎注册表。

    Returns:
        EngineRegistry: 引擎注册表。
    """
    global _registry_cache
    if _registry_cache is None:
        _registry_cache = EngineRegistry(EngineFactory(get_settings()))
    return _registry_cache


def _hash_chain() -> BaseHashChain:
    """解析哈希链实现（`[hash_chain].provider`；缺省回落 null）。

    Returns:
        BaseHashChain: 哈希链实例。
    """
    global _chain_cache
    if _chain_cache is None:
        settings = get_settings()
        _chain_cache = cast(
            "BaseHashChain",
            resolve_plugin(
                "hash_chain",
                settings.hash_chain.provider or Sha256HashChain.plugin_name,
                expected_version=BaseHashChain.contract_version,
            ),
        )
    return _chain_cache


def reset_audit_registry() -> None:
    """清空懒建注册表、链与指标器缓存（测试隔离用）。"""
    global _registry_cache, _chain_cache, _metrics_cache, _metrics_resolved
    _registry_cache = None
    _chain_cache = None
    _metrics_cache = None
    _metrics_resolved = False


def _metrics() -> BaseMetrics | None:
    """解析查询用指标器（`[metrics].provider`；空串 = 不记指标）。

    Returns:
        BaseMetrics | None: 指标器实例；未配置返回 None。
    """
    global _metrics_cache, _metrics_resolved
    if not _metrics_resolved:
        provider = get_settings().metrics.provider
        _metrics_cache = (
            cast(
                "BaseMetrics",
                resolve_plugin("metrics", provider, expected_version=BaseMetrics.contract_version),
            )
            if provider
            else None
        )
        _metrics_resolved = True
    return _metrics_cache


class AuditLogConsumer(EventConsumer):
    """单事件处理器：把一条审计事件写入对应分片表。"""

    def __init__(self, event_type: str) -> None:
        """初始化。

        Args:
            event_type: 订阅的事件类型。
        """
        self._event_type = event_type

    @property
    def event_type(self) -> str:
        """事件类型（订阅主题）。

        Returns:
            str: 事件类型。
        """
        return self._event_type

    async def consume(self, event: EventEnvelope) -> None:
        """消费一条审计事件（同事务内建表兜底 + 链计算 + 写入）。

        Args:
            event: 审计事件信封。
        """
        async with (
            session_scope(_audit_registry(), db_key=PLATFORM_DB_KEY, factory=SessionFactory()) as session,
            session.begin(),
        ):
            await AuditLogWriter(session, _hash_chain(), metrics=_metrics()).write(event)

    async def consume_batch(
        self, events: ConcurrentStableList[EventEnvelope]
    ) -> ConcurrentStableList[BatchConsumeOutcome]:
        """批量消费（一批一个事务：每链一次链尾查询 + 内存衔接 + 批量插入）。

        Args:
            events: 同一链键内按拉取顺序排列的事件。

        Returns:
            ConcurrentStableList[BatchConsumeOutcome]: 与入参等长的逐条结果。
        """
        started = time.perf_counter()
        try:
            async with (
                session_scope(_audit_registry(), db_key=PLATFORM_DB_KEY, factory=SessionFactory()) as session,
                session.begin(),
            ):
                return await AuditLogWriter(session, _hash_chain(), metrics=_metrics()).write_batch(events)
        finally:
            observe_batch_phase("commit", time.perf_counter() - started)


def _audit_chain_key(event: EventEnvelope) -> str:
    """审计链键：租户 + 事件类型（每个事件类型对应一张分片表，故等价于「租户 × 日志类型」）。

    Args:
        event: 审计事件信封。

    Returns:
        str: 链键（同键串行追加，跨键并行）。
    """
    return f"{event.tenant_id or 'global'}:{event.event_type}"


def event_consumer_records() -> ConcurrentStableList[EventConsumerRecord]:
    """平台自持的审计链消费组声明（四类事件各一条记录）。

    Returns:
        ConcurrentStableList[EventConsumerRecord]: 消费组声明。
    """
    records: ConcurrentStableList[EventConsumerRecord] = ConcurrentStableList()
    for event_type in _AUDIT_EVENTS:
        records.add(
            EventConsumerRecord(
                consumer=AUDIT_CHAIN_GROUP,
                event_type=event_type,
                handler_factory=_factory(event_type),
                ordered=True,
                chain_key=_audit_chain_key,
                description=f"审计链落库：{event_type} → 按月分片 + 哈希链",
            )
        )
    return records


def _factory(event_type: str) -> Callable[[], AuditLogConsumer]:
    """构造处理器工厂（每次返回独立实例）。

    Args:
        event_type: 订阅的事件类型。

    Returns:
        Callable[[], AuditLogConsumer]: 零参工厂。
    """

    def _build() -> AuditLogConsumer:
        return AuditLogConsumer(event_type)

    return _build
