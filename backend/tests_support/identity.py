"""认证与身份服务测试支撑（第 81 批）：造数 + 记录型业务端口替身。

为什么单独一个模块：identity 的 auth 域既要在共享租户库**真造** `sys_user`（platform 归属、
登录链路必须真校验）与 `sys_session`（本服务归属），又要在服务层精准驱动那些装配态不可达的
分支（占位限流恒放行、占位流程状态恒未命中、占位会话存储恒定未命中黑名单）。造数函数与替身
放一处，第 82 批 federation 直接复用。

口径：
- 造数只写**本用例命名空间**派生的行，收尾不清理（叠加语义，见《测试规范》§4）；
- 替身全部落**业务端口**（`BaseSessionStore` / `BaseRateLimiter` / `BaseCaptcha` /
  `BaseIdpStateStore` / `BaseNotifier` / `BaseRealtimePublisher` / `BaseServiceClient` /
  `BaseUserTokenIssuer` / `BaseSessionSecurity`），不替换引擎 / 会话（G7 零基线）；
- 口令哈希用真实 PBKDF2（默认迭代档），进程内缓存一份，避免每条用例重复算。
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator, Callable, Generator, Iterable, Mapping
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, cast

import httpx

from bms_core.captcha.base import (
    BaseCaptcha,
    CaptchaChallenge,
    CaptchaCredential,
    CaptchaKind,
    CaptchaScenePolicy,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CaptchaVerifyError, RateLimitError
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.idp.state.base import (
    DEFAULT_IDP_STATE_TTL,
    IDP_STATE_DEFAULT_NAMESPACE,
    BaseIdpStateStore,
)
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT
from bms_core.lock.null import NullDistributedLock
from bms_core.models.identity.client import SysClient
from bms_core.models.identity.identity_provider import SysIdentityProvider
from bms_core.models.identity.session import SysSession
from bms_core.models.identity.user_identity import SysUserIdentity
from bms_core.models.platform.user import SysUser
from bms_core.notify.base import BaseNotifier, NotificationMessage, SendResult
from bms_core.oauth.user_token import BaseUserTokenIssuer, UserTokenPair, UserTokenSpec
from bms_core.oauth.verify import VerifiedToken
from bms_core.outbox.null import NullOutboxStore
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_core.security.base import BaseSessionSecurity
from bms_core.security.pbkdf2 import PBKDF2_ITERATIONS, Pbkdf2PasswordHasher
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.session.base import DEFAULT_SESSION_TTL, BaseSessionStore
from bms_core.ws.base import BaseRealtimePublisher, RealtimeEvent

__all__ = [
    "IDP_SECRET_PLAINTEXT",
    "TEST_PASSWORD",
    "BlockingLock",
    "MemoryIdpStateStore",
    "RecordingNotifier",
    "RecordingOutbox",
    "RecordingPublisher",
    "RecordingSessionStore",
    "ScriptedCaptcha",
    "ScriptedRateLimiter",
    "ScriptedServiceClient",
    "ScriptedSessionSecurity",
    "ScriptedUserTokenIssuer",
    "app_scope",
    "build_request",
    "create_client_row",
    "create_identity_provider_row",
    "create_session_row",
    "create_user_identity_row",
    "create_user_row",
    "default_idp_config",
    "expired_at",
    "install_mock_transport",
    "mock_idp_transport",
    "oidc_idp_transport",
    "password_hash",
    "rolled_back_session",
    "signed_id_token",
    "utc_now",
]

TEST_PASSWORD = "Passw0rd!Bms831"
"""测试统一口令（固定测试值，不入真实凭据）。"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与产品侧落库口径一致）。

    Returns:
        datetime: UTC naive 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def expired_at(*, minutes: int = 30) -> datetime:
    """相对当前时刻的偏移时间（负数为过去）。

    Args:
        minutes: 偏移分钟数（正数=未来，负数=过去）。

    Returns:
        datetime: 偏移后的 UTC naive 时间。
    """
    return utc_now() + timedelta(minutes=minutes)


@lru_cache(maxsize=1)
def password_hash() -> str:
    """测试口令的 PBKDF2 自描述哈希（进程内只算一次）。

    Returns:
        str: `pbkdf2_sha256$<iterations>$<salt>$<hash>`。
    """
    return Pbkdf2PasswordHasher(iterations=PBKDF2_ITERATIONS).hash(TEST_PASSWORD)


async def create_user_row(
    session: DbSession,
    *,
    username: str,
    name: str | None = None,
    status: str = "enabled",
    hashed: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    locale: str | None = None,
    timezone: str | None = None,
    commit: bool = True,
) -> SysUser:
    """造一个 `sys_user` 行（platform 归属表，落在共享租户库）。

    Args:
        session: 租户库会话。
        username: 登录账号（调用方按命名空间派生，保证唯一）。
        name: 显示名（缺省取账号）。
        status: 账号状态（`enabled` / `disabled`）。
        hashed: 口令哈希（缺省取测试口令的真实哈希）。
        email: 邮箱（可空）。
        phone: 手机号（可空）。
        locale: 语言偏好（可空）。
        timezone: 时区偏好（可空）。
        commit: 是否立即提交（端点 / 服务侧新事务要读到就必须提交）。

    Returns:
        SysUser: 已落库的用户行。
    """
    user = SysUser(
        username=username,
        password_hash=hashed or password_hash(),
        name=name or username,
        status=status,
        email=email,
        phone=phone,
        locale=locale,
        timezone=timezone,
    )
    session.add(user)
    if commit:
        await session.commit()
    return user


