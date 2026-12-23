"""审计链消费组声明与处理器（Kiwi 3235）：三条事件、强有序、链键与真落分片。

口径（06_01 / 06_02）：
- 组名 `audit-chain`（装载时补 `[event_consumer].group_prefix` 前缀）；`ordered=True` 让全组串行，
  保证同租户 `prev_hash` 衔接不乱序；
- **链键 = 租户 + 事件类型**（每个事件类型对应一张分片表，故等价于「租户 × 日志类型」）；
- 处理器每次启动构造独立实例；写库用平台库短事务（`PLATFORM_DB_KEY`）；
- 哈希链实现与指标器按配置解析并**进程内缓存**，用例收尾必须调 `reset_audit_registry()` 复位，
  否则同进程后续用例会沿用上一例的引擎注册表。
"""

# pyright: reportPrivateUsage=false
# 理由：懒建注册表 / 哈希链 / 指标器缓存与链键都是本模块私有助手，直调是覆盖「懒建 + 复位」两态
# 与链键分支的唯一合法手段（口径同第 63 批作业用例）。

from __future__ import annotations

import pytest

from bms_core.audit.events import (
    DATA_CHANGED_EVENT,
    LOGIN_LOG_EVENT,
    OPEN_CALL_EVENT,
    OPERATION_LOG_EVENT,
)
from bms_core.audit.hashchain import BaseHashChain
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.events.base import EventEnvelope
from bms_core.metrics.base import BaseMetrics
from bms_platform.domains.log.jobs import (
    AUDIT_CHAIN_GROUP,
    AuditLogConsumer,
    _audit_chain_key,
    _audit_registry,
    _hash_chain,
    _metrics,
    event_consumer_records,
    reset_audit_registry,
)
from tests_support.cases import PlatformDbCase
from tests_support.log import current_month, login_event, operation_event, raw_event, shard_rows

pytestmark = pytest.mark.kiwi_id(3235)


