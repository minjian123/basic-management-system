"""非 platform 服务用例基类（服务中间层）：search / ai / report / file（第 78 批）+ tenant（第 79 批）。

为什么单独一个文件：`cases.py` 已承载 platform 的十二个中间层类（1,300+ 行），而 B4 还要为其余
八个服务各加一层；两簇分文件后各自只读自己那份，避免单文件继续膨胀（2026-12-03 第 78 批拍板）。

分层沿用《测试规范》14.4：根系 `Case` → 能力层 `ApiCase` / `DbCase` → **本文件的服务中间层** →
用例层。服务中间层只声明该服务的默认前提（`service_key` / `db_kind`）与专属造数入口：

- `SearchCase` / `AiCase` / `ReportCase` / `FileCase` / `WorkflowCase`：装配态应用 + 带认证头的 ASGI 客户端；
- `ReportDbCase` / `FileDbCase` / `WorkflowDbCase`：租户库会话（表的库归属以服务表文件为准）；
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
  federation 域的 `sys_user_identity` 在平台库，故第 82 批再加四层：
- `IdentityPlatformDbCase` / `IdentityPlatformSessionCase`（第 82 批）：平台库单库（身份映射仓储 / JIT /
  身份绑定端点只碰平台库）；
- `IdentityDualDbCase` / `IdentityDualSessionCase`（第 82 批）：**平台库为主会话 + 租户库为副会话**
  （跨库顺序口径「平台库在前、租户库在后」；访问器 `platform_session` 指平台库、`session` 指租户库）。
- `TxnCase` / `TxnDbCase` / `TxnSessionCase`（第 83 批）：跨服务事务管理器。账本三表
  （`txn_global` / `txn_global_branch` / `txn_global_recovery`）只在**共享平台库**（开批逐库实测），
  故库层 `db_kind = "platform"`、无跨库；业务端点一律服务身份鉴权，故另给 `service_http()`。

身份：测试隔离把 `[permission].provider` 置空（回落 null 占位，恒放行），故本层**不声明
`identity`**——`require_auth` 只要求有效用户令牌，由 `case_providers.headers` 统一注入。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast

import httpx

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.testing import ApiCase, DbCase, UnitCase
from bms_core.transaction.base import BRANCH_ACTIVE, TXN_ACTIVE
from tests_support.component_app import LocalComponentAppMixin
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.shared_access import shared_engine, shared_platform_url, shared_session, shared_tenant_url
from tests_support.txn import create_branch_row, create_recovery_row, create_txn_row, unique_branch_id

__all__ = [
    "AiCase",
    "FileCase",
    "FileDbCase",
    "FileSessionCase",
    "IdentityCase",
    "IdentityDbCase",
    "IdentityDualDbCase",
    "IdentityDualSessionCase",
    "IdentityPlatformDbCase",
    "IdentityPlatformSessionCase",
    "IdentitySessionCase",
    "NotificationCase",
    "NotificationDbCase",
    "NotificationSessionCase",
    "OpenCase",
    "OpenDbCase",
    "OpenSessionCase",
    "ReportCase",
    "ReportDbCase",
    "ReportSessionCase",
    "SearchCase",
    "ServiceDbCase",
    "ServiceUnitCase",
    "TenantCase",
    "TenantDbCase",
    "TenantSessionCase",
    "TxnCase",
    "TxnDbCase",
    "TxnSessionCase",
    "WorkflowCase",
    "WorkflowDbCase",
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

    def key(self, suffix: str) -> str:
        """按命名空间派生**业务键**（`{前缀}-{后缀}`）。

        为什么与 `slug()` 并存：`Namespace.owns()` 按 `{前缀}-` 判定归属，凡「断言只看自己的行」的
        表（身份源 / 客户端 / 外部身份映射）必须用连字符形态；`slug()` 留给下划线白名单的业务码。

        Args:
            suffix: 业务后缀（小写字母 / 数字 / 下划线 / 连字符）。

        Returns:
            str: 业务键。
        """
        return self.ns.code(suffix)

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生，避免与他人撞行）。

        Returns:
            int: 用户主键（雪花量级的十进制整数）。
        """
        return int(self.ns.prefix[2:], 16)


