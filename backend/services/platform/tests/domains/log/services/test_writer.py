"""审计日志链写入器（Kiwi 3239）：三类事件落分片、幂等、毒消息与批量衔接。

口径（06_01 / 06_02）：
- **分片键 = 写入时刻**：`clock()` 缺省当前 UTC，事件时间另存 `occurred_at`（延迟事件不会插进旧月）；
- **链序按租户**：`prev_hash` 取更早分片同租户末条，无则 `GENESIS_HASH`——故 `tenant_id` 是链分组键，
  两个用例共用一个租户键会让并发写入各自读到同一 `prev_hash`；
- **幂等**：同分片内 `event_id` 已存在即跳过（返回 False / 批量 `skipped`）；
- **毒消息**：必填字段缺失或类型非法一律 `EventConsumeError`（消费侧转不可重试失败）。

分片表由**初始化通道**建好（当月 + 次月），本文件只做 DML，不触发运行期建表。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import pytest

from bms_core.audit.hashchain import GENESIS_HASH
from bms_core.audit.observability import GLOBAL_TENANT_LABEL, METRIC_AUDIT_WRITE
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import EventConsumeError
from bms_core.events.base import EventEnvelope
from bms_platform.domains.log.schema import (
    LOG_TYPE_DATA_AUDIT,
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPERATION,
)
from bms_platform.domains.log.services.writer import AuditLogWriter, parse_occurred_at
from tests_support.cases import PlatformDbCase
from tests_support.log import (
    current_month,
    data_audit_event,
    login_event,
    month_pair,
    operation_event,
    raw_event,
    shard_rows,
    utc_now,
)
from tests_support.metrics import RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3239)


class _WriterCase(PlatformDbCase):
    """写入器用例公共构造（平台库会话 + 真哈希链 + 命名空间租户键）。"""

    def tenant_id(self) -> int:
        """本用例日志行的租户主键（= 链分组键，命名空间派生）。"""
        return self.user_id()

    def writer(
        self,
        *,
        metrics: RecordingMetrics | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> AuditLogWriter:
        """构造写入器。

        Args:
            metrics: 指标器（None = 不记容量指标）。
            clock: 写入时钟（None = 缺省当前 UTC）。

        Returns:
            AuditLogWriter: 写入器实例。
        """
        if clock is None:
            return AuditLogWriter(self.session, Sha256HashChain(), metrics=metrics)
        return AuditLogWriter(self.session, Sha256HashChain(), clock=clock, metrics=metrics)

    async def rows(self, log_type: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """取本用例租户在当前分片内的行。"""
        return await shard_rows(self.session, log_type, current_month(), tenant_id=self.tenant_id())


class TestWriteDispatch(_WriterCase):
    """三类事件的分派与落库。"""

    async def test_unknown_event_type_rejected(self) -> None:
        """未知事件类型按毒消息拒绝。"""
        with pytest.raises(EventConsumeError):
            await self.writer().write(raw_event("sys.unknown.event", event_id="evt-unknown"))

    async def test_operation_event_appends_row(self) -> None:
        """操作日志：字段映射、链头哈希、写入时间回填。"""
        event = operation_event(
            event_id=self.slug("evt-op"),
            tenant_id=self.tenant_id(),
            module=self.slug("mod"),
            action=self.slug("act"),
            path=f"/api/v1/{self.slug('p')}",
            status=201,
            user_id=self.tenant_id(),
            username=self.slug("user"),
            query="a=1",
            params='{"b":2}',
            ip="10.0.0.1",
            user_agent="pytest",
            cost_time="15",
            occurred_at=utc_now() - timedelta(minutes=1),
        )

        written = await self.writer().write(event)
        rows = await self.rows(LOG_TYPE_OPERATION)

        assert written is True
        assert len(list(rows)) == 1
        row = rows[0]
        assert row["event_id"] == event.event_id
        assert row["module"] == event.payload["module"]
        assert row["action"] == event.payload["action"]
        assert row["status"] == 201
        assert row["cost_time"] == 15
        assert row["tenant_id"] == self.tenant_id()
        assert row["prev_hash"] == GENESIS_HASH
        assert row["created_at"] is not None

    async def test_login_event_appends_row(self) -> None:
        """登录日志：失败原因与客户端信息落库。"""
        event = login_event(
            event_id=self.slug("evt-login"),
            tenant_id=self.tenant_id(),
            username=self.slug("login"),
            status="failed",
            fail_reason="口令错误",
            ip="10.0.0.2",
            user_agent="pytest",
        )

        written = await self.writer().write(event)
        rows = await self.rows(LOG_TYPE_LOGIN)

        assert written is True
        assert len(list(rows)) == 1
        assert rows[0]["fail_reason"] == "口令错误"
        assert rows[0]["status"] == "failed"

    async def test_data_audit_event_appends_row(self) -> None:
        """字段级变更：源表 / 字段 / 行主键 / 域键（超长按 64 截断）。"""
        long_domain = self.slug("dom") + "-" + "x" * 80
        event = data_audit_event(
            event_id=self.slug("evt-data"),
            tenant_id=self.tenant_id(),
            table=self.slug("tbl"),
            field="name",
            model_id="1800000000000000123",
            old_value="旧",
            new_value="新",
            operator_id=self.tenant_id(),
            domain_key=long_domain,
        )

        written = await self.writer().write(event)
        rows = await self.rows(LOG_TYPE_DATA_AUDIT)

        assert written is True
        assert len(list(rows)) == 1
        assert rows[0]["record_id"] == 1800000000000000123
        assert rows[0]["domain_key"] == long_domain[:64]

    async def test_duplicate_event_id_skipped(self) -> None:
        """同分片内同 `event_id` 第二次写入跳过（幂等兜底）。"""
        event = operation_event(event_id=self.slug("evt-dup"), tenant_id=self.tenant_id(), module=self.slug("m"))
        writer = self.writer()

        first = await writer.write(event)
        second = await writer.write(event)
        rows = await self.rows(LOG_TYPE_OPERATION)

        assert first is True
        assert second is False
        assert len(list(rows)) == 1

    @pytest.mark.parametrize(
        "event_type",
        ["sys.operation.logged", "sys.login.logged", "sys.data.changed"],
    )
    async def test_write_requires_event_id(self, event_type: str) -> None:
        """三类写入都要求信封带 `event_id`（缺即毒消息）。"""
        with pytest.raises(EventConsumeError):
            await self.writer().write(raw_event(event_type))

    async def test_duplicate_login_and_data_audit_skipped(self) -> None:
        """登录 / 字段级变更同样按 `event_id` 幂等跳过。"""
        writer = self.writer()
        login = login_event(event_id=self.slug("evt-dup-login"), tenant_id=self.tenant_id(), username=self.slug("u"))
        audit = data_audit_event(event_id=self.slug("evt-dup-data"), tenant_id=self.tenant_id(), table=self.slug("t"))

        assert await writer.write(login) is True
        assert await writer.write(login) is False
        assert await writer.write(audit) is True
        assert await writer.write(audit) is False

    async def test_chain_continues_within_tenant(self) -> None:
        """同租户第二条的 `prev_hash` 等于第一条的 `record_hash`。"""
        writer = self.writer()
        first_event = operation_event(event_id=self.slug("evt-c1"), tenant_id=self.tenant_id(), module=self.slug("m"))
        second_event = operation_event(event_id=self.slug("evt-c2"), tenant_id=self.tenant_id(), module=self.slug("m"))

        await writer.write(first_event)
        await writer.write(second_event)
        rows = await self.rows(LOG_TYPE_OPERATION)

        assert len(list(rows)) == 2
        assert rows[1]["prev_hash"] == rows[0]["record_hash"]


class TestRowConstruction(_WriterCase):
    """行值构造（公开构造器）与毒消息拒绝。"""

    async def test_operation_row_missing_event_id(self) -> None:
        """缺 `event_id` 即毒消息。"""
        with pytest.raises(EventConsumeError):
            self.writer().operation_row(raw_event("sys.operation.logged"))

    @pytest.mark.parametrize("missing", ["module", "action", "method", "path", "status"])
    async def test_operation_row_requires_core_fields(self, missing: str) -> None:
        """模块 / 动作 / 方法 / 路径 / 状态任一缺失即毒消息。"""
        payload = {
            "module": "m",
            "action": "a",
            "method": "GET",
            "path": "/p",
            "status": 200,
            "event_id": "e",
        }
        payload.pop(missing)
        event = raw_event("sys.operation.logged", event_id="evt-poison")
        for key, value in payload.items():
            event.payload.set(key, value)

        with pytest.raises(EventConsumeError):
            self.writer().operation_row(event)

    async def test_operation_row_optional_fields(self) -> None:
        """可选字段：空串转 None、字符串数字转整型、查询串映射 `query`。"""
        event = operation_event(
            event_id="evt-op-row",
            tenant_id=str(self.tenant_id()),
            module="m",
            action="a",
            path="/p",
            status="500",
            user_id=str(self.tenant_id()),
            username="",
            query="q=1",
            ip="",
            cost_time="7",
            error_msg="失败",
        )

        values, tenant_id = self.writer().operation_row(event)

        assert tenant_id == self.tenant_id()
        assert values["status"] == 500
        assert values["user_id"] == self.tenant_id()
        assert values["username"] is None
        assert values["query_params"] == "q=1"
        assert values["ip"] is None
        assert values["cost_time"] == 7
        assert values["error_msg"] == "失败"

    async def test_operation_row_rejects_non_integer_status(self) -> None:
        """状态无法转整型即毒消息（消费侧不可重试）。"""
        event = operation_event(event_id="evt-bad-status", status="oops")

        with pytest.raises(EventConsumeError):
            self.writer().operation_row(event)

    async def test_login_row_missing_event_id_and_fields(self) -> None:
        """缺 `event_id` / 登录名 / 结果任一即毒消息。"""
        writer = self.writer()
        with pytest.raises(EventConsumeError):
            writer.login_row(raw_event("sys.login.logged"))
        for missing in ("username", "status"):
            event = login_event(event_id="evt-login-poison", username="u", status="success")
            event.payload.pop(missing)
            with pytest.raises(EventConsumeError):
                writer.login_row(event)

    async def test_login_row_optional_fields(self) -> None:
        """可选字段为空时落 None。"""
        event = login_event(event_id="evt-login-row", ip="", user_agent="", fail_reason="")

        values, tenant_id = self.writer().login_row(event)

        assert tenant_id is None
        assert values["ip"] is None
        assert values["user_agent"] is None
        assert values["fail_reason"] is None

    async def test_data_audit_row_missing_event_id_and_fields(self) -> None:
        """缺 `event_id` / 表名 / 字段任一即毒消息。"""
        writer = self.writer()
        with pytest.raises(EventConsumeError):
            writer.data_audit_row(raw_event("sys.data.changed"))
        for missing in ("table", "field"):
            event = data_audit_event(event_id="evt-data-poison")
            event.payload.pop(missing)
            with pytest.raises(EventConsumeError):
                writer.data_audit_row(event)

    async def test_data_audit_row_defaults_domain_key(self) -> None:
        """未给业务域键时落 `unknown`；行主键缺省为 None。"""
        event = data_audit_event(event_id="evt-data-row", model_id=None, domain_key=None)

        values, _tenant = self.writer().data_audit_row(event)

        assert values["domain_key"] == "unknown"
        assert values["record_id"] is None

    async def test_occurred_at_defaults_to_now(self) -> None:
        """信封无发生时间时取当前 UTC（naive）。"""
        occurred = parse_occurred_at(raw_event("sys.operation.logged"))

        assert occurred.tzinfo is None
        assert abs((utc_now() - occurred).total_seconds()) < 60

    async def test_occurred_at_normalizes_timezone(self) -> None:
        """带时区的发生时间归一到 UTC naive（+08:00 的 20:00 记为 12:00）。"""
        offset = datetime(2026, 12, 2, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))

        normalized = parse_occurred_at(raw_event("sys.operation.logged", occurred_at=offset))

        assert normalized == datetime(2026, 12, 2, 12, 0, 0)
        assert normalized.tzinfo is None

    async def test_injected_clock_sets_created_at(self) -> None:
        """注入时钟：`created_at` 取时钟值（同月内，分片表已由初始化通道建好）。"""
        pinned = utc_now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

        await self.writer(clock=lambda: pinned).write(
            operation_event(event_id=self.slug("evt-clock"), tenant_id=self.tenant_id(), module=self.slug("m"))
        )
        rows = await self.rows(LOG_TYPE_OPERATION)

        assert rows[0]["created_at"] == pinned


class TestBatchWrite(_WriterCase):
    """批量写入（一次链尾查询 + 内存衔接 + 批量插入）。"""

    async def test_batch_mixed_outcomes(self) -> None:
        """成功 / 幂等跳过 / 未知类型 / 毒消息四态各自归类。"""
        writer = self.writer()
        duplicate = operation_event(event_id=self.slug("evt-b-dup"), tenant_id=self.tenant_id(), module=self.slug("m"))
        await writer.write(duplicate)
        poison = operation_event(event_id=self.slug("evt-b-poison"), tenant_id=self.tenant_id())
        poison.payload.pop("module")
        events = ConcurrentStableList[EventEnvelope](
            (
                operation_event(event_id=self.slug("evt-b-new"), tenant_id=self.tenant_id(), module=self.slug("m")),
                duplicate,
                raw_event("sys.unknown.event", event_id=self.slug("evt-b-unknown")),
                poison,
            )
        )

        outcomes = await writer.write_batch(events)

        assert [outcome.kind for outcome in outcomes] == ["succeeded", "skipped", "failed", "failed"]
        assert outcomes[2].retryable is False
        assert outcomes[3].error is not None
        rows = await self.rows(LOG_TYPE_OPERATION)
        assert {row["event_id"] for row in rows} >= {events[0].event_id, duplicate.event_id}

    async def test_batch_skips_repeated_event_in_same_batch(self) -> None:
        """同批次内重复 `event_id`：第一条成功、第二条跳过（内存去重集）。"""
        event_id = self.slug("evt-repeat")
        events = ConcurrentStableList[EventEnvelope](
            (
                login_event(event_id=event_id, tenant_id=self.tenant_id(), username=self.slug("u")),
                login_event(event_id=event_id, tenant_id=self.tenant_id(), username=self.slug("u")),
            )
        )

        outcomes = await self.writer().write_batch(events)

        assert [outcome.kind for outcome in outcomes] == ["succeeded", "skipped"]
        assert len(list(await self.rows(LOG_TYPE_LOGIN))) == 1

    async def test_batch_chains_and_groups_by_tenant(self) -> None:
        """批量内同租户按顺序衔接，且三类事件分别落表。"""
        tenant = self.tenant_id()
        events = ConcurrentStableList[EventEnvelope](
            (
                operation_event(event_id=self.slug("evt-g1"), tenant_id=tenant, module=self.slug("m")),
                data_audit_event(event_id=self.slug("evt-g2"), tenant_id=tenant, table=self.slug("t")),
                operation_event(event_id=self.slug("evt-g3"), tenant_id=tenant, module=self.slug("m")),
            )
        )

        outcomes = await self.writer().write_batch(events)
        operation_rows = await self.rows(LOG_TYPE_OPERATION)
        audit_rows = await self.rows(LOG_TYPE_DATA_AUDIT)

        assert [outcome.kind for outcome in outcomes] == ["succeeded", "succeeded", "succeeded"]
        assert len(list(operation_rows)) == 2
        assert operation_rows[1]["prev_hash"] == operation_rows[0]["record_hash"]
        assert len(list(audit_rows)) == 1

    async def test_batch_month_boundary_chains_across_months(self) -> None:
        """跨月边界：本批统一月份；下一批首条链头取上月同租户末条。"""
        current, following = month_pair()
        current_clock = datetime(int(current[:4]), int(current[4:]), 15, 12, 0, 0)
        next_clock = datetime(int(following[:4]), int(following[4:]), 15, 12, 0, 0)
        tenant = self.tenant_id()
        first = operation_event(event_id=self.slug("evt-mb1"), tenant_id=tenant, module=self.slug("m"))
        second = operation_event(event_id=self.slug("evt-mb2"), tenant_id=tenant, module=self.slug("m"))

        first_outcomes = await self.writer(clock=lambda: current_clock).write_batch(
            ConcurrentStableList[EventEnvelope]([first])
        )
        second_outcomes = await self.writer(clock=lambda: next_clock).write_batch(
            ConcurrentStableList[EventEnvelope]([second])
        )
        rows_current = await shard_rows(self.session, LOG_TYPE_OPERATION, current, tenant_id=tenant)
        rows_next = await shard_rows(self.session, LOG_TYPE_OPERATION, following, tenant_id=tenant)

        assert [outcome.kind for outcome in first_outcomes] == ["succeeded"]
        assert [outcome.kind for outcome in second_outcomes] == ["succeeded"]
        assert len(list(rows_current)) == 1
        assert len(list(rows_next)) == 1
        assert rows_next[0]["prev_hash"] == rows_current[0]["record_hash"]

    async def test_batch_metrics_use_tenant_labels(self) -> None:
        """批量写入记容量指标：有租户取租户字符串，平台级取 `global`。"""
        metrics = RecordingMetrics()
        tenant = self.tenant_id()
        events = ConcurrentStableList[EventEnvelope](
            (
                login_event(event_id=self.slug("evt-m1"), tenant_id=tenant, username=self.slug("u")),
                login_event(event_id=self.slug("evt-m2"), tenant_id=None, username=self.slug("u2")),
            )
        )

        await self.writer(metrics=metrics).write_batch(events)
        labels = metrics.labels_of(METRIC_AUDIT_WRITE)

        assert labels[0] == {"log_type": LOG_TYPE_LOGIN, "tenant": str(tenant)}
        assert labels[1] == {"log_type": LOG_TYPE_LOGIN, "tenant": GLOBAL_TENANT_LABEL}

    async def test_single_write_metrics(self) -> None:
        """单条写入同样记容量指标（租户标签为字符串）。"""
        metrics = RecordingMetrics()

        await self.writer(metrics=metrics).write(
            operation_event(event_id=self.slug("evt-single-m"), tenant_id=self.tenant_id(), module=self.slug("m"))
        )
        labels = metrics.labels_of(METRIC_AUDIT_WRITE)

        assert list(labels) == [{"log_type": LOG_TYPE_OPERATION, "tenant": str(self.tenant_id())}]
