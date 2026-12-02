"""菜单表单域造数助手（只造数、不建表、不自建会话）。

与 `tests_support/role.py` 的分工：那边是角色授权链的最小造数（菜单 / 表单 / 按钮 / 字段各一条、
不带多语言与锚点）；本模块补 menu_form 域自己需要的形态——**多级菜单**（`parent_id`）、
**多语言附表**（`sys_menu_i18n` / `sys_field_i18n`）、**帮助锚点**（`help_key`）、
**多入口挂同一表单**（`sys_menu_form` 多条）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：六张表由初始化通道建好，会话一律由调用方传入；
- **只写自己的行**：路径 / 业务码 / 字段键 / 锚点一律由用例命名空间派生；不删不改他人行
  （共享库叠加语义，收尾不清理自己的行）；
- **写入即提交**：服务与端点另开事务读取，未提交的行它们看不到（第 67 批实测踩坑）。

锚点（`help_key`）的真实格式是五段式 `产品:模块:表单:动作:字段`，由 `bms_core.help.anchors`
校验；本模块不校验格式，只负责落库——格式分支由服务用例经真写入端点覆盖。
"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.models.platform.menu_form import (
    SysButton,
    SysField,
    SysFieldI18n,
    SysForm,
    SysMenu,
    SysMenuForm,
    SysMenuI18n,
)

__all__ = [
    "attach_menu_form",
    "seed_button",
    "seed_field",
    "seed_field_i18n",
    "seed_form",
    "seed_menu",
    "seed_menu_i18n",
]


async def seed_menu(
    session: DbSession,
    *,
    path: str,
    name: str,
    parent_id: int = 0,
    component: str | None = None,
    icon: str | None = None,
    sort: int = 0,
    hidden: bool = False,
    status: str = "enabled",
    help_key: str | None = None,
) -> SysMenu:
    """造一个菜单节点并提交（平台库）。

    Args:
        session: 平台库会话。
        path: 前端路由路径（`/` 开头；调用方负责命名空间唯一）。
        name: 默认文案（主表列）。
        parent_id: 父菜单主键（0 = 根）。
        component: 视图组件标识（None = 目录节点）。
        icon: 图标键。
        sort: 同级排序。
        hidden: 是否仅隐藏侧栏入口。
        status: 状态（`enabled` / `disabled`）。
        help_key: 帮助锚点（None = 未登记）。

    Returns:
        SysMenu: 已落库的菜单行。
    """
    row = SysMenu(
        parent_id=parent_id,
        name=name,
        path=path,
        component=component,
        icon=icon,
        sort=sort,
        hidden=hidden,
        status=status,
        help_key=help_key,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_menu_i18n(session: DbSession, *, menu_id: int, names: ConcurrentStableDict[str, str]) -> None:
    """造菜单的多语言文案行（每个语言一行）并提交。

    Args:
        session: 平台库会话。
        menu_id: 菜单主键（落 `mid`）。
        names: 语言标识 → 文案。
    """
    for locale, text in names.items():
        session.add(SysMenuI18n(mid=menu_id, locale=locale, name=text))
    await session.commit()


async def seed_form(
    session: DbSession,
    *,
    business_id: int,
    menu_ids: ConcurrentStableList[int] | None = None,
    component: str | None = None,
    status: str = "enabled",
    help_key: str | None = None,
) -> SysForm:
    """造一个表单并提交（平台库；可挂多个菜单入口）。

    Args:
        session: 平台库会话。
        business_id: 所属业务码主键（1:1）。
        menu_ids: 关联菜单入口主键清单（None = 不挂入口）。
        component: 表单视图组件标识。
        status: 状态（`enabled` / `disabled`）。
        help_key: 帮助锚点（None = 未登记）。

    Returns:
        SysForm: 已落库的表单行。
    """
    row = SysForm(business_id=business_id, component=component, status=status, help_key=help_key)
    session.add(row)
    await session.flush()
    for menu_id in menu_ids or ():
        session.add(SysMenuForm(menu_id=menu_id, form_id=int(row.id)))
    await session.commit()
    return row


async def attach_menu_form(session: DbSession, *, menu_id: int, form_id: int) -> None:
    """追加一条「菜单入口 → 表单」关联并提交。

    Args:
        session: 平台库会话。
        menu_id: 菜单入口主键。
        form_id: 表单主键。
    """
    session.add(SysMenuForm(menu_id=menu_id, form_id=form_id))
    await session.commit()


async def seed_button(
    session: DbSession,
    *,
    form_id: int,
    permission_id: int,
    name: str = "测试按钮",
    type: str = "toolbar",
    sort: int = 0,
    status: str = "enabled",
    help_key: str | None = None,
) -> SysButton:
    """造一个表单按钮并提交（平台库；`mid` 为表单主键）。

    Args:
        session: 平台库会话。
        form_id: 所属表单主键（落 `mid`）。
        permission_id: 挂接的权限码主键。
        name: 按钮名。
        type: 按钮形态（`toolbar` / `interface`）。
        sort: 同表内排序。
        status: 状态。
        help_key: 帮助锚点（动作级；None = 未登记）。

    Returns:
        SysButton: 已落库的按钮行。
    """
    row = SysButton(
        mid=form_id,
        permission_id=permission_id,
        name=name,
        type=type,
        sort=sort,
        status=status,
        help_key=help_key,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_field(
    session: DbSession,
    *,
    form_id: int,
    field_key: str,
    name: str | None = None,
    type: str = "input",
    sort: int = 0,
    status: str = "enabled",
    help_key: str | None = None,
) -> SysField:
    """造一个表单字段并提交（平台库；`mid` 为表单主键）。

    Args:
        session: 平台库会话。
        form_id: 所属表单主键（落 `mid`）。
        field_key: 字段键（表单内唯一）。
        name: 字段名（缺省取字段键）。
        type: 字段类型（组件语义键）。
        sort: 同表内排序。
        status: 状态。
        help_key: 帮助锚点（字段级；None = 未登记）。

    Returns:
        SysField: 已落库的字段行。
    """
    row = SysField(
        mid=form_id,
        field_key=field_key,
        name=name or field_key,
        type=type,
        sort=sort,
        status=status,
        help_key=help_key,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_field_i18n(session: DbSession, *, field_id: int, names: ConcurrentStableDict[str, str]) -> None:
    """造字段的多语言文案行（每个语言一行）并提交。

    Args:
        session: 平台库会话。
        field_id: 字段主键（落 `mid`）。
        names: 语言标识 → 文案。
    """
    for locale, text in names.items():
        session.add(SysFieldI18n(mid=field_id, locale=locale, name=text))
    await session.commit()
