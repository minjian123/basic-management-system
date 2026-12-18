"""服务中间层基类（产品仓侧）：承载各服务专属方法。


分层（《测试规范》14.4 / 《后端开发规范》「后端基座体系」同构）：

- 根系 `Case`：生命周期 / 命名空间 / 通用断言；
- 能力层 `UnitCase` / `DbCase` / `ApiCase` / `FlowCase`：无库 / 库会话 / 应用客户端 / 多应用编排；
- **本文件 = 服务中间层**：某服务的默认声明（`service_key` / `db_kind` / `identity`）与专属方法
  （`user_id()`，以及后续按实际调用长出来的造数方法）；
- 用例层：只写业务意图与断言，不碰资源。

新增服务就是**加一个中间层类**（加层优先于在用例里堆准备逻辑）。

**库会话与请求链可以并存**（门已退场，2026-11-27）：`db_kind` 与 `service_key` 同时声明即可
（见 `PlatformSessionCase`）——两条连接互不阻塞，但请求内事务提交后直连会话才可见；写同一行时
按数据库行锁语义等待，用例不得依赖「另一侧立刻可见」。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import cast

import httpx

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.dashboard import (
    SysDashboardCard,
    SysDashboardCardI18n,
    SysDashboardTemplate,
)
from bms_core.models.platform.form_design import (
    SysFieldExt,
    SysFieldExtI18n,
    SysFormFieldAttr,
    SysFormLayout,
)
from bms_core.models.platform.help import SysHelpArticle, SysHelpCategory, SysHelpPackage
from bms_core.models.platform.i18n import SysI18nLocale, SysI18nMessage
from bms_core.models.platform.icon import SysIcon, SysIconI18n
from bms_core.models.platform.job import SysJobMonitor, SysJobType
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu
from bms_core.models.platform.recycle import SysRecycleLog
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
from bms_core.models.platform.user import SysUser
from bms_core.testing import ApiCase, DbCase, FlowCase, UnitCase
from tests_support.component_app import LocalComponentAppMixin, ensure_local_component_plugins
from tests_support.dashboard import seed_card as _seed_dashboard_card
from tests_support.dashboard import seed_card_i18n as _seed_dashboard_card_i18n
from tests_support.dashboard import seed_template as _seed_dashboard_template
from tests_support.form_design import CATALOG_FORM_CODE as _CATALOG_FORM_CODE
from tests_support.form_design import CATALOG_FORM_TABLE as _CATALOG_FORM_TABLE
from tests_support.form_design import seed_ext_field as _seed_ext_field
from tests_support.form_design import seed_ext_field_i18n as _seed_ext_field_i18n
from tests_support.form_design import seed_form_field_attr as _seed_form_field_attr
from tests_support.form_design import seed_form_layout as _seed_form_layout
from tests_support.help import (
    create_action_anchor as _seed_action_anchor,
)
from tests_support.help import (
    drop_action_anchor as _drop_action_anchor,
)
from tests_support.help import (
    seed_article as _seed_article,
)
from tests_support.help import (
    seed_category as _seed_category,
)
from tests_support.help import (
    seed_package as _seed_package,
)
from tests_support.i18n import seed_locale as _seed_locale
from tests_support.i18n import seed_message as _seed_message
from tests_support.job import seed_job_monitor as _seed_job_monitor
from tests_support.job import seed_job_type as _seed_job_type
from tests_support.permission_meta import DEFAULT_ICON_SVG as _DEFAULT_ICON_SVG
from tests_support.permission_meta import seed_icon as _seed_icon
from tests_support.permission_meta import seed_icon_i18n as _seed_icon_i18n
from tests_support.platform_config import seed_config as _seed_config
from tests_support.recycle import seed_recycle_log as _seed_recycle_log
from tests_support.role import (
    ensure_action as _ensure_action,
)
from tests_support.role import (
    ensure_business as _ensure_business,
)
from tests_support.role import (
    seed_button as _seed_button,
)
from tests_support.role import (
    seed_data_scope as _seed_data_scope,
)
from tests_support.role import (
    seed_field as _seed_field,
)
from tests_support.role import (
    seed_form as _seed_form,
)
from tests_support.role import (
    seed_menu as _seed_menu,
)
from tests_support.role import (
    seed_permission as _seed_permission,
)
from tests_support.role import (
    seed_role as _seed_role,
)
from tests_support.role import (
    seed_role_field as _seed_role_field,
)
from tests_support.role import (
    seed_role_permission as _seed_role_permission,
)
from tests_support.role import (
    seed_user_role as _seed_user_role,
)
from tests_support.shared_access import shared_platform_url, shared_session

__all__ = (
    "FlowCaseBase",
    "PlatformArchiveDbCase",
    "PlatformArchiveSessionCase",
    "PlatformCase",
    "PlatformDbCase",
    "PlatformDualDbCase",
    "PlatformDualSessionCase",
    "PlatformRoleDualSessionCase",
    "PlatformRoleSessionCase",
    "PlatformSessionCase",
    "PlatformTenantDbCase",
    "PlatformTenantSessionCase",
    "PlatformUnitCase",
)


_EMPTY_TARGETS: ConcurrentStableFrozenList[tuple[str, str]] = ConcurrentStableFrozenList()
"""空目标集合（方法默认值用模块常量，避免签名里调构造触发 B008）。"""

_EMPTY_LOCALES: ConcurrentStableFrozenList[tuple[str, str, str]] = ConcurrentStableFrozenList()
"""空语言文案集合（同上）。"""

_EMPTY_SCOPE_CONFIG: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = ConcurrentStableFrozenList()
"""空数据权限配置（同上）。"""

_EMPTY_LAYOUT_CONFIG: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({})
"""空布局配置（表单布局造数默认值；同上）。"""

_EMPTY_ATTRS_CONFIG: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({})
"""空字段属性（表单属性造数默认值；同上）。"""

_EMPTY_TEMPLATE_LAYOUT: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(
    {"cards": ConcurrentStableList()}
)
"""空工作台模板布局（同上）。"""

_EMPTY_FIELD_SUFFIXES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
"""空平台字段后缀序列（同上）。"""

_DEFAULT_EXT_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"zh-CN": "自建字段"})
"""缺省自建字段多语言文案（同上）。"""

_DEFAULT_CARD_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"zh-CN": "测试卡片"})
"""缺省卡片多语言文案（同上）。"""

_EMPTY_I18N_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({})
"""空多语言名称映射（图标造数默认值；同上）。"""


def _http_of(case: PlatformDbCase) -> httpx.AsyncClient:
    """取用例的带认证头客户端（未装配即报错）。

    Args:
        case: 已装配的用例实例。

    Returns:
        httpx.AsyncClient: 客户端。

    Raises:
        RuntimeError: 未声明 `service_key`（基类没有创建客户端）。
    """
    if case.client is None:
        raise RuntimeError("未声明 service_key：基类没有创建客户端，用例无法发请求")
    return case.client


def _subject_id_of(prefix: str) -> int:
    """按命名空间前缀派生测试主体主键（雪花量级的十进制整数）。

    Args:
        prefix: 命名空间前缀（`w{worker}{8 位十六进制}`）。

    Returns:
        int: 测试主体主键（同一用例内稳定、跨用例不同）。
    """
    return int(prefix[2:], 16)


def _slug_of(prefix: str, suffix: str) -> str:
    """按命名空间派生「下划线形态」业务键（适配表单标识 / 字段键 / 卡片标识白名单）。

    `ns.code()` 产出 `{前缀}-{后缀}`（含连字符），而 `form_key` / `field_key` / 卡片标识的白名单
    是 `^[a-z][a-z0-9_]*$` 一类的形态——故命名空间内统一改用本方法派生，避免用例各写一套替换。

    Args:
        prefix: 命名空间前缀。
        suffix: 业务后缀（小写字母 / 数字 / 下划线）。

    Returns:
        str: `{前缀}_{后缀}`（全小写，白名单形态）。
    """
    return f"{prefix}_{suffix}".replace("-", "_").lower()


def _locale_code_of(prefix: str, suffix: str) -> str:
    """按命名空间派生「IETF 形态」语言标识（如 `qab-a1b2c3d`）。

    为什么不能直接复用 `slug()`：语言标识受 IETF 形态约束（`^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$`、
    长度 ≤ 16），下划线形态一律非法。故取命名空间 hex 前缀映射成三字母 + 七位字母数字子标签：
    主语言段 `q` + 两位字母（hex 0~15 → a~p），子标签 = hex 第 3~6 位 + 三位后缀摘要。子标签长度
    恒为 7（不是 2 / 4），避免 `normalize_locale` 的大小写改写（2 位转大写、4 位首字母大写）。

    后缀必须取**摘要**而非前缀字母：`repo-kw` 与 `repo-absent` 的前两位都是 `re`，同一用例内会撞码
    （第 71 批实测）。

    Args:
        prefix: 命名空间前缀（`w{worker}{8 位十六进制}`）。
        suffix: 业务后缀（取摘要前三位十六进制）。

    Returns:
        str: `q{两字母}-{七位}`（全小写，IETF 形态）。
    """
    hex_part = prefix[2:].lower()
    letters = "".join(chr(ord("a") + int(ch, 16)) for ch in hex_part[:2])
    # 后缀取摘要（不能用前两位字母：`repo-kw` 与 `repo-absent` 都只剩 `re`，同一用例内会撞码）
    tail = hashlib.sha1(suffix.encode("utf-8")).hexdigest()[:3]
    return f"q{letters}-{hex_part[2:6]}{tail}"


class PlatformUnitCase(UnitCase):
    """platform 服务用例基类：纯逻辑（不取库、不取应用）。

    服务用例必须经服务中间层派生（不得直接继承能力层），纯函数 / 常量 / 声明类用例走本层。
    """


class PlatformCase(LocalComponentAppMixin, ApiCase):
    """platform 服务用例基类：平台应用 + 系统管理员身份（经 HTTP 访问）。

    不声明 `db_kind`：这一类用例只经端点取数，库会话由应用在请求内自取。
    需要直连库验证的用例请继承 `PlatformDbCase`；既要造数又要经端点验证的用 `PlatformSessionCase`。
    """

    service_key = "platform"
    identity = "system_admin"

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生，避免与他人撞行）。

        Returns:
            int: 用户主键。
        """
        return _subject_id_of(self.ns.prefix)

    def slug(self, suffix: str) -> str:
        """按命名空间派生白名单形态的业务键（表单标识 / 字段键 / 卡片标识）。

        Args:
            suffix: 业务后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: `{前缀}_{后缀}`。
        """
        return _slug_of(self.ns.prefix, suffix)

    def locale_code(self, suffix: str = "0") -> str:
        """按命名空间派生 IETF 形态的语言标识（语言清单 / 语言包造数用）。

        为什么不能复用 `slug()`：语言标识受 IETF 形态约束（不允许下划线）。同一条用例里要造多种
        语言时用 `suffix` 区分（取前两位字母数字进子标签）。

        Args:
            suffix: 业务后缀（如 `a` / `b`；取前两位字母数字，不足补 `0`）。

        Returns:
            str: `q{两字母}-{六位}`（全小写，IETF 形态）。
        """
        return _locale_code_of(self.ns.prefix, suffix)


