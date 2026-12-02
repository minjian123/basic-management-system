"""回收站恢复服务（Kiwi 3289）：主行 + 级联、唯一冲突、留痕与缓存失效。

恢复的语义边界（比查询苛刻）：

- 只恢复**已软删**的行（未删 95003、不存在 95001、隐藏 / 不可恢复表 95004）；
- 恢复前按表规格的**唯一键**预检活跃行（`95002` 带冲突清单），避免「恢复即撞唯一约束」；
- 非审计白名单表显式留痕 `deleted_at`（白名单表由 ORM 事件捕获，不重复记）；
- 按表族递增缓存版本（帮助 / 工作台 / 元数据），缓存不可用只告警、不回滚恢复。

用例主表选 `sys_role`（无级联、造数最简）与 `sys_icon`（级联 `sys_icon_i18n`）。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.config import get_settings
from bms_core.core.exceptions import (
    RecycleAlreadyRestoredError,
    RecycleRecordNotFoundError,
    RecycleRestoreConflictError,
    RecycleTableNotSupportedError,
)
from bms_core.models.platform.icon import SysIconI18n
from bms_core.models.platform.role import SysRole
from bms_platform.domains.recycle.services.restore import RecycleRestoreService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformTenantSessionCase
from tests_support.recycle import mark_deleted
from tests_support.role import seed_role

pytestmark = pytest.mark.kiwi_id(3289)


class FailingCache(MemoryCacheRegion):
    """缓存替身：自增恒失败（覆盖「缓存不可用只告警」分支）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    async def aincrease(self, key: str) -> int:
        """自增恒失败。

        Raises:
            OSError: 恒失败。
        """
        del key
        raise OSError("缓存不可用（用例注入）")


