"""审计事件发射（短事务写发件箱、失败分档、事务内写入、暂存排空）。"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from bms_core.audit import emit as emit_module
from bms_core.audit.emit import METRIC_AUDIT_EMIT_FAILED, AuditEventEmitter, drain_staged
from bms_core.audit.staging import reset_staged, stage_event, staged_count
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import PluginSelection, Settings
from bms_core.core.exceptions import InternalError
from bms_core.events.base import EventEnvelope
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.outbox.base import BaseOutboxStore
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2688)


class _Begin:
    """空事务上下文（`session.begin()`）。"""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        del exc
        return False


class _Session:
    """假会话：只记录被开启了几次事务。"""

    def __init__(self) -> None:
        self.begins = 0

    def begin(self) -> _Begin:
        self.begins += 1
        return _Begin()


class _Store:
    """发件箱存储替身：按事件类型决定是否失败。"""

    def __init__(self, *, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.sessions: ConcurrentStableList[object] = ConcurrentStableList()
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: object, event: EventEnvelope) -> str:
        self.sessions.append(session)
        self.events.append(event)
        if self.fail_on is not None and event.event_type == self.fail_on:
            raise RuntimeError("发件箱写入失败（用例注入）")
        return event.event_type


class _Metrics(BaseMetrics):
    """指标替身：记录计数器入参。"""

    auto_register = False

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, MetricLabels | None]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        self.counters.append((name, value, labels))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels


def _patch_store(monkeypatch: pytest.MonkeyPatch, store: _Store) -> None:
    """把插件解析器换成固定存储（构造期只解析一次）。"""

    def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
        del plugin_key, provider, expected_version
        return store

    monkeypatch.setattr(emit_module, "resolve_plugin", _resolve)


def _event(event_type: str = "audit.crud") -> EventEnvelope:
    """造一条审计事件。"""
    return EventEnvelope(event_type=event_type)


class TestConstruction(UnitCase):
    """装配期解析发件箱存储。"""

    def test_metric_name(self) -> None:
        assert METRIC_AUDIT_EMIT_FAILED == "bms_audit_emit_failed_total"

    def test_store_is_resolved_with_contract_version(self) -> None:
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return _Store()

        self.monkeypatch.setattr(emit_module, "resolve_plugin", _resolve)

        AuditEventEmitter(
            registry=cast(Any, object()),
            session_factory=cast(Any, object()),
            settings=Settings(outbox_store=PluginSelection(provider="db")),
        )

        assert list(calls) == [("outbox_store", "db", BaseOutboxStore.contract_version)]


class TestEmit(UnitCase):
    """短事务发射：成功入账、失败分档。"""

    def _emitter(self, store: _Store, *, metrics: BaseMetrics | None = None) -> tuple[AuditEventEmitter, Any]:
        _patch_store(self.monkeypatch, store)
        sessions: ConcurrentStableList[_Session] = ConcurrentStableList()

        @asynccontextmanager
        async def _scope(registry: object, *, db_key: str, factory: object) -> AsyncGenerator[_Session]:
            del registry, db_key, factory
            session = _Session()
            sessions.append(session)
            yield session

        self.monkeypatch.setattr(emit_module, "session_scope", _scope)
        emitter = AuditEventEmitter(
            registry=cast(Any, object()),
            session_factory=cast(Any, object()),
            settings=Settings(outbox_store=PluginSelection(provider="db")),
            metrics=metrics,
        )
        return emitter, sessions

    async def test_success_commits_in_short_transaction(self) -> None:
        store = _Store()
        emitter, sessions = self._emitter(store)
        event = _event()

        assert await emitter.emit(event) is True
        assert list(store.events) == [event]
        # 发射器自开短事务（写发件箱 + 提交），不参与业务事务。
        assert len(sessions) == 1
        assert sessions[0].begins == 1

    async def test_optional_failure_counts_and_swallows(self) -> None:
        metrics = _Metrics()
        emitter, _ = self._emitter(_Store(fail_on="audit.crud"), metrics=metrics)

        assert await emitter.emit(_event()) is False
        assert len(metrics.counters) == 1
        name, value, labels = metrics.counters[0]
        assert (name, value) == (METRIC_AUDIT_EMIT_FAILED, 1.0)
        assert labels is not None
        assert labels["event_type"] == "audit.crud"

    async def test_required_failure_raises_internal_error(self) -> None:
        metrics = _Metrics()
        emitter, _ = self._emitter(_Store(fail_on="audit.crud"), metrics=metrics)

        with pytest.raises(InternalError) as caught:
            await emitter.emit(_event(), required=True)

        # 强审计失败即业务失败：不再计数（调用方按异常处理）。
        assert caught.value.code == 10000
        assert list(metrics.counters) == []

    async def test_failure_without_metrics_is_swallowed(self) -> None:
        emitter, _ = self._emitter(_Store(fail_on="audit.crud"))

        assert await emitter.emit(_event()) is False


class TestEmitInSession(UnitCase):
    """写进调用方事务：不自开会话、不提交。"""

    def _emitter(self, store: _Store, *, metrics: BaseMetrics | None = None) -> AuditEventEmitter:
        _patch_store(self.monkeypatch, store)
        return AuditEventEmitter(
            registry=cast(Any, object()),
            session_factory=cast(Any, object()),
            settings=Settings(outbox_store=PluginSelection(provider="db")),
            metrics=metrics,
        )

    async def test_writes_into_caller_session(self) -> None:
        store = _Store()
        emitter = self._emitter(store)
        session = _Session()

        assert await emitter.emit_in_session(cast(Any, session), _event()) is True
        assert list(store.sessions) == [session]
        # 事务边界归调用方：这里不开事务。
        assert session.begins == 0

    async def test_optional_failure_counts(self) -> None:
        metrics = _Metrics()
        emitter = self._emitter(_Store(fail_on="audit.crud"), metrics=metrics)

        assert await emitter.emit_in_session(cast(Any, _Session()), _event()) is False
        assert len(metrics.counters) == 1

    async def test_required_failure_raises(self) -> None:
        emitter = self._emitter(_Store(fail_on="audit.crud"))

        with pytest.raises(InternalError):
            await emitter.emit_in_session(cast(Any, _Session()), _event(), required=True)


class TestDrainStaged(UnitCase):
    """请求级暂存排空：逐条发射、只计成功。"""

    def _emitter(self, store: _Store) -> AuditEventEmitter:
        _patch_store(self.monkeypatch, store)

        @asynccontextmanager
        async def _scope(registry: object, *, db_key: str, factory: object) -> AsyncGenerator[_Session]:
            del registry, db_key, factory
            yield _Session()

        self.monkeypatch.setattr(emit_module, "session_scope", _scope)
        return AuditEventEmitter(
            registry=cast(Any, object()),
            session_factory=cast(Any, object()),
            settings=Settings(outbox_store=PluginSelection(provider="db")),
        )

    async def test_empty_buffer_returns_zero(self) -> None:
        reset_staged()

        assert await drain_staged(self._emitter(_Store())) == 0

    async def test_counts_only_successes_and_clears_buffer(self) -> None:
        reset_staged()
        store = _Store(fail_on="audit.bad")
        emitter = self._emitter(store)
        stage_event(_event("audit.good"))
        stage_event(_event("audit.bad"))

        try:
            assert await drain_staged(emitter) == 1
            assert staged_count() == 0
            assert [event.event_type for event in store.events] == ["audit.good", "audit.bad"]
        finally:
            reset_staged()
