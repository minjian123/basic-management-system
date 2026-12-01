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

from datetime import datetime
from typing import cast

import httpx

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.help import SysHelpArticle, SysHelpCategory, SysHelpPackage
from bms_core.models.platform.user import SysUser
from bms_core.testing import ApiCase, DbCase, FlowCase, UnitCase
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
from tests_support.shared_access import shared_platform_url, shared_session

__all__ = (
    "FlowCaseBase",
    "PlatformCase",
    "PlatformDbCase",
    "PlatformDualDbCase",
    "PlatformDualSessionCase",
    "PlatformSessionCase",
    "PlatformTenantDbCase",
    "PlatformTenantSessionCase",
    "PlatformUnitCase",
)


_EMPTY_TARGETS: ConcurrentStableFrozenList[tuple[str, str]] = ConcurrentStableFrozenList()
"""空目标集合（方法默认值用模块常量，避免签名里调构造触发 B008）。"""

_EMPTY_LOCALES: ConcurrentStableFrozenList[tuple[str, str, str]] = ConcurrentStableFrozenList()
"""空语言文案集合（同上）。"""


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


class PlatformUnitCase(UnitCase):
    """platform 服务用例基类：纯逻辑（不取库、不取应用）。

    服务用例必须经服务中间层派生（不得直接继承能力层），纯函数 / 常量 / 声明类用例走本层。
    """


class PlatformCase(ApiCase):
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


class PlatformDbCase(DbCase):
    """platform 服务用例基类：平台库会话（直连库验证，不经端点）。

    不声明 `identity`：纯库用例不需要登录态，也就不必反复绑定系统管理员角色。
    """

    db_kind = "platform"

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


class FlowCaseBase(FlowCase):
    """跨服务编排用例基类：不预设单一应用，按 `self.system.app(key)` 逐个取。"""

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
