"""审计留痕类别（四类缺省、基座与产品合并、按动作取类别）。"""

from __future__ import annotations

import pytest

from bms_core.audit.classes import (
    AUDIT_CLASS_READ,
    AUDIT_CLASS_RECORD_OPERATION,
    AUDIT_CLASS_SENSITIVE,
    AUDIT_CLASS_WRITE,
    DEFAULT_AUDIT_CLASSES,
    AuditClass,
    audit_class_for,
    merge_audit_classes,
)
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2689)


class TestDefaults(UnitCase):
    """基座四类缺省的强度与定位要求。"""

    def test_class_keys(self) -> None:
        assert list(DEFAULT_AUDIT_CLASSES.keys()) == [
            AUDIT_CLASS_WRITE,
            AUDIT_CLASS_SENSITIVE,
            AUDIT_CLASS_RECORD_OPERATION,
            AUDIT_CLASS_READ,
        ]

    def test_flags(self) -> None:
        assert (AUDIT_CLASS_WRITE, AUDIT_CLASS_SENSITIVE) == ("write", "sensitive")

        write = DEFAULT_AUDIT_CLASSES[AUDIT_CLASS_WRITE]
        sensitive = DEFAULT_AUDIT_CLASSES[AUDIT_CLASS_SENSITIVE]
        record = DEFAULT_AUDIT_CLASSES[AUDIT_CLASS_RECORD_OPERATION]
        read = DEFAULT_AUDIT_CLASSES[AUDIT_CLASS_READ]

        assert (write.strong, write.record_level) == (False, False)
        assert (sensitive.strong, sensitive.record_level) == (True, False)
        assert (record.strong, record.record_level) == (True, True)
        assert (read.strong, read.record_level) == (False, False)

    def test_labels_are_filled(self) -> None:
        for audit_class in DEFAULT_AUDIT_CLASSES.values():
            assert audit_class.label
            assert audit_class.class_key


class TestMerge(UnitCase):
    """基座缺省与产品声明的合并。"""

    def test_none_returns_fresh_copy(self) -> None:
        merged = merge_audit_classes()

        assert isinstance(merged, ConcurrentStableDict)
        assert merged is not DEFAULT_AUDIT_CLASSES
        assert list(merged.keys()) == list(DEFAULT_AUDIT_CLASSES.keys())

    def test_empty_mapping_returns_fresh_copy(self) -> None:
        empty: ConcurrentStableDict[str, AuditClass] = ConcurrentStableDict()

        merged = merge_audit_classes(empty)

        assert list(merged.keys()) == list(DEFAULT_AUDIT_CLASSES.keys())

    def test_product_adds_and_overrides(self) -> None:
        custom = AuditClass("write", strong=True, label="产品改写的写")
        replay = AuditClass("msg.replay", strong=True, record_level=True, label="消息重放")

        merged = merge_audit_classes(ConcurrentStableDict({"write": custom, "msg.replay": replay}))

        assert merged["write"] is custom
        assert merged["msg.replay"] is replay
        # 基座常量不被产品声明改写。
        assert DEFAULT_AUDIT_CLASSES["write"].strong is False
        assert "msg.replay" not in DEFAULT_AUDIT_CLASSES

    def test_merge_result_is_independent_per_call(self) -> None:
        first = merge_audit_classes()
        first.set("extra", AuditClass("extra"))

        assert "extra" not in merge_audit_classes()


class TestAuditClassFor(UnitCase):
    """按动作取类别：精确 → 动词 → 缺省。"""

    def test_exact_class_key_hits(self) -> None:
        assert audit_class_for("sensitive").class_key == AUDIT_CLASS_SENSITIVE

    def test_verb_segment_hits(self) -> None:
        replay = AuditClass("msg.replay", strong=True, record_level=True)
        classes = merge_audit_classes(ConcurrentStableDict({"replay": replay}))

        assert audit_class_for("msg:replay", classes) is replay

    def test_unknown_action_falls_back_to_write(self) -> None:
        assert audit_class_for("msg:unknown").class_key == AUDIT_CLASS_WRITE
        assert audit_class_for("opaque").class_key == AUDIT_CLASS_WRITE
        assert audit_class_for("").class_key == AUDIT_CLASS_WRITE

    def test_default_view_is_used_when_classes_absent(self) -> None:
        assert audit_class_for("read").class_key == AUDIT_CLASS_READ

    def test_given_view_replaces_defaults(self) -> None:
        # 传入视图即不再回落基座常量（装配期已合并好的视图是唯一来源）。
        empty: ConcurrentStableDict[str, AuditClass] = ConcurrentStableDict()

        assert audit_class_for("sensitive", empty).class_key == AUDIT_CLASS_WRITE