async def create_session_row(
    session: DbSession,
    *,
    session_id: str,
    user_id: int,
    refresh_token_hash: str = "unused-hash",
    login_at: datetime | None = None,
    expires_at: datetime | None = None,
    revoked_at: datetime | None = None,
    remember_me: bool | None = True,
    device: str | None = None,
    ip: str | None = None,
    commit: bool = True,
) -> SysSession:
    """造一个 `sys_session` 行（本服务归属表，落在共享租户库）。

    Args:
        session: 租户库会话。
        session_id: 会话 id（= JWT `jti`；调用方按命名空间派生）。
        user_id: 用户主键。
        refresh_token_hash: refresh 哈希（默认占位值，轮换用例自行覆盖）。
        login_at: 登录时间（缺省为一小时前）。
        expires_at: 过期时间（缺省为一天后）。
        revoked_at: 撤销时间（缺省未撤销）。
        remember_me: 是否记住我。
        device: 设备标识（可空）。
        ip: 登录 IP（可空）。
        commit: 是否立即提交。

    Returns:
        SysSession: 已落库的会话行。
    """
    record = SysSession(
        session_id=session_id,
        user_id=user_id,
        refresh_token_hash=refresh_token_hash,
        login_at=login_at or (utc_now() - timedelta(hours=1)),
        expires_at=expires_at or (utc_now() + timedelta(days=1)),
        revoked_at=revoked_at,
        remember_me=remember_me,
        device=device,
        ip=ip,
    )
    session.add(record)
    if commit:
        await session.commit()
    return record


class RecordingSessionStore(BaseSessionStore):
    """记录型会话存储替身：记录写入 / 删除 / 黑名单，可配置读取与故障注入。"""

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self, *, present: bool = True, fail_on: str = "") -> None:
        """初始化。

        Args:
            present: `load` 是否返回占位会话（False = 会话已失效）。
            fail_on: 需要抛错的方法名（`save` / `load` / `delete` / `blacklist`），空串不注入。
        """
        self.present = present
        self.fail_on = fail_on
        self.saved: ConcurrentStableList[str] = ConcurrentStableList()
        self.deleted: ConcurrentStableList[str] = ConcurrentStableList()
        self.blacklisted: ConcurrentStableList[str] = ConcurrentStableList()
        self.saved_payloads: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    def _guard(self, name: str) -> None:
        """按配置抛错（模拟 Redis 不可用）。

        Args:
            name: 方法名。

        Raises:
            RuntimeError: 该方法被配置为故障。
        """
        if self.fail_on == name:
            raise RuntimeError(f"记录型会话存储故障注入：{name}")

    async def save(
        self,
        session_id: str,
        payload: ConcurrentStableDict[str, object],
        *,
        tenant: str | None = None,
        ttl: int = DEFAULT_SESSION_TTL,
    ) -> None:
        """记录写入（不落真实存储）。

        Args:
            session_id: 会话 id。
            payload: 会话数据。
            tenant: 租户（未使用）。
            ttl: 有效期（未使用）。
        """
        del tenant, ttl
        self._guard("save")
        self.saved.add(session_id)
        self.saved_payloads.add(payload)

    async def load(self, session_id: str, *, tenant: str | None = None) -> ConcurrentStableDict[str, object] | None:
        """按配置返回占位会话或未命中。

        Args:
            session_id: 会话 id。
            tenant: 租户（未使用）。

        Returns:
            ConcurrentStableDict[str, object] | None: 占位会话 / None。
        """
        del tenant
        self._guard("load")
        return ConcurrentStableDict({"session_id": session_id}) if self.present else None

    async def delete(self, session_id: str, *, tenant: str | None = None) -> None:
        """记录删除。

        Args:
            session_id: 会话 id。
            tenant: 租户（未使用）。
        """
        del tenant
        self._guard("delete")
        self.deleted.add(session_id)

    async def blacklist(self, key: str, *, ttl: int) -> None:
        """记录黑名单写入。

        Args:
            key: 黑名单键。
            ttl: 有效期（未使用）。
        """
        del ttl
        self._guard("blacklist")
        self.blacklisted.add(key)

    async def is_blacklisted(self, key: str) -> bool:
        """判定是否已拉黑（按记录表）。

        Args:
            key: 黑名单键。

        Returns:
            bool: 已记录为 True。
        """
        return key in self.blacklisted


