"""归档策略服务（Kiwi 3252）：四类校验、审计分片特批、唯一性、乐观锁与执行中互斥。

口径（14_01）：
- `create` / `update` 都过 `_validate`：目标 / 批次 / 登记表归属 / 时间字段类型；
- **审计分片表特批**：时间字段固定 `occurred_at`、只允许两段式（`archive_db`）、必须 `require_chain=true`；
- 同一张登记表同时只能有一条策略（`93001`）；`update` 要回传 `version`（`10004`）；
  有 `running` 批次时不可改 / 删（`93002`）；只有停用的策略可删（`10001`）。

真实写入类用例按 `POLICY_TABLES` **逐个分配不同登记表**，收尾硬删自造行（唯一约束要求一表一条）。
"""

# pyright: reportArgumentType=false
# 理由：造数助手把「可变关键字」透传给契约模型（调用方传的都是字面量），静态类型看不到具体形态；
# 值域由 pydantic 在运行期校验（这正是本批要验证的边界）。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import (
    ArchiveDataNotFoundError,
    ArchivePolicyDuplicateError,
    ArchivePolicyRunningError,
    ConcurrentConflictError,
    ParamError,
)
from bms_core.models.platform.archive import SysArchivePolicy
from bms_platform.domains.archive.schemas.archive import ArchivePolicyCreateRequest, ArchivePolicyUpdateRequest
from bms_platform.domains.archive.services.policy import ArchivePolicyService, utc_now
from tests_support.archive import delete_row, policy_table, seed_log, seed_policy
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3252)

_AUDIT_SHARD_TABLE = "sys_operation_log"
"""审计分片逻辑表（受特批规则约束：occurred_at + archive_db + require_chain）。"""


class _PolicyServiceCase(PlatformDbCase):
    """服务用例公共构造（平台库会话 + 收尾硬删自造策略）。"""

    _created: ConcurrentStableList[SysArchivePolicy] = ConcurrentStableList()

    def service(self) -> ArchivePolicyService:
        """真库服务。"""
        return ArchivePolicyService(self.session, get_settings())

    async def setup_layer(self) -> None:
        """前置：清空自造策略登记（收尾统一删）。"""
        await super().setup_layer()
        self._created.clear()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造策略（按主键重取，避免已删行再删报错）。"""
        for policy in self._created:
            fresh = await self.session.get(SysArchivePolicy, int(policy.id))
            if fresh is not None:
                await self.session.delete(fresh)
        await self.session.commit()
        await super().cleanup_layer()

    async def create(self, table_name: str, **overrides: object) -> SysArchivePolicy:
        """经服务新增一条策略并登记收尾清理。"""
        request = ArchivePolicyCreateRequest(
            table_name=table_name,
            time_field=str(overrides.pop("time_field", "created_at")),
            **overrides,
        )
        policy = await self.service().create(request)
        await self.session.commit()
        self._created.append(policy)
        return policy


class TestPolicyCreateValidation(_PolicyServiceCase):
    """新增策略的四类校验。"""

    async def test_create_uses_default_batch_size(self) -> None:
        """未给批次时取 `[archive].batch_size_default`。"""
        policy = await self.create(policy_table(0))

        assert policy.batch_size == get_settings().archive_options.batch_size_default
        assert policy.status == "enabled"

    async def test_create_rejects_bad_target(self) -> None:
        """非法归档目标（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=policy_table(1), time_field="created_at", target="tape")
            )

    async def test_create_rejects_bad_batch_size(self) -> None:
        """批次上界由服务判定（超 `max_batch_rows` 即 10001）；下界由契约拦（≥1）。"""
        max_rows = get_settings().archive_options.max_batch_rows

        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=policy_table(1), time_field="created_at", batch_size=max_rows + 1)
            )
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name=policy_table(1), time_field="created_at", batch_size=0)

    async def test_create_rejects_unregistered_table(self) -> None:
        """未登记的表（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=self.slug("absent-table"), time_field="created_at")
            )

    async def test_create_rejects_tenant_owned_table(self) -> None:
        """租户库表不可归档（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(ArchivePolicyCreateRequest(table_name="sys_user", time_field="created_at"))

    async def test_create_rejects_non_datetime_and_missing_field(self) -> None:
        """时间字段必须存在且为时间类型（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(ArchivePolicyCreateRequest(table_name=policy_table(1), time_field="id"))
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=policy_table(1), time_field=self.slug("no-column"))
            )

    async def test_create_rejects_planned_table(self) -> None:
        """已登记但未定稿（`status=planned`）的表不可归档：10001。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name="sys_ai_provider", time_field="created_at")
            )

    async def test_create_rejects_duplicate_table(self) -> None:
        """同一张表已有在用策略（93001）。"""
        await self.create(policy_table(1))

        with pytest.raises(ArchivePolicyDuplicateError):
            await self.service().create(ArchivePolicyCreateRequest(table_name=policy_table(1), time_field="created_at"))


