"""开放调用审计记录端口测试（阶段十 02_02；Kiwi 3620）。

覆盖：
- `OpenCallAuditRecord` 字段与默认值；
- `OpenCallAuditRecorder` 抽象不可直接实例化、`LoggingOpenCallAuditRecorder` 写 `open_call_audit` 结构化日志
  （字段即记录字段，不含密钥 / 令牌明文）；
- `sanitize_audit_error_msg`（空值 / 空白 / 截断 512 / 连接串密码脱敏 / 非字符串转换）；
- `get_open_call_audit_recorder`（应用状态可覆盖，默认日志实现）。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit import open_call as open_call_module
from bms_core.audit.open_call import (
    AUDIT_ERROR_MSG_MAX_LENGTH,
    LoggingOpenCallAuditRecorder,
    OpenCallAuditRecord,
    OpenCallAuditRecorder,
    get_open_call_audit_recorder,
    sanitize_audit_error_msg,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3620)

_NOW = datetime(2026, 12, 23, 8, 0, 0)


class _RecordingLogger:
    """记录型日志门面替身（断言事件名与字段）。"""

    def __init__(self) -> None:
        self.events: Any = []

    def info(self, event: str, **fields: object) -> None:
        """记录事件名与字段。"""
        self.events.append((event, fields))


class TestAuditRecord(UnitCase):
    """记录模型与脱敏助手。"""

    def test_record_defaults(self) -> None:
        """必填字段外默认空串 / 0，字段与 `sys_open_log` 口径一致。"""
        record = OpenCallAuditRecord(event_id="e-1", method="POST", status=200, occurred_at=_NOW)

        assert (record.tenant_id, record.client_id, record.path, record.ip) == ("", "", "", "")
        assert (record.cost_time, record.error_code, record.error_msg) == (0, "", "")
        assert record.occurred_at is _NOW

    def test_sanitize_empty_and_text(self) -> None:
        """空值 / 空白摘要为空串；普通文本去首尾空白。"""
        assert sanitize_audit_error_msg(None) == ""
        assert sanitize_audit_error_msg("") == ""
        assert sanitize_audit_error_msg("  bad request  ") == "bad request"

    def test_sanitize_truncates_and_masks(self) -> None:
        """超长截断 512；连接串密码经既有脱敏替换；非字符串值转文本。"""
        truncated = sanitize_audit_error_msg("x" * (AUDIT_ERROR_MSG_MAX_LENGTH + 50))
        assert len(truncated) == AUDIT_ERROR_MSG_MAX_LENGTH

        masked = sanitize_audit_error_msg("connect mysql://user:topsecret@db:3306/bms failed")
        assert "topsecret" not in masked
        assert "***" in masked

        assert sanitize_audit_error_msg(cast("Any", 123)) == "123"


class TestRecorderPort(UnitCase):
    """端口抽象 / 默认结构化日志实现 / 依赖提供者。"""

    def test_port_is_abstract(self) -> None:
        """审计记录端口为抽象类，不可直接实例化。"""
        with pytest.raises(TypeError):
            OpenCallAuditRecorder()  # type: ignore[abstract]

    async def test_logging_recorder_emits_structured_event(self) -> None:
        """默认实现写 `open_call_audit` 事件，字段与记录一致。"""
        logger = _RecordingLogger()
        self.monkeypatch.setattr(open_call_module, "_LOGGER", logger)
        record = OpenCallAuditRecord(
            event_id="e-2",
            method="POST",
            status=401,
            occurred_at=_NOW,
            tenant_id="1001",
            client_id="bms_client",
            path="/api/open/token",
            ip="127.0.0.1",
            cost_time=12,
            error_code="81101",
            error_msg="客户端凭证无效",
        )

        await LoggingOpenCallAuditRecorder().record(record)

        event, fields = logger.events[0]
        assert event == "open_call_audit"
        assert fields["event_id"] == "e-2"
        assert (fields["tenant_id"], fields["client_id"], fields["method"], fields["path"]) == (
            "1001",
            "bms_client",
            "POST",
            "/api/open/token",
        )
        assert (fields["ip"], fields["status"], fields["cost_time"]) == ("127.0.0.1", 401, 12)
        assert (fields["error_code"], fields["error_msg"]) == ("81101", "客户端凭证无效")
        assert fields["occurred_at"] == _NOW.isoformat()

    def test_provider_resolves_default_and_override(self) -> None:
        """无应用状态时返回默认日志实现；应用状态预置实现优先。"""
        empty_request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        assert isinstance(get_open_call_audit_recorder(cast("Any", empty_request)), LoggingOpenCallAuditRecorder)

        custom = LoggingOpenCallAuditRecorder()
        overridden = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(open_call_audit_recorder=custom)))
        assert get_open_call_audit_recorder(cast("Any", overridden)) is custom