class ServiceUnitCase(LocalComponentAppMixin, _Naming, UnitCase):
    """非 platform 服务纯逻辑用例基类：不取库、不取应用（声明 / 规则 / 契约类用例）。

    继承局部组件应用壳：白盒解析生产插件 / 事件契约时按需经 `self.app` 装配局部应用壳。
    """


class SearchCase(LocalComponentAppMixin, _Naming, ApiCase):
    """检索服务用例基类：检索应用 + 登录态（三端点只要求登录）。"""

    service_key = "search"


class AiCase(LocalComponentAppMixin, _Naming, ApiCase):
    """AI 服务用例基类：AI 应用 + 登录态（对话端点只要求登录）。"""

    service_key = "ai"


class ReportCase(LocalComponentAppMixin, _Naming, ApiCase):
    """报表打印服务用例基类：打印应用 + 登录态。"""

    service_key = "report"


class FileCase(LocalComponentAppMixin, _Naming, ApiCase):
    """文件服务用例基类：文件应用 + 登录态（权限置空恒放行）。"""

    service_key = "file"


class WorkflowCase(LocalComponentAppMixin, _Naming, ApiCase):
    """工作流服务用例基类：工作流应用 + 登录态（无业务端点时访问分支路由与服务探针）。"""

    service_key = "workflow"


class OpenCase(LocalComponentAppMixin, _Naming, ApiCase):
    """开放接口服务用例基类：开放接口应用 + 登录态（01_01 无业务端点时访问分支路由与服务探针）。"""

    service_key = "open"


