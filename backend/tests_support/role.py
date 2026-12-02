"""角色域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：角色五表（租户库）与元数据五表（平台库）由初始化通道建好，本模块
  既不 `create_all` 也不开自己的引擎——会话一律由调用方传入（用例基类的租户库 / 平台库会话）；
- **只写自己的行**：角色码 / 表单字段键由用例命名空间派生；平台库的**种子码**（`role` / `log`
  等业务码与 `query` 等动作码）按 `code` 复用主键最小行，不删不改他人行（播种对已存在行只跳过
  主表、仍补写 i18n 附表，故 `name` 取种子中文名，见 `tests_support/seed_names.py`）；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到（第 67 批实测踩坑）。

落点是「一处造数、多处复用」：用例只声明业务意图与断言，不重复写建行代码。
"""

from __future__ import annotations

from sqlalchemy import select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu, SysMenuForm
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.models.platform.role import (
    NO_SOURCE_MENU_ID,
    PERM_TYPE_MENU,
    POLICY_TYPE_SELECT,
    ROLE_TYPE_CUSTOM,
    SysDataScope,
    SysRole,
    SysRoleField,
    SysRolePermission,
    SysUserRole,
)
from tests_support.seed_names import seed_name

__all__ = [
    "ensure_action",
    "ensure_business",
    "seed_button",
    "seed_data_scope",
    "seed_field",
    "seed_form",
    "seed_menu",
    "seed_permission",
    "seed_role",
    "seed_role_field",
    "seed_role_permission",
    "seed_user_role",
]

_EMPTY_CONFIG: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = ConcurrentStableFrozenList()
"""空数据权限配置（方法默认值用模块常量，避免签名里调构造触发 B008）。"""


async def seed_role(
    session: DbSession,
    *,
    code: str,
    name: str | None = None,
    status: str = "enabled",
    role_type: str = ROLE_TYPE_CUSTOM,
) -> SysRole:
    """造一个角色并提交（租户库）。

    Args:
        session: 租户库会话。
        code: 角色码（调用方负责命名空间唯一且格式合法）。
        name: 角色名称（缺省取角色码）。
        status: 状态（`enabled` / `disabled`）。
        role_type: 角色类型（默认 `custom`；内置三类用于三权与保护分支）。

    Returns:
        SysRole: 已落库的角色行。
    """
    row = SysRole(code=code, name=name or code, status=status, role_type=role_type)
    session.add(row)
    await session.commit()
    return row


async def seed_user_role(session: DbSession, *, role_id: int, user_id: int) -> SysUserRole:
    """造一条角色 × 用户分配行并提交。

    Args:
        session: 租户库会话。
        role_id: 角色主键。
        user_id: 用户主键。

    Returns:
        SysUserRole: 已落库的分配行。
    """
    row = SysUserRole(role_id=role_id, user_id=user_id)
    session.add(row)
    await session.commit()
    return row


async def seed_role_permission(
    session: DbSession,
    *,
    role_id: int,
    target_id: int,
    perm_type: str = PERM_TYPE_MENU,
    source_menu_id: int = NO_SOURCE_MENU_ID,
) -> SysRolePermission:
    """造一条角色授权行并提交。

    Args:
        session: 租户库会话。
        role_id: 角色主键。
        target_id: 授权目标主键（菜单 / 表单 / 权限码）。
        perm_type: 授权类型（`menu` / `form` / `permission`）。
        source_menu_id: 来源菜单入口主键（0 = 表单级直接授予）。

    Returns:
        SysRolePermission: 已落库的授权行。
    """
    row = SysRolePermission(role_id=role_id, perm_type=perm_type, target_id=target_id, source_menu_id=source_menu_id)
    session.add(row)
    await session.commit()
    return row