class ScriptedRateLimiter(BaseRateLimiter):
    """脚本化限流替身：按调用方给的判定表返回，记录调用键。"""

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(self, *, decisions: Callable[[str, RateLimitRule], RateLimitDecision] | None = None) -> None:
        """初始化。

        Args:
            decisions: 自定义判定（缺省恒放行，`remaining` 等于规则上限）。
        """
        self._decisions = decisions
        self.checked: ConcurrentStableList[str] = ConcurrentStableList()
        self.required: ConcurrentStableList[str] = ConcurrentStableList()
        self.reset_keys: ConcurrentStableList[str] = ConcurrentStableList()
        self.peeked: ConcurrentStableList[str] = ConcurrentStableList()
        self.peek_value = 0
        """`peek` 的返回值（连续失败次数）。"""

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """按脚本返回判定。

        Args:
            key: 限流键。
            rule: 规则。

        Returns:
            RateLimitDecision: 判定结果。
        """
        self.checked.add(key)
        if self._decisions is not None:
            return self._decisions(key, rule)
        return RateLimitDecision(allowed=True, limit=rule.limit, remaining=rule.limit, reset_after=0)

    async def require(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """记录并复用 `check` 判定，不放行即抛 `RateLimitError`。

        Args:
            key: 限流键。
            rule: 规则。

        Returns:
            RateLimitDecision: 放行判定。

        Raises:
            RateLimitError: 判定不放行。
        """
        decision = await self.check(key, rule)
        self.required.add(key)
        if not decision.allowed:
            raise RateLimitError("限流命中")
        return decision

    async def reset(self, key: str) -> None:
        """记录重置。

        Args:
            key: 限流键。
        """
        self.reset_keys.add(key)

    async def peek(self, key: str) -> int:
        """返回配置的计数。

        Args:
            key: 限流键。

        Returns:
            int: 计数。
        """
        self.peeked.add(key)
        return self.peek_value


class ScriptedCaptcha(BaseCaptcha):
    """脚本化验证码替身：策略可配、凭证校验可配（默认恒通过）。"""

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(self, *, required: bool = False, fail_threshold: int = 3, reject: bool = False) -> None:
        """初始化。

        Args:
            required: 场景是否强制验证码。
            fail_threshold: 连续失败强制阈值。
            reject: 携带凭证时是否判定失败（抛 `CaptchaVerifyError`）。
        """
        self._required = required
        self._fail_threshold = fail_threshold
        self._reject = reject
        self.verified: ConcurrentStableList[CaptchaCredential] = ConcurrentStableList()
        self.generated: ConcurrentStableList[str] = ConcurrentStableList()
        self.sent: ConcurrentStableList[str] = ConcurrentStableList()

    async def generate(self, scene: str = "login", *, kind: CaptchaKind = CaptchaKind.IMAGE) -> CaptchaChallenge:
        """生成占位挑战。

        Args:
            scene: 场景。
            kind: 形态。

        Returns:
            CaptchaChallenge: 占位挑战。
        """
        self.generated.add(scene)
        return CaptchaChallenge(captcha_id=f"{scene}-id", image=b"", scene=scene, kind=kind)

    async def send_sms(self, phone: str, scene: str = "login") -> CaptchaChallenge:
        """生成占位短信挑战。

        Args:
            phone: 手机号。
            scene: 场景。

        Returns:
            CaptchaChallenge: 占位挑战。
        """
        self.sent.add(phone)
        return CaptchaChallenge(captcha_id=f"{scene}-sms", image=b"", scene=scene, kind=CaptchaKind.SMS)

    async def verify_credential(self, credential: CaptchaCredential) -> bool:
        """记录凭证并返回是否通过。

        Args:
            credential: 凭证。

        Returns:
            bool: 通过为 True。
        """
        self.verified.add(credential)
        return not self._reject

    async def require_credential(self, credential: CaptchaCredential) -> None:
        """记录凭证；配置为拒绝时抛错。

        Args:
            credential: 凭证。

        Raises:
            CaptchaVerifyError: 配置为拒绝。
        """
        if not await self.verify_credential(credential):
            raise CaptchaVerifyError("验证码错误")

    async def policy(self, scene: str) -> CaptchaScenePolicy:
        """返回可配策略。

        Args:
            scene: 场景。

        Returns:
            CaptchaScenePolicy: 策略（场景回显）。
        """
        return CaptchaScenePolicy(scene=scene, required=self._required, fail_threshold=self._fail_threshold)

    async def verify(self, captcha_id: str, code: str) -> bool:
        """校验占位凭证。

        Args:
            captcha_id: 挑战编号（未使用）。
            code: 校验码（未使用）。

        Returns:
            bool: 恒定通过。
        """
        del captcha_id, code
        return True


class MemoryIdpStateStore(BaseIdpStateStore):
    """内存流程状态存储替身：一次性消费、可注入写入故障。"""

    plugin_name = "test-memory"
    """替身标识。"""

    def __init__(self, *, fail_save: bool = False) -> None:
        """初始化。

        Args:
            fail_save: 写入是否抛错（模拟存储不可用）。
        """
        self._fail_save = fail_save
        self._items: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
        self.saved: ConcurrentStableList[str] = ConcurrentStableList()
        self.deleted: ConcurrentStableList[str] = ConcurrentStableList()

    def _key(self, state: str, tenant: str | None, namespace: str) -> str:
        """组合存储键。

        Args:
            state: 流程状态。
            tenant: 租户。
            namespace: 命名空间。

        Returns:
            str: 存储键。
        """
        return f"{namespace}:{tenant or ''}:{state}"

    async def save(
        self,
        state: str,
        payload: ConcurrentStableDict[str, object],
        *,
        tenant: str | None = None,
        ttl: int = DEFAULT_IDP_STATE_TTL,
        namespace: str = IDP_STATE_DEFAULT_NAMESPACE,
    ) -> None:
        """写入流程状态。

        Args:
            state: 流程状态。
            payload: 载荷。
            tenant: 租户。
            ttl: 有效期（未使用）。
            namespace: 命名空间。

        Raises:
            RuntimeError: 配置为写入故障。
        """
        del ttl
        if self._fail_save:
            raise RuntimeError("流程状态存储不可用")
        self._items.set(self._key(state, tenant, namespace), payload)
        self.saved.add(state)

    async def consume(
        self,
        state: str,
        *,
        tenant: str | None = None,
        namespace: str = IDP_STATE_DEFAULT_NAMESPACE,
    ) -> ConcurrentStableDict[str, object] | None:
        """一次性消费流程状态。

        Args:
            state: 流程状态。
            tenant: 租户。
            namespace: 命名空间。

        Returns:
            ConcurrentStableDict[str, object] | None: 载荷 / 未命中。
        """
        return self._items.pop(self._key(state, tenant, namespace), None)

    async def delete(
        self,
        state: str,
        *,
        tenant: str | None = None,
        namespace: str = IDP_STATE_DEFAULT_NAMESPACE,
    ) -> None:
        """删除流程状态。

        Args:
            state: 流程状态。
            tenant: 租户。
            namespace: 命名空间。
        """
        self._items.pop(self._key(state, tenant, namespace), None)
        self.deleted.add(state)


class RecordingNotifier(BaseNotifier):
    """记录型通知替身：记录消息，可配置未送达或抛错。"""

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self, *, delivered: bool = True, raise_error: bool = False) -> None:
        """初始化。

        Args:
            delivered: 是否返回已送达。
            raise_error: 是否抛错（模拟渠道不可用）。
        """
        self._delivered = delivered
        self._raise = raise_error
        self.messages: ConcurrentStableList[NotificationMessage] = ConcurrentStableList()

    async def send(self, message: NotificationMessage) -> SendResult:
        """记录消息并返回配置结果。

        Args:
            message: 通知消息。

        Returns:
            SendResult: 发送结果。

        Raises:
            RuntimeError: 配置为渠道不可用。
        """
        self.messages.add(message)
        if self._raise:
            raise RuntimeError("通知渠道不可用")
        return SendResult(delivered=self._delivered, message_id="msg-1")