class PlatformDbCase(LocalComponentAppMixin, DbCase):
    """platform 服务用例基类：平台库会话（直连库验证，不经端点）。

    不声明 `identity`：纯库用例不需要登录态，也就不必反复绑定系统管理员角色。
    """

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """纯库 / 直调服务前装入局部组件环境（测试库连接串 + 共享 Redis 替身）。

        worker 进程不接服务宿主环境；直调的服务 / 作业代码经 `get_settings()` 与共享 Redis
        取资源时须指向测试库拓扑与进程内 Redis。系统档 HTTP 用例继承 `PlatformCase` /
        `FlowCase`，不经过本层。
        """
        await super().setup_layer()
        self._ensure_local_component_env()
        ensure_local_component_plugins()

    @property
    def session(self) -> DbSession:
        """本用例的库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（装配构造器入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生）。

        Returns:
            int: 用户主键。
        """
        return _subject_id_of(self.ns.prefix)

    def slug(self, suffix: str) -> str:
        """按命名空间派生白名单形态的业务键（表单标识 / 字段键 / 卡片标识）。

        Args:
            suffix: 业务后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: `{前缀}_{后缀}`。
        """
        return _slug_of(self.ns.prefix, suffix)

    def locale_code(self, suffix: str = "0") -> str:
        """按命名空间派生 IETF 形态的语言标识（语言清单 / 语言包造数用）。

        为什么不能复用 `slug()`：语言标识受 IETF 形态约束（不允许下划线）。同一条用例里要造多种
        语言时用 `suffix` 区分（取前两位字母数字进子标签）。

        Args:
            suffix: 业务后缀（如 `a` / `b`；取前两位字母数字，不足补 `0`）。

        Returns:
            str: `q{两字母}-{六位}`（全小写，IETF 形态）。
        """
        return _locale_code_of(self.ns.prefix, suffix)


