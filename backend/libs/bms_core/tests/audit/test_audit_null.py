"""审计捕获与哈希链占位实现（Kiwi 3002）。

为什么钉住：未接入真实审计时，占位实现必须「不判定、不落库、恒定通过」——一旦它开始拒写或
判定为已审计，会在无审计环境里凭空拦住业务写；反过来若它假装算过哈希，会让链校验得出假结论。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.audit.base import FieldChange
from bms_core.audit.hashchain import HashChainEntry
from bms_core.audit.null import NullAuditCapturer, NullHashChain
from bms_core.collaboration.domain_scope import domain_of_table
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3002)


class TestNullAuditCapturer(UnitCase):
    """占位捕获：恒不判定、返回占位事件。"""

    def test_is_audited_is_always_false(self) -> None:
        """占位实现不把任何表判为已审计。"""
        capturer = NullAuditCapturer()

        assert capturer.is_audited("sys_user") is False
        assert capturer.is_audited("sys_outbox") is False

    def test_capture_returns_placeholder_envelope(self) -> None:
        """占位捕获返回占位事件：带表名与域归属，不写库、不入暂存。"""
        envelope = NullAuditCapturer().capture(
            table="sys_user",
            model_id=1,
            changes=ConcurrentStableList([FieldChange(field="name", old="a", new="b")]),
            actor=7,
        )

        assert envelope.event_type == "audit.null"
        assert envelope.payload.get("table") == "sys_user"
        assert envelope.payload.get("domain_key") == domain_of_table("sys_user")


class TestNullHashChain(UnitCase):
    """占位哈希链：恒定哈希与恒定通过。"""

    def test_compute_is_constant(self) -> None:
        """占位哈希恒定（不随前序或内容变化）。"""
        chain = NullHashChain()

        assert chain.compute("prev", ConcurrentStableDict({"a": 1})) == "null-record-hash"
        assert chain.compute("", ConcurrentStableDict()) == "null-record-hash"

    def test_verify_always_passes(self) -> None:
        """占位校验恒定通过（即使记录哈希明显不符）。"""
        entries: ConcurrentStableList[HashChainEntry] = ConcurrentStableList(
            [
                HashChainEntry(
                    prev_hash="x",
                    record=ConcurrentStableFrozenDict({"a": 1}),
                    record_hash="not-a-real-hash",
                )
            ]
        )

        assert NullHashChain().verify(entries).valid is True
