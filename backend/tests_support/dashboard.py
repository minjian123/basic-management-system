"""首页工作台域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：卡片 / 卡片名多语言 / 模板三表在租户库，结构由初始化通道建好；
  本模块既不 `create_all` 也不开自己的引擎——**会话一律由调用方传入**；
- **只写自己的行**：卡片 `code` 与模板绑定的角色由用例命名空间派生（`PlatformDbCase.slug()`），
  断言一律限定本命名空间；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到。

**平台默认模板不可造**：`seed/dashboard.py` 恒播种一份 `scope=platform` 的启用模板（全局唯一），
用例再建必撞唯一约束；故「平台模板创建成功」分支不进用例（已登记覆盖率待补）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import cast

from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.models.platform.dashboard import (
    CARD_TYPE_BUILTIN,
    SCOPE_PLATFORM,
    STATUS_ENABLED,
    SysDashboardCard,
    SysDashboardCardI18n,
    SysDashboardTemplate,
)

__all__ = [
    "PERSONAL_LAYOUT_PREF_KEY",
    "delete_card_i18n",
    "seed_card",
    "seed_card_i18n",
    "seed_template",
    "set_card_status",
]

PERSONAL_LAYOUT_PREF_KEY = "dashboard.layout"
"""个人布局偏好键（与 `services/resolve.py` 的常量同值；用例断言直读库时用）。"""

_EMPTY_LAYOUT: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({"cards": ConcurrentStableList()})
"""空布局配置（方法默认值用模块常量，避免签名里调构造触发 B008）。"""

_EMPTY_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"zh-CN": "测试卡片"})
"""缺省多语言文案（同上）。"""


def _plain(value: object) -> object:
    """把基座并发集合递归转内置容器（`json.dumps` 只接受内置容器）。

    Args:
        value: 任意值（并发集合 / 标量 / 容器）。

    Returns:
        object: 可 JSON 序列化的等价结构。
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    entries = getattr(value, "items", None)
    if callable(entries):
        pairs = cast("Mapping[object, object]", value).items()
        return {str(key): _plain(item) for key, item in pairs}
    if isinstance(value, Iterable):
        return [_plain(item) for item in cast("Iterable[object]", value)]
    return value


def json_text(payload: object) -> str:
    """把布局配置序列化为库内文本形态（UTF-8 直出，不转义中文）。

    Args:
        payload: 布局配置（字典 / 并发集合 / 已序列化字符串）。

    Returns:
        str: JSON 文本；传入字符串时原样返回。
    """
    if isinstance(payload, str):
        return payload
    return json.dumps(_plain(payload), ensure_ascii=False)