class RecordingPublisher(BaseRealtimePublisher):
    """记录型实时推送替身：记录事件。"""

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self) -> None:
        """初始化。"""
        self.events: ConcurrentStableList[RealtimeEvent] = ConcurrentStableList()

    async def emit(self, event: RealtimeEvent) -> None:
        """记录推送事件。

        Args:
            event: 事件。
        """
        self.events.add(event)

    async def join(self, session_id: str, room: str) -> None:
        """空操作（未使用）。

        Args:
            session_id: 会话 id。
            room: 房间。
        """
        del session_id, room

    async def leave(self, session_id: str, room: str) -> None:
        """空操作（未使用）。

        Args:
            session_id: 会话 id。
            room: 房间。
        """
        del session_id, room


@asynccontextmanager
async def rolled_back_session() -> AsyncGenerator[Any]:
    """共享租户库上的**显式事务**会话：用例内的写入与「全局扫描」操作收尾整体回滚。

    为什么需要：`revoke_tenant_sessions` 这类按租户全量撤销是**全局操作**，直接提交会踢掉并行用例
    正在用的会话。本上下文把操作放在一个永不提交的事务里（内层 `uow.begin()` 走 SAVEPOINT），
    退出统一回滚——库结构、别人数据一概不动，也满足「不自建库 / 不删他人数据」的口径。

    Yields:
        Any: `AsyncSession`（绑定显式事务连接，`join_transaction_mode=create_savepoint`）。
    """
    from sqlalchemy.ext.asyncio import AsyncSession

    from tests_support.shared_access import shared_engine, shared_tenant_url

    engine = shared_engine(shared_tenant_url())
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            session = AsyncSession(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False)
            try:
                yield session
            finally:
                await session.close()
                await transaction.rollback()
    finally:
        await engine.dispose()


def build_request(
    app: object,
    *,
    path: str = "/api/v1/auth/login",
    method: str = "POST",
    cookies: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> Any:
    """构造最小 `Request`（只带端点用得到的 app 与头，不 mock 任何引擎 / 会话）。

    Args:
        app: 装配态应用（端点经 `request.app.state` 取注册表 / 会话工厂 / 配置）。
        path: 请求路径。
        method: HTTP 方法。
        cookies: 需要随请求发送的 cookie。
        headers: 额外请求头。
        body: 请求体字节（给出时按 `x-www-form-urlencoded` 提供可读取的 receive 通道，
            供 `await request.form()` 消费）。

    Returns:
        Any: `starlette.requests.Request` 实例（按 `Any` 交接，避免测试侧类型体操）。
    """
    from starlette.requests import Request

    raw: list[tuple[bytes, bytes]] = [(b"host", b"test")]
    if cookies:
        joined = "; ".join(f"{key}={value}" for key, value in cookies.items())
        raw.append((b"cookie", joined.encode()))
    if headers:
        for key, value in headers.items():
            raw.append((key.lower().encode(), value.encode()))
    if body is not None:
        raw.append((b"content-type", b"application/x-www-form-urlencoded"))
        raw.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw,
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
        "app": app,
        "state": {},
    }
    if body is None:
        return Request(scope)

    sent: list[bool] = []

    async def receive() -> dict[str, object]:
        """按 ASGI 协议一次性交付请求体（重复调用回空片）。"""
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent.append(True)
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


