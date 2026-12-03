"""非 platform 服务用例基类（服务中间层）：search / ai / report / file（第 78 批）+ tenant（第 79 批）。

为什么单独一个文件：`cases.py` 已承载 platform 的十二个中间层类（1,300+ 行），而 B4 还要为其余
八个服务各加一层；两簇分文件后各自只读自己那份，避免单文件继续膨胀（2026-12-03 第 78 批拍板）。

分层沿用《测试规范》14.4：根系 `Case` → 能力层 `ApiCase` / `DbCase` → **本文件的服务中间层** →
用例层。服务中间层只声明该服务的默认前提（`service_key` / `db_kind`）与专属造数入口：

- `SearchCase` / `AiCase` / `ReportCase` / `FileCase`：装配态应用 + 带认证头的 ASGI 客户端；
- `ReportDbCase` / `FileDbCase`：租户库会话（两个服务的表都在租户库）；
- `ReportSessionCase` / `FileSessionCase`：库会话 + 应用客户端（先造数、再经端点验证）；
- `TenantCase` / `TenantDbCase` / `TenantSessionCase`（第 79 批）：租户服务的表**全在平台服务库**
  （`sys_tenant` / `sys_tenant_database` / `sys_tenant_module` / `sys_tenant_quota` / `sys_user_tenant`），
  故这一层的 `db_kind` 是 `platform` 而非 `tenant`；另多给一条**共享库真引擎路由**
  （`tenants.engines`），供 `LocalTenantSource` / `LocalTenantMembershipStore` / `session_scope`
  这类「要一个引擎注册表」的构造入参使用（只路由到基座已开的共享库引擎，不自建库）。
- `NotificationCase` / `NotificationDbCase` / `NotificationSessionCase`（第 80 批）：通知服务的九张表
  （`sys_notification` / `sys_notice*` / `sys_mail_*` / `sys_sms_*`）**全在 notification 服务租户库**
  `bms_notification_{code}`，故库层直接复用共享租户库会话（`ServiceDbCase` 的 `session` / `uow`），
  无平台库需求、无双库会话。
- `IdentityCase` / `IdentityDbCase` / `IdentitySessionCase`（第 81 批）：认证与身份服务。auth 域只有
  一张自有表 `sys_session`，在**共享租户库**（`bms_identity_{code}`），故库层同 `ServiceDbCase`
  （`db_kind = "tenant"`）。**为什么不复用 `TenantSessionCase`**：那是租户服务专用、`db_kind`
  是 `platform`，套到 identity 上会把行写进平台库、登录凭据校验必然查不到（第 81 批开批实测）。
  federation 域的 `sys_user_identity` 在平台库，双库层留第 82 批按实际需求加。

身份：测试隔离把 `[permission].provider` 置空（回落 null 占位，恒放行），故本层**不声明
`identity`**——`require_auth` 只要求有效用户令牌，由 `case_providers.headers` 统一注入。
"""

from __future__ import annotations

from typing import Any, cast

import httpx

from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.testing import ApiCase, DbCase, UnitCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.shared_access import shared_engine, shared_platform_url

__all__ = [
    "AiCase",
    "FileCase",
    "FileDbCase",
    "FileSessionCase",
    "IdentityCase",
    "IdentityDbCase",
    "IdentitySessionCase",
    "NotificationCase",
    "NotificationDbCase",
    "NotificationSessionCase",
    "ReportCase",
    "ReportDbCase",
    "ReportSessionCase",
    "SearchCase",
    "ServiceDbCase",
    "ServiceUnitCase",
    "TenantCase",
    "TenantDbCase",
    "TenantSessionCase",
]


def _http_of(case: ApiCase | DbCase) -> httpx.AsyncClient:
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


