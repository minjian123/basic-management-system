"""认证与身份服务 services 层：客户端注册与管理（`sys_client` 最小接口）。

- create：字段校验（含 **scope 登记集合校验**，见 `bms_core/oauth/scopes.py`）→ 服务端生成
  `client_id`（`bms_` 前缀）与 `client_secret`（公共客户端不生成）→ `password_hasher.hash` 落库 →
  返回明文一次。
- reset_secret：重生成密钥并更新哈希（旧值即时失效），新明文仅本次返回。
- set_status：启停（写操作审计占位）。
- list / get：只读（永不返回 secret 与哈希）。
"""

from __future__ import annotations

import ipaddress
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from bms_core.audit.base import AuditCapturer, FieldChange
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ClientInvalidError, ClientNotFoundError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.models.identity.client import SysClient
from bms_core.oauth.base import GRANT_TYPES
from bms_core.oauth.oidc_provider import OIDC_GRANT_AUTHORIZATION_CODE, OIDC_SCOPE_OPENID
from bms_core.oauth.revocation import bump_client_token_version
from bms_core.oauth.scopes import validate_scopes
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.base import BasePasswordHasher
from bms_identity.domains.identity_federation.repositories.client import SysClientRepository
from bms_identity.domains.identity_federation.schemas.oidc import ClientConfigResult, ClientVerifyResult

__all__ = ["ClientSecret", "ClientService", "ClientTokenRevocation"]

_CLIENT_ID_PREFIX = "bms_"
_ALLOWED_STATUS = ("enabled", "disabled")
_REDIRECT_SCHEMES = ("http://", "https://")


class ClientSecret(BaseFrameworkObject):
    """客户端凭据（明文仅在创建 / 重置响应返回一次）。"""

    def __init__(self, *, client: SysClient, secret: str) -> None:
        """初始化。

        Args:
            client: 客户端行。
            secret: 明文密钥（公共客户端为空串）。
        """
        self.client = client
        self.secret = secret


@dataclass(frozen=True)
class ClientTokenRevocation(BaseValueObject):
    """客户端全部访问令牌撤销结果。"""

    client: SysClient
    """客户端行（只读回显用）。"""

    revoked_at: datetime
    """撤销时间（UTC naive）。"""

    token_version: int
    """递增后的客户端令牌版本。"""