@contextmanager
def app_scope(app: object) -> Generator[None]:
    """在「当前应用」上下文内执行（直调端点时必须）。

    为什么需要：多服务同进程装配时插件注册表是进程级的，请求期按 `current_app` 取**本应用**装配的
    实例；直调端点绕过了请求中间件，不设该上下文就会落到最后装配那家应用的实例上——典型症状是
    出站服务 JWT 的 `sub` 变成别家服务名，下游内部端点一律 401。

    Args:
        app: 装配态应用。

    Yields:
        None: 上下文生效期。
    """
    from bms_core.core.context import reset_current_app, set_current_app

    token = set_current_app(app)
    try:
        yield
    finally:
        reset_current_app(token)


def _plain(value: object) -> object:
    """把插入序集合类递归降级成内置容器（构造 JSON 用）。

    Args:
        value: 任意值（含 `ConcurrentStable*` 集合）。

    Returns:
        object: 可 JSON 序列化的等价物。
    """
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        return {str(key): _plain(item) for key, item in mapping.items()}
    if isinstance(value, (list, tuple, set, ConcurrentStableList)):
        sequence = cast("Iterable[object]", value)
        return [_plain(item) for item in sequence]
    return value


class ScriptedServiceClient(BaseServiceClient):
    """脚本化服务客户端替身：按请求路径返回预置响应。"""

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(self) -> None:
        """初始化（缺省对所有路径返回空成功响应）。"""
        self.responses: ConcurrentStableDict[str, ServiceResponse] = ConcurrentStableDict()
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()
        self.raise_error = False
        """是否抛错（模拟下游不可达）。"""

    def respond(self, path: str, *, status_code: int = 200, body: object = None) -> None:
        """预置某路径的响应（载荷按 JSON 编码，插入序集合类自动降级为内置容器）。

        Args:
            path: 请求路径。
            status_code: HTTP 状态码。
            body: 响应体（`None` 表示 `{"code": 0, "data": {}}`）。
        """
        import json

        payload: object = body if body is not None else {"code": 0, "data": {}}
        self.responses.set(
            path,
            ServiceResponse(status_code=status_code, content=json.dumps(_plain(payload), ensure_ascii=False).encode()),
        )

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """返回预置响应（未预置的路径回空成功体）。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 响应。

        Raises:
            RuntimeError: 配置为下游不可达。
        """
        self.requests.add(request)
        if self.raise_error:
            raise RuntimeError("下游不可达")
        return self.responses.get(request.path, ServiceResponse(status_code=200, content=b'{"code": 0, "data": {}}'))


class ScriptedUserTokenIssuer(BaseUserTokenIssuer):
    """脚本化用户令牌签发替身：固定双 token + 可配验签结果。"""

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(self) -> None:
        """初始化。"""
        self.specs: ConcurrentStableList[UserTokenSpec] = ConcurrentStableList()
        self.verified: ConcurrentStableDict[str, VerifiedToken] = ConcurrentStableDict()
        self.verify_error: Exception | None = None
        self.access_expires_in = 1800
        self.refresh_expires_in = 1209600

    async def issue_pair(self, spec: UserTokenSpec) -> UserTokenPair:
        """按请求签发固定双 token。

        Args:
            spec: 签发请求。

        Returns:
            UserTokenPair: 双 token（含会话 id 与有效期）。
        """
        self.specs.add(spec)
        return UserTokenPair(
            access_token=f"access-{spec.session_id}",
            refresh_token=f"refresh-{spec.session_id}",
            expires_in=self.access_expires_in,
            refresh_expires_in=self.refresh_expires_in,
            session_id=spec.session_id,
        )

    def jwks(self) -> ConcurrentStableDict[str, object]:
        """返回空键集。

        Returns:
            ConcurrentStableDict[str, object]: 空键集。
        """
        return ConcurrentStableDict()

    def verify(self, token: str, *, expected_type: str) -> Any:
        """返回预置验签结果。

        Args:
            token: 令牌。
            expected_type: 期望类型（未使用）。

        Returns:
            Any: 预置的 `VerifiedToken`（与基类 `IdentityClaims` 结构兼容）。

        Raises:
            Exception: 配置的验签异常（`verify_error`）。
        """
        del expected_type
        if self.verify_error is not None:
            raise self.verify_error
        return self.verified.get(token, VerifiedToken(subject="0"))

    def token_for(self, *, session_id: str, tenant_id: str | None) -> str:
        """预置一枚可验签的 refresh 令牌并返回其原文。

        Args:
            session_id: 会话 id。
            tenant_id: 租户主键。

        Returns:
            str: 令牌原文。
        """
        token = f"refresh-{session_id}"
        self.verified.set(
            token,
            VerifiedToken(
                subject="1",
                token_id=session_id,
                tenant_id=tenant_id,
                payload=ConcurrentStableFrozenDict({"jti": session_id, "tenant_id": tenant_id}),
            ),
        )
        return token