class ServiceDbCase(LocalComponentAppMixin, _Naming, DbCase):
    """非 platform 服务库用例基类：服务租户库会话（各服务自带库归属）。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """直调服务前装入局部组件环境（测试库连接串 + 共享 Redis 替身）。

        worker 进程不接服务宿主环境；服务实现经 `get_settings()` 或共享 Redis（如文件分片
        会话快照）取资源时须指向测试库拓扑与进程内 Redis。系统档 HTTP 用例继承各服务
        `*Case`（`ApiCase`/`FlowCase`），不经过本层。
        """
        await super().setup_layer()
        self._ensure_local_component_env()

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


class WorkflowDbCase(ServiceDbCase):
    """工作流服务库用例基类（8 张 `wf_*` 表在 workflow 服务租户库）。"""


class OpenDbCase(ServiceDbCase):
    """开放接口服务库用例基类（`sys_webhook` / `sys_webhook_log` 落 open 服务租户库；`sys_open_log` 归平台审计域）。"""


class OpenSessionCase(OpenDbCase):
    """开放接口服务库 + 应用：先造数（提交）、再经管理面端点验证（04_01）。"""

    service_key = "open"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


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


class TenantCase(LocalComponentAppMixin, _Naming, ApiCase):
    """租户服务用例基类：装配态租户应用 + 登录态。

    取数全在平台服务库（`sys_tenant*`），端点自己按 `get_platform_*` 开会话，故本层不声明
    `db_kind`；要直连库造数 / 断言的用例继承 `TenantDbCase`。
    """

    service_key = "tenant"


class TenantDbCase(LocalComponentAppMixin, _Naming, DbCase):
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


class NotificationCase(LocalComponentAppMixin, _Naming, ApiCase):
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


class IdentityCase(LocalComponentAppMixin, _Naming, ApiCase):
    """认证与身份服务用例基类：装配态 identity 应用 + 登录态。"""

    service_key = "identity"


class _TenantRowHelpers(_Naming):
    """租户库造数助手（`sys_identity_provider` / `sys_client`）：租户库单库层与双库层共用。

    为什么抽成 mixin 而不是各写一遍：两层的主会话都是租户库、造数口径完全一致，复制两份必然漂移；
    mixin 只依赖 `session` 访问器，由使用它的层提供（`IdentityDbCase` / `IdentityDualDbCase`）。
    """

    @property
    def session(self) -> DbSession:
        """本用例的租户库会话（由使用它的层实现）。

        Returns:
            DbSession: 租户库会话。

        Raises:
            NotImplementedError: 未在使用层实现（属装配错误）。
        """
        raise NotImplementedError("租户库会话由使用 `_TenantRowHelpers` 的层提供")

    async def create_identity_provider(
        self,
        *,
        suffix: str = "idp",
        protocol: str = "oidc",
        config: Any = None,
        status: str = "enabled",
        sort: int = 0,
        name: str | None = None,
    ) -> Any:
        """按命名空间造一个外部 IdP 配置行并提交。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。
            protocol: 协议类型（oidc / cas / wecom / dingtalk）。
            config: 行配置对象（None 取该协议的缺省合规配置）。
            status: 状态（enabled / disabled）。
            sort: 登录页排序。
            name: 显示名（None 按标识派生）。

        Returns:
            Any: 已落库的 `SysIdentityProvider` 行。
        """
        from tests_support.identity import create_identity_provider_row

        return await create_identity_provider_row(
            self.session,
            idp_key=self.key(suffix),
            protocol=protocol,
            config=config,
            status=status,
            sort=sort,
            name=name,
        )

    async def create_client(
        self,
        *,
        suffix: str = "cli",
        name: str | None = None,
        secret_hash: str | None = None,
        redirect_uris: tuple[str, ...] = ("https://app.test/callback",),
        grant_types: tuple[str, ...] = ("authorization_code",),
        scopes: tuple[str, ...] = ("openid", "profile"),
        status: str = "enabled",
    ) -> Any:
        """按命名空间造一个 OIDC 客户端行并提交。

        Args:
            suffix: 命名空间内的业务后缀。
            name: 应用名称（None 按标识派生）。
            secret_hash: 密钥哈希（None = 公共客户端）。
            redirect_uris: 回调地址白名单。
            grant_types: 授权类型。
            scopes: scope 集合。
            status: 状态（enabled / disabled）。

        Returns:
            Any: 已落库的 `SysClient` 行。
        """
        from tests_support.identity import create_client_row

        return await create_client_row(
            self.session,
            client_id=self.key(suffix),
            name=name,
            secret_hash=secret_hash,
            redirect_uris=redirect_uris,
            grant_types=grant_types,
            scopes=scopes,
            status=status,
        )


class _PlatformUserHelpers(_Naming):
    """platform 服务租户库造数入口（`sys_user` 属 platform 服务租户库）。"""

    @asynccontextmanager
    async def platform_user_session(self) -> AsyncGenerator[DbSession]:
        """开一条 platform 服务租户库会话（只写自己命名空间用户行）。

        Yields:
            DbSession: platform 服务租户库会话。
        """
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            yield session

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
        """按命名空间在 platform 服务租户库造一个 `sys_user` 行并提交。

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

        async with self.platform_user_session() as user_session:
            return await create_user_row(
                user_session,
                username=self.ns.code(suffix),
                name=f"身份用例-{suffix}",
                status=status,
                hashed=hashed,
                email=email,
                phone=phone,
                locale=locale,
                timezone=timezone,
            )

    async def update_user(self, user_id: int, **fields: object) -> None:
        """按主键更新 platform 服务租户库用户行（只改本用例自造行的指定字段）。

        Args:
            user_id: 用户主键。
            **fields: 要更新的字段（如 `locked_until` / `status`）。
        """
        from bms_core.models.platform.user import SysUser

        async with self.platform_user_session() as user_session:
            row = await user_session.get(SysUser, user_id)
            if row is None:
                raise RuntimeError(f"用户不存在：{user_id}")
            for key, value in fields.items():
                setattr(row, key, value)
            await user_session.commit()