class ClientService(BaseFrameworkObject):
    """客户端注册与管理服务（每请求装配：会话 / 工作单元 / 哈希器 / 审计占位）。"""

    def __init__(
        self,
        *,
        session: DbSession,
        uow: UnitOfWork,
        password_hasher: BasePasswordHasher,
        audit: AuditCapturer,
    ) -> None:
        """初始化。

        Args:
            session: identity 服务租户库会话。
            uow: 工作单元（写事务边界）。
            password_hasher: 口令哈希实现（密钥哈希 / 校验）。
            audit: 审计捕获占位（真实落库随审计阶段）。
        """
        self._repo = SysClientRepository(session)
        self._uow = uow
        self._hasher = password_hasher
        self._audit = audit

    async def create(
        self,
        *,
        name: str,
        redirect_uris: ConcurrentStableList[str],
        grant_types: ConcurrentStableList[str],
        scopes: ConcurrentStableList[str],
        ip_whitelist: ConcurrentStableList[str],
        public: bool,
    ) -> ClientSecret:
        """注册客户端（`client_secret` 仅本次明文返回）。

        Args:
            name: 应用名称。
            redirect_uris: 回调地址白名单。
            grant_types: 授权类型。
            scopes: scope 集合。
            ip_whitelist: IP / CIDR 白名单。
            public: 是否公共客户端（不生成密钥）。

        Returns:
            ClientSecret: 客户端行 + 明文密钥。

        Raises:
            ClientInvalidError: 字段非法（80112/400）。
        """
        grants, redirects, allowed_scopes, ips = _validate(
            grant_types=grant_types,
            redirect_uris=redirect_uris,
            scopes=scopes,
            ip_whitelist=ip_whitelist,
        )
        client_id = _new_client_id()
        secret = "" if public else secrets.token_urlsafe(32)
        async with self._uow.begin():
            client = await self._repo.create(
                client_id=client_id,
                client_secret_hash=None if public else self._hasher.hash(secret),
                name=name,
                redirect_uris=json.dumps(list(redirects), ensure_ascii=False),
                grant_types=json.dumps(list(grants), ensure_ascii=False),
                scopes=json.dumps(list(allowed_scopes), ensure_ascii=False),
                ip_whitelist=json.dumps(list(ips), ensure_ascii=False),
                status="enabled",
            )
        self._record(client, "created")
        return ClientSecret(client=client, secret=secret)

    async def list(
        self,
        query: BasePageQuery,
        *,
        status: str | None = None,
        name: str | None = None,
    ) -> tuple[ConcurrentStableList[SysClient], int]:
        """客户端分页查询。

        Args:
            query: 页码分页请求。
            status: 状态过滤（可选）。
            name: 名称模糊过滤（可选）。

        Returns:
            tuple[ConcurrentStableList[SysClient], int]: 当前页客户端与总数。
        """
        items = await self._repo.list_filtered(query, status=status, name=name)
        total = await self._repo.count_filtered(status=status, name=name)
        return items, total

    async def get(self, client_id: int) -> SysClient:
        """按主键取客户端。

        Args:
            client_id: 客户端主键。

        Returns:
            SysClient: 客户端行。

        Raises:
            ClientNotFoundError: 不存在（80111/404）。
        """
        row = await self._repo.get(client_id)
        if row is None:
            raise ClientNotFoundError("客户端不存在")
        return row

    async def update(
        self,
        client_id: int,
        *,
        name: str,
        redirect_uris: ConcurrentStableList[str],
        grant_types: ConcurrentStableList[str],
        scopes: ConcurrentStableList[str],
        ip_whitelist: ConcurrentStableList[str],
        tenant_id: str,
        token_ttl_seconds: int,
    ) -> SysClient:
        """全量更新客户端五项配置（安全相关字段变化即时失效既有令牌）。

        Args:
            client_id: 客户端主键。
            name: 应用名称。
            redirect_uris: 回调地址白名单。
            grant_types: 授权类型。
            scopes: scope 集合。
            ip_whitelist: IP / CIDR 白名单。
            tenant_id: 租户主键（令牌版本键租户位）。
            token_ttl_seconds: 令牌版本键 TTL（秒，对齐访问令牌有效期）。

        Returns:
            SysClient: 更新后的客户端行。

        Raises:
            ClientInvalidError: 字段非法（80112/400）。
            ClientNotFoundError: 不存在（80111/404）。
            RedisUnavailableError: 令牌版本递增失败（10012/503）。
        """
        grants, redirects, allowed_scopes, ips = _validate(
            grant_types=grant_types,
            redirect_uris=redirect_uris,
            scopes=scopes,
            ip_whitelist=ip_whitelist,
        )
        async with self._uow.begin():
            current = await self._repo.get(client_id)
            if current is None:
                raise ClientNotFoundError("客户端不存在")
            security_changed = (
                _parse_list(current.grant_types) != grants
                or _parse_list(current.scopes) != allowed_scopes
                or _parse_list(current.ip_whitelist) != ips
            )
            updated = await self._repo.update(
                client_id,
                name=name,
                redirect_uris=json.dumps(list(redirects), ensure_ascii=False),
                grant_types=json.dumps(list(grants), ensure_ascii=False),
                scopes=json.dumps(list(allowed_scopes), ensure_ascii=False),
                ip_whitelist=json.dumps(list(ips), ensure_ascii=False),
            )
        if updated is None:  # pragma: no cover - 事务内已确认存在
            raise ClientNotFoundError("客户端不存在")
        if security_changed:
            await bump_client_token_version(
                tenant_id=tenant_id,
                client_id=updated.client_id,
                ttl_seconds=token_ttl_seconds,
            )
        self._record(updated, "updated")
        return updated

    async def set_status(
        self,
        client_id: int,
        status: str,
        *,
        tenant_id: str,
        token_ttl_seconds: int,
    ) -> SysClient:
        """启停客户端（停用即时失效既有访问令牌）。

        Args:
            client_id: 客户端主键。
            status: 目标状态（enabled/disabled）。
            tenant_id: 租户主键（令牌版本键租户位）。
            token_ttl_seconds: 令牌版本键 TTL（秒）。

        Returns:
            SysClient: 更新后的客户端行。

        Raises:
            ClientInvalidError: 状态取值非法（80112/400）。
            ClientNotFoundError: 不存在（80111/404）。
            RedisUnavailableError: 令牌版本递增失败（10012/503）。
        """
        if status not in _ALLOWED_STATUS:
            raise ClientInvalidError("状态取值非法")
        async with self._uow.begin():
            row = await self._repo.update(client_id, status=status)
        if row is None:
            raise ClientNotFoundError("客户端不存在")
        if status == "disabled":
            await bump_client_token_version(
                tenant_id=tenant_id,
                client_id=row.client_id,
                ttl_seconds=token_ttl_seconds,
            )
        self._record(row, "status_changed")
        return row

    async def reset_secret(
        self,
        client_id: int,
        *,
        tenant_id: str,
        token_ttl_seconds: int,
    ) -> ClientSecret:
        """重置客户端密钥（新明文仅本次返回；旧密钥与既有令牌即时失效）。

        Args:
            client_id: 客户端主键。
            tenant_id: 租户主键（令牌版本键租户位）。
            token_ttl_seconds: 令牌版本键 TTL（秒）。

        Returns:
            ClientSecret: 客户端行 + 新明文密钥。

        Raises:
            ClientNotFoundError: 不存在（80111/404）。
            ClientInvalidError: 公共客户端无密钥可重置（80112/400）。
            RedisUnavailableError: 令牌版本递增失败（10012/503）。
        """
        secret = secrets.token_urlsafe(32)
        async with self._uow.begin():
            row = await self._repo.get(client_id)
            if row is None:
                raise ClientNotFoundError("客户端不存在")
            if not row.client_secret_hash:
                raise ClientInvalidError("公共客户端无密钥可重置")
            updated = await self._repo.update(client_id, client_secret_hash=self._hasher.hash(secret))
        if updated is None:  # pragma: no cover - 事务内已确认存在
            raise ClientNotFoundError("客户端不存在")
        await bump_client_token_version(
            tenant_id=tenant_id,
            client_id=updated.client_id,
            ttl_seconds=token_ttl_seconds,
        )
        self._record(updated, "secret_reset")
        return ClientSecret(client=updated, secret=secret)

    async def revoke_token(
        self,
        client_id: int,
        *,
        tenant_id: str,
        token_ttl_seconds: int,
    ) -> ClientTokenRevocation:
        """独立撤销该客户端全部访问令牌（递增客户端令牌版本并显式审计）。

        Args:
            client_id: 客户端主键。
            tenant_id: 租户主键（令牌版本键租户位）。
            token_ttl_seconds: 令牌版本键 TTL（秒）。

        Returns:
            ClientTokenRevocation: 撤销结果（客户端行 / 撤销时间 / 递增后的令牌版本）。

        Raises:
            ClientNotFoundError: 不存在（80111/404）。
            RedisUnavailableError: 令牌版本递增失败（10012/503）。
        """
        row = await self._repo.get(client_id)
        if row is None:
            raise ClientNotFoundError("客户端不存在")
        token_version = await bump_client_token_version(
            tenant_id=tenant_id,
            client_id=row.client_id,
            ttl_seconds=token_ttl_seconds,
        )
        revoked_at = datetime.now(UTC).replace(tzinfo=None)
        changes: ConcurrentStableList[FieldChange] = ConcurrentStableList(
            (FieldChange(field="access_token_revoked_at", old=None, new=revoked_at.isoformat()),)
        )
        self._audit.capture(table="sys_client", model_id=row.id, changes=changes, actor=None)
        return ClientTokenRevocation(client=row, revoked_at=revoked_at, token_version=token_version)

    async def verify_credentials(
        self,
        *,
        client_id: str,
        client_secret: str,
        tenant_id: str,
    ) -> ClientVerifyResult:
        """校验客户端凭证与状态并返回配置（只读；不含密钥明文与哈希）。

        Args:
            client_id: 客户端标识（业务标识）。
            client_secret: 客户端密钥（公共客户端 / 无密钥时为空串）。
            tenant_id: 生效租户主键（响应回显）。

        Returns:
            ClientVerifyResult: 结构化校验结果。
        """
        row = await self._repo.get_by_client_id(client_id)
        if row is None:
            return ClientVerifyResult(
                found=False,
                verified=False,
                reason="not_found",
                client_id=client_id,
                tenant_id=tenant_id,
            )
        if row.status != "enabled":
            verified, reason = False, "disabled"
        elif not row.client_secret_hash:
            verified, reason = False, "public_client"
        else:
            secret = (client_secret or "").strip()
            if secret and self._hasher.verify(secret, row.client_secret_hash):
                verified, reason = True, "ok"
            else:
                verified, reason = False, "invalid_credentials"
        return ClientVerifyResult(
            found=True,
            verified=verified,
            reason=reason,
            client_id=row.client_id,
            tenant_id=tenant_id,
            grant_types=_parse_list(row.grant_types),
            scopes=_parse_list(row.scopes),
            ip_whitelist=_parse_list(row.ip_whitelist),
            status=row.status,
            version=row.version,
        )

    async def config(self, *, client_id: str, tenant_id: str) -> ClientConfigResult:
        """读取客户端当前配置（只读；不含密钥明文与哈希）。

        Args:
            client_id: 客户端标识（业务标识）。
            tenant_id: 生效租户主键（响应回显）。

        Returns:
            ClientConfigResult: 客户端配置结果（未找到 `found=False` 与默认空值）。
        """
        row = await self._repo.get_by_client_id(client_id)
        if row is None:
            return ClientConfigResult(
                found=False,
                client_id=client_id,
                tenant_id=tenant_id,
            )
        return ClientConfigResult(
            found=True,
            client_id=row.client_id,
            tenant_id=tenant_id,
            grant_types=_parse_list(row.grant_types),
            scopes=_parse_list(row.scopes),
            ip_whitelist=_parse_list(row.ip_whitelist),
            status=row.status,
            version=int(row.version),
        )

    def _record(self, client: SysClient, action: str) -> None:
        """写操作审计留痕入口（ORM 字段级捕获为主，此处保持 `AuditCapturer` 调用面）。

        Args:
            client: 客户端行。
            action: 动作标识（created / updated / status_changed / secret_reset）。
        """
        self._audit.capture(table="sys_client", model_id=client.id, changes=ConcurrentStableList(), actor=None)