async def seed_role_field(
    session: DbSession,
    *,
    role_id: int,
    form_id: int,
    field_id: int,
    visible: bool = True,
    editable: bool = True,
    source_menu_id: int = NO_SOURCE_MENU_ID,
) -> SysRoleField:
    """造一条角色字段权限行并提交。

    Args:
        session: 租户库会话。
        role_id: 角色主键。
        form_id: 表单主键。
        field_id: 字段主键。
        visible: 是否可见。
        editable: 是否可编辑。
        source_menu_id: 来源菜单入口主键（0 = 表单级直接授予）。

    Returns:
        SysRoleField: 已落库的字段权限行。
    """
    row = SysRoleField(
        role_id=role_id,
        form_id=form_id,
        field_id=field_id,
        visible=visible,
        editable=editable,
        source_menu_id=source_menu_id,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_data_scope(
    session: DbSession,
    *,
    role_id: int,
    data_source_key: str = "dept",
    policy_type: str = POLICY_TYPE_SELECT,
    config: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = _EMPTY_CONFIG,
) -> SysDataScope:
    """造一条角色数据权限行并提交（明细归属列为 `mid`）。

    Args:
        session: 租户库会话。
        role_id: 角色主键（落 `mid`）。
        data_source_key: 字典标识（业务码字符串）。
        policy_type: 策略类型（`select` / `region` / `match` / `extension`）。
        config: 结构化策略配置。

    Returns:
        SysDataScope: 已落库的数据权限行。
    """
    row = SysDataScope(
        mid=role_id,
        data_source_key=data_source_key,
        policy_type=policy_type,
        config=ConcurrentStableList(config),
    )
    session.add(row)
    await session.commit()
    return row


async def ensure_business(session: DbSession, *, code: str, name: str = "测试业务", status: str = "enabled") -> int:
    """取 / 建业务码并提交（按 `code` 复用主键最小行，不删他人行）。

    为什么复用而不是无脑插入：业务码台账 `list_all()` 主键升序只认第一行，共享库累积重复行时
    新建的权限码挂在最后一行，「数据驱动校验」就看不到它（实测 `role` 业务授予被漏判为合法）。

    Args:
        session: 平台库会话。
        code: 业务码（种子码如 `role` / `log`，或命名空间派生码）。
        name: 名称（种子码取种子中文名）。
        status: 状态。

    Returns:
        int: 业务码主键。
    """
    existing = (
        await session.execute(select(SysBusiness.id).where(SysBusiness.code == code).order_by(SysBusiness.id).limit(1))
    ).scalar_one_or_none()
    if existing is not None:
        return int(existing)
    row = SysBusiness(code=code, name=seed_name(code, kind="business", fallback=name), status=status)
    session.add(row)
    await session.commit()
    return int(row.id)


async def ensure_action(session: DbSession, *, code: str, name: str = "查询") -> int:
    """取 / 建动作码并提交（按 `code` 复用首行；动作码是全局动词）。

    Args:
        session: 平台库会话。
        code: 动作码（`query` / `manage` / `create` 等）。
        name: 动作名（种子码取种子中文名）。

    Returns:
        int: 动作码主键。
    """
    existing = (
        await session.execute(
            select(SysAction.id)
            .where(SysAction.code == code, SysAction.deleted_at.is_(None))
            .order_by(SysAction.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return int(existing)
    row = SysAction(code=code, name=seed_name(code, kind="action", fallback=name), status="enabled")
    session.add(row)
    await session.commit()
    return int(row.id)


async def seed_permission(session: DbSession, *, business_id: int, action_id: int) -> SysPermission:
    """造一个权限码（业务码 × 动作码）并提交。

    Args:
        session: 平台库会话。
        business_id: 业务码主键。
        action_id: 动作码主键。

    Returns:
        SysPermission: 已落库的权限码行。
    """
    row = SysPermission(business_id=business_id, action_id=action_id, status="enabled")
    session.add(row)
    await session.commit()
    return row


async def seed_menu(
    session: DbSession,
    *,
    path: str,
    name: str,
    component: str | None = None,
    icon: str | None = None,
    sort: int = 0,
    status: str = "enabled",
) -> SysMenu:
    """造一个菜单并提交（平台库）。

    Args:
        session: 平台库会话。
        path: 前端路由路径（`/` 开头，调用方负责命名空间唯一）。
        name: 菜单名。
        component: 视图组件标识（None = 目录节点）。
        icon: 图标键（`custom:{自建图标码}` 形态；None = 无图标）。
        sort: 同级排序。
        status: 状态。

    Returns:
        SysMenu: 已落库的菜单行。
    """
    row = SysMenu(parent_id=0, name=name, path=path, component=component, icon=icon, sort=sort, status=status)
    session.add(row)
    await session.commit()
    return row


async def seed_form(
    session: DbSession,
    *,
    business_id: int,
    menu_id: int | None = None,
    component: str | None = None,
    status: str = "enabled",
) -> SysForm:
    """造一个表单并提交（平台库；可选挂菜单入口）。

    Args:
        session: 平台库会话。
        business_id: 所属业务码主键。
        menu_id: 菜单入口主键（None = 不挂入口）。
        component: 表单视图组件标识。
        status: 状态。

    Returns:
        SysForm: 已落库的表单行。
    """
    row = SysForm(business_id=business_id, component=component, status=status)
    session.add(row)
    await session.flush()
    if menu_id is not None:
        session.add(SysMenuForm(menu_id=menu_id, form_id=int(row.id)))
    await session.commit()
    return row


async def seed_button(
    session: DbSession,
    *,
    form_id: int,
    permission_id: int,
    name: str = "测试按钮",
    type: str = "toolbar",
    sort: int = 0,
    status: str = "enabled",
) -> SysButton:
    """造一个表单按钮并提交（平台库；`mid` 为表单主键）。

    Args:
        session: 平台库会话。
        form_id: 所属表单主键。
        permission_id: 挂接的权限码主键。
        name: 按钮名。
        type: 按钮形态（`toolbar` / `interface`）。
        sort: 同表内排序。
        status: 状态。

    Returns:
        SysButton: 已落库的按钮行。
    """
    row = SysButton(mid=form_id, permission_id=permission_id, name=name, type=type, sort=sort, status=status)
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
) -> SysField:
    """造一个表单字段并提交（平台库；`mid` 为表单主键）。

    Args:
        session: 平台库会话。
        form_id: 所属表单主键。
        field_key: 字段键（表单内唯一）。
        name: 字段名（缺省取字段键）。
        type: 字段类型（组件语义键）。
        sort: 同表内排序。
        status: 状态。

    Returns:
        SysField: 已落库的字段行。
    """
    row = SysField(mid=form_id, field_key=field_key, name=name or field_key, type=type, sort=sort, status=status)
    session.add(row)
    await session.commit()
    return row