class ScriptedSessionSecurity(BaseSessionSecurity):
    """脚本化会话安全替身：可预设会话 id 序列。"""

    plugin_name = "test-scripted"
    """替身标识。"""

    def __init__(self, *, session_ids: tuple[str, ...] = ()) -> None:
        """初始化。

        Args:
            session_ids: 预设会话 id 序列（用尽后按递增派生）。
        """
        self._ids: ConcurrentStableList[str] = ConcurrentStableList(session_ids)
        self._counter = 0

    def new_session_id(self) -> str:
        """取下一个会话 id。

        Returns:
            str: 会话 id。
        """
        if self._ids:
            return self._ids[0]
        self._counter += 1
        return f"99{self._counter:016d}"

    def fingerprint(self, *, ip: str | None, user_agent: str | None) -> str:
        """派生占位指纹。

        Args:
            ip: 客户端 IP。
            user_agent: 客户端 UA。

        Returns:
            str: 指纹。
        """
        return f"{ip or ''}|{user_agent or ''}"

    def blacklist_key(self, session_id: str) -> str:
        """派生黑名单键。

        Args:
            session_id: 会话 id。

        Returns:
            str: 黑名单键。
        """
        return f"bms:global:token:blacklist:{session_id}"


IDP_SECRET_PLAINTEXT = "case-idp-secret"
"""密钥引用解析后的明文（仅测试进程内存，不入真实凭据）。"""

OIDC_TEST_ISSUER = "https://idp.test"
"""测试 OIDC 身份源 issuer（公网形态主机，SSRF 校验放行）。"""

CAS_TEST_SERVER = "https://cas.test/cas"
"""测试 CAS 服务基址。"""

WECOM_TEST_BASE = "https://wecom.test"
"""测试企业微信接口基址。"""

DINGTALK_TEST_BASE = "https://ding.test"
"""测试钉钉接口基址。"""


def default_idp_config(protocol: str, **overrides: object) -> ConcurrentStableDict[str, object]:
    """按协议造一份**通过写入校验**的行配置（必填键齐全、密钥用 `env:` 引用）。

    Args:
        protocol: 协议类型（`oidc` / `cas` / `wecom` / `dingtalk`）。
        **overrides: 覆盖 / 追加的配置键。

    Returns:
        ConcurrentStableDict[str, object]: 配置对象（可直接交给服务层 `create`）。

    Raises:
        ValueError: 协议未支持。
    """
    config: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if protocol == "oidc":
        config.set("issuer", OIDC_TEST_ISSUER)
        config.set("client_id", "case-client")
        config.set("client_secret_ref", "env:CASE_IDP_SECRET")
        config.set("scopes", ("openid", "profile", "email"))
    elif protocol == "cas":
        config.set("cas_server_url", CAS_TEST_SERVER)
    elif protocol == "wecom":
        config.set("corp_id", "case-corp")
        config.set("agent_id", "1001")
        config.set("secret_ref", "env:CASE_WECOM_SECRET")
        config.set("api_base_url", WECOM_TEST_BASE)
    elif protocol == "dingtalk":
        config.set("client_id", "case-ding")
        config.set("client_secret_ref", "env:CASE_DING_SECRET")
        config.set("api_base_url", DINGTALK_TEST_BASE)
    else:
        raise ValueError(f"未支持的测试身份源协议：{protocol!r}")
    for key, value in overrides.items():
        config.set(key, value)
    return config


async def create_identity_provider_row(
    session: DbSession,
    *,
    idp_key: str,
    protocol: str = "oidc",
    config: ConcurrentStableDict[str, object] | None = None,
    status: str = "enabled",
    sort: int = 0,
    name: str | None = None,
    icon: str | None = None,
    commit: bool = True,
) -> SysIdentityProvider:
    """造一个 `sys_identity_provider` 行（本服务租户库）。

    Args:
        session: 租户库会话。
        idp_key: 租户内标识（调用方按命名空间派生，全表无唯一约束但用例须自持）。
        protocol: 协议类型。
        config: 行配置对象（缺省取 `default_idp_config(protocol)`）。
        status: 状态（`enabled` / `disabled`）。
        sort: 登录页排序。
        name: 显示名（缺省按标识派生）。
        icon: 图标（可空）。
        commit: 是否立即提交（端点 / 服务侧新事务要读到就必须提交）。

    Returns:
        SysIdentityProvider: 已落库的行。
    """
    payload = config if config is not None else default_idp_config(protocol)
    row = SysIdentityProvider(
        form_key="identity_provider",
        name=(name or f"测试身份源-{idp_key}")[:64],
        idp_key=idp_key,
        type=protocol,
        icon=icon,
        config=json.dumps(_plain(payload), ensure_ascii=False),
        status=status,
        sort=sort,
        parent_id=None,
    )
    session.add(row)
    if commit:
        await session.commit()
    return row