def _new_client_id() -> str:
    """生成客户端标识（`bms_` + 随机串）。

    Returns:
        str: 客户端标识。
    """
    return f"{_CLIENT_ID_PREFIX}{secrets.token_urlsafe(24)}"


def _validate(
    *,
    grant_types: ConcurrentStableList[str],
    redirect_uris: ConcurrentStableList[str],
    scopes: ConcurrentStableList[str],
    ip_whitelist: ConcurrentStableList[str],
) -> tuple[ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str], ConcurrentStableList[str]]:
    """校验并归一化客户端字段。

    Args:
        grant_types: 授权类型。
        redirect_uris: 回调地址白名单。
        scopes: scope 集合。
        ip_whitelist: IP / CIDR 白名单。

    Returns:
        tuple: (授权类型, 回调地址, scope, IP 白名单) 归一化结果。

    Raises:
        ClientInvalidError: 任一字段非法（80112/400），含 scope 不在开放接口登记集合。
    """
    grants = _dedupe(grant_types)
    if not grants or any(item not in GRANT_TYPES for item in grants):
        raise ClientInvalidError("授权类型非法")
    redirects = _dedupe(redirect_uris)
    if OIDC_GRANT_AUTHORIZATION_CODE in grants and not redirects:
        raise ClientInvalidError("授权码客户端须登记回调地址")
    if any(not item.startswith(_REDIRECT_SCHEMES) for item in redirects):
        raise ClientInvalidError("回调地址须为 http / https")
    allowed_scopes = _dedupe(scopes)
    if not allowed_scopes or any(not item for item in allowed_scopes):
        raise ClientInvalidError("scope 集合非法")
    if OIDC_GRANT_AUTHORIZATION_CODE in grants and OIDC_SCOPE_OPENID not in allowed_scopes:
        raise ClientInvalidError("授权码客户端 scope 须含 openid")
    unknown_scopes = validate_scopes(allowed_scopes)
    if unknown_scopes:
        raise ClientInvalidError("scope 未登记：" + "、".join(unknown_scopes))
    ips = _dedupe(ip_whitelist)
    _validate_ip_whitelist(ips)
    return grants, redirects, allowed_scopes, ips