class IdentityDbCase(LocalComponentAppMixin, _PlatformUserHelpers, _TenantRowHelpers, DbCase):
    """认证与身份服务库用例基类：服务**租户**库会话（`sys_session` 等在本服务租户库）。

    造数入口只在本层提供：`create_user()` 造 platform 归属的 `sys_user` 行（登录链路的真实凭据来源），
    `create_session()` 造本服务的 `sys_session` 行，`create_identity_provider()` / `create_client()`
    造 federation 域两张租户库表。全部按命名空间派生业务键、只读写自己造的行。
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
    identity = "system_admin"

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


class _PlatformRowHelpers(_Naming):
    """平台库造数助手（`sys_user_identity`）：平台单库层与双库层共用。

    为什么抽成 mixin：两层都必须往**平台库**写映射（租户库没有该表），造数口径完全一致；
    mixin 只依赖 `platform_session` 访问器，由使用它的层提供。
    """

    @property
    def platform_session(self) -> DbSession:
        """本用例的平台库会话（由使用它的层实现）。

        Returns:
            DbSession: 平台库会话。

        Raises:
            NotImplementedError: 未在使用层实现（属装配错误）。
        """
        raise NotImplementedError("平台库会话由使用 `_PlatformRowHelpers` 的层提供")

    async def create_user_identity(
        self,
        *,
        suffix: str = "m",
        tenant_id: int | None = None,
        user_id: int | None = None,
        external_id: str | None = None,
        idp_suffix: str | None = None,
    ) -> Any:
        """按命名空间造一个 SSO 身份映射行并提交（平台库）。

        Args:
            suffix: 命名空间内的业务后缀（映射键后缀与外部主体的缺省来源）。
            tenant_id: 租户主键（缺省演示租户 1001）。
            user_id: 本地用户主键（缺省按命名空间派生）。
            external_id: 外部主体（缺省按命名空间派生）。
            idp_suffix: 映射键里的 IdP 标识后缀（缺省同 `suffix`；对端 IdP 行名不同时显式给）。

        Returns:
            Any: 已落库的 `SysUserIdentity` 行。
        """
        from tests_support.auth import TEST_TENANT_ID
        from tests_support.identity import create_user_identity_row

        resolved_tenant = tenant_id if tenant_id is not None else int(TEST_TENANT_ID)
        resolved_user = user_id if user_id is not None else self.user_id()
        return await create_user_identity_row(
            self.platform_session,
            idp_key=f"{resolved_tenant}:{self.ns.code(idp_suffix or suffix)}",
            external_id=external_id if external_id is not None else self.ns.code(suffix),
            tenant_id=resolved_tenant,
            user_id=resolved_user,
        )


class IdentityPlatformDbCase(LocalComponentAppMixin, _PlatformRowHelpers, DbCase):
    """认证与身份服务**平台库**用例基类（`sys_user_identity` 只在平台库）。

    为什么单列一层：`sys_user_identity` 属「租户定位前即按外部身份命中映射」的表，只在平台库建；
    SSO 映射仓储 / JIT 建号 / 身份绑定端点都只碰它，套租户库会「连通却取不到表」。
    """

    db_kind = "platform"

    @property
    def session(self) -> DbSession:
        """本用例的平台库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 平台库会话。
        """
        return cast("DbSession", self.db)

    @property
    def platform_session(self) -> DbSession:
        """平台库会话（与 `session` 同源，供 mixin 使用）。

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