class PlatformTenantDbCase(PlatformDbCase):
    """platform 服务用例基类：租户库会话（租户侧数据在此域）。

    平台服务的业务表（`sys_user` / `sys_account_lock` / `sys_user_extension` / `sys_role` 等）
    全在**租户库**，凡需直连造用户 / 角色 / 锁定的用例继承本层。造数入口 `create_user()` 只在此层
    提供（平台库无用户表，放在上层会写出「能调但跑不通」的方法）。
    """

    db_kind = "tenant"

    async def create_user(
        self,
        *,
        suffix: str = "u",
        name: str | None = None,
        status: str = "enabled",
        password_hash: str = "x",
        email: str | None = None,
        phone: str | None = None,
        locale: str | None = None,
        timezone: str | None = None,
    ) -> SysUser:
        """按命名空间造一个用户并落库提交（保证服务侧新事务能读到）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            name: 显示名（缺省按后缀派生）。
            status: 账号状态（`enabled` / `disabled`）。
            password_hash: 口令哈希（用例不验真口令时给占位）。
            email: 邮箱（可空）。
            phone: 手机号（可空）。
            locale: 语言偏好（可空）。
            timezone: 时区偏好（可空）。

        Returns:
            SysUser: 已落库的用户记录。
        """
        user = SysUser(
            username=self.ns.code(suffix),
            password_hash=password_hash,
            name=name or f"测试用户-{suffix}",
            status=status,
            email=email,
            phone=phone,
            locale=locale,
            timezone=timezone,
        )
        self.db.add(user)
        await self.db.commit()
        return user

    async def create_help_category(
        self,
        *,
        suffix: str = "cat",
        parent_id: int = 0,
        sort: int = 0,
        status: str = "enabled",
    ) -> SysHelpCategory:
        """按命名空间造一个帮助分类（租户库，已提交）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            parent_id: 上级分类主键（0 = 根）。
            sort: 同级排序。
            status: 状态（`enabled` / `disabled`）。

        Returns:
            SysHelpCategory: 已落库的分类行。
        """
        return await _seed_category(
            self.session, name=self.ns.code(suffix), parent_id=parent_id, sort=sort, status=status
        )

    async def create_help_article(
        self,
        *,
        category_id: int,
        suffix: str = "art",
        title: str | None = None,
        content: str = "<p>帮助正文</p>",
        status: str = "published",
        source: str = "tenant",
        is_top: bool = False,
        package_id: int | None = None,
        source_key: str | None = None,
        local_override: bool = False,
        generated_by: str = "manual",
        ai_model: str | None = None,
        reviewed_by: str | None = None,
        publish_at: datetime | None = None,
        view_count: int = 0,
        helpful_count: int = 0,
        unhelpful_count: int = 0,
        targets: ConcurrentStableFrozenList[tuple[str, str]] = _EMPTY_TARGETS,
        locales: ConcurrentStableFrozenList[tuple[str, str, str]] = _EMPTY_LOCALES,
    ) -> SysHelpArticle:
        """按命名空间造一篇帮助文章（租户库，含多语言与目标，已提交）。

        Args:
            category_id: 所属分类主键。
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            title: 主表标题（缺省按后缀派生）。
            content: 主表正文 HTML。
            status: 状态（`draft` / `published` / `offline`）。
            source: 来源（`builtin` / `product` / `tenant`）。
            is_top: 是否置顶。
            package_id: 来源包登记主键。
            source_key: 包内稳定键。
            local_override: 是否本地覆盖。
            generated_by: 生成方式（`manual` / `ai`）。
            ai_model: AI 模型。
            reviewed_by: 审核人。
            publish_at: 发布时间。
            view_count: 阅读数初值。
            helpful_count: 有帮助数初值。
            unhelpful_count: 无帮助数初值。
            targets: 目标集合 `[(类型, 键)]`。
            locales: 语言文案 `[(语言, 标题, 正文)]`。

        Returns:
            SysHelpArticle: 已落库的文章行。
        """
        return await _seed_article(
            self.session,
            category_id=category_id,
            title=title or self.ns.code(suffix),
            content=content,
            status=status,
            source=source,
            is_top=is_top,
            package_id=package_id,
            source_key=source_key,
            local_override=local_override,
            generated_by=generated_by,
            ai_model=ai_model,
            reviewed_by=reviewed_by,
            publish_at=publish_at,
            view_count=view_count,
            helpful_count=helpful_count,
            unhelpful_count=unhelpful_count,
            targets=targets,
            locales=locales,
        )

    async def create_help_package(
        self,
        *,
        suffix: str = "pkg",
        version: str = "1.0.0",
        status: str = "loaded",
        article_count: int = 1,
    ) -> SysHelpPackage:
        """按命名空间造一条帮助包登记行（租户库，已提交）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            version: 包版本 `X.Y.Z`。
            status: 包状态（`loaded` / `outdated` / `unloaded`）。
            article_count: 清单文章数。

        Returns:
            SysHelpPackage: 已落库的包登记行。
        """
        return await _seed_package(
            self.session,
            product_key=self.ns.code(suffix),
            version=version,
            status=status,
            article_count=article_count,
        )

    async def create_role(
        self,
        *,
        suffix: str = "role",
        name: str | None = None,
        status: str = "enabled",
        role_type: str = ROLE_TYPE_CUSTOM,
    ) -> SysRole:
        """按命名空间造一个角色（租户库，已提交）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            name: 角色名称（缺省按后缀派生）。
            status: 状态（`enabled` / `disabled`）。
            role_type: 角色类型（默认 `custom`；内置三类用于三权与保护分支）。

        Returns:
            SysRole: 已落库的角色行。
        """
        return await _seed_role(
            self.session,
            code=self.ns.code(suffix),
            name=name or f"测试角色-{suffix}",
            status=status,
            role_type=role_type,
        )

    async def create_user_role(self, *, role_id: int, user_id: int) -> SysUserRole:
        """按角色 + 用户造一条分配行（租户库，已提交）。

        Args:
            role_id: 角色主键。
            user_id: 用户主键。

        Returns:
            SysUserRole: 已落库的分配行。
        """
        return await _seed_user_role(self.session, role_id=role_id, user_id=user_id)

    async def create_role_permission(
        self,
        *,
        role_id: int,
        target_id: int,
        perm_type: str = PERM_TYPE_MENU,
        source_menu_id: int = NO_SOURCE_MENU_ID,
    ) -> SysRolePermission:
        """按角色造一条授权行（租户库，已提交）。

        Args:
            role_id: 角色主键。
            target_id: 授权目标主键（菜单 / 表单 / 权限码）。
            perm_type: 授权类型（`menu` / `form` / `permission`）。
            source_menu_id: 来源菜单入口主键（0 = 表单级直接授予）。

        Returns:
            SysRolePermission: 已落库的授权行。
        """
        return await _seed_role_permission(
            self.session,
            role_id=role_id,
            target_id=target_id,
            perm_type=perm_type,
            source_menu_id=source_menu_id,
        )

    async def create_role_field(
        self,
        *,
        role_id: int,
        form_id: int,
        field_id: int,
        visible: bool = True,
        editable: bool = True,
        source_menu_id: int = NO_SOURCE_MENU_ID,
    ) -> SysRoleField:
        """按角色造一条字段权限行（租户库，已提交）。

        Args:
            role_id: 角色主键。
            form_id: 表单主键。
            field_id: 字段主键。
            visible: 是否可见。
            editable: 是否可编辑。
            source_menu_id: 来源菜单入口主键。

        Returns:
            SysRoleField: 已落库的字段权限行。
        """
        return await _seed_role_field(
            self.session,
            role_id=role_id,
            form_id=form_id,
            field_id=field_id,
            visible=visible,
            editable=editable,
            source_menu_id=source_menu_id,
        )

    async def create_data_scope(
        self,
        *,
        role_id: int,
        data_source_key: str = "dept",
        policy_type: str = POLICY_TYPE_SELECT,
        config: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = _EMPTY_SCOPE_CONFIG,
    ) -> SysDataScope:
        """按角色造一条数据权限行（租户库，已提交；明细归属列 `mid`）。

        Args:
            role_id: 角色主键（落 `mid`）。
            data_source_key: 字典标识（业务码字符串）。
            policy_type: 策略类型（`select` / `region` / `match` / `extension`）。
            config: 结构化策略配置（默认空集）。

        Returns:
            SysDataScope: 已落库的数据权限行。
        """
        return await _seed_data_scope(
            self.session,
            role_id=role_id,
            data_source_key=data_source_key,
            policy_type=policy_type,
            config=config,
        )

    async def create_form_layout(
        self,
        *,
        form_code: str,
        scope: str = "tenant",
        role_id: int = 0,
        layout_config: object = _EMPTY_LAYOUT_CONFIG,
        status: str = "enabled",
    ) -> SysFormLayout:
        """按命名空间造一条层级布局（租户库，已提交）。

        Args:
            form_code: 表单标识（布局类用例用 `slug()` 派生的命名空间码）。
            scope: 层级（`platform` / `tenant` / `role`）。
            role_id: 角色主键（非角色层级传 0）。
            layout_config: 布局配置（字典）。
            status: 状态（`enabled` / `disabled`）。

        Returns:
            SysFormLayout: 已落库的布局行。
        """
        return await _seed_form_layout(
            self.session,
            form_code=form_code,
            scope=scope,
            role_id=role_id,
            layout_config=layout_config,
            status=status,
        )

    async def create_form_field_attr(
        self,
        *,
        form_code: str,
        field_key: str,
        scope: str = "tenant",
        role_id: int = 0,
        attrs: object = _EMPTY_ATTRS_CONFIG,
    ) -> SysFormFieldAttr:
        """按命名空间造一条层级字段属性（租户库，已提交）。

        Args:
            form_code: 表单标识。
            field_key: 字段键（引用平台字段或自建字段）。
            scope: 层级（`platform` / `tenant` / `role`）。
            role_id: 角色主键（非角色层级传 0）。
            attrs: 字段属性（字典）。

        Returns:
            SysFormFieldAttr: 已落库的属性行。
        """
        return await _seed_form_field_attr(
            self.session,
            form_code=form_code,
            field_key=field_key,
            scope=scope,
            role_id=role_id,
            attrs=attrs,
        )

    async def create_ext_field(
        self,
        *,
        form_code: str,
        suffix: str = "f",
        name: str | None = None,
        field_type: str = "text",
        option_set_key: str | None = None,
        table_name: str = _CATALOG_FORM_TABLE,
        ddl_status: str = "active",
        sort: int = 0,
        status: str = "enabled",
    ) -> SysFieldExt:
        """按命名空间造一条自建字段元数据（租户库，已提交；**不执行 DDL**）。

        Args:
            form_code: 表单标识。
            suffix: 字段键后缀（`slug()` 派生，同一表单内不得重复）。
            name: 字段名（缺省取字段键）。
            field_type: 字段类型（自建字段白名单）。
            option_set_key: 选项集标识（仅枚举类型）。
            table_name: 目标物理表名。
            ddl_status: 建列生命周期（`pending` / `active` / `failed`）。
            sort: 同表单内排序。
            status: 状态（`enabled` / `disabled`）。

        Returns:
            SysFieldExt: 已落库的自建字段行。
        """
        return await _seed_ext_field(
            self.session,
            form_code=form_code,
            field_key=self.slug(suffix),
            name=name,
            field_type=field_type,
            option_set_key=option_set_key,
            table_name=table_name,
            ddl_status=ddl_status,
            sort=sort,
            status=status,
        )

    async def create_ext_field_i18n(
        self,
        *,
        field_id: int,
        names: ConcurrentStableFrozenDict[str, str] = _DEFAULT_EXT_NAMES,
    ) -> ConcurrentStableList[SysFieldExtI18n]:
        """按语言造自建字段名的多语言行（租户库，已提交）。

        Args:
            field_id: 自建字段主键（落 `mid`）。
            names: 语言 → 文案。

        Returns:
            ConcurrentStableList[SysFieldExtI18n]: 已落库的多语言行（插入序）。
        """
        return await _seed_ext_field_i18n(self.session, field_id=field_id, names=names)

    async def create_dashboard_card(
        self,
        *,
        suffix: str = "card",
        name: str | None = None,
        card_type: str = "builtin",
        status: str = "enabled",
        sort: int = 0,
        dataset_id: str | None = None,
        chart_type: str | None = None,
        chart_config: object | None = None,
        default_width: int = 4,
        default_height: int = 2,
        mobile_supported: bool = True,
        data_endpoint: str = "",
    ) -> SysDashboardCard:
        """按命名空间造一张工作台卡片（租户库，已提交）。

        Args:
            suffix: 卡片标识后缀（`slug()` 派生，同一用例内不得重复）。
            name: 卡片名默认文案（缺省取标识）。
            card_type: 卡片类型（`builtin` / `dataset`）。
            status: 状态（`enabled` / `disabled`）。
            sort: 排序（升序）。
            dataset_id: 数据集标识（仅数据集卡）。
            chart_type: 图表类型（仅数据集卡）。
            chart_config: 图表样式覆盖（字典）。
            default_width: 默认宽（列）。
            default_height: 默认高（行）。
            mobile_supported: 是否参与移动端单列布局。
            data_endpoint: 数据接口地址。

        Returns:
            SysDashboardCard: 已落库的卡片行。
        """
        return await _seed_dashboard_card(
            self.session,
            code=self.slug(suffix),
            name=name,
            card_type=card_type,
            status=status,
            sort=sort,
            dataset_id=dataset_id,
            chart_type=chart_type,
            chart_config=chart_config,
            default_width=default_width,
            default_height=default_height,
            mobile_supported=mobile_supported,
            data_endpoint=data_endpoint,
        )

    async def create_dashboard_card_i18n(
        self,
        *,
        card_id: int,
        names: ConcurrentStableFrozenDict[str, str] = _DEFAULT_CARD_NAMES,
    ) -> ConcurrentStableList[SysDashboardCardI18n]:
        """按语言造卡片名的多语言行（租户库，已提交）。

        Args:
            card_id: 卡片主键（落 `mid`）。
            names: 语言 → 文案。

        Returns:
            ConcurrentStableList[SysDashboardCardI18n]: 已落库的多语言行（插入序）。
        """
        return await _seed_dashboard_card_i18n(self.session, card_id=card_id, names=names)

    async def create_dashboard_template(
        self,
        *,
        role_id: int,
        suffix: str = "tpl",
        scope: str = "role",
        name: str | None = None,
        layout: object = _EMPTY_TEMPLATE_LAYOUT,
        status: str = "enabled",
    ) -> SysDashboardTemplate:
        """按命名空间造一份工作台模板（租户库，已提交；**平台层级不可造**）。

        种子恒播种一份 `scope=platform` 的启用模板（全局唯一），故本方法只用于角色模板；
        平台层级的唯一性与「已存在即拒」由服务层用例覆盖。

        Args:
            role_id: 角色主键（角色模板必填）。
            suffix: 模板名后缀（`slug()` 派生）。
            scope: 层级（恒 `role`，保留参数以便断言非法值）。
            name: 模板名称（缺省取 `slug(suffix)`）。
            layout: 布局配置（字典）。
            status: 状态（`enabled` / `disabled`）。

        Returns:
            SysDashboardTemplate: 已落库的模板行。
        """
        return await _seed_dashboard_template(
            self.session,
            scope=scope,
            role_id=role_id,
            name=name or self.slug(suffix),
            layout=layout,
            status=status,
        )

    async def create_icon(
        self,
        *,
        suffix: str = "icon",
        name: str | None = None,
        category: str = "custom",
        tags: str = "",
        svg: str = _DEFAULT_ICON_SVG,
        status: str = "active",
        names: ConcurrentStableFrozenDict[str, str] = _EMPTY_I18N_NAMES,
    ) -> SysIcon:
        """按命名空间造一个自定义图标（租户库，已提交）。

        Args:
            suffix: 图标键后缀（`slug()` 派生，同一用例内不得重复）。
            name: 默认文案（缺省取图标键）。
            category: 图标分组。
            tags: 逗号分隔标签。
            svg: 内联 SVG（缺省为通过基础校验的最小内容）。
            status: 状态（`active` / `disabled`）。
            names: 多语言名称（空 = 只写主表文案）。

        Returns:
            SysIcon: 已落库的图标行。
        """
        return await _seed_icon(
            self.session,
            code=self.slug(suffix),
            name=name,
            category=category,
            tags=tags,
            svg=svg,
            status=status,
            names=names,
        )

    async def create_icon_names(
        self,
        *,
        icon_id: int,
        names: ConcurrentStableFrozenDict[str, str],
    ) -> ConcurrentStableList[SysIconI18n]:
        """给已有图标补多语言名称行（租户库，已提交；明细归属列 `mid`）。

        Args:
            icon_id: 图标主键。
            names: 语言 → 文案。

        Returns:
            ConcurrentStableList[SysIconI18n]: 已落库的多语言行（插入序）。
        """
        return await _seed_icon_i18n(self.session, icon_id=icon_id, names=names)

    async def create_config(
        self,
        *,
        suffix: str = "cfg",
        config_key: str | None = None,
        value: str = "v",
        name: str | None = None,
        remark: str | None = None,
        status: str = "enabled",
        is_overridden: bool = True,
    ) -> SysConfig:
        """按命名空间造一条系统参数行（租户库，已提交）。

        `is_overridden` 是业务语义开关而非展示字段：`false` 表示「平台默认值行」，
        删除保护（`40506`）与重置幂等（未覆盖直接返回）两条分支只认它。

        Args:
            suffix: 参数键后缀（`slug()` 派生，同一用例内不得重复）。
            config_key: 完整参数键（None 时取 `{slug(suffix)}.value`，两段都是白名单形态）。
            value: 参数值。
            name: 参数名称（缺省取参数键）。
            remark: 备注。
            status: 状态（`enabled` / `disabled`）。
            is_overridden: 是否覆盖态（`false` = 平台默认值行）。

        Returns:
            SysConfig: 已落库的参数行。
        """
        return await _seed_config(
            self.session,
            config_key=config_key if config_key is not None else f"{self.slug(suffix)}.value",
            value=value,
            name=name,
            remark=remark,
            status=status,
            is_overridden=is_overridden,
        )

    async def create_locale(
        self,
        *,
        suffix: str = "a",
        code: str | None = None,
        name: str | None = None,
        rtl: bool = False,
        status: str = "enabled",
        sort: int = 0,
        is_overridden: bool = True,
    ) -> SysI18nLocale:
        """按命名空间造一条语言清单行（租户库，已提交；**恒非默认语言**）。

        默认语言标记带「清其它行」的全局副作用，共享库上等于改他人数据，故造数不提供该能力。

        Args:
            suffix: 后缀摘要（进子标签，同一用例内造多语言时用于区分）。
            code: 完整语言标识（None 时取 `locale_code(suffix)`）。
            name: 语言名称（缺省取语言标识）。
            rtl: 是否从右到左。
            status: 状态（`enabled` / `disabled`）。
            sort: 排序（升序）。
            is_overridden: 是否覆盖态。

        Returns:
            SysI18nLocale: 已落库的语言行。
        """
        return await _seed_locale(
            self.session,
            code=code if code is not None else self.locale_code(suffix),
            name=name,
            rtl=rtl,
            status=status,
            sort=sort,
            is_overridden=is_overridden,
        )

    async def create_message(
        self,
        *,
        suffix: str = "msg",
        msg_key: str | None = None,
        locale: str | None = None,
        value: str = "测试文案",
        remark: str | None = None,
        status: str = "enabled",
        is_overridden: bool = True,
    ) -> SysI18nMessage:
        """按命名空间造一条语言包文案行（租户库，已提交）。

        Args:
            suffix: 文案 key 后缀（`slug()` 派生）。
            msg_key: 完整文案 key（None 时取 `{slug}.{suffix}`，点分小写合法）。
            locale: 语言标识（None 时取 `locale_code()`）。
            value: 该语言文案（空白即视为缺失）。
            remark: 备注。
            status: 状态（`enabled` / `disabled`）。
            is_overridden: 是否覆盖态（`false` = 平台默认文案，删除保护只认它）。

        Returns:
            SysI18nMessage: 已落库的文案行。
        """
        return await _seed_message(
            self.session,
            msg_key=msg_key if msg_key is not None else f"{self.slug(suffix)}.{suffix}",
            locale=locale if locale is not None else self.locale_code(),
            value=value,
            remark=remark,
            status=status,
            is_overridden=is_overridden,
        )

    async def create_recycle_log(
        self,
        *,
        table_name: str,
        suffix: str = "batch",
        status: str = "running",
        retention_days: int = 30,
        cutoff_at: datetime | None = None,
        deleted_count: int = 0,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        error_msg: str | None = None,
        detail: str | None = None,
    ) -> SysRecycleLog:
        """按命名空间造一条回收站清理批次记录（租户库，已提交）。

        Args:
            table_name: 被清理的逻辑表名。
            suffix: 批次键后缀（同一用例内不得重复）。
            status: 状态（`running` / `success` / `failed`）。
            retention_days: 本次采用的保留天数。
            cutoff_at: 清理截止时刻（None 取当前）。
            deleted_count: 物理删除条数。
            started_at: 开始时间（None 取当前）。
            finished_at: 结束时间。
            error_msg: 失败摘要。
            detail: 明细 JSON。

        Returns:
            SysRecycleLog: 已落库的批次记录。
        """
        return await _seed_recycle_log(
            self.session,
            table_name=table_name,
            batch_key=f"recycle:{self.ns.code(suffix)}",
            status=status,
            retention_days=retention_days,
            cutoff_at=cutoff_at,
            deleted_count=deleted_count,
            started_at=started_at,
            finished_at=finished_at,
            error_msg=error_msg,
            detail=detail,
        )