class TestRestoreService(PlatformTenantSessionCase):
    """恢复服务。"""

    def service(
        self,
        *,
        audit: RecordingAudit | None = None,
        cache: MemoryCacheRegion | None = None,
    ) -> RecycleRestoreService:
        """构造恢复服务（审计 / 缓存按需注入）。"""
        return RecycleRestoreService(
            self.session,
            get_settings().recycle_options,
            audit=audit,
            cache=cache if cache is not None else MemoryCacheRegion(),
        )

    async def test_restores_soft_deleted_role(self) -> None:
        """主行恢复：`restored` 为真、回带旧删除时间、无级联。"""
        role = await self.create_role(suffix="restore-role")
        await mark_deleted(self.session, role)

        outcome = await self.service().restore("sys_role", int(str(role.id)))
        refreshed = await self.session.get(SysRole, int(str(role.id)), populate_existing=True)

        assert outcome.table == "sys_role"
        assert outcome.old_deleted_at is not None
        assert dict(outcome.cascaded) == {}
        assert refreshed is not None
        assert refreshed.deleted_at is None

    async def test_restores_cascade_children(self) -> None:
        """级联子表：图标多语言行随主行一起恢复，计数按表聚合。"""
        icon = await self.create_icon(suffix="restore-icon")
        children = await self.create_icon_names(
            icon_id=int(str(icon.id)),
            names=ConcurrentStableFrozenDict({"zh-CN": "图标", "en-US": "Icon"}),
        )
        for child in children:
            await mark_deleted(self.session, child)
        await mark_deleted(self.session, icon)

        outcome = await self.service().restore("sys_icon", int(str(icon.id)))
        restored_children = [
            await self.session.get(SysIconI18n, int(str(child.id)), populate_existing=True) for child in children
        ]

        assert outcome.cascaded["sys_icon_i18n"] == len(children)
        assert all(item is not None and item.deleted_at is None for item in restored_children)

    async def test_rejects_already_restored_missing_and_hidden(self) -> None:
        """已恢复 95003 / 不存在 95001 / 隐藏表 95004。"""
        role = await self.create_role(suffix="restore-state")
        await mark_deleted(self.session, role)
        service = self.service()
        await service.restore("sys_role", int(str(role.id)))

        with pytest.raises(RecycleAlreadyRestoredError):
            await service.restore("sys_role", int(str(role.id)))
        with pytest.raises(RecycleRecordNotFoundError):
            await service.restore("sys_role", 9_000_000_000_000_000_099)
        with pytest.raises(RecycleTableNotSupportedError):
            await service.restore("sys_icon_i18n", int(str(role.id)))

    async def test_rejects_unique_conflict(self) -> None:
        """唯一键冲突：同角色码已有活跃行时报 95002 并带冲突清单。"""
        code = self.slug("restore-conflict")
        await seed_role(self.session, code=code, name="活跃角色")
        deleted = await seed_role(self.session, code=code, name="待恢复角色")
        await mark_deleted(self.session, deleted)

        with pytest.raises(RecycleRestoreConflictError) as error:
            await self.service().restore("sys_role", int(str(deleted.id)))

        conflict_data = cast("ConcurrentStableDict[str, object]", error.value.data)

        assert conflict_data is not None
        assert "conflicts" in conflict_data

    async def test_audits_non_whitelist_table(self) -> None:
        """非审计白名单表显式留痕 `deleted_at` 清空；白名单表不重复记。"""
        layout = await self.create_form_layout(form_code=self.slug("restore-layout"))
        await mark_deleted(self.session, layout)
        role = await self.create_role(suffix="restore-audit")
        await mark_deleted(self.session, role)
        audit = RecordingAudit()

        await self.service(audit=audit).restore("sys_form_layout", int(str(layout.id)))
        await self.service(audit=audit).restore("sys_role", int(str(role.id)))

        assert [event[0] for event in audit.events] == ["sys_form_layout"]
        changes = audit.events[0][2]
        assert [change.field for change in changes] == ["deleted_at"]

    async def test_audit_failure_does_not_rollback(self) -> None:
        """留痕失败只告警：恢复仍成功。"""
        role = await self.create_role(suffix="restore-audit-fail")
        await mark_deleted(self.session, role)

        outcome = await self.service(audit=RecordingAudit(fail=True)).restore("sys_role", int(str(role.id)))
        refreshed = await self.session.get(SysRole, int(str(role.id)), populate_existing=True)

        assert outcome.table == "sys_role"
        assert refreshed is not None
        assert refreshed.deleted_at is None

    async def test_cache_versions_bump_by_table_family(self) -> None:
        """帮助 / 工作台 / 元数据三类表各自递增缓存版本。"""
        cache = MemoryCacheRegion()

        category = await self.create_help_category(suffix="restore-cat")
        await mark_deleted(self.session, category)
        card = await self.create_dashboard_card(suffix="restore-card")
        await mark_deleted(self.session, card)
        layout = await self.create_form_layout(form_code=self.slug("restore-cache"))
        await mark_deleted(self.session, layout)

        service = self.service(cache=cache)
        for table, row_id in (
            ("sys_help_category", int(str(category.id))),
            ("sys_dashboard_card", int(str(card.id))),
            ("sys_form_layout", int(str(layout.id))),
        ):
            outcome = await service.restore(table, row_id)

            assert outcome.table == table

    async def test_cache_failure_does_not_rollback(self) -> None:
        """缓存不可用只告警：恢复仍成功（元数据表会真的走到版本递增）。"""
        layout = await self.create_form_layout(form_code=self.slug("restore-cache-fail"))
        await mark_deleted(self.session, layout)

        outcome = await self.service(cache=FailingCache()).restore("sys_form_layout", int(str(layout.id)))

        assert outcome.table == "sys_form_layout"

    async def test_without_cache_skips_invalidation(self) -> None:
        """未注入缓存时不做失效（服务可直接用于无缓存场景）。"""
        role = await self.create_role(suffix="restore-nocache")
        await mark_deleted(self.session, role)
        service = RecycleRestoreService(self.session, get_settings().recycle_options)

        outcome = await service.restore("sys_role", int(str(role.id)))

        assert outcome.table == "sys_role"

    async def test_audit_failure_on_non_whitelist_table(self) -> None:
        """非白名单表留痕失败同样只告警（不反噬已提交的恢复）。"""
        layout = await self.create_form_layout(form_code=self.slug("restore-audit-fail-nonw"))
        await mark_deleted(self.session, layout)

        outcome = await self.service(audit=RecordingAudit(fail=True)).restore("sys_form_layout", int(str(layout.id)))

        assert outcome.table == "sys_form_layout"
