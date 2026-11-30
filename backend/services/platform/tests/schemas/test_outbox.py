"""死信响应契约（Kiwi 3087）：必填 / 可空字段、集合契约类型与时间字段。

与 `sys_event_dead_letter` 对齐：死信看板把存储层行原样映射成该契约输出。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict
from bms_platform.schemas.outbox import DeadLetterResponse
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3087)

_OCCURRED_AT = datetime(2026, 11, 1, 2, 3, 4, tzinfo=UTC).replace(tzinfo=None)


def _payload(**overrides: object) -> ConcurrentStableDict[str, object]:
    """构造死信响应字段集（可覆盖单项；返回可变字典便于删键）。

    Args:
        **overrides: 覆盖项。

    Returns:
        ConcurrentStableDict[str, object]: 字段集。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "id": 1,
            "source": "outbox",
            "event_id": "evt-1",
            "event_type": "sys.user.created",
            "consumer": None,
            "aggregate_key": None,
            "tenant_id": None,
            "payload": ConcurrentStableDict({"k": "v"}),
            "error_msg": "投递失败",
            "retry_count": 3,
            "status": "pending",
            "occurred_at": _OCCURRED_AT,
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return fields


class TestDeadLetterResponse(PlatformUnitCase):
    """死信响应契约的字段口径。"""

    def test_full_row_parsed(self) -> None:
        """完整行可解析：可空字段接受空值，整型标识 JSON 输出为字符串。"""
        response = DeadLetterResponse.model_validate(_payload(consumer="job-worker", aggregate_key="agg-1"))
        dumped = json.loads(response.model_dump_json())

        assert response.retry_count == 3
        assert response.status == "pending"
        assert response.occurred_at == _OCCURRED_AT
        assert dumped["id"] == "1"
        assert dumped["consumer"] == "job-worker"
        assert dumped["aggregate_key"] == "agg-1"
        assert dumped["tenant_id"] is None

    def test_payload_is_contract_collection(self) -> None:
        """载荷按契约集合类型解析（并发字典，非内置 dict）。"""
        response = DeadLetterResponse.model_validate(_payload())

        assert isinstance(response.payload, ConcurrentStableDict)
        assert response.payload.get("k") == "v"

    def test_tenant_id_stringified(self) -> None:
        """租户标识非空时同样按 JSON 字符串输出。"""
        response = DeadLetterResponse.model_validate(_payload(tenant_id=1001))

        assert response.tenant_id == 1001
        assert json.loads(response.model_dump_json())["tenant_id"] == "1001"

    def test_missing_required_field_rejected(self) -> None:
        """必填字段缺失即拒（来源 / 事件标识 / 载荷 / 时间）。"""
        for missing in ("source", "event_id", "payload", "occurred_at"):
            fields = _payload()
            del fields[missing]
            with pytest.raises(ValidationError):
                DeadLetterResponse.model_validate(fields)
