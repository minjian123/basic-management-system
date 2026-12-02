"""权限元数据域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：`sys_icon` / `sys_icon_i18n`（租户库）与 `sys_business` /
  `sys_action` / `sys_permission`（平台库）由初始化通道建好，本模块只传会话造行；
- **只写自己的行**：图标码由用例 `slug()` 派生；业务码 / 动作码 / 权限码复用
  `tests_support/role.py` 的 `ensure_business` / `ensure_action` / `seed_permission`
  （按码复用首行，种子码取种子中文名），本模块不重复实现；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到。

多语言附表按「一行一个语言」造：`replace_i18n` 的整表替换语义由被测服务承担，造数只负责
把待覆盖的语言行写进去。
"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.icon.base import DEFAULT_ICON_STATUS
from bms_core.models.platform.icon import SysIcon, SysIconI18n

__all__ = [
    "DEFAULT_ICON_SVG",
    "seed_icon",
    "seed_icon_i18n",
]

DEFAULT_ICON_SVG = '<svg viewBox="0 0 16 16"><path d="M2 2h12v12H2z"/></svg>'
"""缺省内联 SVG（通过基础校验的最小合法内容）。"""

_EMPTY_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({})
"""空多语言名称（方法默认值用模块常量，避免签名里调构造触发 B008）。"""


async def seed_icon(
    session: DbSession,
    *,
    code: str,
    name: str | None = None,
    category: str = "custom",
    tags: str = "",
    svg: str = DEFAULT_ICON_SVG,
    status: str = DEFAULT_ICON_STATUS,
    names: ConcurrentStableFrozenDict[str, str] = _EMPTY_NAMES,
) -> SysIcon:
    """造一个自定义图标（租户库）并提交。

    Args:
        session: 租户库会话。
        code: 图标键（调用方负责命名空间唯一且 snake_case 合法）。
        name: 默认文案（缺省取图标键）。
        category: 图标分组。
        tags: 逗号分隔标签（跨方言安全，`sys_icon.tags` 为文本列）。
        svg: 内联 SVG 内容。
        status: 状态（`active` / `disabled`）。
        names: 多语言名称（语言 → 文案；空 = 只写主表文案）。

    Returns:
        SysIcon: 已落库的图标行。
    """
    row = SysIcon(
        code=code,
        name=name or code,
        category=category,
        tags=tags,
        svg=svg,
        status=status,
    )
    session.add(row)
    await session.flush()
    for locale, text in names.items():
        session.add(SysIconI18n(mid=int(row.id), locale=locale, name=text))
    await session.commit()
    return row


async def seed_icon_i18n(
    session: DbSession,
    *,
    icon_id: int,
    names: ConcurrentStableFrozenDict[str, str],
) -> ConcurrentStableList[SysIconI18n]:
    """按语言造图标名称的多语言行并提交（明细归属列 `mid`）。

    Args:
        session: 租户库会话。
        icon_id: 图标主键（落 `mid`）。
        names: 语言 → 文案。

    Returns:
        ConcurrentStableList[SysIconI18n]: 已落库的多语言行（插入序）。
    """
    rows: ConcurrentStableList[SysIconI18n] = ConcurrentStableList()
    for locale, text in names.items():
        row = SysIconI18n(mid=icon_id, locale=locale, name=text)
        session.add(row)
        rows.add(row)
    await session.commit()
    return rows
