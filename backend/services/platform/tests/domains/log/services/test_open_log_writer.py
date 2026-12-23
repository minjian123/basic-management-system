"""开放调用审计事件落库写入测试（阶段十 03_02；Kiwi 3625）。

覆盖：
- `AuditLogWriter.write_open`：事件映射到 `sys_open_log` 分片（字段 / 链首哈希 / 截断 / 可选字段为空 /
  `client_id` 空串合法）；
- 幂等（同 `event_id` 跳过）、毒消息（缺 `event_id` / 必填字段缺失或非法 / `status` 非数值）；
- `write_batch` 混合事件（open + 操作 + 批内重复 + 毒消息 + 未知类型）逐条结果；
- 平台 `audit-chain` 消费组声明含 `open.call.logged` 第 4 条（同组强有序、链键可用）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from bms_core.audit.events import OPEN_CALL_EVENT, build_open_call_event
from bms_core.audit.hashchain import GENESIS_HASH
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import EventConsumeError
from bms_core.events.base import EventEnvelope
from bms_platform.domains.log.jobs import AUDIT_CHAIN_GROUP, event_consumer_records
from bms_platform.domains.log.schema import LOG_TYPE_OPEN
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformDbCase
from tests_support.log import current_month, operation_event, raw_event, shard_rows, utc_now

pytestmark = pytest.mark.kiwi_id(3625)


def _open_event(
    *,
    event_id: str,
    tenant_id: int | None,
    client_id: str = "client-a",
    method: str = "POST",
    path: str = "/api/open/v1/demo",
    ip: str = "10.0.0.1",
    status: int = 200,
    cost_time: int = 12,
    error_code: str = "",
    error_msg: str = "",
    occurred_at: datetime | None = None,
) -> EventEnvelope:
    """构造一条开放调用审计事件。"""
    return build_open_call_event(
        event_id=event_id,
        tenant_id=None if tenant_id is None else str(tenant_id),
        client_id=client_id,
        method=method,
        path=path,
        ip=ip,
        status=status,
        cost_time=cost_time,
        error_code=error_code,
        error_msg=error_msg,
        occurred_at=occurred_at or utc_now(),
    )


class _OpenWriterCase(PlatformDbCase):
    """写入器用例公共构造。"""

    def tenant_id(self) -> int:
        """本用例租户主键（链分组键，命名空间派生）。"""
        return self.user_id()

    def writer(self, *, clock: datetime | None = None) -> AuditLogWriter:
        """构造写入器（固定时钟供跨月场景注入）。"""
        return AuditLogWriter(self.session, Sha256HashChain(), clock=(lambda: clock) if clock else (lambda: utc_now()))


class TestWriteOpen(_OpenWriterCase):
    """`write_open` 行映射 / 截断 / 可选字段 / 幂等。"""

    async def test_write_maps_fields_and_genesis_hash(self) -> None:
        """首条事件落分片：字段齐备、链首 `prev_hash` 为创世哈希、`record_hash` 已计算。"""
        tenant = self.tenant_id()
        event_id = self.slug("evt_ok")
        event = _open_event(
            event_id=event_id,
            tenant_id=tenant,
            status=403,
            error_code="81106",
            error_msg="未授予所需授权范围",
        )

        written = await self.writer().write(event)
        await self.session.commit()
        rows = await shard_rows(self.session, LOG_TYPE_OPEN, current_month(), tenant_id=tenant)

        assert written is True
        row = next(item for item in rows if item.get("event_id") == event_id)
        assert row.get("tenant_id") == tenant
        assert row.get("client_id") == "client-a"
        assert row.get("method") == "POST"
        assert row.get("path") == "/api/open/v1/demo"
        assert row.get("ip") == "10.0.0.1"
        assert row.get("status") == 403
        assert row.get("cost_time") == 12
        assert row.get("error_code") == "81106"
        assert row.get("error_msg") == "未授予所需授权范围"
        assert row.get("prev_hash") == GENESIS_HASH
        assert len(str(row.get("record_hash"))) == 64
        assert row.get("occurred_at") is not None
        assert row.get("created_at") is not None

    async def test_duplicate_event_skipped(self) -> None:
        """同 `event_id` 重复写入返回 False 且不新增行。"""
        tenant = self.tenant_id()
        event_id = self.slug("evt_dup")
        event = _open_event(event_id=event_id, tenant_id=tenant)
        writer = self.writer()
        assert await writer.write(event) is True
        assert await writer.write(event) is False
        await self.session.commit()
        rows = await shard_rows(self.session, LOG_TYPE_OPEN, current_month(), tenant_id=tenant)

        assert len([item for item in rows if item.get("event_id") == event_id]) == 1

    async def test_too_long_fields_clipped(self) -> None:
        """超长字段按列宽截断（client_id 64 / method 8 / path 512 / ip 64 / error_code 16 / error_msg 512）。"""
        tenant = self.tenant_id()
        event_id = self.slug("evt_clip")
        event = build_open_call_event(
            event_id=event_id,
            tenant_id=str(tenant),
            client_id="c" * 80,
            method="POSTPOSTPOST",
            path="/" + "p" * 600,
            ip="i" * 90,
            status=400,
            cost_time=1,
            error_code="e" * 20,
            error_msg="m" * 600,
            occurred_at=utc_now(),
        )

        assert await self.writer().write(event) is True
        await self.session.commit()
        rows = await shard_rows(self.session, LOG_TYPE_OPEN, current_month(), tenant_id=tenant)
        row = next(item for item in rows if item.get("event_id") == event_id)

        assert len(str(row.get("client_id"))) == 64
        assert len(str(row.get("method"))) == 8
        assert len(str(row.get("path"))) == 512
        assert len(str(row.get("ip"))) == 64
        assert len(str(row.get("error_code"))) == 16
        assert len(str(row.get("error_msg"))) == 512

    async def test_empty_client_id_and_absent_optional_fields(self) -> None:
        """`client_id` 空串合法；可选字段缺失或空串落 NULL（`ip` / `cost_time` / 错误码等）。"""
        tenant = self.tenant_id()
        event_id = self.slug("evt_min")
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"client_id": "", "method": "GET", "path": "/api/open/token", "status": 401}
        )
        event = raw_event(
            OPEN_CALL_EVENT,
            payload,
            event_id=event_id,
            tenant_id=str(tenant),
            occurred_at=utc_now(),
        )

        assert await self.writer().write(event) is True
        await self.session.commit()
        rows = await shard_rows(self.session, LOG_TYPE_OPEN, current_month(), tenant_id=tenant)
        row = next(item for item in rows if item.get("event_id") == event_id)

        assert row.get("client_id") == ""
        assert row.get("ip") is None
        assert row.get("cost_time") is None
        assert row.get("error_code") is None
        assert row.get("error_msg") is None

    async def test_global_chain_row_when_tenant_absent(self) -> None:
        """载荷与信封均无租户时行值为平台级链（`tenant_id` 为空；共享库不落 global 行避免干扰他例）。"""
        event_id = self.slug("evt_global")
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"client_id": "client-global", "method": "GET", "path": "/api/open/token", "status": 401}
        )
        event = raw_event(
            OPEN_CALL_EVENT,
            payload,
            event_id=event_id,
            tenant_id=None,
            occurred_at=utc_now(),
        )

        values, tenant_id = self.writer().open_row(event)

        assert tenant_id is None
        assert values.get("tenant_id") is None
        assert values.get("client_id") == "client-global"
        assert values.get("event_id") == event_id


class TestPoisonMessages(_OpenWriterCase):
    """毒消息：缺必填 / 类型非法一律 `EventConsumeError`。"""

    @pytest.mark.parametrize(
        "payload",
        [
            {"method": "POST", "path": "/p", "status": 200},
            {"client_id": "c", "path": "/p", "status": 200},
            {"client_id": "c", "method": "", "path": "/p", "status": 200},
            {"client_id": "c", "method": "POST", "path": 123, "status": 200},
            {"client_id": "c", "method": "POST", "path": "/p"},
            {"client_id": "c", "method": "POST", "path": "/p", "status": "abc"},
        ],
    )
    async def test_invalid_payload_rejected(self, payload: Any) -> None:
        """必填字段缺失 / 空方法 / 非字符串路径 / status 非法即毒消息。"""
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(dict(payload))
        event = raw_event(
            OPEN_CALL_EVENT,
            values,
            event_id=self.slug("evt_bad"),
            tenant_id=str(self.tenant_id()),
            occurred_at=utc_now(),
        )

        with pytest.raises(EventConsumeError):
            await self.writer().write(event)

    async def test_missing_event_id_rejected(self) -> None:
        """事件缺少 `event_id` 即毒消息。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"client_id": "c", "method": "GET", "path": "/p", "status": 200}
        )
        event = raw_event(OPEN_CALL_EVENT, payload, event_id=None, tenant_id=str(self.tenant_id()))

        with pytest.raises(EventConsumeError):
            await self.writer().write(event)
        with pytest.raises(EventConsumeError):
            self.writer().open_row(event)


