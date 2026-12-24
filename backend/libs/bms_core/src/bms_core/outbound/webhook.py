"""出站集成能力域 · Webhook：投递契约与正文序列化口径。

- `WebhookResult`：投递结果数据契约（frozen；失败时可带脱敏摘要前原文 `error`）。
- `BaseWebhookSender`：能力域中间层契约（`key = "webhook_sender"`）——异步 `send`（签名 / 投递；
  指数退避重试与 `sys_webhook_log` 失败记录归上层，发送器单次尝试）。
- `serialize_webhook_body`：推送正文稳定序列化（紧凑 JSON / `ensure_ascii=False` / 保持键序）；
  真实发送器与日志快照共用，保证正文与签名对象一致。
- `get_webhook_sender`：依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

签名口径：真实实现按出站口径 `sha256(secret, body)` 经 `core/security.py` 的 `SignatureCodec.sign_body` 计算
（不另写 HMAC）。
"""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import cast

from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.objects import BaseDeliveryResultContract
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin
from bms_core.core.serialization import normalize_collections

__all__ = [
    "BaseWebhookSender",
    "WebhookResult",
    "get_webhook_sender",
    "serialize_webhook_body",
]


def serialize_webhook_body(payload: object) -> str:
    """稳定序列化推送正文（紧凑 JSON、非 ASCII 直出、保持键序）。

    Args:
        payload: 待序列化载荷（集合体系对象自动规整为内置容器）。

    Returns:
        str: JSON 正文文本。
    """
    return json.dumps(
        normalize_collections(payload),
        ensure_ascii=False,
        sort_keys=False,
        separators=(",", ":"),
        default=str,
    )


@dataclass(frozen=True)
class WebhookResult(BaseDeliveryResultContract):
    """投递结果数据契约。"""

    delivered: bool
    """是否投递成功。"""

    status_code: int | None = None
    """响应状态码（可选）。"""

    attempts: int = 1
    """实际尝试次数。"""

    error: str | None = None
    """失败摘要原文（可选；落库前由调用方脱敏截断）。"""


class BaseWebhookSender(BasePluggable, ABC):
    """Webhook 投递契约：签名 / 投递（单次尝试；退避重试由上层状态机编排）。"""

    key: str = "webhook_sender"
    plugin_key: str = "webhook_sender"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    @abstractmethod
    async def send(
        self,
        url: str,
        payload: ConcurrentStableDict[str, object],
        *,
        secret: str | None = None,
        timeout: int | None = None,
    ) -> WebhookResult:
        """投递 Webhook。

        Args:
            url: 目标地址。
            payload: 载荷（真实实现序列化为 JSON body）。
            secret: 签名密钥（可选；真实实现按 `sha256(secret, body)` 签名）。
            timeout: 单次请求超时（秒；None 取实现默认）。

        Returns:
            WebhookResult: 投递结果。
        """


def get_webhook_sender(request: Request) -> BaseWebhookSender:
    """取应用级 Webhook 发送器（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        BaseWebhookSender: 应用装配的发送器实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseWebhookSender",
        resolve_plugin(
            "webhook_sender",
            settings.webhook_sender.provider,
            expected_version=BaseWebhookSender.contract_version,
        ),
    )
