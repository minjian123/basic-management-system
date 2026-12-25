"""审计分片预创建适配（Kiwi 3644；任务 13/02_03）。

- `audit_log_type_of`：逻辑表 → 审计日志类型（唯一映射来自 `LOGIC_TABLES`）；
- `audit_shard_type_label`：审计取 `log_type`，非审计回落逻辑表名（摘要 / 接口展示标识同源）。
"""

from __future__ import annotations

import pytest

from bms_core.audit.precreate import audit_log_type_of, audit_shard_type_label
from bms_core.audit.shards import (
    LOG_TYPE_DATA_AUDIT,
    LOG_TYPE_LOGIN,
    LOG_TYPE_OPEN,
    LOG_TYPE_OPERATION,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3644)


class TestAuditPrecreateMapping(UnitCase):
    """审计日志逻辑表映射与展示标识。"""

    async def test_audit_log_type_of_four_types(self) -> None:
        """四类审计逻辑表映射到对应 `log_type`。"""
        assert audit_log_type_of("sys_operation_log") == LOG_TYPE_OPERATION
        assert audit_log_type_of("sys_login_log") == LOG_TYPE_LOGIN
        assert audit_log_type_of("sys_data_audit_log") == LOG_TYPE_DATA_AUDIT
        assert audit_log_type_of("sys_open_log") == LOG_TYPE_OPEN
        assert audit_log_type_of("ai_chat_log") is None
        assert audit_log_type_of("tmp_unknown_shard") is None

    async def test_audit_shard_type_label_falls_back_to_logical_table(self) -> None:
        """审计表返回 `log_type`；非审计 / `planned` 回落逻辑表名。"""
        assert audit_shard_type_label("sys_open_log") == LOG_TYPE_OPEN
        assert audit_shard_type_label("ai_chat_log") == "ai_chat_log"
        assert audit_shard_type_label("tmp_unknown_shard") == "tmp_unknown_shard"
