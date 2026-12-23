"""开放调用审计事件契约、发件箱发布与记录器（阶段十 03_02；Kiwi 3625）。

覆盖：
- `open.call.logged` 契约登记（38 条 / 1.0.0 / 必填与可选字段）与 `build_open_call_event`
  （必填始终写入、可空空值不写、`aggregate_key` 租户 / global、时间归一、载荷校验通过）；
- `record_open_call_metrics`：调用量 / 失败（status>=400）/ 限流（81109）计数与标签、指标器为空
  空操作、方法为空回落 `unknown`；
- `EventOpenCallAuditRecorder`：写发件箱（`required=False`）并保留 `open_call_audit` 日志；
  发件箱返回失败 / 抛异常降级为 `open_call_audit_degraded`、指标或告警异常只告警不外抛；
- `build_event_open_call_audit_recorder`：按局部组件应用状态构造事件记录器（`AuditEventEmitter`）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from bms_core.audit import open_call as open_call_module
from bms_core.audit.emit import AuditEventEmitter
from bms_core.audit.events import OPEN_CALL_EVENT, build_open_call_event
from bms_core.audit.open_call import (
    METRIC_OPEN_CALL_FAILED,
    METRIC_OPEN_CALL_TOTAL,
    METRIC_OPEN_RATE_LIMITED,
    EventOpenCallAuditRecorder,
    OpenCallAuditRecord,
    OpenCallFailureAlert,
    build_event_open_call_audit_recorder,
    record_open_call_metrics,
)
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.error_codes import ErrorCode
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import validate_event_payload
from bms_core.events.platform_events import PLATFORM_EVENT_CONTRACTS, register_platform_event_contracts
from bms_core.metrics.base import BaseMetrics
from bms_core.testing.case import UnitCase
from tests_support.metrics import RecordingMetrics
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3625)

_NOW = datetime(2026, 12, 23, 8, 0, 0)


class _RecordingLogger:
    """记录型日志门面替身（断言事件名与字段）。"""

    def __init__(self) -> None:
        self.events: Any = []

    def info(self, event: str, **fields: object) -> None:
        """记录 info 事件。"""
        self.events.append(("info", event, fields))

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning 事件。"""
        self.events.append(("warning", event, fields))

    def names(self) -> Any:
        """返回事件名清单。"""
        return [entry[1] for entry in self.events]

    def find(self, event: str) -> Any:
        """取指定事件首次出现的级别与字段。"""
        for entry in self.events:
            if entry[1] == event:
                return entry
        raise AssertionError(f"日志事件未记录：{event}")


class _StubEmitter:
    """脚本化事件发射器替身（记录入参、可返回失败或抛错）。"""

    def __init__(self, *, ok: bool = True, error: Exception | None = None) -> None:
        self.calls: Any = []
        self._ok = ok
        self._error = error

    async def emit(self, event: EventEnvelope, *, required: bool = False) -> bool:
        """记录发射调用。"""
        self.calls.append((event, required))
        if self._error is not None:
            raise self._error
        return self._ok


class _BoomMetrics(BaseMetrics):
    """计数抛异常的指标替身。"""

    plugin_name = "boom"
    auto_register = False

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        """抛错。"""
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: Any = None) -> None:
        """未使用。"""
        del name, value, labels