class _Naming:
    """命名空间派生助手（各服务中间层共用，避免每层重写一遍）。"""

    ns: Any

    def slug(self, suffix: str) -> str:
        """按命名空间派生白名单形态的业务键（文件名 / 单据键）。

        Args:
            suffix: 业务后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: `{前缀}_{后缀}`（全小写）。
        """
        return f"{self.ns.prefix}_{suffix}".replace("-", "_").lower()

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生，避免与他人撞行）。

        Returns:
            int: 用户主键（雪花量级的十进制整数）。
        """
        return int(self.ns.prefix[2:], 16)


class ServiceUnitCase(_Naming, UnitCase):
    """非 platform 服务纯逻辑用例基类：不取库、不取应用（声明 / 规则 / 契约类用例）。"""


class SearchCase(_Naming, ApiCase):
    """检索服务用例基类：检索应用 + 登录态（三端点只要求登录）。"""

    service_key = "search"


class AiCase(_Naming, ApiCase):
    """AI 服务用例基类：AI 应用 + 登录态（对话端点只要求登录）。"""

    service_key = "ai"


class ReportCase(_Naming, ApiCase):
    """报表打印服务用例基类：打印应用 + 登录态。"""

    service_key = "report"


class FileCase(_Naming, ApiCase):
    """文件服务用例基类：文件应用 + 登录态（权限置空恒放行）。"""

    service_key = "file"


class ServiceDbCase(_Naming, DbCase):
    """非 platform 服务库用例基类：共享租户库会话（两服务的表都在租户库）。"""

    db_kind = "tenant"

    @property
    def session(self) -> DbSession:
        """本用例的库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（服务构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)


class ReportDbCase(ServiceDbCase):
    """报表打印服务库用例基类（`sys_job` 租户链）。"""


class FileDbCase(ServiceDbCase):
    """文件服务库用例基类（`sys_file` / `sys_file_part` 租户链）。"""


class ReportSessionCase(ReportDbCase):
    """报表打印服务库 + 应用：先造作业行、再经端点 / 作业处理器验证。"""

    service_key = "report"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class FileSessionCase(FileDbCase):
    """文件服务库 + 应用：先造文件行、再经端点验证。"""

    service_key = "file"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class TenantCase(_Naming, ApiCase):
    """租户服务用例基类：装配态租户应用 + 登录态。

    取数全在平台服务库（`sys_tenant*`），端点自己按 `get_platform_*` 开会话，故本层不声明
    `db_kind`；要直连库造数 / 断言的用例继承 `TenantDbCase`。
    """

    service_key = "tenant"


class TenantDbCase(_Naming, DbCase):
    """租户服务库用例基类：共享**平台**库会话 + 共享库真引擎路由。

    为什么 `db_kind` 是 `platform`：本服务五张表全在平台服务库 `bms_tenant`（表文件逐张注明
    「平台库常驻」），读租户库在这里只会连通却取不到表。

    为什么另给 `engines`：`LocalTenantSource` / `LocalTenantMembershipStore` 与 `session_scope`
    的入参是**引擎注册表**；用例不得自建引擎（G7 零基线），故按 `ExistingEngineRouter` 把注册表
    路由到基座已开的共享库引擎上（只路由、不建库）。
    """

    db_kind = "platform"

    engines: Any = None

    async def setup_layer(self) -> None:
        """在平台库会话之外再开一条共享库真引擎（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        engine = shared_engine(shared_platform_url())
        self._stack.push_async_callback(engine.dispose)
        self.engines = cast("EngineRegistry", ExistingEngineRouter(engine))
        self.layers.add("engines=shared")

    @property
    def session(self) -> DbSession:
        """本用例的库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 平台库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（服务构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)


class TenantSessionCase(TenantDbCase):
    """租户服务库 + 应用：先造数、再经端点验证。"""

    service_key = "tenant"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class NotificationCase(_Naming, ApiCase):
    """通知服务用例基类：装配态通知应用 + 登录态（权限置空恒放行）。"""

    service_key = "notification"


class NotificationDbCase(ServiceDbCase):
    """通知服务库用例基类：共享**租户**库会话（九张表全在 `bms_notification_{code}`）。"""


class NotificationSessionCase(NotificationDbCase):
    """通知服务库 + 应用：先造数（提交）、再经端点 / 消费者验证。"""

    service_key = "notification"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class IdentityCase(_Naming, ApiCase):
    """认证与身份服务用例基类：装配态 identity 应用 + 登录态。"""

    service_key = "identity"