def _validate_ip_whitelist(entries: ConcurrentStableList[str]) -> None:
    """校验 IP / CIDR 白名单格式（IPv4 / IPv6 单地址或网段）。

    Args:
        entries: 归一化后的白名单条目。

    Raises:
        ClientInvalidError: 任一条目非法（80112/400）。
    """
    for entry in entries:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise ClientInvalidError(f"IP 白名单格式非法：{entry}") from exc


def _parse_list(raw: str | None) -> ConcurrentStableList[str]:
    """解析 JSON 数组字段（非法返回空列表；与端点展示口径一致）。

    Args:
        raw: 列原文。

    Returns:
        ConcurrentStableList[str]: 字符串列表。
    """
    try:
        parsed = json.loads(raw or "[]")
    except ValueError:
        return ConcurrentStableList()
    if not isinstance(parsed, list):
        return ConcurrentStableList()
    return ConcurrentStableList(str(item) for item in cast("list[object]", parsed))


def _dedupe(values: ConcurrentStableList[str]) -> ConcurrentStableList[str]:
    """去重并去空白（保持首次出现顺序）。

    Args:
        values: 原始值序列。

    Returns:
        ConcurrentStableList[str]: 去重结果。
    """
    seen: ConcurrentStableList[str] = ConcurrentStableList()
    for value in values:
        item = (value or "").strip()
        if item and item not in seen:
            seen.add(item)
    return seen
