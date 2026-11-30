"""审计捕获真实实现与显式留痕暂存（Kiwi 2999）。

为什么钉住：`DbAuditCapturer` 是「不写库的判定场景」（三权分立拒绝、账号锁定）唯一留痕通道，
四类错误会让审计丢条或重复：
① 表白名单判定必须复用唯一判定点（各写一份必然漂移）；
② 显式留痕必须进请求级暂存，由中间件统一发射（不能当场写库）；
③ 同 `(表, 主键, 字段)` 与 ORM 通道去重（否则一条变更记两条）；
④ 空变更不产生记录，只返回不落库的占位信封（保持既有调用面签名）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.audit.base import FieldChange
from bms_core.audit.db_capturer import TOUCH_FIELD, DbAuditCapturer
from bms_core.audit.field_capture import reserve_capture_key, reset_capture_state
from bms_core.audit.staging import drain_staged, reset_staged, staged_count
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2999)


def _changes(*fields: str) -> ConcurrentStableList[FieldChange]:
    """造字段变更列表。

    Args:
        *fields: 字段名（旧值 / 新值按字段名派生）。

    Returns:
        ConcurrentStableList[FieldChange]: 变更列表。
    """
    return ConcurrentStableList([FieldChange(field=name, old=f"old-{name}", new=f"new-{name}") for name in fields])


class _CapturerCase(UnitCase):
    """公共前置：清去重键与暂存缓冲（进程级状态）。"""

    async def setup_layer(self) -> None:
        """复位去重键与暂存。"""
        await super().setup_layer()
        reset_capture_state()
        reset_staged()
        self.capturer = DbAuditCapturer()

    async def cleanup_layer(self) -> None:
        """再次复位（不把状态留给后续用例）。"""
        reset_staged()
        reset_capture_state()
        await super().cleanup_layer()


class TestAuditedTable(_CapturerCase):
    """表白名单判定复用唯一判定点。"""

    def test_whitelisted_table_is_audited(self) -> None:
        """关键表纳入审计。"""
        assert self.capturer.is_audited("sys_user") is True

    def test_infra_table_is_excluded(self) -> None:
        """基础设施账本表硬排除（避免自审计递归）。"""
        assert self.capturer.is_audited("sys_outbox") is False
        assert self.capturer.is_audited("sys_data_audit_log") is False

    def test_plugin_name(self) -> None:
        """实现名 `db`（装配按配置解析）。"""
        assert self.capturer.plugin_name == "db"


class TestExplicitCapture(_CapturerCase):
    """显式留痕：转事件、暂存、去重与占位信封。"""

    def test_changes_are_staged(self) -> None:
        """多条变更逐条转事件并暂存，返回首个事件。"""
        envelope = self.capturer.capture(table="sys_user", model_id=1001, changes=_changes("name", "status"), actor=9)

        assert envelope.event_type == "sys.data.changed"
        assert staged_count() == 2
        assert envelope.payload.get("operator_id") == "9"
        assert envelope.payload.get("model_id") == "1001"

    def test_actor_falls_back_to_request_context(self) -> None:
        """未给操作人时取请求上下文。"""
        token = set_current_user_id(4242)
        try:
            envelope = self.capturer.capture(table="sys_user", model_id=1002, changes=_changes("name"))
        finally:
            reset_current_user_id(token)

        assert envelope.payload.get("operator_id") == "4242"

    def test_duplicate_field_is_skipped(self) -> None:
        """同 `(表, 主键, 字段)` 已占位时不重复暂存。"""
        reserve_capture_key("sys_user", 1003, "name")

        envelope = self.capturer.capture(table="sys_user", model_id=1003, changes=_changes("name"))

        assert staged_count() == 0
        assert envelope.payload.get("field") == TOUCH_FIELD

    def test_empty_changes_return_placeholder_without_staging(self) -> None:
        """空变更不产生记录：返回不落库的占位信封。"""
        envelope = self.capturer.capture(table="sys_user", model_id=1004, changes=ConcurrentStableList())

        assert staged_count() == 0
        assert envelope.payload.get("field") == TOUCH_FIELD
        assert envelope.payload.get("table") == "sys_user"

    def test_staged_events_can_be_drained(self) -> None:
        """暂存事件可一次排空（中间件收尾发射口径）。"""
        self.capturer.capture(table="sys_user", model_id=1005, changes=_changes("name"))

        drained = drain_staged()

        assert len(drained) == 1
        assert staged_count() == 0