class TestPolicyCreateAuditShard(_PolicyServiceCase):
    """审计分片表的特批规则。"""

    async def test_rejects_wrong_time_field(self) -> None:
        """审计分片的归档时间字段固定 `occurred_at`（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=_AUDIT_SHARD_TABLE, time_field="created_at", require_chain=True)
            )

    async def test_rejects_wrong_target(self) -> None:
        """审计分片只允许两段式归档（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(
                    table_name=_AUDIT_SHARD_TABLE,
                    time_field="occurred_at",
                    target="minio",
                    require_chain=True,
                )
            )

    async def test_rejects_chain_disabled(self) -> None:
        """审计分片必须开启哈希链校验（10001）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                ArchivePolicyCreateRequest(table_name=_AUDIT_SHARD_TABLE, time_field="occurred_at")
            )

    async def test_accepts_compliant_shard_policy(self) -> None:
        """合规特批（occurred_at + archive_db + require_chain）放行。"""
        policy = await self.create(
            _AUDIT_SHARD_TABLE,
            time_field="occurred_at",
            require_chain=True,
            target="archive_db",
        )

        assert policy.require_chain is True
        assert policy.table_name == _AUDIT_SHARD_TABLE


class TestPolicyUpdate(_PolicyServiceCase):
    """修改策略。"""

    async def test_update_changes_fields(self) -> None:
        """逐字段更新（时间字段 / 阈值 / 保留期 / 目标 / 批次 / 状态 / 链校验 / 备注）。"""
        policy = await self.create(policy_table(2))
        version = int(policy.version)

        updated = await self.service().update(
            int(policy.id),
            ArchivePolicyUpdateRequest(
                time_field="updated_at",
                threshold_days=7,
                retention_days=30,
                target="minio",
                batch_size=5,
                status="disabled",
                require_chain=True,
                remark="改后备注",
                version=version,
            ),
        )
        await self.session.commit()

        assert updated.time_field == "updated_at"
        assert updated.threshold_days == 7
        assert updated.retention_days == 30
        assert updated.target == "minio"
        assert updated.batch_size == 5
        assert updated.status == "disabled"
        assert updated.require_chain is True
        assert updated.remark == "改后备注"
        assert int(updated.version) == version + 1

    async def test_update_keeps_unspecified_fields(self) -> None:
        """未传的字段保持原值（备注只在传了才覆盖）。"""
        policy = await self.create(policy_table(3), remark="原备注")

        updated = await self.service().update(int(policy.id), ArchivePolicyUpdateRequest(version=int(policy.version)))
        await self.session.commit()

        assert updated.remark == "原备注"
        assert updated.time_field == "created_at"
        assert updated.status == "enabled"

    async def test_update_missing(self) -> None:
        """策略不存在（93005）。"""
        with pytest.raises(ArchiveDataNotFoundError):
            await self.service().update(9_000_000_000_000_000_030, ArchivePolicyUpdateRequest(version=1))

    async def test_update_rejects_running(self) -> None:
        """策略执行中（93002）。"""
        policy = await seed_policy(self.session, table_name=self.slug("upd-running"))
        await seed_log(self.session, table_name=policy.table_name, policy_id=int(policy.id), status="running")

        with pytest.raises(ArchivePolicyRunningError):
            await self.service().update(int(policy.id), ArchivePolicyUpdateRequest(version=int(policy.version)))

    async def test_update_rejects_version_conflict(self) -> None:
        """版本不匹配（10004）。"""
        policy = await seed_policy(self.session, table_name=self.slug("upd-stale"))

        with pytest.raises(ConcurrentConflictError):
            await self.service().update(int(policy.id), ArchivePolicyUpdateRequest(version=int(policy.version) + 3))

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（10001）。"""
        policy = await seed_policy(self.session, table_name=self.slug("upd-status"))

        with pytest.raises(ParamError):
            await self.service().update(
                int(policy.id), ArchivePolicyUpdateRequest(status="frozen", version=int(policy.version))
            )

    async def test_update_revalidates_table(self) -> None:
        """更新同样过登记校验：把时间字段改成非时间列即拒。"""
        policy = await self.create(policy_table(4))

        with pytest.raises(ParamError):
            await self.service().update(
                int(policy.id), ArchivePolicyUpdateRequest(time_field="id", version=int(policy.version))
            )