async def create_client_row(
    session: DbSession,
    *,
    client_id: str,
    name: str | None = None,
    secret_hash: str | None = None,
    redirect_uris: tuple[str, ...] = ("https://app.test/callback",),
    grant_types: tuple[str, ...] = ("authorization_code",),
    scopes: tuple[str, ...] = ("openid", "profile"),
    ip_whitelist: tuple[str, ...] = (),
    status: str = "enabled",
    commit: bool = True,
) -> SysClient:
    """造一个 `sys_client` 行（本服务租户库）。

    Args:
        session: 租户库会话。
        client_id: 客户端标识（调用方按命名空间派生）。
        name: 应用名称（缺省按标识派生）。
        secret_hash: 密钥哈希（None 表示公共客户端）。
        redirect_uris: 回调地址白名单。
        grant_types: 授权类型。
        scopes: scope 集合。
        ip_whitelist: IP 白名单。
        status: 状态（`enabled` / `disabled`）。
        commit: 是否立即提交。

    Returns:
        SysClient: 已落库的行。
    """
    row = SysClient(
        form_key="client",
        client_id=client_id,
        client_secret_hash=secret_hash,
        name=(name or f"测试客户端-{client_id}")[:128],
        redirect_uris=json.dumps(list(redirect_uris), ensure_ascii=False),
        grant_types=json.dumps(list(grant_types), ensure_ascii=False),
        scopes=json.dumps(list(scopes), ensure_ascii=False),
        ip_whitelist=json.dumps(list(ip_whitelist), ensure_ascii=False),
        status=status,
        parent_id=None,
    )
    session.add(row)
    if commit:
        await session.commit()
    return row


async def create_user_identity_row(
    session: DbSession,
    *,
    idp_key: str,
    external_id: str,
    tenant_id: int,
    user_id: int,
    commit: bool = True,
) -> SysUserIdentity:
    """造一个 `sys_user_identity` 行（**平台库**：映射在租户定位前即按外部身份命中）。

    Args:
        session: 平台库会话。
        idp_key: 映射键（`{tenant_id}:{provider_key}`；调用方按命名空间派生）。
        external_id: 外部身份主体（OIDC 取 `sub`）。
        tenant_id: 租户主键。
        user_id: 本地用户主键。
        commit: 是否立即提交（服务侧新事务要读到就必须提交）。

    Returns:
        SysUserIdentity: 已落库的行。
    """
    row = SysUserIdentity(idp_key=idp_key, external_id=external_id, tenant_id=tenant_id, user_id=user_id)
    session.add(row)
    if commit:
        await session.commit()
    return row


def mock_idp_transport(
    routes: Mapping[str, tuple[int, object]] | None = None,
) -> tuple[httpx.MockTransport, ConcurrentStableList[httpx.Request]]:
    """按「URL 子串 → (状态码, 载荷)」构造 `httpx.MockTransport`（**零真实网络**）。

    为什么按子串匹配：各 IdP 客户端的端点地址由行配置派生（issuer / api_base_url 可带路径与
    查询串），精确等于 URL 会把「配置里多一个斜杠」变成 404；最长键优先保证
    `.../token` 不会被 `https://idp.test` 这样的短键抢走。

    Args:
        routes: 路由表（键为 URL 子串；载荷为 `dict`/`list` 按 JSON 回、`str` 按 XML 文本回、
            `None` 回空响应）。

    Returns:
        tuple[httpx.MockTransport, ConcurrentStableList[httpx.Request]]: 传输与世界记录（按到达序）。
    """
    table: ConcurrentStableDict[str, tuple[int, object]] = ConcurrentStableDict()
    for key, value in (routes or {}).items():
        table.set(key, value)
    recorded: ConcurrentStableList[httpx.Request] = ConcurrentStableList()
    keys = sorted(table, key=len, reverse=True)

    def handler(request: httpx.Request) -> httpx.Response:
        """按路由表应答（未命中 404，便于把「少配一条路由」暴露成断言失败）。"""
        recorded.add(request)
        url = str(request.url)
        for key in keys:
            if key not in url:
                continue
            status, payload = table[key]
            if payload is None:
                return httpx.Response(status)
            if isinstance(payload, str):
                return httpx.Response(status, text=payload, headers={"content-type": "application/xml"})
            return httpx.Response(status, json=normalize_collections(payload))
        return httpx.Response(404, json={"error": "unmatched", "url": url})

    return httpx.MockTransport(handler), recorded


def oidc_idp_transport(
    *,
    issuer: str = OIDC_TEST_ISSUER,
    token: Mapping[str, object] | None = None,
    jwks: Mapping[str, object] | None = None,
    userinfo: Mapping[str, object] | None = None,
) -> tuple[httpx.MockTransport, ConcurrentStableList[httpx.Request]]:
    """OIDC 身份源的常用路由表（Discovery / 换码 / JWKS / userinfo）。

    Args:
        issuer: 身份源 issuer（决定四个端点地址）。
        token: 换码响应（缺省含 access_token，无 id_token → 走 userinfo 回退）。
        jwks: JWKS 文档（缺省空键集）。
        userinfo: 用户信息响应。

    Returns:
        tuple[httpx.MockTransport, ConcurrentStableList[httpx.Request]]: 传输与世界记录。
    """
    discovery: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "userinfo_endpoint": f"{issuer}/userinfo",
            "jwks_uri": f"{issuer}/jwks",
        }
    )
    token_payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        token if token is not None else {"access_token": "case-access-token", "token_type": "Bearer", "expires_in": 300}
    )
    jwks_payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(jwks if jwks is not None else {"keys": []})
    userinfo_payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        userinfo
        if userinfo is not None
        else {"sub": "case-external-subject", "preferred_username": "case-ext-user", "email": "case@corp.test"}
    )
    routes: ConcurrentStableDict[str, tuple[int, object]] = ConcurrentStableDict(
        {
            f"{issuer}/.well-known/openid-configuration": (200, dict(discovery)),
            f"{issuer}/token": (200, dict(token_payload)),
            f"{issuer}/jwks": (200, dict(jwks_payload)),
            f"{issuer}/userinfo": (200, dict(userinfo_payload)),
        }
    )
    return mock_idp_transport(routes)


