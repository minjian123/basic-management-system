"""网络回调订阅与推送记录管理服务（`/api/v1/webhooks` 业务逻辑，阶段十 04_01）。

- 密钥安全：回调地址复算公共出站校验（`82103`）；事件集合去重保序并经 `require_subscribable_events`
  校验（`82104`）；密钥 `whsec_` + 32 字节随机，经 `BaseSecretCipher` 加密后入库（明文仅本次返回）；
- 密钥重置：新密文覆盖旧密文，并发乐观锁冲突映射 `82105/409`；
- 推送记录：按订阅 + 状态 / 事件筛选分页；手动重试仅允许 `failed` 且订阅启用，重置为 `pending` /
  `next_retry_at=当前 UTC` / `retry_count=0` / `error_msg=None`，实际重推交 04_02 调度；
- 订阅软删不连带日志；子端点统按订阅不存在（`82101`）拒绝；重新启用清零 `fail_count`。
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    WebhookLogNotFoundError,
    WebhookLogNotRetryableError,
    WebhookSecretResetConflictError,
    WebhookSubscriptionDisabledError,
    WebhookSubscriptionNotFoundError,
    WebhookUrlInvalidError,
)
from bms_core.core.objects import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.events.contracts import require_subscribable_events
from bms_core.outbound.safety import validate_outbound_url
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.base import BaseSecretCipher
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.domains.open.repositories.webhook import (
    SysWebhookLogRepository,
    SysWebhookRepository,
    serialize_events,
)

__all__ = ["WebhookService", "normalize_subscription_events", "validate_callback_url"]

_SECRET_PREFIX = "whsec_"
"""网络回调签名密钥明文前缀（便于识别与后续泄露扫描）。"""

_SECRET_RANDOM_BYTES = 32
"""密钥随机部分字节数（256 位熵）。"""


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，跨库统一口径）。

    Returns:
        datetime: 当前 UTC 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def generate_webhook_secret() -> str:
    """生成签名密钥明文（`whsec_` + url-safe 32 字节随机串）。

    Returns:
        str: 密钥明文（仅创建 / 重置响应使用）。
    """
    return f"{_SECRET_PREFIX}{secrets.token_urlsafe(_SECRET_RANDOM_BYTES)}"


def validate_callback_url(url: str, *, allow_private_hosts: bool) -> str:
    """校验回调地址（出站安全静态校验，转为网络回调域错误 `82103`）。

    Args:
        url: 回调地址。
        allow_private_hosts: 是否允许私网 / 回环 / 本机地址（部署级放行开关）。

    Returns:
        str: 去空白后的地址。

    Raises:
        WebhookUrlInvalidError: 地址非法或不允许访问（82103 / 400）。
    """
    try:
        return validate_outbound_url(url, allow_private_hosts=allow_private_hosts)
    except ValueError as exc:
        raise WebhookUrlInvalidError(str(exc)) from exc


def normalize_subscription_events(events: ConcurrentStableList[str]) -> ConcurrentStableList[str]:
    """事件集合去重保序并校验可订阅性。

    Args:
        events: 原始事件名集合（1~200 条由契约层约束）。

    Returns:
        ConcurrentStableList[str]: 去重保序后的事件集合。

    Raises:
        WebhookEventNotSubscribableError: 存在不可订阅或未登记事件（82104 / 400）。
    """
    unique: ConcurrentStableList[str] = ConcurrentStableList()
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    for event in events:
        if event in seen:
            continue
        seen.add(event)
        unique.add(event)
    require_subscribable_events(unique)
    return unique


class WebhookService(BaseFrameworkObject):
    """网络回调订阅管理服务（每请求装配：会话 / 工作单元 / 加密实现 / 放行开关）。"""

    def __init__(
        self,
        *,
        session: DbSession,
        uow: UnitOfWork,
        secret_cipher: BaseSecretCipher,
        allow_private_hosts: bool = False,
    ) -> None:
        """初始化。

        Args:
            session: `open` 服务租户库会话。
            uow: 工作单元（写事务边界）。
            secret_cipher: 敏感数据加密实现（密钥加密存储）。
            allow_private_hosts: 是否允许私网 / 回环回调地址（部署级放行开关）。
        """
        self._webhooks = SysWebhookRepository(session)
        self._logs = SysWebhookLogRepository(session)
        self._uow = uow
        self._cipher = secret_cipher
        self._allow_private_hosts = allow_private_hosts

    async def list(
        self,
        query: BasePageQuery,
        *,
        status: str | None = None,
        event: str | None = None,
    ) -> tuple[ConcurrentStableList[SysWebhook], int]:
        """订阅分页查询（状态 / 事件筛选）。

        Args:
            query: 页码分页请求。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            tuple[ConcurrentStableList[SysWebhook], int]: 当前页订阅与总数。
        """
        rows = await self._webhooks.list_filtered(query, status=status, event=event)
        total = await self._webhooks.count_filtered(status=status, event=event)
        return rows, total

    async def create(
        self,
        *,
        name: str,
        url: str,
        events: ConcurrentStableList[str],
    ) -> tuple[SysWebhook, str]:
        """创建订阅（返回订阅行与一次性密钥明文）。

        Args:
            name: 订阅名称。
            url: 回调地址。
            events: 订阅事件集合（去重保序并校验可订阅）。

        Returns:
            tuple[SysWebhook, str]: 新建订阅行与密钥明文（明文仅本次返回）。

        Raises:
            WebhookUrlInvalidError: 回调地址非法（82103 / 400）。
            WebhookEventNotSubscribableError: 事件不可订阅 / 未登记（82104 / 400）。
            ConfigError: 加密实现未配置 / 密钥非法（40001）。
        """
        validated_url = validate_callback_url(url, allow_private_hosts=self._allow_private_hosts)
        normalized_events = normalize_subscription_events(events)
        secret = generate_webhook_secret()
        encrypted = self._cipher.encrypt(secret)
        async with self._uow.begin():
            row = await self._webhooks.create(
                name=name,
                url=validated_url,
                events=serialize_events(normalized_events),
                secret=encrypted,
                status="enabled",
                fail_count=0,
            )
        return row, secret

    async def update(
        self,
        webhook_id: int,
        *,
        name: str,
        url: str,
        events: ConcurrentStableList[str],
        status: str,
    ) -> SysWebhook:
        """全量更新订阅（名称 / 回调地址 / 事件集合 / 状态）。

        Args:
            webhook_id: 订阅主键。
            name: 订阅名称。
            url: 回调地址。
            events: 订阅事件集合。
            status: 目标状态（enabled / disabled；停用 → 启用时清零 `fail_count`）。

        Returns:
            SysWebhook: 更新后的订阅行。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在 / 已删除（82101 / 404）。
            WebhookUrlInvalidError: 回调地址非法（82103 / 400）。
            WebhookEventNotSubscribableError: 事件不可订阅 / 未登记（82104 / 400）。
        """
        validated_url = validate_callback_url(url, allow_private_hosts=self._allow_private_hosts)
        normalized_events = normalize_subscription_events(events)
        async with self._uow.begin():
            current = await self._require(webhook_id)
            values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
                {
                    "name": name,
                    "url": validated_url,
                    "events": serialize_events(normalized_events),
                    "status": status,
                }
            )
            if current.status == "disabled" and status == "enabled":
                values.set("fail_count", 0)
            updated = await self._webhooks.update(webhook_id, **values)
        if updated is None:  # pragma: no cover - 事务内已确认存在
            raise WebhookSubscriptionNotFoundError("网络回调订阅不存在")
        return updated

    async def delete(self, webhook_id: int) -> int:
        """软删除订阅（不连带删除推送记录）。

        Args:
            webhook_id: 订阅主键。

        Returns:
            int: 已删除订阅主键。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在 / 已删除（82101 / 404）。
        """
        async with self._uow.begin():
            row = await self._require(webhook_id)
            _ = await self._webhooks.soft_delete(row.id)
            deleted_id = row.id
        return deleted_id

    async def reset_secret(self, webhook_id: int) -> tuple[int, str]:
        """重置订阅签名密钥（新明文仅本次返回；旧密钥即时失效）。

        Args:
            webhook_id: 订阅主键。

        Returns:
            tuple[int, str]: 订阅主键与新密钥明文。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在 / 已删除（82101 / 404）。
            WebhookSecretResetConflictError: 并发重置 / 更新冲突（82105 / 409）。
            ConfigError: 加密实现未配置 / 密钥非法（40001）。
        """
        secret = generate_webhook_secret()
        encrypted = self._cipher.encrypt(secret)
        try:
            async with self._uow.begin():
                await self._require(webhook_id)
                updated = await self._webhooks.update(webhook_id, secret=encrypted)
        except ConcurrentConflictError as exc:
            raise WebhookSecretResetConflictError("网络回调密钥重置冲突，请刷新后重试") from exc
        if updated is None:  # pragma: no cover - 事务内已确认存在
            raise WebhookSubscriptionNotFoundError("网络回调订阅不存在")
        return webhook_id, secret

    async def list_logs(
        self,
        webhook_id: int,
        query: BasePageQuery,
        *,
        status: str | None = None,
        event: str | None = None,
    ) -> tuple[ConcurrentStableList[SysWebhookLog], int]:
        """推送记录分页查询（父订阅须存在且未删除）。

        Args:
            webhook_id: 订阅主键。
            query: 页码分页请求。
            status: 状态精确筛选（可选）。
            event: 事件名精确筛选（可选）。

        Returns:
            tuple[ConcurrentStableList[SysWebhookLog], int]: 当前页推送记录与总数。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在 / 已删除（82101 / 404）。
        """
        await self._require(webhook_id)
        rows = await self._logs.list_filtered(query, webhook_id=webhook_id, status=status, event=event)
        total = await self._logs.count_filtered(webhook_id=webhook_id, status=status, event=event)
        return rows, total

    async def retry_log(self, webhook_id: int, log_id: int) -> SysWebhookLog:
        """手动重试失败推送（状态流转为待重试，由 04_02 重试调度实际重推）。

        Args:
            webhook_id: 订阅主键。
            log_id: 推送记录主键。

        Returns:
            SysWebhookLog: 更新后的推送记录。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在 / 已删除（82101 / 404）。
            WebhookSubscriptionDisabledError: 订阅已停用（82102 / 409）。
            WebhookLogNotFoundError: 日志不存在或不属于该订阅（82106 / 404）。
            WebhookLogNotRetryableError: 记录当前状态不允许重试 / 并发状态已变化（82107 / 409）。
        """
        try:
            async with self._uow.begin():
                webhook = await self._require(webhook_id)
                if webhook.status != "enabled":
                    raise WebhookSubscriptionDisabledError("网络回调订阅已停用")
                log = await self._logs.get(log_id)
                if log is None or log.webhook_id != webhook_id:
                    raise WebhookLogNotFoundError("网络回调推送记录不存在")
                if log.status != "failed":
                    raise WebhookLogNotRetryableError("推送记录当前状态不允许重试")
                updated = await self._logs.update(
                    log_id,
                    status="pending",
                    next_retry_at=_utc_now(),
                    retry_count=0,
                    error_msg=None,
                )
        except ConcurrentConflictError as exc:
            raise WebhookLogNotRetryableError("推送记录状态已变化，不可重试") from exc
        if updated is None:  # pragma: no cover - 事务内已确认存在
            raise WebhookLogNotFoundError("网络回调推送记录不存在")
        return updated

    async def _require(self, webhook_id: int) -> SysWebhook:
        """按主键取订阅（不存在 / 已软删 → `82101`）。

        Args:
            webhook_id: 订阅主键。

        Returns:
            SysWebhook: 订阅行。

        Raises:
            WebhookSubscriptionNotFoundError: 订阅不存在（82101 / 404）。
        """
        row = await self._webhooks.get(webhook_id)
        if row is None:
            raise WebhookSubscriptionNotFoundError("网络回调订阅不存在")
        return row