class TestBatchAndRecords(_OpenWriterCase):
    """批量写入与消费组声明。"""

    async def test_batch_mixed_outcomes(self) -> None:
        """混合批次：有效 open / 操作 succeeded，重复 open skipped，毒消息与未知类型 failed(retryable=False)。"""
        tenant = self.tenant_id()
        ok_id = self.slug("evt_batch_ok")
        dup_id = self.slug("evt_batch_dup")
        op_id = self.slug("evt_batch_op")
        bad_id = self.slug("evt_batch_bad")
        unknown_id = self.slug("evt_batch_unknown")
        bad_payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"client_id": "c", "method": "POST", "status": 200}
        )
        events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList(
            (
                _open_event(event_id=ok_id, tenant_id=tenant),
                operation_event(event_id=op_id, tenant_id=tenant),
                _open_event(event_id=dup_id, tenant_id=tenant),
                _open_event(event_id=dup_id, tenant_id=tenant),
                raw_event(OPEN_CALL_EVENT, bad_payload, event_id=bad_id, tenant_id=str(tenant)),
                raw_event("x.unknown.event", ConcurrentStableDict({"a": 1}), event_id=unknown_id),
            )
        )

        outcomes = await self.writer().write_batch(events)
        await self.session.commit()

        assert [item.event_id for item in outcomes] == [ok_id, op_id, dup_id, dup_id, bad_id, unknown_id]
        assert [item.kind for item in outcomes] == [
            "succeeded",
            "succeeded",
            "succeeded",
            "skipped",
            "failed",
            "failed",
        ]
        assert outcomes[4].retryable is False
        assert outcomes[5].retryable is False

    async def test_consumer_records_include_open_event(self) -> None:
        """`audit-chain` 消费组声明四类事件（最后一条为 `open.call.logged`，同组强有序）。"""
        records = event_consumer_records()

        assert [record.event_type for record in records] == [
            "sys.operation.logged",
            "sys.login.logged",
            "sys.data.changed",
            OPEN_CALL_EVENT,
        ]
        open_record = records[-1]
        assert open_record.consumer == AUDIT_CHAIN_GROUP
        assert open_record.ordered is True
        assert open_record.chain_key is not None
        assert open_record.chain_key(_open_event(event_id="evt-key", tenant_id=1001)) == (f"1001:{OPEN_CALL_EVENT}")
        assert "按月分片" in open_record.description