def signed_id_token(
    *,
    issuer: str = OIDC_TEST_ISSUER,
    subject: str = "case-external-subject",
    nonce: str = "",
    audience: str = "case-client",
    kid: str = "idp-test",
    extra: Mapping[str, object] | None = None,
) -> tuple[str, ConcurrentStableDict[str, object]]:
    """用真密钥签发一枚测试 ID Token，并返回与之匹配的 JWKS 文档。

    为什么要真签：`verify_token` 的验签 / `kid` 选键 / `iss` / `nonce` 校验只有跑真 JOSE 才有意义；
    私钥由 `tests_support.jwt_keys` 进程内生成（不落盘、不入仓）。

    Args:
        issuer: 签发方（须与身份源行配置一致）。
        subject: 外部主体（OIDC `sub`）。
        nonce: ID Token `nonce` 声明（与流程记录比对）。
        audience: 受众（客户端标识）。
        kid: 密钥标识（JWKS 与签名头共用）。
        extra: 追加声明（如 `preferred_username` / `name` / `email`）。

    Returns:
        tuple[str, ConcurrentStableDict[str, object]]: ID Token 紧凑串与 JWKS 文档。
    """
    from joserfc import jwt as jose_jwt
    from joserfc.jwk import RSAKey

    from bms_core.oauth.keys import build_jwks
    from tests_support.jwt_keys import pem_pair, token_key

    private_pem, _ = pem_pair("RS256")
    now = int(time.time())
    claims: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"iss": issuer, "sub": subject, "aud": audience, "exp": now + 300, "iat": now, "auth_time": now}
    )
    if nonce:
        claims.set("nonce", nonce)
    for key, value in (extra or {}).items():
        claims.set(key, value)
    encoded = jose_jwt.encode(
        {"alg": "RS256", "kid": kid},
        dict(claims),
        RSAKey.import_key(private_pem),
    )
    return encoded, build_jwks([cast("Any", token_key(kid))])


def install_mock_transport(
    monkeypatch: Any,
    module: Any,
    *,
    routes: Mapping[str, tuple[int, object]] | None = None,
    secret: str = IDP_SECRET_PLAINTEXT,
) -> tuple[Any, ConcurrentStableList[httpx.Request]]:
    """把 `module.ProviderRegistry` 换成本用例的实例桥接（注入 MockTransport 与密钥解析）。

    为什么替换模块符号而不是改装配态：端点在请求内自己构造 `ProviderRegistry`（只传回调基址），
    装配态没有任何注入口；替换**本模块的类符号**能让端点跑完整编排，同时不动 `app.state`、
    不动全局 Settings（P5），也不替换引擎 / 会话（G7）。

    Args:
        monkeypatch: pytest `monkeypatch` 夹具。
        module: 目标模块（其 `ProviderRegistry` 名字被替换）。
        routes: 传给 `mock_idp_transport` 的路由表。
        secret: 密钥引用解析后的明文。

    Returns:
        tuple[Any, ConcurrentStableList[httpx.Request]]: （基座实例注册表, 出站请求记录）。
    """
    from bms_core.idp.registry import IdentityProviderRegistry
    from bms_identity.domains.identity_federation.services.provider_registry import ProviderRegistry

    transport, recorded = oidc_idp_transport() if routes is None else mock_idp_transport(routes)
    registry = IdentityProviderRegistry(lambda _ref: secret, transport=transport)

    def factory(*_args: object, **kwargs: object) -> ProviderRegistry:
        """按端点调用形态构造（只透传回调基址，其余一律用本用例的注册表）。"""
        base_url = kwargs.get("callback_base_url", "")
        return ProviderRegistry(registry=registry, callback_base_url=str(base_url))

    monkeypatch.setattr(module, "ProviderRegistry", factory)
    return registry, recorded


class RecordingOutbox(NullOutboxStore):
    """记录型发件箱替身：只记录入队事件与会话，不落库（断言事件载荷用）。"""

    plugin_name = "test-recording"
    """替身标识。"""

    def __init__(self) -> None:
        """初始化（记录两条插入序清单）。"""
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()
        self.sessions: ConcurrentStableList[DbSession] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        """记录事件并回显事件 ID（写入语义由真实存储的用例覆盖）。

        Args:
            session: 会话（首登事件与映射同事务）。
            event: 事件信封。

        Returns:
            str: 事件 ID（缺省回占位串）。
        """
        self.sessions.add(session)
        self.events.add(event)
        return event.event_id or "recorded-event"


class BlockingLock(NullDistributedLock):
    """取锁恒失败的锁替身：驱动「JIT 临界区抢锁失败」分支（20055）。"""

    plugin_name = "test-blocking"
    """替身标识。"""

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """恒定返回 None（未取到锁）。

        Args:
            key: 锁 key（记录用）。
            ttl: 锁 TTL（未使用）。
            wait: 等待时长（未使用）。

        Returns:
            str | None: 恒 None。
        """
        del key, ttl, wait
        return None
