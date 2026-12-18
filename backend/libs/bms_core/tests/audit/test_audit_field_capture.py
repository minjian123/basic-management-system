"""字段级变更捕获与同事务发件箱（Kiwi 3001）。

为什么钉住：这是「业务提交即留痕、业务回滚即撤销」的唯一实现，六类分支错了会丢审计或误拒业务：
① 挂载幂等与开关（关闭时不挂、重复安装不重复挂）；
② 新增 / 修改 / 软删 / 物理删除四态取值（旧值新值方向错会让审计读反）；
③ 噪声列（更新时间 / 乐观锁版本）不入账，软删时间必须留痕；
④ 同 `(表, 主键, 字段)` 去重（与显式留痕通道共用占位键）；
⑤ 暂存转 `sys_outbox` 同事务入账，回滚必须丢弃暂存（不得下次 flush 补发）；
⑥ 预算截断与失败分档（`fail_closed` 真时业务回滚，假时只记错误日志）。

隔离口径（2026-11-30 拍板）：真挂全局 Session 事件，在**共享平台库**真 flush 本用例自造的 `sys_user`
行；租户主键按用例命名空间一次性派生，断言只看本租户的 `sys_outbox` 行；收尾 `uninstall` + `reset_capture_state`。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import select

from bms_core.audit import field_capture as capture_module
from bms_core.audit.events import DATA_CHANGED_EVENT
from bms_core.audit.field_capture import (
    _PENDING_KEY,
    install_field_audit,
    is_field_audit_installed,
    reserve_capture_key,
    reset_capture_state,
    uninstall_field_audit,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import AuditCaptureSettings, Settings
from bms_core.core.context import (
    reset_current_tenant_id,
    reset_current_user_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.core.exceptions import InternalError
from bms_core.models.outbox import SysOutbox
from bms_core.models.platform.user import SysUser
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(3001)


def _payload(row: SysOutbox) -> ConcurrentStableDict[str, Any]:
    """取发件箱行的载荷（驱动可能回 dict 或 JSON 文本）。

    Args:
        row: 发件箱行。

    Returns:
        ConcurrentStableDict[str, Any]: 载荷。
    """
    raw = row.payload
    if isinstance(raw, str):
        return ConcurrentStableDict(cast("Mapping[str, Any]", json.loads(raw)))
    return ConcurrentStableDict(cast("Mapping[str, Any]", raw))


class _CaptureCase(DbCase):
    """公共前置：真挂全局监听 + 租户 / 操作人上下文 + 自造行工具。"""

    db_kind = "tenant"
    tenant_id: str = ""
    tenant_int: int = 0
    operator_id: int = 0
    _tenant_token: Any = None
    _user_token: Any = None

    async def setup_layer(self) -> None:
        """挂监听、置上下文、清进程级状态。"""
        await super().setup_layer()
        self.tenant_id = str(int(uuid4().int % 1_000_000) + 9_000_000)
        self.tenant_int = int(self.tenant_id)
        self.operator_id = int(uuid4().int % 1_000_000) + 6_000_000
        reset_capture_state()
        uninstall_field_audit()
        install_field_audit()
        self._tenant_token = set_current_tenant_id(self.tenant_id)
        self._user_token = set_current_user_id(self.operator_id)

    async def cleanup_layer(self) -> None:
        """卸载监听、复位上下文、清去重键（不留全局副作用）。"""
        uninstall_field_audit()
        reset_capture_state()
        if self._user_token is not None:
            reset_current_user_id(self._user_token)
        if self._tenant_token is not None:
            reset_current_tenant_id(self._tenant_token)
        await super().cleanup_layer()

    def new_user(self, *, name: str = "审计测试用户") -> SysUser:
        """造一行本用例的用户（用户名带命名空间前缀）。

        Args:
            name: 昵称。

        Returns:
            SysUser: 未落库的模型实例。
        """
        return SysUser(
            username=f"{self.ns.prefix}_u{uuid4().hex[:6]}",
            password_hash="pbkdf2_sha256$1$salt$hash",
            name=name,
        )

    async def outbox_rows(self) -> ConcurrentStableList[SysOutbox]:
        """取本租户的字段级变更发件箱行。

        Returns:
            ConcurrentStableList[SysOutbox]: 行列表（插入序）。
        """
        result = await self.db.execute(
            select(SysOutbox)
            .where(SysOutbox.event_type == DATA_CHANGED_EVENT, SysOutbox.tenant_id == self.tenant_int)
            .order_by(SysOutbox.id)
        )
        return ConcurrentStableList(result.scalars().all())

    async def changes_for(self, field: str) -> ConcurrentStableList[ConcurrentStableDict[str, Any]]:
        """取指定字段的变更载荷。

        Args:
            field: 字段名。

        Returns:
            ConcurrentStableList[ConcurrentStableDict[str, Any]]: 载荷列表。
        """
        return ConcurrentStableList(
            payload for payload in (_payload(row) for row in await self.outbox_rows()) if payload.get("field") == field
        )


class TestInstall(_CaptureCase):
    """挂载幂等与开关。"""

    def test_install_is_idempotent(self) -> None:
        """重复安装返回真且不重复挂监听。"""
        assert is_field_audit_installed() is True
        assert install_field_audit() is True
        assert is_field_audit_installed() is True


class TestInsert(_CaptureCase):
    """新增：非空列逐条留痕，噪声列跳过。"""

    async def test_insert_writes_outbox_rows(self) -> None:
        """新增一行即按字段逐条入发件箱（旧值为空、新值为写入值）。"""
        user = self.new_user()
        self.db.add(user)

        await self.db.flush()
        await self.db.commit()

        username_rows = await self.changes_for("username")
        assert len(username_rows) == 1
        assert username_rows[0].get("new_value") == user.username
        assert "old_value" not in username_rows[0]
        assert username_rows[0].get("table") == "sys_user"
        assert username_rows[0].get("operator_id") == str(self.operator_id)

        assert list(await self.changes_for("updated_at")) == []
        assert list(await self.changes_for("version")) == []

    async def test_reserved_key_is_not_captured(self) -> None:
        """已被显式留痕占位的键不重复入账（两通道共用占位键）。"""
        user = self.new_user()
        reserve_capture_key("sys_user", None, "username")
        self.db.add(user)

        await self.db.flush()
        await self.db.commit()

        assert list(await self.changes_for("username")) == []


class TestUpdateAndDelete(_CaptureCase):
    """修改 / 软删 / 物理删除三态取值方向。"""

    async def test_update_records_old_and_new(self) -> None:
        """修改：旧值与新值都入载荷。"""
        user = self.new_user(name="旧昵称")
        self.db.add(user)
        await self.db.commit()

        user.name = "新昵称"
        await self.db.flush()
        await self.db.commit()

        name_rows = await self.changes_for("name")
        updates = [row for row in name_rows if row.get("old_value") is not None]
        assert len(updates) == 1
        assert updates[0].get("old_value") == "旧昵称"
        assert updates[0].get("new_value") == "新昵称"

    async def test_soft_delete_records_deleted_at(self) -> None:
        """软删：`deleted_at` 必须留痕（不得当噪声列跳过）。"""
        user = self.new_user()
        self.db.add(user)
        await self.db.commit()

        user.soft_delete()
        await self.db.flush()
        await self.db.commit()

        deleted_rows = await self.changes_for("deleted_at")
        assert len(deleted_rows) == 1
        assert deleted_rows[0].get("new_value") is not None
        assert "old_value" not in deleted_rows[0]

    async def test_physical_delete_records_old_values(self) -> None:
        """物理删除：旧值入载荷、新值为空。"""
        user = self.new_user()
        self.db.add(user)
        await self.db.commit()
        username = user.username

        await self.db.delete(user)
        await self.db.flush()
        await self.db.commit()

        username_rows = await self.changes_for("username")
        deleted = [row for row in username_rows if "new_value" not in row]
        assert len(deleted) == 1
        assert deleted[0].get("old_value") == username


class TestBudgetAndRollback(_CaptureCase):
    """预算截断、回滚丢弃与卸载停止捕获。"""

    async def test_budget_truncates_changes(self) -> None:
        """单事务预算为 1 时只入一条（溢出丢弃并告警）。"""
        limited = Settings(audit_capture=AuditCaptureSettings(max_changes_per_tx=1))
        self.monkeypatch.setattr(capture_module, "get_settings", lambda: limited)
        self.db.add(self.new_user())

        await self.db.flush()
        await self.db.commit()

        assert len(await self.outbox_rows()) == 1

    async def test_rollback_discards_pending(self) -> None:
        """回滚后暂存被丢弃（不得在下次 flush 补发）。"""
        self.db.add(self.new_user())
        await self.db.flush()
        await self.db.rollback()

        assert _PENDING_KEY not in self.db.info
        assert list(await self.outbox_rows()) == []

    async def test_disabled_capture_skips_flush(self) -> None:
        """采集开关关闭时 flush 不产生任何变更（监听已挂但直接返回）。"""
        disabled = Settings(audit_capture=AuditCaptureSettings(enabled=False))
        self.monkeypatch.setattr(capture_module, "get_settings", lambda: disabled)
        self.db.add(self.new_user())

        await self.db.flush()
        await self.db.commit()

        assert list(await self.outbox_rows()) == []

    async def test_uninstall_stops_capture(self) -> None:
        """卸载后不再捕获（生产不调用，仅测试隔离口径）。"""
        uninstall_field_audit()
        assert is_field_audit_installed() is False

        self.db.add(self.new_user())
        await self.db.flush()
        await self.db.commit()

        assert list(await self.outbox_rows()) == []


class TestFailClosed(_CaptureCase):
    """发件箱写入失败分档：强一致回滚 / 只记日志放行。"""

    async def test_fail_closed_raises_and_rolls_back(self) -> None:
        """租户主键非数值导致入账失败：fail_closed 真时抛内部错误（业务事务随之中止）。"""
        token = set_current_tenant_id("not-a-number")
        try:
            self.db.add(self.new_user())

            with pytest.raises(InternalError):
                await self.db.flush()
        finally:
            await self.db.rollback()
            reset_current_tenant_id(token)

        assert list(await self.outbox_rows()) == []

    async def test_fail_closed_false_only_logs(self) -> None:
        """fail_closed 假时只记错误日志并放行（不阻断业务写）。"""
        relaxed = Settings(audit_capture=AuditCaptureSettings(fail_closed=False))
        self.monkeypatch.setattr(capture_module, "get_settings", lambda: relaxed)
        token = set_current_tenant_id("not-a-number")
        try:
            self.db.add(self.new_user())
            await self.db.flush()
            await self.db.commit()
        finally:
            reset_current_tenant_id(token)

        assert list(await self.outbox_rows()) == []


class TestInstallSwitch(DbCase):
    """未安装态：开关关闭不挂、卸载幂等。"""

    async def test_disabled_settings_does_not_install(self) -> None:
        """`[audit_capture].enabled=false` 时安装返回假且不挂监听。"""
        uninstall_field_audit()

        assert install_field_audit(Settings(audit_capture=AuditCaptureSettings(enabled=False))) is False
        assert is_field_audit_installed() is False

    async def test_uninstall_without_install_is_noop(self) -> None:
        """未安装时卸载为幂等空操作。"""
        uninstall_field_audit()

        uninstall_field_audit()

        assert is_field_audit_installed() is False
