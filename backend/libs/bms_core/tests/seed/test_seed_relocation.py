"""三类清单种子归位（16-1 第三批）：任务 / 工作台 / 参数真实执行、幂等与保留语义。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from sqlalchemy import delete, select

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.db.sync import DbSession
from bms_core.models.platform.dashboard import (
    SCOPE_PLATFORM,
    SysDashboardCard,
    SysDashboardCardI18n,
    SysDashboardTemplate,
)
from bms_core.models.platform.task import SysTask
from bms_core.seed.executor import run_data_seed
from bms_core.tenant.seed.dashboard import seed_dashboard_template_entry
from bms_core.testing.case import DbCase, UnitCase

pytestmark = [
    pytest.mark.kiwi_id(3532),
    pytest.mark.xdist_group("seed-relocation"),
]
"""种子归位用例操作共享默认数据，串行执行避免并行插入同一自然键。"""

_SEED_TASKS = "seed-tasks"
_SEED_DASHBOARD = "seed-dashboard"
_SEED_CONFIG = "seed-config"


async def _run(session: DbSession, name: str) -> None:
    """按种子名执行数据文件（测试内直连通用执行器）。"""
    await run_data_seed(session, ConcurrentStableDict({"seed": name}))


class TestSeedConfigSource(UnitCase):
    """参数常量来自数据文件（不是第二份代码清单）。"""

    def test_defaults_loaded_from_data_file(self) -> None:
        """参数条数与首项来自 `seed-config.toml`。"""
        from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS

        # 16-5 新增 `import.precheck.error_limit`（67 → 68）；01-01 新增 `wf.task_timeout_days`（68 → 69）；
        # 01-04 新增 10 个 `open.*` 参数（69 → 79）；03-02 新增 2 个 `open.alert.*` 告警阈值参数（79 → 81）；
        # 13 阶段 01-02 新增 14 个 `monitor.*` / `backup.*` 参数（81 → 95）
        assert len(PLATFORM_CONFIG_DEFAULTS) == 95
        assert PLATFORM_CONFIG_DEFAULTS[0].config_key == "captcha.scene.login.required"
        assert PLATFORM_CONFIG_DEFAULTS[-1].config_key == "backup.offsite_storage_enabled"


class TestSeedTasks(DbCase):
    """内置任务：幂等校正，启停与运行痕迹保留。"""

    db_kind = "tenant"

    async def _task(self, code: str) -> SysTask | None:
        statement = (
            select(SysTask)
            .where(SysTask.code == code, SysTask.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return (await self.db.execute(statement)).scalars().first()

    async def test_real_execution_and_preserve(self) -> None:
        """首次写入十条；重复执行校正名称 / cron，但保留启停与下次到期。"""
        await _run(self.db, _SEED_TASKS)
        codes = ("cleanup_orphan_parts", "archive_audit_logs", "expire_notices")
        for code in codes:
            assert await self._task(code) is not None

        row = await self._task("cleanup_orphan_parts")
        assert row is not None
        row.name = "被运营改过"
        row.status = "disabled"
        row.enabled = False
        next_run = datetime(2030, 1, 1, 3, 0, 0)
        row.next_run_at = next_run
        await self.db.flush()

        await _run(self.db, _SEED_TASKS)

        row = await self._task("cleanup_orphan_parts")
        assert row is not None
        assert row.name == "孤儿分片清理"
        assert row.cron == "0 3 * * *"
        assert row.status == "disabled"
        assert row.enabled is False
        assert row.next_run_at == next_run


class TestSeedDashboard(DbCase):
    """工作台：卡片与英文文案只增不改；模板由启用卡片派生。"""

    db_kind = "tenant"

    async def _card(self, code: str) -> SysDashboardCard | None:
        statement = (
            select(SysDashboardCard)
            .where(SysDashboardCard.code == code, SysDashboardCard.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return (await self.db.execute(statement)).scalars().first()

    async def _clear_dashboard(self) -> None:
        """清掉本用例事务内的六张内置卡与平台模板（限定范围；提交后即恢复共享库原貌）。"""
        codes = ["todo", "notification", "notice", "quick_links", "help", "stats"]
        await self.db.execute(
            delete(SysDashboardCardI18n).where(
                SysDashboardCardI18n.locale == "en-US",
                SysDashboardCardI18n.mid.in_(select(SysDashboardCard.id).where(SysDashboardCard.code.in_(codes))),
            )
        )
        await self.db.execute(delete(SysDashboardTemplate).where(SysDashboardTemplate.scope == SCOPE_PLATFORM))
        await self.db.execute(delete(SysDashboardCard).where(SysDashboardCard.code.in_(codes)))
        await self.db.flush()

    async def cleanup_layer(self) -> None:
        """收尾清掉本类写入的平台模板与内置卡并提交（防止共享库残留影响布局解析用例）。

        2026-12-14 起因：`test_template_derived_from_cards` 落下的 scope=platform 模板行会让
        `dashboard/services/test_dashboard.py::test_resolve_layout_falls_back_to_empty` 解析到
        `platform` 而非 `empty`（CI 流水线 2125 实证）。
        """
        await self._clear_dashboard()
        await self.db.commit()
        await super().cleanup_layer()

    async def test_cards_and_i18n_insert_only(self) -> None:
        """首次写入六卡六文案；重复执行不覆盖租户改过的名称与停用状态。"""
        await self._clear_dashboard()
        await _run(self.db, _SEED_DASHBOARD)
        card = await self._card("todo")
        assert card is not None
        card.name = "运营改名"
        card.status = "disabled"
        await self.db.flush()

        await _run(self.db, _SEED_DASHBOARD)

        card = await self._card("todo")
        assert card is not None
        assert card.name == "运营改名"
        assert card.status == "disabled"
        i18n_statement = (
            select(SysDashboardCardI18n)
            .where(SysDashboardCardI18n.mid == int(card.id), SysDashboardCardI18n.locale == "en-US")
            .where(SysDashboardCardI18n.deleted_at.is_(None))
        )
        assert (await self.db.execute(i18n_statement)).scalars().first() is not None

    async def test_template_derived_from_cards(self) -> None:
        """模板种子按启用卡片生成一份平台默认布局，重复执行不重复插入。"""
        await self._clear_dashboard()
        await _run(self.db, _SEED_DASHBOARD)
        await seed_dashboard_template_entry(self.db, ConcurrentStableDict())

        statement = (
            select(SysDashboardTemplate)
            .where(SysDashboardTemplate.scope == SCOPE_PLATFORM)
            .where(SysDashboardTemplate.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        templates = (await self.db.execute(statement)).scalars().all()
        assert len(templates) == 1
        layout = json.loads(templates[0].layout_config)
        codes = [item["code"] for item in layout["cards"]]
        # 共享库并行用例会留下自己的卡片；只断言本用例六张内置卡的相对顺序与去重，
        # 不要求布局恰好等于六张（否则会被他人卡片的数量淹没）。
        expected = ["todo", "notification", "notice", "quick_links", "help", "stats"]
        assert [code for code in codes if code in expected] == expected
        assert len(codes) == len(set(codes))

        await seed_dashboard_template_entry(self.db, ConcurrentStableDict())
        templates = (await self.db.execute(statement)).scalars().all()
        assert len(templates) == 1


class TestSeedConfig(DbCase):
    """系统参数：未覆盖行校正，已覆盖行整行跳过。"""

    db_kind = "tenant"

    async def _config(self, key: str) -> SysConfig | None:
        statement = (
            select(SysConfig)
            .where(SysConfig.config_key == key, SysConfig.deleted_at.is_(None))
            .execution_options(populate_existing=True)
        )
        return (await self.db.execute(statement)).scalars().first()

    async def test_wrapper_counts_and_is_idempotent(self) -> None:
        """初始化通道薄封装按数据文件补行、返回新增数，并在内部提交（此处替换为不提交）。"""
        from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS, seed_configs

        keys = [item.config_key for item in PLATFORM_CONFIG_DEFAULTS]
        await self.db.execute(delete(SysConfig).where(SysConfig.config_key.in_(keys)))
        await self.db.flush()

        async def noop() -> None:
            return None

        self.monkeypatch.setattr(self.db, "commit", noop)
        assert await seed_configs(self.db) == len(keys)
        assert await seed_configs(self.db) == 0

    async def test_overridden_row_is_not_touched(self) -> None:
        """`is_overridden=true` 的行即使值被改也不校正。"""
        await _run(self.db, _SEED_CONFIG)
        row = await self._config("password.min_length")
        assert row is not None
        try:
            row.value = "12"
            row.remark = "租户改过"
            row.is_overridden = True
            await self.db.flush()

            await _run(self.db, _SEED_CONFIG)

            row = await self._config("password.min_length")
            assert row is not None
            assert row.value == "12"
            assert row.remark == "租户改过"
        finally:
            # 共享库「成功即提交」：本用例改的是种子行，收尾必须还原为声明默认值，
            # 否则后续口令策略用例会读到 12 并失败（推送环实测）。
            row = await self._config("password.min_length")
            if row is not None:
                row.value = "8"
                row.remark = "密码最小长度"
                row.is_overridden = False
                await self.db.commit()

    async def test_unoverridden_row_is_corrected(self) -> None:
        """`is_overridden=false` 的行按声明校正值与备注，但保留启停状态。"""
        await _run(self.db, _SEED_CONFIG)
        row = await self._config("password.max_length")
        assert row is not None
        row.value = "1"
        row.remark = "旧备注"
        row.status = "disabled"
        row.is_overridden = False
        await self.db.flush()

        await _run(self.db, _SEED_CONFIG)

        row = await self._config("password.max_length")
        assert row is not None
        assert row.value == "128"
        assert row.remark == "密码最大长度"
        assert row.status == "disabled"
