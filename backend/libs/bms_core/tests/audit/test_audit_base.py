"""审计捕获基座（字段变更、记录级定位、扩展位校验与追加、提供者）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit import base as base_module
from bms_core.audit.base import (
    AUDIT_EXTENSION_RESERVED_KEYS,
    MAX_AUDIT_EXTENSION_VALUE_LENGTH,
    MAX_AUDIT_EXTENSIONS,
    AuditCapturer,
    FieldChange,
    RecordRef,
    get_audit_capturer,
    validate_audit_extensions,
    with_audit_extensions,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.config import PluginSelection, Settings
from bms_core.core.exceptions import ParamError
from bms_core.events.base import EventEnvelope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2685)


def _changes() -> ConcurrentStableList[FieldChange]:
    """造一条字段变更。"""
    return ConcurrentStableList([FieldChange(field="name", old="a", new="b")])


def _event() -> EventEnvelope:
    """造一条标准载荷的审计事件。"""
    return EventEnvelope(event_type="audit.crud", payload=ConcurrentStableDict({"table": "sys_user"}))


class _Capturer(AuditCapturer):
    """最小捕获实现（验证基类缺省扩展方法）。"""

    auto_register = False

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[tuple[str, int, int, int | None]] = ConcurrentStableList()

    def is_audited(self, table: str) -> bool:
        return table == "sys_user"

    def capture(
        self,
        *,
        table: str,
        model_id: int,
        changes: ConcurrentStableList[FieldChange],
        actor: int | None = None,
    ) -> EventEnvelope:
        self.calls.append((table, model_id, len(changes), actor))
        return EventEnvelope(
            event_type="audit.crud",
            payload=ConcurrentStableDict({"table": table, "model_id": model_id}),
        )


class TestConstants(UnitCase):
    """扩展位的值域上限与保留键。"""

    def test_limits(self) -> None:
        assert MAX_AUDIT_EXTENSIONS == 16
        assert MAX_AUDIT_EXTENSION_VALUE_LENGTH == 255

    def test_reserved_keys_cover_standard_fields(self) -> None:
        assert isinstance(AUDIT_EXTENSION_RESERVED_KEYS, ConcurrentStableFrozenSet)
        for key in ("module", "action", "table", "record_ref", "extensions", "domain_key"):
            assert key in AUDIT_EXTENSION_RESERVED_KEYS


class TestFieldChange(UnitCase):
    """字段变更值对象。"""

    def test_defaults(self) -> None:
        change = FieldChange(field="name")

        assert change.field == "name"
        assert change.old is None
        assert change.new is None


class TestRecordRef(UnitCase):
    """记录级定位的形态校验与载荷。"""

    def test_valid_single_segment(self) -> None:
        ref = RecordRef(type="sys_user", id="1234567890")

        assert ref.to_payload() == {"type": "sys_user", "id": "1234567890"}
        assert isinstance(ref.to_payload(), ConcurrentStableDict)

    def test_valid_dotted_type_and_business_id(self) -> None:
        ref = RecordRef(type="msg.topic", id="order-2026_01:a")

        assert (ref.type, ref.id) == ("msg.topic", "order-2026_01:a")

    def test_invalid_type_is_rejected(self) -> None:
        for type_name in ("", "Sys_User", "a.b.c", "1abc", "a" * 65):
            with pytest.raises(ParamError):
                RecordRef(type=type_name, id="1")

    def test_invalid_id_is_rejected(self) -> None:
        for record_id in ("", "has space", "wild*card", "x" * 65):
            with pytest.raises(ParamError):
                RecordRef(type="sys_user", id=record_id)

    def test_max_length_boundary_passes(self) -> None:
        ref = RecordRef(type="a" * 64, id="b" * 64)

        assert len(ref.type) == 64
        assert len(ref.id) == 64


class TestValidateExtensions(UnitCase):
    """扩展位的键 / 数量 / 值域 / 保留键校验。"""

    def test_empty_mapping(self) -> None:
        result = validate_audit_extensions(ConcurrentStableDict())

        assert isinstance(result, ConcurrentStableDict)
        assert list(result.items()) == []

    def test_scalars_pass_and_order_is_kept(self) -> None:
        result = validate_audit_extensions(
            ConcurrentStableDict({"reason": "manual", "count": 3, "ratio": 0.5, "urgent": True, "note": None})
        )

        assert list(result.items()) == [
            ("reason", "manual"),
            ("count", 3),
            ("ratio", 0.5),
            ("urgent", True),
            ("note", None),
        ]

    def test_too_many_keys_is_rejected(self) -> None:
        extensions: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for index in range(MAX_AUDIT_EXTENSIONS + 1):
            extensions.set(f"k{index}", index)

        with pytest.raises(ParamError):
            validate_audit_extensions(extensions)

    def test_bad_key_shape_is_rejected(self) -> None:
        for key in ("Bad", "with-dash", "a" * 33):
            with pytest.raises(ParamError):
                validate_audit_extensions(ConcurrentStableDict({key: 1}))

    def test_reserved_key_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_audit_extensions(ConcurrentStableDict({"table": "sys_user"}))

    def test_too_long_string_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            validate_audit_extensions(ConcurrentStableDict({"note": "x" * (MAX_AUDIT_EXTENSION_VALUE_LENGTH + 1)}))

    def test_non_scalar_value_is_rejected(self) -> None:
        for value in ([1], ConcurrentStableDict({"a": 1}), b"raw"):
            with pytest.raises(ParamError):
                validate_audit_extensions(ConcurrentStableDict({"payload": value}))


class TestWithExtensions(UnitCase):
    """扩展位追加：只在有值时写键、原信封不变。"""

    def test_empty_returns_same_object(self) -> None:
        event = _event()

        assert with_audit_extensions(event) is event
        assert with_audit_extensions(event, extensions=ConcurrentStableDict()) is event

    def test_record_ref_only(self) -> None:
        event = _event()

        enriched = with_audit_extensions(event, record_ref=RecordRef(type="sys_user", id="9"))

        assert enriched.payload["record_ref"] == ConcurrentStableDict({"type": "sys_user", "id": "9"})
        assert "extensions" not in enriched.payload
        assert "record_ref" not in event.payload

    def test_extensions_only(self) -> None:
        enriched = with_audit_extensions(_event(), extensions=ConcurrentStableDict({"reason": "manual"}))

        assert enriched.payload["extensions"] == ConcurrentStableDict({"reason": "manual"})
        assert "record_ref" not in enriched.payload

    def test_both_are_appended(self) -> None:
        enriched = with_audit_extensions(
            _event(),
            record_ref=RecordRef(type="sys_user", id="9"),
            extensions=ConcurrentStableDict({"reason": "manual"}),
        )

        assert "record_ref" in enriched.payload
        assert "extensions" in enriched.payload

    def test_invalid_extensions_are_rejected(self) -> None:
        with pytest.raises(ParamError):
            with_audit_extensions(_event(), extensions=ConcurrentStableDict({"table": "x"}))


class TestDefaultCaptureExtended(UnitCase):
    """基类缺省扩展方法：先 capture 再追加。"""

    def test_calls_capture_then_appends(self) -> None:
        capturer = _Capturer()

        enriched = capturer.capture_extended(
            table="sys_user",
            model_id=7,
            changes=_changes(),
            actor=3,
            record_ref=RecordRef(type="sys_user", id="7"),
            extensions=ConcurrentStableDict({"reason": "manual"}),
        )

        assert list(capturer.calls) == [("sys_user", 7, 1, 3)]
        assert enriched.payload["table"] == "sys_user"
        assert enriched.payload["model_id"] == 7
        assert "record_ref" in enriched.payload
        assert "extensions" in enriched.payload

    def test_without_extensions_keeps_capture_payload(self) -> None:
        capturer = _Capturer()

        captured = capturer.capture_extended(table="sys_user", model_id=7, changes=_changes())

        assert list(captured.payload.items()) == [("table", "sys_user"), ("model_id", 7)]


class TestProvider(UnitCase):
    """依赖注入提供者按装配配置解析实现。"""

    def test_provider_is_resolved_with_contract_version(self) -> None:
        sentinel = SimpleNamespace(name="capturer")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings(audit=PluginSelection(provider="db"))
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_audit_capturer(cast(Any, request)) is sentinel
        assert list(calls) == [("audit", "db", AuditCapturer.contract_version)]