class PlatformSessionCase(PlatformDbCase):
    """platform 服务用例基类：库会话 + 装配态应用（先造数、再经端点验证）。"""

    service_key = "platform"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。

        Raises:
            RuntimeError: 未声明 `service_key`（拿不到应用与客户端）。
        """
        return _http_of(self)


class PlatformTenantSessionCase(PlatformTenantDbCase):
    """platform 服务用例基类：租户库会话 + 装配态应用（租户侧数据先造后验）。

    继承 `PlatformTenantDbCase` 而非 `PlatformSessionCase`：租户库用例要造用户 / 角色 / 锁定行
    （`create_user()` 只在租户层提供），同时要经端点验证——两条能力并在本层。
    """

    service_key = "platform"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `PlatformSessionCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。

        Raises:
            RuntimeError: 未声明 `service_key`（拿不到应用与客户端）。
        """
        return _http_of(self)


class FlowCaseBase(LocalComponentAppMixin, FlowCase):
    """跨服务编排用例基类：系统档经运行清单基址走真实 HTTP；局部组件分支按需取 `self.app`。

    继承局部组件壳混入：仅访问 `self.app` 时才惰性装入局部组件环境（假 Redis 与测试库连接串），
    系统档真实 HTTP / 纯库用例不触发。
    """

    identity = "system_admin"


