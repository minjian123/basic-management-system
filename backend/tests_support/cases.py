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

from typing import cast

import httpx

from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.user import SysUser
from bms_core.testing import ApiCase, DbCase, FlowCase, UnitCase

__all__ = (
    "FlowCaseBase",
    "PlatformCase",
    "PlatformDbCase",
    "PlatformSessionCase",
    "PlatformTenantDbCase",
    "PlatformTenantSessionCase",
    "PlatformUnitCase",
)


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
