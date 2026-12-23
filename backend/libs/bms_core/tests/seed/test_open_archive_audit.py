"""网络回调调用日志归档策略与审计脱敏白名单（阶段十 01_04；Kiwi 3617）。

覆盖：
- `sys_open_log` 90 天归档策略种子（数据文件四行与 `ARCHIVE_POLICY_SEEDS` 同步、真实执行幂等与保留状态）；
- `LOGIC_TABLES["open"] == "sys_open_log"`；`sys_open_log` / `sys_webhook_log` 字段级审计边界；
- `[log].redact_keys` 追加 `client_secret_hash` 与 `mask_sensitive` / `encode_audit_value` 脱敏截断；
- `[audit_log].exclude_paths` 追加 `/api/open`（配置与模型默认一致）。
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import delete, select

from bms_core.audit.events import encode_audit_value
from bms_core.audit.shards import LOGIC_TABLES
from bms_core.audit.tables import is_audited_table
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import AuditLogSettings, get_settings
from bms_core.core.logging import mask_sensitive
from bms_core.models.platform.archive import SysArchivePolicy
from bms_core.seed.datafile import data_seed_path, load_data_file
from bms_core.tenant.seed.archive import ARCHIVE_POLICY_SEEDS, seed_archive_policies_entry
from bms_core.testing.case import DbCase, UnitCase

pytestmark = [
    pytest.mark.kiwi_id(3617),
    pytest.mark.xdist_group("seed-relocation"),
]

_ARCHIVE_SEED_FILE = "platform/platform/seed-archive-policies.toml"
_POLICY_TABLES = ("sys_operation_log", "sys_login_log", "sys_data_audit_log", "sys_open_log")


class TestArchivePolicySeedData(UnitCase):
    """数据文件与遗留常量一致性。"""

    def test_data_file_has_four_policies_including_open_log(self) -> None:
        """数据文件恰四行，第四行 `sys_open_log` 90/180/archive_db/1000/require_chain=true。"""
        package = load_data_file(data_seed_path(_ARCHIVE_SEED_FILE))

        assert len(package.rows) == 4
        row = package.rows[3]
        assert row.table == "sys_archive_policy"
        assert list(row.key.items()) == [("table_name", "sys_open_log")]
        assert row.values["time_field"] == "occurred_at"
        assert row.values["threshold_days"] == 90
        assert row.values["retention_days"] == 180
        assert row.values["target"] == "archive_db"
        assert row.values["batch_size"] == 1000
        assert row.values["require_chain"] is True
        assert "开放接口调用审计" in str(row.values["remark"])

    def test_legacy_constant_syncs_with_data_file(self) -> None:
        """`ARCHIVE_POLICY_SEEDS` 四项且与数据文件逐字段一致。"""
        package = load_data_file(data_seed_path(_ARCHIVE_SEED_FILE))

        assert len(ARCHIVE_POLICY_SEEDS) == len(package.rows) == 4
        for seed, row in zip(ARCHIVE_POLICY_SEEDS, package.rows, strict=True):
            assert seed.table_name == row.key["table_name"]
            assert seed.time_field == row.values["time_field"]
            assert seed.threshold_days == row.values["threshold_days"]
            assert seed.retention_days == row.values["retention_days"]
            assert seed.target == row.values["target"]
            assert seed.batch_size == row.values["batch_size"]
            assert seed.require_chain == row.values["require_chain"]
            assert seed.remark == row.values["remark"]

    def test_open_log_is_registered_audit_shard_type(self) -> None:
        """`open` 日志类型映射 `sys_open_log`；审计自身表硬排除且 `sys_webhook_log` 不纳入。"""
        assert LOGIC_TABLES["open"] == "sys_open_log"
        assert is_audited_table("sys_open_log") is False
        assert is_audited_table("sys_webhook_log") is False


class TestArchivePolicySeedEntry(DbCase):
    """真实执行：四类策略插入与校正幂等，启停状态保留。"""

    db_kind = "platform"

    async def cleanup_layer(self) -> None:
        """清理本用例写入的四条策略行（共享平台库无残留）。"""
        await self.db.execute(delete(SysArchivePolicy).where(SysArchivePolicy.table_name.in_(_POLICY_TABLES)))
        await self.db.commit()
        await super().cleanup_layer()

    async def _policy(self, table_name: str) -> SysArchivePolicy | None:
        statement = (
            select(SysArchivePolicy)
            .where(SysArchivePolicy.table_name == table_name, SysArchivePolicy.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return (await self.db.execute(statement)).scalars().first()

    async def test_entry_inserts_and_corrects_preserving_status(self) -> None:
        """首次写入四行；改阈值与停用后再跑校正阈值且保留启停。"""
        await seed_archive_policies_entry(self.db, ConcurrentStableDict())
        for table_name in _POLICY_TABLES:
            assert await self._policy(table_name) is not None
        row = await self._policy("sys_open_log")
        assert row is not None
        assert row.time_field == "occurred_at"
        assert row.threshold_days == 90
        assert row.retention_days == 180
        assert row.target == "archive_db"
        assert row.batch_size == 1000
        assert row.require_chain is True
        assert row.status == "enabled"

        row.threshold_days = 1
        row.remark = "人工修改"
        row.status = "disabled"
        await self.db.flush()
        await seed_archive_policies_entry(self.db, ConcurrentStableDict())
        refreshed = await self._policy("sys_open_log")
        assert refreshed is not None
        assert refreshed.threshold_days == 90
        assert refreshed.remark == "开放接口调用审计 90 天归档（链校验后整月迁出）"
        assert refreshed.status == "disabled"


class TestOpenAuditMaskingConfig(UnitCase):
    """脱敏键、截断与外部开放前缀操作日志排除。"""

    def test_redact_keys_and_exclude_paths(self) -> None:
        """`[log].redact_keys` 含 `client_secret_hash`；`[audit_log].exclude_paths` 含 `/api/open`。"""
        settings = get_settings()

        assert "client_secret_hash" in settings.log.redact_keys
        assert "/api/open" in settings.audit_log.exclude_paths
        assert "/api/open" in AuditLogSettings().exclude_paths
        assert "/api/v1/auth/login" in AuditLogSettings().exclude_paths

    def test_mask_sensitive_covers_secret_token_and_client_secret_hash(self) -> None:
        """`secret` / `client_secret` / `token` / `client_secret_hash` 均掩码为 `***`。"""
        masked = mask_sensitive(
            ConcurrentStableDict(
                {
                    "secret": "enc:v1:abc",
                    "client_secret": "plain-secret",
                    "token": "jwt-token",
                    "client_secret_hash": "pbkdf2:hash",
                    "name": "订阅A",
                }
            )
        )
        result = cast("ConcurrentStableDict[str, object]", masked)

        assert result["secret"] == "***"
        assert result["client_secret"] == "***"
        assert result["token"] == "***"
        assert result["client_secret_hash"] == "***"
        assert result["name"] == "订阅A"

    def test_encode_audit_value_masks_and_truncates(self) -> None:
        """字段级审计编码按字段名脱敏，超 `max_value_chars` 截断并标记。"""
        limit = get_settings().audit_capture.max_value_chars

        assert encode_audit_value("secret", "plain-secret") == "***"
        encoded = encode_audit_value("name", "x" * (limit + 10))
        assert encoded is not None
        assert encoded.endswith("…(truncated)")
        assert len(encoded) == limit + len("…(truncated)")

    def test_audit_value_none_passthrough(self) -> None:
        """`None` 值编码原样返回 `None`（覆盖编码早退分支）。"""
        assert encode_audit_value("name", None) is None