async def seed_card(
    session: DbSession,
    *,
    code: str,
    name: str | None = None,
    card_type: str = CARD_TYPE_BUILTIN,
    render_key: str | None = None,
    dataset_id: str | None = None,
    chart_type: str | None = None,
    chart_config: object | None = None,
    data_endpoint: str = "",
    default_width: int = 4,
    default_height: int = 2,
    mobile_supported: bool = True,
    sort: int = 0,
    status: str = STATUS_ENABLED,
) -> SysDashboardCard:
    """造一张卡片并提交（租户库 `sys_dashboard_card`）。

    Args:
        session: 租户库会话。
        code: 卡片标识（须符合 `^[a-z][a-z0-9_]{1,63}$`，用例侧用 `slug()` 派生）。
        name: 卡片名默认文案（缺省取标识）。
        card_type: 卡片类型（`builtin` / `dataset`）。
        render_key: 前端渲染器标识（内置卡必填，缺省取标识）。
        dataset_id: 数据集标识（仅数据集卡）。
        chart_type: 图表类型（仅数据集卡）。
        chart_config: 图表样式覆盖（字典或已序列化文本）。
        data_endpoint: 数据接口地址。
        default_width: 默认宽（列）。
        default_height: 默认高（行）。
        mobile_supported: 是否参与移动端单列布局。
        sort: 排序（升序）。
        status: 状态（`enabled` / `disabled`）。

    Returns:
        SysDashboardCard: 已落库的卡片行。
    """
    row = SysDashboardCard(
        code=code,
        name=name or code,
        card_type=card_type,
        render_key=render_key if render_key is not None else (code if card_type == CARD_TYPE_BUILTIN else ""),
        dataset_id=dataset_id,
        chart_type=chart_type,
        chart_config=None if chart_config is None else json_text(chart_config),
        data_endpoint=data_endpoint,
        default_width=default_width,
        default_height=default_height,
        mobile_supported=mobile_supported,
        sort=sort,
        status=status,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_card_i18n(
    session: DbSession,
    *,
    card_id: int,
    names: ConcurrentStableFrozenDict[str, str] = _EMPTY_NAMES,
) -> ConcurrentStableList[SysDashboardCardI18n]:
    """造卡片名的多语言行并提交（租户库 `sys_dashboard_card_i18n`）。

    Args:
        session: 租户库会话。
        card_id: 卡片主键（落 `mid`）。
        names: 语言 → 文案。

    Returns:
        ConcurrentStableList[SysDashboardCardI18n]: 已落库的多语言行（插入序）。
    """
    rows: ConcurrentStableList[SysDashboardCardI18n] = ConcurrentStableList()
    for locale, name in names.items():
        row = SysDashboardCardI18n(mid=card_id, locale=locale, name=name)
        session.add(row)
        rows.add(row)
    await session.commit()
    return rows


async def seed_template(
    session: DbSession,
    *,
    scope: str = SCOPE_PLATFORM,
    role_id: int = 0,
    name: str = "测试模板",
    layout: object = _EMPTY_LAYOUT,
    status: str = STATUS_ENABLED,
) -> SysDashboardTemplate:
    """造一份模板并提交（租户库 `sys_dashboard_template`）。

    **不要用本方法造 `scope=platform`**：种子已占唯一行，再建即撞唯一约束（用例会红而非被测逻辑红）。

    Args:
        session: 租户库会话。
        scope: 层级（`platform` / `role`）。
        role_id: 角色主键（角色模板必填，平台层级传 0）。
        name: 模板名称。
        layout: 布局配置（字典或已序列化文本）。
        status: 状态（`enabled` / `disabled`）。

    Returns:
        SysDashboardTemplate: 已落库的模板行。
    """
    row = SysDashboardTemplate(
        scope=scope,
        role_id=role_id,
        name=name,
        layout_config=json_text(layout),
        status=status,
    )
    session.add(row)
    await session.commit()
    return row


async def set_card_status(session: DbSession, *, code: str, status: str) -> None:
    """改本命名空间卡片的启用状态并提交（停用场景造数）。

    Args:
        session: 租户库会话。
        code: 卡片标识（调用方保证是本用例自造的行）。
        status: 目标状态。
    """
    existing = await _find_card(session, code)
    if existing is None:
        return
    existing.status = status
    await session.commit()


async def delete_card_i18n(session: DbSession, *, card_id: int) -> None:
    """软删某卡片的多语言行并提交（构造「附表已删、主表仍在」的降级场景）。

    Args:
        session: 租户库会话。
        card_id: 卡片主键（`mid`）。
    """
    rows = await _list_card_i18n(session, card_id)
    for row in rows:
        row.soft_delete()
    await session.commit()


async def _find_card(session: DbSession, code: str) -> SysDashboardCard | None:
    """按标识取本用例卡片活行。

    Args:
        session: 租户库会话。
        code: 卡片标识。

    Returns:
        SysDashboardCard | None: 卡片行（不存在为 None）。
    """
    statement = (
        select(SysDashboardCard).where(SysDashboardCard.code == code, SysDashboardCard.deleted_at.is_(None)).limit(1)
    )
    return (await session.execute(statement)).scalars().first()


async def _list_card_i18n(session: DbSession, card_id: int) -> ConcurrentStableList[SysDashboardCardI18n]:
    """取某卡片的全部未删多语言行。

    Args:
        session: 租户库会话。
        card_id: 卡片主键（`mid`）。

    Returns:
        ConcurrentStableList[SysDashboardCardI18n]: 多语言行。
    """
    statement = select(SysDashboardCardI18n).where(
        SysDashboardCardI18n.mid == card_id,
        SysDashboardCardI18n.deleted_at.is_(None),
    )
    return ConcurrentStableList((await session.execute(statement)).scalars().all())