class PlatformDualDbCase(PlatformTenantDbCase):
    """platform 服务用例基类：租户库会话 + 平台库会话（内容表 + 平台元数据表）。

    为什么需要这一层：帮助内容六表在**租户库**，而目标校验用的锚点清单在**平台库**（`sys_action`
    等五张元数据表）——一次用例要同时读两边（包装载计划、文章目标校验）。根系只支持一个
    `db_kind`，双库需求经本层加一层解决（「加层优先于在用例里堆准备逻辑」）。

    平台库会话经 `tests_support.shared_access.shared_session` 开合（共享库唯一入口，用例侧不自建
    引擎 / 不自建库），由基类栈统一释放；本层另记录「本用例造过的锚点动作码」，收尾自动删掉自己
    的行，避免污染共享平台库的锚点清单。
    """

    platform_db: DbSession | None = None

    async def setup_layer(self) -> None:
        """在租户库会话之外再开一条平台库会话（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self._anchor_codes: ConcurrentStableList[str] = ConcurrentStableList()
        self.platform_db = cast(
            "DbSession",
            await self._stack.enter_async_context(shared_session(shared_platform_url(), read_only=False)),
        )
        self.layers.add("db=platform")

    async def cleanup_layer(self) -> None:
        """删掉本用例造的平台库锚点行（**必须** `await super().cleanup_layer()`）。"""
        for code in self._anchor_codes:
            await _drop_action_anchor(self.platform_session, code)
        await super().cleanup_layer()

    @property
    def platform_session(self) -> DbSession:
        """本用例的平台库会话（基类已在 `setup_layer` 打开）。

        Returns:
            DbSession: 平台库会话。

        Raises:
            RuntimeError: 未经基类装配（`platform_db` 未打开）。
        """
        if self.platform_db is None:
            raise RuntimeError("平台库会话未打开：应由 PlatformDualDbCase.setup_layer 装配")
        return self.platform_db

    async def create_action_anchor(self, *, suffix: str = "act", help_key: str | None = None) -> str:
        """在平台库造一个带锚点的动作码，并登记为「本用例自造、收尾清理」。

        Args:
            suffix: 动作码后缀（同一用例内不得重复；码由命名空间前缀 + 后缀派生）。
            help_key: 自定义锚点（None 时按动作码形态派生）；用于验证「锚点类型不匹配」等分支。

        Returns:
            str: 该动作码的锚点值（供文章目标直接引用）。
        """
        code = f"{self.ns.prefix}{suffix}"
        await _seed_action_anchor(self.platform_session, form_key=code, code=code, help_key=help_key)
        self._anchor_codes.add(code)
        if help_key is not None:
            return help_key
        return f"platform::::{code}"

    async def create_business(
        self,
        *,
        suffix: str = "biz",
        code: str | None = None,
        name: str | None = None,
        status: str = "enabled",
    ) -> int:
        """按命名空间造一个业务码（平台库，已提交；种子码复用首行）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            code: 业务码（None 时取 `slug(suffix)`；契约白名单是 `^[a-z][a-z0-9_]*$`，
                含连字符的 `ns.code()` 形态会被写端点拒收）。
            name: 名称（非种子码生效）。
            status: 状态。

        Returns:
            int: 业务码主键。
        """
        return await _ensure_business(
            self.platform_session,
            code=code if code is not None else self.slug(suffix),
            name=name or "测试业务",
            status=status,
        )

    async def create_permission_code(self, *, business_id: int, action_code: str = "query") -> int:
        """造一个权限码（业务码 × 动作码，平台库，已提交）。

        Args:
            business_id: 业务码主键。
            action_code: 动作码（全局动词，按码复用首行）。

        Returns:
            int: 权限码主键。
        """
        action_id = await _ensure_action(self.platform_session, code=action_code)
        row = await _seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        return int(row.id)

    async def create_menu(
        self,
        *,
        suffix: str = "menu",
        name: str | None = None,
        component: str | None = None,
        icon: str | None = None,
        sort: int = 0,
    ) -> SysMenu:
        """按命名空间造一个菜单（平台库，已提交）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            name: 菜单名（缺省按后缀派生）。
            component: 视图组件标识（None = 目录节点）。
            icon: 图标键（`custom:{自建图标码}` 形态；None = 无图标）。
            sort: 同级排序。

        Returns:
            SysMenu: 已落库的菜单行。
        """
        return await _seed_menu(
            self.platform_session,
            path=f"/{self.ns.code(suffix)}",
            name=name or f"测试菜单-{suffix}",
            component=component,
            icon=icon,
            sort=sort,
        )

    async def create_form(
        self,
        *,
        business_id: int,
        menu_id: int | None = None,
        component: str | None = None,
        status: str = "enabled",
    ) -> SysForm:
        """造一个表单（平台库，已提交；可选挂菜单入口）。

        Args:
            business_id: 所属业务码主键。
            menu_id: 菜单入口主键（None = 不挂入口）。
            component: 表单视图组件标识。
            status: 状态。

        Returns:
            SysForm: 已落库的表单行。
        """
        return await _seed_form(
            self.platform_session,
            business_id=business_id,
            menu_id=menu_id,
            component=component,
            status=status,
        )

    async def create_button(
        self,
        *,
        form_id: int,
        permission_id: int,
        name: str = "测试按钮",
        field_type: str = "toolbar",
    ) -> SysButton:
        """造一个表单按钮（平台库，已提交；`mid` 为表单主键）。

        Args:
            form_id: 所属表单主键。
            permission_id: 挂接的权限码主键。
            name: 按钮名。
            field_type: 按钮形态（`toolbar` / `interface`）。

        Returns:
            SysButton: 已落库的按钮行。
        """
        return await _seed_button(
            self.platform_session,
            form_id=form_id,
            permission_id=permission_id,
            name=name,
            type=field_type,
        )

    async def create_field(
        self,
        *,
        form_id: int,
        suffix: str = "f",
        key: str | None = None,
        name: str | None = None,
        field_type: str = "input",
        sort: int = 0,
        status: str = "enabled",
    ) -> SysField:
        """造一个表单字段（平台库，已提交；`mid` 为表单主键）。

        Args:
            form_id: 所属表单主键。
            suffix: 字段键后缀（命名空间派生，同一表单内不得重复）。
            key: 字段键（None 时取 `ns.code(suffix)`，含连字符；表单定制域需白名单形态，
                故传 `slug()` 派生值）。
            name: 字段名（缺省按后缀派生）。
            field_type: 字段类型（组件语义键）。
            sort: 同表内排序。
            status: 状态。

        Returns:
            SysField: 已落库的字段行。
        """
        return await _seed_field(
            self.platform_session,
            form_id=form_id,
            field_key=key if key is not None else self.ns.code(suffix),
            name=name or f"测试字段-{suffix}",
            type=field_type,
            sort=sort,
            status=status,
        )

    async def create_customizable_form(
        self,
        *,
        suffix: str = "form",
        field_suffixes: ConcurrentStableFrozenList[str] = _EMPTY_FIELD_SUFFIXES,
    ) -> tuple[str, int]:
        """造一个可定制的表单（平台库：业务码 + 表单 + 平台字段），返回（表单标识, 表单主键）。

        **表单标识用 `slug()` 派生**（白名单形态），业务码与之同名以保证元数据读面按码命中；
        平台字段键同样 `slug()` 派生，供布局 / 属性引用与生效解析断言。业务码由命名空间派生，
        故该业务下只有本用例的表单，`load()` 取首行不会读到他人数据。

        Args:
            suffix: 表单标识后缀（同一用例内不得重复）。
            field_suffixes: 平台字段后缀序列（逐个造 `sys_field`）。

        Returns:
            tuple[str, int]: （表单标识（业务码）, 表单主键）。
        """
        form_code = self.slug(suffix)
        business_id = await self.create_business(suffix=suffix, code=form_code)
        form = await self.create_form(business_id=business_id)
        for field_suffix in field_suffixes:
            await self.create_field(form_id=int(form.id), suffix=field_suffix, key=self.slug(field_suffix))
        return form_code, int(form.id)

    async def create_catalog_form(self, *, code: str = _CATALOG_FORM_CODE) -> int:
        """确保**真实登记码**的业务码与表单存在（幂等复用首行），返回表单主键。

        为什么需要它：自建字段「新建」要求物理表名可解析，而表名来自装配态表单标识清单
        （用例不得改 app 状态）——故这条路径只能用清单里真实存在的登记码（缺省 `role` → `sys_role`）。
        业务码按 `code` 复用首行，表单每次新建（同业务下多行不影响建列：服务只用表名与表单标识）。

        Args:
            code: 真实登记码（缺省 `role`）。

        Returns:
            int: 表单主键。
        """
        business_id = await self.create_business(suffix=code, code=code)
        form = await self.create_form(business_id=business_id)
        return int(form.id)

    async def create_job_type(
        self,
        *,
        suffix: str = "jtype",
        job_type: str | None = None,
        service_key: str = "platform",
        domain_key: str = "job",
        status: str = "enabled",
        source: str = "platform",
        content_hash: str | None = None,
    ) -> SysJobType:
        """按命名空间造一条作业类型目录行（平台库，已提交）。

        Args:
            suffix: 类型后缀（`slug()` 派生，同一用例内不得重复）。
            job_type: 完整作业类型（None 时取 `slug(suffix)`；全局唯一，不能带连字符时另行传入）。
            service_key: 提供方服务键。
            domain_key: 提供方业务域。
            status: 目录状态（`enabled` / `deprecated` / `retired`）。
            source: 声明来源。
            content_hash: 内容哈希（None 时按类型派生）。

        Returns:
            SysJobType: 已落库的目录行。
        """
        resolved = job_type if job_type is not None else self.slug(suffix)
        return await _seed_job_type(
            self.platform_session,
            job_type=resolved,
            service_key=service_key,
            domain_key=domain_key,
            status=status,
            source=source,
            content_hash=content_hash,
        )

    async def create_job_monitor(
        self,
        *,
        job_id: int,
        service_key: str = "platform",
        job_type: str = "platform.import.execute",
        tenant_id: int | None = None,
        status: str = "queued",
        progress_done: int = 0,
        progress_total: int | None = None,
        attempts: int = 0,
        error: str | None = None,
        last_event_at: datetime | None = None,
    ) -> SysJobMonitor:
        """造一条作业监控投影行（平台库，已提交）。

        Args:
            job_id: 作业标识（用例派生，全局唯一）。
            service_key: 提供方服务键。
            job_type: 作业类型。
            tenant_id: 租户主键（平台链为空）。
            status: 作业状态。
            progress_done: 已完成量。
            progress_total: 总量。
            attempts: 尝试次数。
            error: 错误摘要。
            last_event_at: 最近事件时刻（None 取当前）。

        Returns:
            SysJobMonitor: 已落库的投影行。
        """
        return await _seed_job_monitor(
            self.platform_session,
            job_id=job_id,
            service_key=service_key,
            job_type=job_type,
            tenant_id=tenant_id,
            status=status,
            progress_done=progress_done,
            progress_total=progress_total,
            attempts=attempts,
            error=error,
            last_event_at=last_event_at,
        )


class PlatformDualSessionCase(PlatformDualDbCase):
    """platform 服务用例基类：双库会话 + 装配态应用（先造数、再经端点验证，必要时跨两库）。"""

    service_key = "platform"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `PlatformSessionCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。

        Raises:
            RuntimeError: 未声明 `service_key`（拿不到应用与客户端）。
        """
        return _http_of(self)


