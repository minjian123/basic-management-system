"""工作台种子（Kiwi 2632）：内置卡、英文文案与平台默认模板（只增不改）。

为什么这层要测：工作台种子是「新租户登进来有没有卡片」的唯一来源，口径是**只增不改**——重复执行
不能覆盖租户已调整的卡名 / 排序，也不能把删掉的卡再加回来；平台默认模板只建一份，多了会让
「未自定义角色」的布局选择出现歧义。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.models.platform.dashboard import (
    SysDashboardCard,
    SysDashboardCardI18n,
    SysDashboardTemplate,
)
from bms_core.tenant.seed import dashboard as dashboard_module
from bms_core.tenant.seed.dashboard import (
    BUILTIN_CARDS,
    PLATFORM_TEMPLATE_NAME,
    SEED_LOCALE_EN,
    DashboardSeedOutcome,
    _active_cards,
    _ensure_en_text,
    seed_dashboard,
    seed_dashboard_entry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2632)


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _url(path: Any) -> str:
    """一次性 SQLite 文件库连接串。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class TestBuiltinCards(UnitCase):
    """内置卡清单口径。"""

    async def test_cards_are_unique_and_ordered(self) -> None:
        """编码唯一、排序递增、渲染键与英文名齐备。"""
        codes = [spec.code for spec in BUILTIN_CARDS]
        assert len(codes) == len(set(codes))
        sorts = [spec.sort for spec in BUILTIN_CARDS]
        assert sorts == sorted(sorts)
        assert all(spec.render_key and spec.name_en for spec in BUILTIN_CARDS)
        assert SEED_LOCALE_EN == "en-US"
        assert PLATFORM_TEMPLATE_NAME == "平台默认布局"

    async def test_outcome_defaults(self) -> None:
        """结果对象各项默认 0（便于只断非零项）。"""
        outcome = DashboardSeedOutcome()
        assert (outcome.created_cards, outcome.created_texts, outcome.created_templates) == (0, 0, 0)


@pytest.mark.own_db("工作台种子：只在 workdir 下的一次性 SQLite 文件建卡片 / 文案 / 模板三张表", scope="create")
class TestSeedDashboard(UnitCase):
    """写入与幂等：首次三态计数、二次全零、只补文案、模板只建一份。"""

    async def _factory(self, name: str) -> async_sessionmaker[AsyncSession]:
        """建库并返回会话工厂（三张表）。

        Args:
            name: 库文件名。

        Returns:
            async_sessionmaker[AsyncSession]: 会话工厂。
        """
        engine = create_async_engine(_url(self.workdir / name), poolclass=NullPool)
        self._engines = getattr(self, "_engines", [])
        self._engines.append(engine)
        async with engine.begin() as connection:
            await connection.run_sync(SysDashboardCard.__table__.create)
            await connection.run_sync(SysDashboardCardI18n.__table__.create)
            await connection.run_sync(SysDashboardTemplate.__table__.create)
        return async_sessionmaker(engine, expire_on_commit=False)

    async def _dispose(self) -> None:
        """释放本用例建的全部引擎。"""
        for engine in cast("list[Any]", getattr(self, "_engines", [])):
            await engine.dispose()

    async def test_first_run_writes_all_then_idempotent(self) -> None:
        """首次建卡 + 文案 + 模板，二次执行全为 0。"""
        factory = await self._factory("dashboard.db")
        try:
            async with factory() as session:
                outcome = await seed_dashboard(session)
                await session.commit()
            assert outcome.created_cards == len(BUILTIN_CARDS)
            assert outcome.created_texts == len(BUILTIN_CARDS)
            assert outcome.created_templates == 1
            async with factory() as session:
                second = await seed_dashboard(session)
                await session.commit()
            assert (second.created_cards, second.created_texts, second.created_templates) == (0, 0, 0)
        finally:
            await self._dispose()

    async def test_only_missing_texts_are_filled(self) -> None:
        """卡片已在但缺英文文案：只补文案，不重建卡。"""
        factory = await self._factory("dashboard_texts.db")
        try:
            async with factory() as session:
                first = BUILTIN_CARDS[0]
                session.add(
                    SysDashboardCard(
                        code=first.code,
                        name=first.name,
                        card_type="builtin",
                        render_key=first.render_key,
                        data_endpoint=first.data_endpoint,
                        default_width=first.default_width,
                        default_height=first.default_height,
                        mobile_supported=first.mobile_supported,
                        sort=first.sort,
                        status="enabled",
                    )
                )
                await session.commit()
            async with factory() as session:
                outcome = await seed_dashboard(session)
                await session.commit()
            assert outcome.created_cards == len(BUILTIN_CARDS) - 1
            assert outcome.created_texts == len(BUILTIN_CARDS)
            assert outcome.created_templates == 1
        finally:
            await self._dispose()

    async def test_existing_platform_template_is_kept(self) -> None:
        """已有平台默认模板时不重建（布局以既有为准）。"""
        factory = await self._factory("dashboard_template.db")
        try:
            async with factory() as session:
                session.add(
                    SysDashboardTemplate(
                        scope="platform",
                        role_id=0,
                        name="租户自定义过",
                        layout_config="[]",
                        status="enabled",
                    )
                )
                await session.commit()
            async with factory() as session:
                outcome = await seed_dashboard(session)
                await session.commit()
                templates = (await session.execute(select(SysDashboardTemplate))).scalars().all()
            assert outcome.created_templates == 0
            assert [item.name for item in templates] == ["租户自定义过"]
        finally:
            await self._dispose()

    async def test_active_cards_and_text_helper(self) -> None:
        """启用卡片按 sort / code 排序；已有文案时助手返回 False。"""
        factory = await self._factory("dashboard_active.db")
        try:
            async with factory() as session:
                await seed_dashboard(session)
                await session.commit()
                cards = await _active_cards(session)
                assert [card.sort for card in cards] == sorted(card.sort for card in cards)
                first = cards[0]
                assert await _ensure_en_text(session, int(first.id), "另一个英文名") is False
        finally:
            await self._dispose()

    async def test_entry_delegates(self) -> None:
        """分支入口就是种子本体（不建连接）。"""
        calls = []

        async def _fake(session: Any) -> DashboardSeedOutcome:
            """记录调用。

            Args:
                session: 会话。

            Returns:
                DashboardSeedOutcome: 空结果。
            """
            calls.append(session)
            return DashboardSeedOutcome()

        self.monkeypatch.setattr(dashboard_module, "seed_dashboard", _fake)
        marker = object()
        await seed_dashboard_entry(cast("Any", marker), cast("Any", {}))
        assert calls == [marker]
