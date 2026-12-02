"""审计捕获替身：记录字段级事件，或按构造失败（验证「留痕失败不反噬业务写」）。

用法口径：审计捕获是**业务端口**（`AuditCapturer`），用例把它作为构造入参交给被测服务即可，
不替换引擎 / 会话（G7 不适用），也不改装配态（P5）。

为什么上提：`permission_meta` 与 `platform_config` 两个域的服务都要「有捕获器就留痕、捕获失败只告警」，
同一动作出现在第二条用例里就该收在一处，避免每个文件各写一份。
"""

from __future__ import annotations

from typing import cast

from bms_core.audit.base import AuditCapturer, FieldChange
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.events.base import EventEnvelope

__all__ = ["RecordingAudit"]


class RecordingAudit(AuditCapturer):
    """记录字段级变更的审计捕获器替身。

    - `events`：`(表名, 记录主键, 字段级变更)` 的插入序清单；
    - `fail=True`：每次捕获都抛错，用于验证「留痕失败只告警」分支。
    """

    auto_register: bool = False

    def __init__(self, *, fail: bool = False) -> None:
        """初始化。

        Args:
            fail: 是否在每次捕获时抛错。
        """
        self.events: ConcurrentStableList[tuple[str, int, ConcurrentStableList[FieldChange]]] = ConcurrentStableList()
        self._fail = fail

    def is_audited(self, table: str) -> bool:
        """所有表都视为纳入审计（替身只关心是否被调用）。

        Args:
            table: 逻辑表名（替身忽略）。

        Returns:
            bool: 恒 True。
        """
        del table
        return True

    def capture(
        self,
        *,
        table: str,
        model_id: int,
        changes: ConcurrentStableList[FieldChange],
        actor: int | None = None,
    ) -> EventEnvelope:
        """记录一次字段级变更（或按构造抛错）。

        Args:
            table: 逻辑表名。
            model_id: 记录主键。
            changes: 字段级变更。
            actor: 操作人（替身忽略）。

        Returns:
            EventEnvelope: 契约要求返回的信封；替身不构造真实信封——被测服务只发起捕获、不消费返回值，
            故返回类型占位（`cast` 满足契约，运行时为 None）。

        Raises:
            RuntimeError: `fail=True` 时抛出。
        """
        del actor
        if self._fail:
            raise RuntimeError("审计捕获不可用")
        self.events.add((table, model_id, changes))
        return cast("EventEnvelope", None)