class PlatformRoleSessionCase(PlatformTenantSessionCase):
    """platform 角色域写端点用例：租户库会话 + 应用 + 角色域操作人身份。

    为什么单独一层：角色域写端点挂操作人护栏（系统 / 审计管理员调用即 `30048`），而安全管理员
    不属豁免层级、拿不到权限码（逐码校验必然 `30001`）。故操作人须**同时**持内置系统管理员
    （命中豁免层级）与内置安全管理员（满足角色域操作人判定）——这是测试装配口径，不代表业务上
    允许三权兼任；三权互斥的真实判定由 `test_separation` 覆盖。
    """

    identity = "role_domain_operator"


class PlatformRoleDualSessionCase(PlatformDualSessionCase):
    """platform 角色域授权端点用例：双库会话 + 应用 + 角色域操作人身份（授权需平台库元数据）。"""

    identity = "role_domain_operator"


class PlatformArchiveDbCase(PlatformDbCase):
    """platform 归档域用例基类：归档库会话（主）+ 平台库会话（副）。

    为什么需要这一层：归档库 `bms_archive` 是**独立物理库、不服务化**——`sys_archive_record`
    在它里面，而 `sys_archive_policy` / `sys_archive_log` / `sys_archive_chain_tail` 在平台库；
    归档域服务（执行 / 冷化 / 销毁 / 只读查询）天然要同时读写两边。根系只支持一个 `db_kind`，
    第二库按「需要第二个库就加一层」的口径解决（与 `PlatformDualDbCase` 同构，只是主库换成归档库）。

    平台库会话经 `tests_support.shared_access.shared_session` 开合（共享库唯一入口，用例侧
    不自建引擎），由基类栈统一反序释放。
    """

    db_kind = "archive"

    platform_db: DbSession | None = None

    async def setup_layer(self) -> None:
        """在归档库会话之外再开一条平台库会话（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.platform_db = cast(
            "DbSession",
            await self._stack.enter_async_context(shared_session(shared_platform_url(), read_only=False)),
        )
        self.layers.add("db=platform")

    @property
    def platform_session(self) -> DbSession:
        """本用例的平台库会话（基类已在 `setup_layer` 打开）。

        Returns:
            DbSession: 平台库会话。

        Raises:
            RuntimeError: 未经基类装配（`platform_db` 未打开）。
        """
        if self.platform_db is None:
            raise RuntimeError("平台库会话未打开：应由 PlatformArchiveDbCase.setup_layer 装配")
        return self.platform_db


class PlatformArchiveSessionCase(PlatformArchiveDbCase):
    """platform 归档域端点用例基类：归档 + 平台双库会话 + 装配态应用（先造数、再经端点验证）。"""

    service_key = "platform"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `PlatformSessionCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。

        Raises:
            RuntimeError: 未声明 `service_key`（拿不到应用与客户端）。
        """
        return _http_of(self)