class _FakeAlert(OpenCallFailureAlert):
    """记录型告警替身（可配置抛错）。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.records: Any = []
        self._error = error

    async def observe(self, record: OpenCallAuditRecord) -> None:
        """记录观察调用或抛错。"""
        if self._error is not None:
            raise self._error
        self.records.append(record)


def _record(**overrides: object) -> OpenCallAuditRecord:
    """构造一条开放调用审计记录（可按字段覆盖）。"""
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "event_id": "evt-open-1",
            "method": "POST",
            "status": 200,
            "occurred_at": _NOW,
            "tenant_id": "1001",
            "client_id": "client-a",
            "path": "/api/open/v1/demo",
            "ip": "10.0.0.1",
            "cost_time": 12,
        }
    )
    for key, value in overrides.items():
        values.set(key, value)
    return OpenCallAuditRecord(**dict(values))  # type: ignore[arg-type]


class TestEventContract(UnitCase):
    """事件契约与载荷构造。"""

    def test_contract_registered_with_fields(self) -> None:
        """平台默认契约 38 条，含 `open.call.logged` 1.0.0 及必填 / 可选字段。"""
        register_platform_event_contracts()
        assert len(PLATFORM_EVENT_CONTRACTS) == 38
        contract = next(item for item in PLATFORM_EVENT_CONTRACTS if item.event_type == OPEN_CALL_EVENT)
        assert contract.version == "1.0.0"
        assert contract.major == 1
        fields = contract.fields
        for name in ("client_id", "method", "path", "status"):
            assert fields[name].required is True, name
        for name in ("tenant_id", "ip", "cost_time", "error_code", "error_msg"):
            assert fields[name].required is False, name

    def test_build_event_full_fields(self) -> None:
        """全字段事件：载荷字段齐备、信封租户与聚合键一致、时间归一。"""
        occurred = datetime(2026, 12, 23, 16, 0, 0, tzinfo=UTC)
        event = build_open_call_event(
            event_id="evt-1",
            tenant_id="1001",
            client_id="client-a",
            method="GET",
            path="/api/open/v1/demo",
            ip="10.0.0.1",
            status=403,
            cost_time=15,
            error_code="81106",
            error_msg="未授予所需授权范围",
            occurred_at=occurred,
        )

        assert event.event_type == OPEN_CALL_EVENT
        assert event.event_id == "evt-1"
        assert event.tenant_id == "1001"
        assert event.aggregate_key == "tenant:1001"
        assert event.occurred_at == datetime(2026, 12, 23, 16, 0, 0)
        payload = event.payload
        assert payload.get("client_id") == "client-a"
        assert payload.get("method") == "GET"
        assert payload.get("path") == "/api/open/v1/demo"
        assert payload.get("status") == 403
        assert payload.get("tenant_id") == "1001"
        assert payload.get("ip") == "10.0.0.1"
        assert payload.get("cost_time") == 15
        assert payload.get("error_code") == "81106"
        assert payload.get("error_msg") == "未授予所需授权范围"
        contract = next(item for item in PLATFORM_EVENT_CONTRACTS if item.event_type == OPEN_CALL_EVENT)
        assert list(validate_event_payload(contract, payload)) == []

    def test_build_event_empty_optional_fields_omitted(self) -> None:
        """必填字段始终写入（含空串 / 0）；可空字段为空不写；无租户落 `global`。"""
        event = build_open_call_event(
            event_id="evt-2",
            tenant_id="",
            client_id="",
            method="POST",
            path="/api/open/token",
            ip="",
            status=401,
            cost_time=0,
            error_code="",
            error_msg="",
            occurred_at=None,
        )

        assert event.tenant_id is None
        assert event.aggregate_key == "global"
        assert event.occurred_at is not None
        payload = event.payload
        assert payload.get("client_id") == ""
        assert payload.get("method") == "POST"
        assert payload.get("path") == "/api/open/token"
        assert payload.get("status") == 401
        assert payload.get("cost_time") == 0
        for omitted in ("tenant_id", "ip", "error_code", "error_msg"):
            assert omitted not in payload, omitted
        contract = next(item for item in PLATFORM_EVENT_CONTRACTS if item.event_type == OPEN_CALL_EVENT)
        assert list(validate_event_payload(contract, payload)) == []


class TestMetrics(UnitCase):
    """调用指标记录。"""

    async def test_none_metrics_is_noop(self) -> None:
        """指标器为空时空操作（不抛错）。"""
        await record_open_call_metrics(None, _record())

    async def test_success_call_counts_total_only(self) -> None:
        """成功调用只记调用量（method 大写 + status 字符串标签）。"""
        metrics = RecordingMetrics()

        await record_open_call_metrics(metrics, _record(method="get"))

        assert [entry[0] for entry in metrics.counters] == [METRIC_OPEN_CALL_TOTAL]
        assert dict(metrics.counters[0][2] or {}) == {"method": "GET", "status": "200"}

    async def test_failed_and_rate_limited_counts(self) -> None:
        """失败（status>=400）记失败计数；81109 另记限流计数；方法为空回落 unknown。"""
        metrics = RecordingMetrics()
        await record_open_call_metrics(
            metrics,
            _record(method="", status=429, error_code=str(int(ErrorCode.OPEN_RATE_LIMITED))),
        )

        names = [entry[0] for entry in metrics.counters]
        assert names == [METRIC_OPEN_CALL_TOTAL, METRIC_OPEN_CALL_FAILED, METRIC_OPEN_RATE_LIMITED]
        assert dict(metrics.counters[0][2] or {}) == {"method": "unknown", "status": "429"}
        assert dict(metrics.counters[2][2] or {}) == {"method": "unknown"}

    async def test_non_rate_limit_error_not_counted_as_limited(self) -> None:
        """非 81109 失败不记限流计数（如配额超限 81110）。"""
        metrics = RecordingMetrics()

        await record_open_call_metrics(metrics, _record(status=429, error_code="81110"))

        assert [entry[0] for entry in metrics.counters] == [METRIC_OPEN_CALL_TOTAL, METRIC_OPEN_CALL_FAILED]


class TestEventRecorder(UnitCase):
    """事件记录器主体（发件箱 / 降级 / 日志 / 指标 / 告警）。"""

    async def test_success_emits_event_logs_and_alerts(self) -> None:
        """正常路径：写发件箱（required=False）、输出 open_call_audit 日志、调用告警器。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        emitter = _StubEmitter()
        metrics = RecordingMetrics()
        alert = _FakeAlert()
        recorder = EventOpenCallAuditRecorder(emitter=emitter, metrics=metrics, alert=alert)

        await recorder.record(_record(status=500, error_code="50001", error_msg="内部错误"))

        assert len(emitter.calls) == 1
        event, required = emitter.calls[0]
        assert required is False
        assert event.event_type == OPEN_CALL_EVENT
        assert event.event_id == "evt-open-1"
        assert event.aggregate_key == "tenant:1001"
        assert event.payload.get("status") == 500
        assert event.payload.get("error_code") == "50001"
        log_entry = logger.find("open_call_audit")
        assert log_entry[0] == "info"
        assert log_entry[2]["event_id"] == "evt-open-1"
        assert log_entry[2]["status"] == 500
        assert [entry[0] for entry in metrics.counters] == [METRIC_OPEN_CALL_TOTAL, METRIC_OPEN_CALL_FAILED]
        assert len(alert.records) == 1

    async def test_emitter_false_degrades_to_log(self) -> None:
        """发件箱返回 False：输出 degraded 告警日志但不抛。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        recorder = EventOpenCallAuditRecorder(emitter=_StubEmitter(ok=False))

        await recorder.record(_record())

        assert "open_call_audit" in logger.names()
        degraded = logger.find("open_call_audit_degraded")
        assert degraded[0] == "warning"
        assert degraded[2] == {"event_id": "evt-open-1", "event_type": OPEN_CALL_EVENT}

    async def test_emitter_exception_caught_and_degraded(self) -> None:
        """发件箱抛异常：捕获、记 emit_failed 告警并降级，不向上抛。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        recorder = EventOpenCallAuditRecorder(emitter=_StubEmitter(error=RuntimeError("db down")))

        await recorder.record(_record())

        assert "open_call_audit_emit_failed" in logger.names()
        assert "open_call_audit_degraded" in logger.names()

    async def test_metrics_exception_does_not_break_record(self) -> None:
        """指标异常只告警，事件仍正常发射。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        emitter = _StubEmitter()
        recorder = EventOpenCallAuditRecorder(emitter=emitter, metrics=_BoomMetrics())

        await recorder.record(_record())

        assert "open_call_metrics_failed" in logger.names()
        assert len(emitter.calls) == 1

    async def test_alert_exception_does_not_break_record(self) -> None:
        """告警器异常只告警（open_call_alert_failed），不影响响应。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        recorder = EventOpenCallAuditRecorder(emitter=_StubEmitter(), alert=_FakeAlert(error=RuntimeError("alert")))

        await recorder.record(_record())

        assert "open_call_alert_failed" in logger.names()


class TestBuilder(ServiceUnitCase):
    """装配工厂：从局部组件应用构造事件记录器。"""

    async def test_build_from_app_state(self) -> None:
        """返回事件记录器，内部发射器为真实 `AuditEventEmitter`。"""
        app = self.app
        recorder = build_event_open_call_audit_recorder(app)

        assert isinstance(recorder, EventOpenCallAuditRecorder)
        assert isinstance(recorder._emitter, AuditEventEmitter)  # pyright: ignore[reportPrivateUsage]
        assert recorder._alert is not None  # pyright: ignore[reportPrivateUsage]
        assert recorder._metrics is not None  # pyright: ignore[reportPrivateUsage]