class IdentityDbCase(_Naming, DbCase):
    """认证与身份服务库用例基类：共享**租户**库会话（`sys_session` 在租户库）。

    造数入口只在本层提供：`create_user()` 造 platform 归属的 `sys_user` 行（登录链路的真实凭据来源），
    `create_session()` 造本服务的 `sys_session` 行。两者都按命名空间派生业务键、只读写自己造的行。
    """

    db_kind = "tenant"

    @property
    def session(self) -> DbSession:
        """本用例的库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（服务构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)

    async def create_user(
        self,
        *,
        suffix: str = "u",
        status: str = "enabled",
        hashed: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        locale: str | None = None,
        timezone: str | None = None,
    ) -> Any:
        """按命名空间造一个 `sys_user` 行并提交（登录链路的真实凭据来源）。

        Args:
            suffix: 命名空间内的业务后缀。
            status: 账号状态（`enabled` / `disabled`）。
            hashed: 口令哈希（缺省为测试口令的真实哈希）。
            email: 邮箱（可空）。
            phone: 手机号（可空）。
            locale: 语言偏好（可空）。
            timezone: 时区偏好（可空）。

        Returns:
            Any: 已落库的 `SysUser` 行。
        """
        from tests_support.identity import create_user_row

        return await create_user_row(
            self.session,
            username=self.ns.code(suffix),
            name=f"身份用例-{suffix}",
            status=status,
            hashed=hashed,
            email=email,
            phone=phone,
            locale=locale,
            timezone=timezone,
        )

    async def create_session(
        self,
        *,
        session_id: str,
        user_id: int,
        revoked: bool = False,
        expired: bool = False,
        refresh_token_hash: str = "unused-hash",
        remember_me: bool | None = True,
        login_at: Any = None,
        expires_at: Any = None,
        device: str | None = None,
        ip: str | None = None,
    ) -> Any:
        """按命名空间造一个 `sys_session` 行并提交。

        Args:
            session_id: 会话 id（调用方按命名空间派生）。
            user_id: 用户主键。
            revoked: 是否已撤销（置 `revoked_at`）。
            expired: 是否已过期（`expires_at` 取过去时刻；显式传 `expires_at` 时以显式值为准）。
            refresh_token_hash: refresh 哈希。
            remember_me: 是否记住我。
            login_at: 登录时间（缺省一小时前）。
            expires_at: 过期时间（显式覆盖 `expired`）。
            device: 设备标识。
            ip: 登录 IP。

        Returns:
            Any: 已落库的 `SysSession` 行。
        """
        from tests_support.identity import create_session_row, expired_at, utc_now

        resolved_expiry = expires_at or (expired_at(minutes=-30) if expired else expired_at(minutes=60))
        return await create_session_row(
            self.session,
            session_id=session_id,
            user_id=user_id,
            refresh_token_hash=refresh_token_hash,
            login_at=login_at,
            expires_at=resolved_expiry,
            revoked_at=utc_now() if revoked else None,
            remember_me=remember_me,
            device=device,
            ip=ip,
        )


class IdentitySessionCase(IdentityDbCase):
    """认证与身份服务库 + 应用：先造数、再经端点验证（登录链路在这里）。"""

    service_key = "identity"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)

    async def login(
        self,
        account: str,
        *,
        password: str | None = None,
        tenant: str = "demo",
        remember_me: bool = True,
        captcha: bool = False,
    ) -> httpx.Response:
        """以本用例造的账号登录（真实平台凭据校验）。

        Args:
            account: 登录账号。
            password: 口令明文（缺省测试口令）。
            tenant: 租户编码（缺省演示租户）。
            remember_me: 是否记住我（决定 refresh cookie 是否持久）。
            captcha: 是否携带验证码凭证（占位实现恒通过）。

        Returns:
            httpx.Response: 登录响应（cookie 已由客户端保存）。
        """
        from tests_support.identity import TEST_PASSWORD

        body: Any = {
            "account": account,
            "password": password or TEST_PASSWORD,
            "tenant": tenant,
            "remember_me": remember_me,
        }
        if captcha:
            body["captcha"] = {"captcha_id": "case", "kind": "image", "code": "1234", "trace": []}
        return await self.http.post("/api/v1/auth/login", json=body)