class IdentityPlatformSessionCase(IdentityPlatformDbCase):
    """认证与身份服务平台库 + 应用：先造映射、再经端点验证。"""

    service_key = "identity"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class IdentityDualDbCase(LocalComponentAppMixin, _PlatformUserHelpers, _TenantRowHelpers, _PlatformRowHelpers, DbCase):
    """认证与身份服务**双库**用例基类：平台库为主会话 + 租户库为副会话。

    为什么主会话是平台库：跨库顺序口径要求「平台库在前、租户库在后」（避免交叉等待），而基类的
    `_apply_db` 在 `setup_layer` 之前执行，故 `self.db` 取平台库、`setup_layer` 里再开租户库。

    访问器分工：`platform_session` / `self.db` 指平台库（身份映射），`session` / `uow` 指租户库
    （IdP 配置 / 客户端）——SSO 编排两侧都要读写，语义按表归属取，不按「主 / 副」取。
    """

    db_kind = "platform"

    tenant_db: Any = None

    async def setup_layer(self) -> None:
        """在平台库会话之外再开一条共享租户库会话（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.tenant_db = await self._stack.enter_async_context(shared_session(shared_tenant_url(), read_only=False))
        self.layers.add("db=tenant(shared)")

    @property
    def platform_session(self) -> DbSession:
        """本用例的平台库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 平台库会话。
        """
        return cast("DbSession", self.db)

    @property
    def session(self) -> DbSession:
        """本用例的租户库会话（`setup_layer` 已打开）。

        Returns:
            DbSession: 租户库会话。

        Raises:
            RuntimeError: 未经基类装配（`tenant_db` 未打开）。
        """
        if self.tenant_db is None:
            raise RuntimeError("租户库会话未打开：应由 IdentityDualDbCase.setup_layer 装配")
        return cast("DbSession", self.tenant_db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于租户库会话的工作单元（服务构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)


class IdentityDualSessionCase(IdentityDualDbCase):
    """认证与身份服务双库 + 应用：SSO 端点先造两侧数据、再走完整编排。"""

    service_key = "identity"
    identity = "system_admin"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class TxnCase(LocalComponentAppMixin, _Naming, ApiCase):
    """跨服务事务管理器用例基类：对外部真实 txn 服务 + 登录态客户端。

    txn 的业务端点一律 `require_service()`（只认服务身份），登录态客户端只用于「用户票据被拒」
    与探针 / 根路由断言；真正调用业务面的用例经 `service_http()` 用服务令牌客户端。
    """

    service_key = "txn"

    @asynccontextmanager
    async def service_http(self, service: str = "identity") -> AsyncGenerator[httpx.AsyncClient]:
        """以服务身份经真实 HTTP 访问全局 txn 服务。

        Args:
            service: 令牌声明的服务标识（`caller_service` 取自它）。

        Yields:
            httpx.AsyncClient: 带服务令牌头的真实 HTTP 客户端。
        """
        from tests_support.service_token import service_http

        async with service_http(self.service_key or "txn", service) as client:
            yield client


class TxnDbCase(LocalComponentAppMixin, _Naming, DbCase):
    """跨服务事务管理器库用例基类：生产同构拓扑下的 txn 服务平台库会话。"""

    db_kind = "platform"

    @property
    def session(self) -> DbSession:
        """本用例的平台库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 平台库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（协调器 / 恢复器 / 清理器构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)

    def caller_service(self, suffix: str = "caller") -> str:
        """本用例的发起方服务键（全局扇描类按它限定范围）。

        Args:
            suffix: 命名空间内的业务后缀。

        Returns:
            str: 发起方服务键（`{前缀}-{后缀}`）。
        """
        return self.key(suffix)

    def scope(self) -> ConcurrentStableList[str]:
        """本用例的发起方范围（恢复器 / 清理器按它限定，避免触达他人事务）。

        Returns:
            ConcurrentStableList[str]: 只含本用例发起方服务键的清单。
        """
        return ConcurrentStableList([self.caller_service()])

    def txn_id(self, suffix: str = "gt") -> str:
        """本用例的全局事务标识（同时作为 XA `gtrid`）。

        Args:
            suffix: 命名空间内的业务后缀（同一用例内不得重复）。

        Returns:
            str: 全局事务标识。
        """
        return self.key(suffix)

    @staticmethod
    def branch_id() -> str:
        """派生一个短分支标识（≤16 字符，满足 XA `bqual` 上限）。

        Returns:
            str: 分支标识。
        """
        return unique_branch_id()

    async def create_txn(
        self,
        *,
        suffix: str = "gt",
        caller_service: str | None = None,
        state: str = TXN_ACTIVE,
        deadline_at: datetime | None = None,
        decided_at: datetime | None = None,
        age_days: int | None = None,
        commit: bool = True,
    ) -> Any:
        """按命名空间造一条全局事务主记录并提交。

        Args:
            suffix: 命名空间内的业务后缀。
            caller_service: 发起方服务键（缺省本用例的 `caller_service()`）。
            state: 状态机取值（`TXN_*`）。
            deadline_at: 提交决定截止时刻（缺省 300 秒后）。
            decided_at: 提交决定点时刻（缺省不设）。
            age_days: 给定时把 `updated_at` 改为该天数之前（清理类用例用）。
            commit: 是否立即提交。

        Returns:
            Any: 已落库的 `GlobalTxn` 行。
        """
        return await create_txn_row(
            self.session,
            global_txn_id=self.txn_id(suffix),
            caller_service=caller_service if caller_service is not None else self.caller_service(),
            state=state,
            deadline_at=deadline_at,
            decided_at=decided_at,
            age_days=age_days,
            commit=commit,
        )

    async def create_branch(
        self,
        *,
        global_txn_id: str,
        branch_id: str | None = None,
        service: str = "identity",
        db_key: str = "platform",
        xid: str | None = None,
        state: str = BRANCH_ACTIVE,
        retry_count: int = 0,
        last_error: str | None = None,
        commit: bool = True,
    ) -> Any:
        """按命名空间造一条分支记录并提交。

        Args:
            global_txn_id: 所属全局事务标识。
            branch_id: 分支标识（缺省派生短标识）。
            service: 参与方服务键。
            db_key: 不透明库键。
            xid: XA 事务标识（缺省按 `gtrid|bqual` 派生）。
            state: 分支状态（`BRANCH_*`）。
            retry_count: 驱动重试次数。
            last_error: 最近一次驱动失败原因。
            commit: 是否立即提交。

        Returns:
            Any: 已落库的 `GlobalTxnBranch` 行。
        """
        return await create_branch_row(
            self.session,
            global_txn_id=global_txn_id,
            branch_id=branch_id or self.branch_id(),
            service=service,
            db_key=db_key,
            xid=xid,
            state=state,
            retry_count=retry_count,
            last_error=last_error,
            commit=commit,
        )

    async def create_recovery(
        self,
        *,
        global_txn_id: str,
        caller_service: str | None = None,
        branch_id: str | None = None,
        detected_at: datetime | None = None,
        action: str = "drive_rollback",
        actor: str = "recoverer",
        conclusion: str | None = None,
        age_days: int | None = None,
        commit: bool = True,
    ) -> Any:
        """按命名空间造一条恢复台账并提交。

        Args:
            global_txn_id: 被处置的全局事务标识。
            caller_service: 发起方服务键（缺省本用例的 `caller_service()`）。
            branch_id: 被处置分支（空 = 整事务级）。
            detected_at: 发现时刻（缺省当前）。
            action: 处置动作（`drive_commit` / `drive_rollback`）。
            actor: 处置方（`recoverer` / `operator`）。
            conclusion: 处置结论。
            age_days: 给定时把 `detected_at` 改为该天数之前（清理类用例用）。
            commit: 是否立即提交。

        Returns:
            Any: 已落库的 `GlobalTxnRecovery` 行。
        """
        return await create_recovery_row(
            self.session,
            global_txn_id=global_txn_id,
            caller_service=caller_service if caller_service is not None else self.caller_service(),
            branch_id=branch_id,
            detected_at=detected_at,
            action=action,
            actor=actor,
            conclusion=conclusion,
            age_days=age_days,
            commit=commit,
        )

    def coordinator(
        self,
        driver: Any,
        *,
        deadline_seconds: float = 300.0,
        metrics: Any = None,
    ) -> Any:
        """按本用例会话构造协调器（服务层用例唯一入口，避免各文件重复拼装）。

        Args:
            driver: 分支驱动（记录型替身或真实 HTTP 驱动）。
            deadline_seconds: 全局提交截止（秒）。
            metrics: 指标出口（None 不上报）。

        Returns:
            Any: `TransactionCoordinator` 实例。
        """
        from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
        from bms_txn.domains.txn.services.coordinator import TransactionCoordinator

        return TransactionCoordinator(
            GlobalTxnRepository(self.session),
            GlobalTxnBranchRepository(self.session),
            self.uow,
            driver,
            deadline_seconds=deadline_seconds,
            metrics=metrics,
        )

    def recovery(self, coordinator: Any, *, batch_limit: int = 200, metrics: Any = None) -> Any:
        """按本用例会话构造恢复器（单轮对账）。

        Args:
            coordinator: 协调器（决定点驱动唯一入口）。
            batch_limit: 单轮扫描上限。
            metrics: 指标出口（None 不上报）。

        Returns:
            Any: `TransactionRecovery` 实例。
        """
        from bms_txn.domains.txn.repositories.ledger import (
            GlobalTxnBranchRepository,
            GlobalTxnRecoveryRepository,
            GlobalTxnRepository,
        )
        from bms_txn.domains.txn.services.recovery import TransactionRecovery

        return TransactionRecovery(
            coordinator,
            GlobalTxnRepository(self.session),
            GlobalTxnBranchRepository(self.session),
            GlobalTxnRecoveryRepository(self.session),
            self.uow,
            batch_limit=batch_limit,
            metrics=metrics,
        )

    def cleanup(
        self,
        *,
        retention_days: int = 30,
        batch_limit: int = 200,
        recovery_batch_limit: int = 500,
        metrics: Any = None,
    ) -> Any:
        """按本用例会话构造账本清理器。

        Args:
            retention_days: 保留期（天）。
            batch_limit: 单轮主记录上限。
            recovery_batch_limit: 单轮台账上限。
            metrics: 指标出口（None 不上报）。

        Returns:
            Any: `LedgerCleanup` 实例。
        """
        from bms_txn.domains.txn.repositories.ledger import (
            GlobalTxnBranchRepository,
            GlobalTxnRecoveryRepository,
            GlobalTxnRepository,
        )
        from bms_txn.domains.txn.services.ledger_cleanup import LedgerCleanup

        return LedgerCleanup(
            GlobalTxnRepository(self.session),
            GlobalTxnBranchRepository(self.session),
            GlobalTxnRecoveryRepository(self.session),
            self.uow,
            retention_days=retention_days,
            batch_limit=batch_limit,
            recovery_batch_limit=recovery_batch_limit,
            metrics=metrics,
        )

    def heuristic(self, probe: Any) -> Any:
        """按本用例会话构造启发式终结器（服务层用例唯一入口）。

        Args:
            probe: 参与端点探测端口（记录型替身）。

        Returns:
            Any: `HeuristicRollbackResolver` 实例。
        """
        from bms_txn.domains.txn.repositories.ledger import (
            GlobalTxnBranchRepository,
            GlobalTxnRecoveryRepository,
            GlobalTxnRepository,
        )
        from bms_txn.domains.txn.services.heuristic import HeuristicRollbackResolver

        return HeuristicRollbackResolver(
            GlobalTxnRepository(self.session),
            GlobalTxnBranchRepository(self.session),
            GlobalTxnRecoveryRepository(self.session),
            self.uow,
            probe,
        )


class TxnSessionCase(TxnDbCase):
    """跨服务事务管理器库 + 外部真实服务：先造账本行、再经端点 / 协调器验证。"""

    service_key = "txn"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的真实 HTTP 客户端（与 `ApiCase.http` 同口径）。"""
        return _http_of(self)

    @asynccontextmanager
    async def service_http(self, service: str = "identity") -> AsyncGenerator[httpx.AsyncClient]:
        """以服务身份经真实 HTTP 访问全局 txn 服务。

        Args:
            service: 令牌声明的服务标识（`caller_service` 取自它）。

        Yields:
            httpx.AsyncClient: 带服务令牌头的真实 HTTP 客户端。
        """
        from tests_support.service_token import service_http

        async with service_http(self.service_key or "txn", service) as client:
            yield client