class TestPolicyDeleteAndList(_PolicyServiceCase):
    """删除（三类保护）与分页。"""

    async def test_delete_missing(self) -> None:
        """策略不存在（93005）。"""
        with pytest.raises(ArchiveDataNotFoundError):
            await self.service().delete(9_000_000_000_000_000_031)

    async def test_delete_rejects_running(self) -> None:
        """策略执行中（93002）。"""
        policy = await seed_policy(self.session, table_name=self.slug("del-running"), status="disabled")
        await seed_log(self.session, table_name=policy.table_name, policy_id=int(policy.id), status="running")

        with pytest.raises(ArchivePolicyRunningError):
            await self.service().delete(int(policy.id))

    async def test_delete_requires_disabled(self) -> None:
        """启用中的策略不可删（10001）。"""
        policy = await seed_policy(self.session, table_name=self.slug("del-enabled"))

        with pytest.raises(ParamError):
            await self.service().delete(int(policy.id))

    async def test_delete_soft_deletes(self) -> None:
        """停用策略可删（软删，列表不再出现）。"""
        table_name = self.slug("del-ok")
        policy = await seed_policy(self.session, table_name=table_name, status="disabled")

        await self.service().delete(int(policy.id))
        await self.session.commit()
        meta, rows = await self.service().list(page=1, size=10, table_name=table_name)

        assert int(str(meta["total"])) == 0
        assert not rows

    async def test_list_filters(self) -> None:
        """分页按表名与状态筛选。"""
        table_name = self.slug("list")
        await seed_policy(self.session, table_name=table_name)
        await seed_policy(self.session, table_name=table_name, status="disabled")

        meta, rows = await self.service().list(page=1, size=10, table_name=table_name, status="enabled")

        assert int(str(meta["total"])) == 1
        assert rows[0].status == "enabled"

    async def test_utc_now_is_naive(self) -> None:
        """模块级 `utc_now` 与服务层同口径（无时区的 UTC）。"""
        now = utc_now()

        assert now.tzinfo is None

    async def test_delete_row_helper(self) -> None:
        """造数助手的硬删：删掉自造策略后按主键取不到。"""
        policy = await seed_policy(self.session, table_name=self.slug("helper-del"))
        policy_id = int(policy.id)

        await delete_row(self.session, policy)

        assert await self.session.get(SysArchivePolicy, policy_id) is None
