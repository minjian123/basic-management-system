"""审计事件构造与值编码（Kiwi 3000）。

为什么钉住：事件载荷是审计消费侧的唯一输入，六处错了会让审计失真：
① 事件时间统一 UTC naive（跨库存储口径，混时区会排错序）；
② 可选字段为空不写载荷（写空串会让「未提供」与「空值」混淆）；
③ 分区键按租户（审计链按租户串行，键错了链会交叉）；
④ 字段级变更的表名 / 字段名必填（缺了就定位不到记录）；
⑤ 值编码类型归一（时间 / 布尔 / 字节 / 集合各一套口径，否则校验侧重算不一致）；
⑥ 敏感字段脱敏 + 超长截断（审计不得成为凭据泄漏或大字段膨胀的入口）。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from bms_core.audit.base import RecordRef
from bms_core.audit.events import (
    DATA_CHANGED_EVENT,
    GLOBAL_AUDIT_TENANT,
    LOGIN_LOG_EVENT,
    OPERATION_LOG_EVENT,
    audit_aggregate_key,
    build_data_changed_event,
    build_login_event,
    build_operation_event,
    encode_audit_value,
    month_of,
    normalize_occurred_at,
)
from bms_core.collaboration.domain_scope import domain_of_table
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ParamError
from bms_core.events.base import EventEnvelope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3000)


def _operation(**overrides: object) -> EventEnvelope:
    """构造操作日志事件（只覆盖需要的字段）。

    Args:
        **overrides: 覆盖的字段取值。

    Returns:
        EventEnvelope: 事件信封。
    """
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "tenant_id": "10086",
            "user_id": 7,
            "username": "alice",
            "module": "system",
            "action": "sys.user.create",
            "method": "POST",
            "path": "/api/v1/users",
            "query": "a=1",
            "params": '{"name":"x"}',
            "ip": "10.0.0.1",
            "user_agent": "pytest",
            "cost_time": 12,
            "status": 200,
            "error_msg": None,
        }
    )
    base.update(overrides)
    return build_operation_event(**base)


class TestConstants(UnitCase):
    """事件类型常量与分区键。"""

    def test_event_types(self) -> None:
        """三类事件类型登记在 `sys` 域。"""
        assert OPERATION_LOG_EVENT == "sys.operation.logged"
        assert LOGIN_LOG_EVENT == "sys.login.logged"
        assert DATA_CHANGED_EVENT == "sys.data.changed"
        assert GLOBAL_AUDIT_TENANT == "global"

    def test_aggregate_key(self) -> None:
        """有租户按租户分区，无租户落全局。"""
        assert audit_aggregate_key("10086") == "tenant:10086"
        assert audit_aggregate_key(None) == GLOBAL_AUDIT_TENANT
        assert audit_aggregate_key("") == GLOBAL_AUDIT_TENANT


class TestTime(UnitCase):
    """事件时间归一与月份键。"""

    def test_none_uses_now_utc_naive(self) -> None:
        """None 取当前 UTC 且去时区。"""
        value = normalize_occurred_at()

        assert value.tzinfo is None
        assert abs((datetime.now(UTC).replace(tzinfo=None) - value).total_seconds()) < 5

    def test_naive_is_kept(self) -> None:
        """naive 原样返回。"""
        value = datetime(2026, 11, 30, 8, 0)

        assert normalize_occurred_at(value) is value

    def test_aware_is_converted(self) -> None:
        """带时区转 UTC naive。"""
        value = datetime(2026, 12, 1, 7, 0, tzinfo=timezone(timedelta(hours=8)))

        assert normalize_occurred_at(value) == datetime(2026, 11, 30, 23, 0)

    def test_month_of(self) -> None:
        """月份键固定六位 `yyyyMM`。"""
        assert month_of(datetime(2026, 1, 5)) == "202601"
        assert month_of(datetime(2026, 11, 30)) == "202611"


class TestOperationEvent(UnitCase):
    """操作日志事件：可选字段为空不落载荷，扩展位按需追加。"""

    def test_full_event(self) -> None:
        """全字段事件：租户 / 操作人 / 参数齐备。"""
        envelope = _operation()

        assert envelope.event_type == OPERATION_LOG_EVENT
        assert envelope.tenant_id == "10086"
        assert envelope.aggregate_key == "tenant:10086"
        assert envelope.payload.get("user_id") == "7"
        assert envelope.payload.get("username") == "alice"
        assert envelope.payload.get("cost_time") == 12
        assert envelope.payload.get("status") == 200

    def test_empty_optional_fields_are_omitted(self) -> None:
        """空字符串与 None 不写入载荷（区分「未提供」与「空值」）。"""
        envelope = _operation(
            tenant_id=None,
            user_id=None,
            username="",
            query=None,
            params="",
            ip=None,
            user_agent="",
            cost_time=None,
            error_msg=None,
            module_key=None,
            resource_key="",
        )

        assert envelope.aggregate_key == GLOBAL_AUDIT_TENANT
        for key in ("tenant_id", "user_id", "username", "query", "params", "ip", "user_agent", "cost_time"):
            assert key not in envelope.payload

    def test_scope_keys_and_extensions(self) -> None:
        """作用域键与记录级定位 / 扩展位按需追加。"""
        envelope = _operation(
            module_key="sys.user",
            resource_key="sys.user.form",
            record_ref=RecordRef(type="sys_user", id="123"),
            extensions=ConcurrentStableDict({"biz_no": "NO-1"}),
        )

        assert envelope.payload.get("module_key") == "sys.user"
        assert envelope.payload.get("resource_key") == "sys.user.form"
        record_ref = envelope.payload.get("record_ref")
        assert isinstance(record_ref, ConcurrentStableDict | dict)
        assert envelope.payload.get("extensions") is not None


class TestLoginEvent(UnitCase):
    """登录日志事件：必填字段与失败原因。"""

    def test_success_event(self) -> None:
        """登录成功：无失败原因键。"""
        envelope = build_login_event(
            tenant_id="10086",
            user_id=7,
            username="alice",
            ip="10.0.0.1",
            user_agent="pytest",
            status="success",
        )

        assert envelope.event_type == LOGIN_LOG_EVENT
        assert envelope.payload.get("status") == "success"
        assert "fail_reason" not in envelope.payload

    def test_failed_event_keeps_reason(self) -> None:
        """登录失败：原因入载荷；无租户时落全局分区。"""
        envelope = build_login_event(
            tenant_id=None,
            user_id=None,
            username="bob",
            ip=None,
            user_agent=None,
            status="failed",
            fail_reason="bad password",
            trace_id="t" * 32,
        )

        assert envelope.payload.get("fail_reason") == "bad password"
        assert envelope.aggregate_key == GLOBAL_AUDIT_TENANT
        assert envelope.trace_id == "t" * 32


class TestDataChangedEvent(UnitCase):
    """字段级变更事件：必填、域归属与新旧值编码。"""

    def test_event_payload(self) -> None:
        """表名 / 字段名 / 域归属 / 主键 / 新旧值齐备。"""
        envelope = build_data_changed_event(
            tenant_id="10086",
            table="sys_user",
            model_id=123,
            field="name",
            old_value="old",
            new_value="new",
            operator_id=7,
        )

        assert envelope.event_type == DATA_CHANGED_EVENT
        assert envelope.payload.get("table") == "sys_user"
        assert envelope.payload.get("field") == "name"
        assert envelope.payload.get("domain_key") == domain_of_table("sys_user")
        assert envelope.payload.get("model_id") == "123"
        assert envelope.payload.get("operator_id") == "7"
        assert envelope.payload.get("old_value") == "old"
        assert envelope.payload.get("new_value") == "new"

    def test_domain_key_override(self) -> None:
        """显式域归属优先于按表派生。"""
        envelope = build_data_changed_event(
            tenant_id=None, table="biz_order", model_id=None, field="amount", domain_key="biz"
        )

        assert envelope.payload.get("domain_key") == "biz"
        assert "model_id" not in envelope.payload
        assert "tenant_id" not in envelope.payload

    def test_new_and_deleted_values_are_optional(self) -> None:
        """新增 / 删除时只写一侧值。"""
        added = build_data_changed_event(tenant_id=None, table="sys_user", model_id=1, field="name", new_value="x")
        removed = build_data_changed_event(tenant_id=None, table="sys_user", model_id=1, field="name", old_value="x")

        assert "old_value" not in added.payload
        assert "new_value" not in removed.payload

    def test_missing_table_or_field_is_rejected(self) -> None:
        """表名或字段名为空：10001。"""
        with pytest.raises(ParamError) as exc:
            build_data_changed_event(tenant_id=None, table="", model_id=1, field="name")

        assert exc.value.code == 10001


class TestEncodeValue(UnitCase):
    """值编码：类型归一、脱敏与截断。"""

    def test_types_are_normalized(self) -> None:
        """九类取值的编码口径。"""
        moment = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)

        assert encode_audit_value("plain", "text") == "text"
        assert encode_audit_value("plain", True) == "true"
        assert encode_audit_value("plain", False) == "false"
        assert encode_audit_value("plain", moment) == "2026-11-30T08:00:00.000000"
        assert encode_audit_value("plain", 12) == "12"
        assert encode_audit_value("plain", 1.5) == "1.5"
        assert encode_audit_value("plain", Decimal("2.50")) == "2.50"
        assert encode_audit_value("plain", b"abc") == "YWJj"
        assert encode_audit_value("plain", ConcurrentStableDict({"a": 1})) == '{"a": 1}'
        assert encode_audit_value("plain", [1, 2]) == "[1, 2]"
        assert encode_audit_value("plain", (1, 2)) == "[1, 2]"
        assert encode_audit_value("plain", object) == str(object)

    def test_none_is_preserved(self) -> None:
        """None 原样返回（表示该端不存在）。"""
        assert encode_audit_value("plain", None) is None

    def test_sensitive_field_is_masked(self) -> None:
        """敏感字段名命中脱敏名单：值替换为掩码。"""
        encoded = encode_audit_value("password", "plain-text-secret")

        assert encoded is not None
        assert "plain-text-secret" not in encoded

    def test_long_value_is_truncated(self) -> None:
        """超过上限的文本截断并标注（不整段入库）。"""
        limit = get_settings().audit_capture.max_value_chars
        encoded = encode_audit_value("plain", "x" * (limit + 10))

        assert encoded is not None
        assert encoded.endswith("…(truncated)")
        assert len(encoded) == limit + len("…(truncated)")
