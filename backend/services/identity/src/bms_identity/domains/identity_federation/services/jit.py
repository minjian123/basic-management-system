"""认证与身份服务 services 层：JIT 自动建号与身份映射写路径（需求 02-2）。

- **开关**：IdP 行 `config.jit_enabled` 优先，行缺配回落全局 `[sso].jit_enabled`（皆缺省 false）。
- **白名单**：域名经行 `config.allowed_email_domains`（非空即要求邮箱域名命中）；租户经全局
  `[sso].jit_allowed_tenants`（非空即要求租户命中）；空 = 不限制。
- **并发**：`distributed_lock` 按映射键（`{tenant}:{provider_key}:{subject}`）串行化；锁内二次查映射命中即复用；
  映射 `(idp_key, external_id)` 唯一约束作跨进程兜底（冲突回读复用）。
- **建号**：用户名来源 `preferred_username → email 本地部分 → sub` 并清洗；撞名加后缀 `_2.._5`（超出拒绝）；
  经 platform 内部接口建号（占位口令，不可本地登录）。
- **事件**：首次建号在平台库与映射插入**同事务**写 `identity.user.jit_created`（Outbox，仅首登发）。
- 错误语义：未启用 / 白名单拒绝 / 用尽后缀 → `20054`；锁或映射冲突 → `20055`；platform 建号不可达 → `20053`。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import cast

from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import SsoSettings
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ConfigError,
    ServiceUnavailableError,
    SsoIdentityConflictError,
    SsoIdentityUnmatchedError,
    SsoProviderUnavailableError,
)
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseFrameworkObject, BaseIdentityProfileContract, BaseValueObject
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.lock.base import BaseDistributedLock, build_lock_key
from bms_core.outbox.base import BaseOutboxStore
from bms_identity.domains.identity_federation.repositories.user_identity import UserIdentityRepository
from bms_identity.domains.identity_federation.schemas.sso import PlatformProfileUser
from bms_identity.services.platform_client import PlatformCredentialClient

__all__ = [
    "ExternalIdentity",
    "JitResult",
    "JitService",
    "derive_username",
    "jit_enabled_for",
]

JIT_EVENT_TYPE = "identity.user.jit_created"
"""JIT 首登建号事件类型（契约见事件模型清单 / `platform_events.py`）。"""

USERNAME_MAX_ATTEMPTS = 5
"""用户名撞名后缀尝试上限（`base` / `base_2` … `base_5`）。"""

USERNAME_MAX_LENGTH = 64
"""用户名最大长度（与 `sys_user.username` 列宽一致）。"""

_USERNAME_SANITIZE_RE = re.compile(r"[^a-z0-9._-]")
_USERNAME_FALLBACK = "user"
_LOGGER = get_logger("bms")


@dataclass(frozen=True)
class ExternalIdentity(BaseIdentityProfileContract):
    """外部身份声明（ID Token / userinfo 归一化结果；JIT 建号与映射的输入）。"""

    subject: str
    """外部主体标识（OIDC 取 `sub`）。"""

    username: str = ""
    """外部用户名（`preferred_username` / userinfo `username`；可空）。"""

    name: str = ""
    """显示名（`name` claim；可空）。"""

    email: str | None = None
    """邮箱（`email` claim；可空）。"""

    locale: str | None = None
    """语言偏好（`locale` claim；可空）。"""

    timezone: str | None = None
    """时区偏好（`zoneinfo` claim；可空）。"""


@dataclass(frozen=True)
class JitResult(BaseValueObject):
    """JIT 建号结果（`created` 表示本次是否新建）。"""

    user_id: int
    """本地用户主键。"""

    created: bool
    """是否本次新建（False = 并发命中既有映射复用）。"""


class JitService(BaseFrameworkObject):
    """JIT 建号编排：开关 / 白名单 / 锁 / 建号 / 映射与事件。"""

    def __init__(
        self,
        *,
        lock: BaseDistributedLock,
        platform_client: PlatformCredentialClient,
        outbox_store: BaseOutboxStore,
        sso_settings: SsoSettings,
    ) -> None:
        """初始化。

        Args:
            lock: 分布式锁（JIT 临界区串行化）。
            platform_client: platform 内部接口客户端（建号）。
            outbox_store: 事务性发件箱（首登建号事件）。
            sso_settings: SSO 配置（全局开关 / 白名单 / 锁参数）。
        """
        self._lock = lock
        self._platform = platform_client
        self._outbox = outbox_store
        self._sso = sso_settings

    def enabled(self, config: str) -> bool:
        """JIT 是否启用（行配置优先，缺配回落全局）。

        Args:
            config: IdP 行配置 JSON 原文（行会话已释放，传值不解引用 ORM）。

        Returns:
            bool: 是否启用 JIT。
        """
        return jit_enabled_for(config, self._sso)

    async def provision(
        self,
        *,
        tenant_id: str,
        tenant_code: str,
        idp_key: str,
        config: str,
        identity: ExternalIdentity,
        platform_session: DbSession,
    ) -> JitResult:
        """首登建号 + 映射写入（锁内二次查；唯一约束兜底）。

        Args:
            tenant_id: 生效租户主键（雪花 id 字符串；映射 / 锁键 / platform 调用依据）。
            tenant_code: 生效租户编码（全局白名单比对）。
            idp_key: 租户内 IdP 标识（协议行 `idp_key`）。
            config: IdP 行配置 JSON 原文（开关 / 白名单来源）。
            identity: 外部身份声明。
            platform_session: 平台库可写会话（映射 + 事件同事务）。

        Returns:
            JitResult: 本地用户主键与是否新建。

        Raises:
            SsoIdentityUnmatchedError: JIT 未启用 / 白名单拒绝 / 用尽用户名后缀（20054/403）。
            SsoIdentityConflictError: 锁未取到或映射冲突回读未命中（20055/409）。
            SsoProviderUnavailableError: platform 建号接口不可达（20053/503）。
        """
        if not self.enabled(config):
            raise SsoIdentityUnmatchedError()
        self._enforce_whitelist(tenant_code, config, idp_key, identity)

        lock_key = build_lock_key(tenant=tenant_id, resource=f"jit:{idp_key}:{identity.subject}")
        try:
            async with self._lock.hold(
                lock_key,
                ttl=self._sso.jit_lock_ttl_seconds,
                wait=self._sso.jit_lock_wait_seconds,
            ):
                return await self._provision_locked(
                    tenant_id=tenant_id,
                    idp_key=idp_key,
                    identity=identity,
                    platform_session=platform_session,
                )
        except ConcurrentConflictError as exc:
            _LOGGER.warning("JIT 并发冲突（未取到锁）", tenant=tenant_id, idp_key=idp_key)
            raise SsoIdentityConflictError() from exc

    async def _provision_locked(
        self,
        *,
        tenant_id: str,
        idp_key: str,
        identity: ExternalIdentity,
        platform_session: DbSession,
    ) -> JitResult:
        """锁内建号：二次查映射 → platform 建号 → 映射 + 事件同事务。

        Args:
            tenant_id: 租户主键（雪花 id 字符串）。
            idp_key: IdP 标识。
            identity: 外部身份声明。
            platform_session: 平台库可写会话。

        Returns:
            JitResult: 本地用户主键与是否新建。

        Raises:
            SsoIdentityUnmatchedError: 用尽用户名后缀（20054/403）。
            SsoIdentityConflictError: 映射冲突回读未命中（20055/409）。
            SsoProviderUnavailableError: platform 建号接口不可达（20053/503）。
        """
        mapping_key = f"{tenant_id}:{idp_key}"
        repo = UserIdentityRepository(platform_session)
        existing = await repo.get_by_key_external(mapping_key, identity.subject)
        if existing is not None:
            return JitResult(user_id=existing.user_id, created=False)

        user = await self._create_org_user(tenant_id, identity)
        try:
            await repo.create(
                idp_key=mapping_key,
                external_id=identity.subject,
                tenant_id=int(tenant_id),
                user_id=user.id,
            )
            await self._outbox.enqueue(
                platform_session,
                EventEnvelope(
                    event_type=JIT_EVENT_TYPE,
                    payload=ConcurrentStableDict({"user_id": str(user.id), "idp_key": mapping_key}),
                    tenant_id=tenant_id,
                    aggregate_key=mapping_key,
                ),
            )
            await platform_session.commit()
        except IntegrityError:
            await platform_session.rollback()
            existing = await repo.get_by_key_external(mapping_key, identity.subject)
            if existing is None:
                raise SsoIdentityConflictError() from None
            _LOGGER.warning(  # pragma: no cover - 并发窗口：映射唯一约束含 deleted_at，NULL 互不相等，单进程不可复现
                "JIT 映射并发冲突，复用既有映射", tenant=tenant_id, idp_key=idp_key
            )
            return JitResult(user_id=existing.user_id, created=False)  # pragma: no cover - 同上（并发窗口）
        _LOGGER.info("JIT 建号成功", tenant=tenant_id, idp_key=idp_key, user_id=user.id)
        return JitResult(user_id=user.id, created=True)

    async def _create_org_user(self, tenant_id: str, identity: ExternalIdentity) -> PlatformProfileUser:
        """经 platform 建号（用户名撞名换后缀，最多 `USERNAME_MAX_ATTEMPTS` 次）。

        Args:
            tenant_id: 租户主键（雪花 id 字符串）。
            identity: 外部身份声明。

        Returns:
            PlatformProfileUser: 新建用户概要。

        Raises:
            SsoIdentityUnmatchedError: 用尽后缀仍撞名（20054/403）。
            SsoProviderUnavailableError: platform 建号接口不可达（20053/503）。
        """
        base = derive_username(identity)
        name = identity.name or identity.username or base
        for attempt in range(USERNAME_MAX_ATTEMPTS):
            candidate = base if attempt == 0 else f"{base}_{attempt + 1}"
            try:
                result = await self._platform.create_user(
                    tenant_id,
                    username=candidate,
                    name=name,
                    locale=identity.locale,
                    timezone=identity.timezone,
                )
            except ServiceUnavailableError as exc:
                _LOGGER.warning("JIT 建号接口不可用", tenant=tenant_id, error=str(exc))
                raise SsoProviderUnavailableError("platform 建号接口不可用") from exc
            if result.created and result.user is not None:
                return result.user
        _LOGGER.warning("JIT 用尽用户名后缀", tenant=tenant_id, base=base)
        raise SsoIdentityUnmatchedError()

    def _enforce_whitelist(self, tenant_code: str, config: str, provider_key: str, identity: ExternalIdentity) -> None:
        """白名单校验：租户全局 + 域名行配置（空 = 不限制）。

        Args:
            tenant_code: 租户编码（全局白名单比对）。
            config: IdP 行配置 JSON 原文（域名白名单来源）。
            provider_key: 租户内 IdP 标识（日志）。
            identity: 外部身份声明。

        Raises:
            SsoIdentityUnmatchedError: 白名单外（20054/403）。
        """
        allowed_tenants = self._sso.jit_allowed_tenants
        if allowed_tenants and tenant_code not in allowed_tenants:
            _LOGGER.warning("JIT 租户不在白名单", tenant=tenant_code)
            raise SsoIdentityUnmatchedError()
        domains = allowed_email_domains(config, provider_key)
        if not domains:
            return
        email = (identity.email or "").strip().lower()
        if "@" not in email or email.rsplit("@", 1)[1] not in domains:
            _LOGGER.warning("JIT 域名不在白名单", tenant=tenant_code, idp_key=provider_key)
            raise SsoIdentityUnmatchedError()


def jit_enabled_for(config: str, settings: SsoSettings) -> bool:
    """解析 JIT 开关：行 `config.jit_enabled` 优先，缺配回落全局。

    Args:
        config: IdP 行配置 JSON 原文。
        settings: SSO 配置。

    Returns:
        bool: 是否启用 JIT。
    """
    value = _row_config(config, "provider").get("jit_enabled")
    if isinstance(value, bool):
        return value
    return settings.jit_enabled


def allowed_email_domains(config: str, provider_key: str) -> ConcurrentStableSet[str]:
    """取行配置的邮箱域名白名单（小写去重；未配置返回空集）。

    Args:
        config: IdP 行配置 JSON 原文。
        provider_key: 租户内 IdP 标识（错误提示用）。

    Returns:
        ConcurrentStableSet[str]: 域名集合（空 = 不限制）。

    Raises:
        ConfigError: 配置项类型非法（40001）。
    """
    raw = _row_config(config, provider_key).get("allowed_email_domains")
    if raw is None:
        return ConcurrentStableSet()
    if not isinstance(raw, list):
        raise ConfigError(f"身份源行配置 allowed_email_domains 必须是数组：{provider_key}")
    domains: ConcurrentStableList[str] = ConcurrentStableList()
    for item in cast("list[object]", raw):
        text = str(item).strip().lower()
        if text:
            domains.add(text)
    return ConcurrentStableSet(domains)


def derive_username(identity: ExternalIdentity) -> str:
    """派生并清洗本地用户名（`preferred_username → email 本地部分 → sub → user`）。

    Args:
        identity: 外部身份声明。

    Returns:
        str: 清洗后的用户名（非空）。
    """
    for source in (identity.username, _email_local(identity.email), identity.subject):
        cleaned = clean_username(source)
        if cleaned:
            return cleaned
    return _USERNAME_FALLBACK


def clean_username(raw: str | None) -> str:
    """清洗用户名：小写、仅保留 `[a-z0-9._-]`、去首尾分隔符、截断 64。

    Args:
        raw: 原始用户名。

    Returns:
        str: 清洗后用户名（可能为空）。
    """
    if not raw:
        return ""
    text = _USERNAME_SANITIZE_RE.sub("", raw.strip().lower())
    return text.strip("._-")[:USERNAME_MAX_LENGTH]


def _email_local(email: str | None) -> str:
    """取邮箱本地部分。

    Args:
        email: 邮箱地址（可空）。

    Returns:
        str: `@` 前部分；无邮箱返回空串。
    """
    if not email or "@" not in email:
        return ""
    return email.rsplit("@", 1)[0]


def _row_config(config: str, provider_key: str) -> ConcurrentStableDict[str, object]:
    """解析 IdP 行配置 JSON（必须是对象）。

    Args:
        config: IdP 行配置 JSON 原文。
        provider_key: 租户内 IdP 标识（错误提示用）。

    Returns:
        ConcurrentStableDict[str, object]: 配置对象。

    Raises:
        ConfigError: 非法 JSON / 非对象（40001）。
    """
    try:
        parsed = json.loads(config or "{}")
    except ValueError as exc:
        raise ConfigError(f"身份源行配置非法 JSON：{provider_key}") from exc
    if not isinstance(parsed, dict):
        raise ConfigError(f"身份源行配置必须是 JSON 对象：{provider_key}")
    return ConcurrentStableDict(cast("dict[str, object]", parsed))
