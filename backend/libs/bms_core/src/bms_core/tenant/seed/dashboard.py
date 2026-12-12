"""工作台平台默认模板种子（16-1 第三批拆分）：布局由当前启用卡片派生。

**口径**（概要 35 §6、架构 29 §3）：

- 内置卡与英文文案已迁数据文件（`deploy/initdata/tenant/platform/seed-dashboard.toml`，
  `kind=data`、只增不改）；
- 平台默认模板（`scope=platform`）缺失才写入，初值 = 当前启用卡片按 `sort` 的行流式布局；
  布局是**派生值**，不落数据文件，故本种子保留 `kind=code` 并写 `code_reason`；
- 已有平台模板一律跳过（不覆盖租户调整）。
"""

from __future__ import annotations

from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.dashboard.layout import CardSize, layout_json, minimal_layout
from bms_core.db.session import DbSession
from bms_core.models.platform.dashboard import (
    NO_ROLE_ID,
    SCOPE_PLATFORM,
    STATUS_ENABLED,
    SysDashboardCard,
    SysDashboardTemplate,
)

__all__ = ["PLATFORM_TEMPLATE_NAME", "seed_dashboard_template", "seed_dashboard_template_entry"]

PLATFORM_TEMPLATE_NAME = "平台默认布局"
"""平台默认模板名称。"""


async def _active_cards(session: DbSession) -> ConcurrentStableList[SysDashboardCard]:
    """取全部启用卡片（按 `sort` 升序、同序按 `code` 升序）。

    Args:
        session: 目标租户库会话。

    Returns:
        ConcurrentStableList[SysDashboardCard]: 启用卡片（插入序即排布序）。
    """
    statement = (
        select(SysDashboardCard)
        .where(SysDashboardCard.status == STATUS_ENABLED)
        .where(SysDashboardCard.deleted_at.is_(None))
        .order_by(SysDashboardCard.sort, SysDashboardCard.code)
    )
    return ConcurrentStableList((await session.execute(statement)).scalars().all())


async def seed_dashboard_template(session: DbSession) -> int:
    """写入平台默认模板（幂等：已存在即跳过）。

    Args:
        session: 目标租户库会话（编排层负责事务提交）。

    Returns:
        int: 新建模板数（0 / 1）。
    """
    template_statement = (
        select(SysDashboardTemplate)
        .where(SysDashboardTemplate.scope == SCOPE_PLATFORM)
        .where(SysDashboardTemplate.deleted_at.is_(None))
    )
    if (await session.execute(template_statement)).scalars().first() is not None:
        return 0
    cards = await _active_cards(session)
    sizes: ConcurrentStableList[CardSize] = ConcurrentStableList(
        CardSize(code=card.code, width=int(card.default_width), height=int(card.default_height)) for card in cards
    )
    session.add(
        SysDashboardTemplate(
            scope=SCOPE_PLATFORM,
            role_id=NO_ROLE_ID,
            name=PLATFORM_TEMPLATE_NAME,
            layout_config=layout_json(minimal_layout(ConcurrentStableFrozenList(sizes))),
            status=STATUS_ENABLED,
        )
    )
    await session.flush()
    return 1


async def seed_dashboard_template_entry(session: DbSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口（种子编排调用）：在分支会话内幂等写入平台默认模板。

    Args:
        session: 已绑定 XA 分支连接的会话。
        args: 分支参数（本种子不消费）。
    """
    del args
    await seed_dashboard_template(session)