class _JobsCase(PlatformDbCase):
    """作业用例公共构造（每例前后复位懒建缓存）。"""

    def tenant_id(self) -> int:
        """本用例日志行的租户主键（链分组键）。"""
        return self.user_id()

    async def setup_layer(self) -> None:
        """前置：清掉上一例可能残留的懒建缓存。"""
        await super().setup_layer()
        reset_audit_registry()

    async def cleanup_layer(self) -> None:
        """后置：复位缓存（引擎注册表进程内单例，跨用例会带到别的库）。"""
        reset_audit_registry()
        await super().cleanup_layer()

    async def rows(self, log_type: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """取本用例租户在当前分片内的行（先结束本地事务，读到他会话已提交的行）。"""
        await self.session.commit()
        return await shard_rows(self.session, log_type, current_month(), tenant_id=self.tenant_id())


class TestConsumerRecords(_JobsCase):
    """消费组声明。"""

    async def test_declares_three_events_in_order(self) -> None:
        """四类事件各一条记录，组名与强有序一致。"""
        records = event_consumer_records()

        assert [record.event_type for record in records] == [
            OPERATION_LOG_EVENT,
            LOGIN_LOG_EVENT,
            DATA_CHANGED_EVENT,
            OPEN_CALL_EVENT,
        ]
        assert {record.consumer for record in records} == {AUDIT_CHAIN_GROUP}
        assert all(record.ordered is True for record in records)

    async def test_chain_key_covers_tenant_and_global(self) -> None:
        """链键 = 租户（无租户落 `global`）+ 事件类型。"""
        tenant = str(self.tenant_id())
        with_tenant = raw_event(OPERATION_LOG_EVENT, event_id="evt-key", tenant_id=tenant)
        without_tenant = raw_event(OPERATION_LOG_EVENT, event_id="evt-key-global")

        assert _audit_chain_key(with_tenant) == f"{tenant}:{OPERATION_LOG_EVENT}"
        assert _audit_chain_key(without_tenant) == f"global:{OPERATION_LOG_EVENT}"

    async def test_chain_key_separates_audit_types(self) -> None:
        """同租户审计事件分别映射到独立链键（等价租户 × 日志类型）。"""
        tenant = str(self.tenant_id())
        events = (
            raw_event(OPERATION_LOG_EVENT, event_id="evt-op-key", tenant_id=tenant),
            raw_event(LOGIN_LOG_EVENT, event_id="evt-login-key", tenant_id=tenant),
            raw_event(DATA_CHANGED_EVENT, event_id="evt-data-key", tenant_id=tenant),
        )

        keys = [_audit_chain_key(event) for event in events]

        assert keys == [
            f"{tenant}:{OPERATION_LOG_EVENT}",
            f"{tenant}:{LOGIN_LOG_EVENT}",
            f"{tenant}:{DATA_CHANGED_EVENT}",
        ]

    async def test_handler_factory_returns_independent_instances(self) -> None:
        """工厂每次返回独立实例，事件类型与记录一致，链键与描述可用。"""
        records = event_consumer_records()
        event = raw_event(OPERATION_LOG_EVENT, event_id="evt-chain")

        first = records[0].handler_factory()
        second = records[0].handler_factory()

        assert isinstance(first, AuditLogConsumer)
        assert first is not second
        assert first.event_type == OPERATION_LOG_EVENT
        assert "按月分片" in records[0].description
        chain_key = records[0].chain_key
        assert chain_key is not None
        assert chain_key(event) == f"global:{OPERATION_LOG_EVENT}"


class TestConsumerConsume(_JobsCase):
    """处理器真消费（平台库短事务）。"""

    async def test_consume_writes_row(self) -> None:
        """单条消费落分片；事件类型即订阅类型。"""
        event = operation_event(
            event_id=self.slug("job-single"),
            tenant_id=self.tenant_id(),
            module=self.slug("mod"),
            user_id=self.tenant_id(),
        )
        consumer = AuditLogConsumer(OPERATION_LOG_EVENT)

        await consumer.consume(event)
        rows = await self.rows("operation")

        assert consumer.event_type == OPERATION_LOG_EVENT
        assert [row["event_id"] for row in rows] == [self.slug("job-single")]

    async def test_consume_batch_returns_outcomes(self) -> None:
        """批量消费：等长结果逐条成功，且一次写入两行。"""
        consumer = AuditLogConsumer(LOGIN_LOG_EVENT)
        events = ConcurrentStableList[EventEnvelope](
            (
                login_event(event_id=self.slug("job-b1"), tenant_id=self.tenant_id(), username=self.slug("u")),
                login_event(event_id=self.slug("job-b2"), tenant_id=self.tenant_id(), username=self.slug("u")),
            )
        )

        outcomes = await consumer.consume_batch(events)
        rows = await self.rows("login")

        assert [outcome.kind for outcome in outcomes] == ["succeeded", "succeeded"]
        assert {row["event_id"] for row in rows} >= {self.slug("job-b1"), self.slug("job-b2")}

    async def test_consume_batch_rolls_back_on_failure(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """批量写入异常整批回滚：一条不落库，异常上抛由运行时按条重试。"""
        consumer = AuditLogConsumer(LOGIN_LOG_EVENT)
        events = ConcurrentStableList[EventEnvelope](
            (
                login_event(event_id=self.slug("job-rb1"), tenant_id=self.tenant_id(), username=self.slug("u")),
                login_event(event_id=self.slug("job-rb2"), tenant_id=self.tenant_id(), username=self.slug("u")),
            )
        )

        async def _insert_fails(self: object, *args: object, **kwargs: object) -> None:
            raise RuntimeError("插入失败")

        monkeypatch.setattr(LogShardRepository, "insert_many", _insert_fails)
        with pytest.raises(RuntimeError, match="插入失败"):
            await consumer.consume_batch(events)

        assert list(await self.rows("login")) == []


class TestLazyCaches(_JobsCase):
    """懒建缓存与复位。"""

    async def test_registry_is_cached_until_reset(self) -> None:
        """引擎注册表懒建一次；复位后重建出新的实例。"""
        first = _audit_registry()
        second = _audit_registry()

        reset_audit_registry()
        rebuilt = _audit_registry()

        assert first is second
        assert rebuilt is not first

    async def test_hash_chain_is_cached_until_reset(self) -> None:
        """哈希链进程内单例；复位后再取仍是可用实现（插件实例由注册表缓存）。"""
        first = _hash_chain()
        second = _hash_chain()

        reset_audit_registry()
        rebuilt = _hash_chain()

        assert isinstance(first, BaseHashChain)
        assert first is second
        assert isinstance(rebuilt, BaseHashChain)

    async def test_metrics_resolved_once(self) -> None:
        """指标器只解析一次：缓存命中返回同一结果（装配态 provider 为空 ⇒ None）。"""
        first = _metrics()
        second = _metrics()

        assert first is second
        assert isinstance(first, BaseMetrics) or first is None
