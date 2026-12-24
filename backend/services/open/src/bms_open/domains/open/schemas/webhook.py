"""网络回调订阅管理面契约：请求 / 响应模型（阶段十 04_01）。

- 请求：`WebhookCreateRequest`（名称 / 回调地址 / 事件集合）、`WebhookUpdateRequest`（追加状态，全量替换）；
- 响应：`WebhookItem`（列表 / 更新项，不含 `secret`）、`WebhookCreated`（创建项 + 一次性明文密钥）、
  `WebhookSecretReset`（重置密钥：主键 + 一次性新明文）、`WebhookDeleted`、`WebhookLogItem`；
- 集合字段统一内联 `CONTRACT_COLLECTION`；ID 字段用 `SnowflakeIdStr` 序列化为字符串；响应永不回显密文。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema, SnowflakeIdStr

__all__ = [
    "MAX_SUBSCRIPTION_EVENTS",
    "WebhookCreateRequest",
    "WebhookCreated",
    "WebhookDeleted",
    "WebhookItem",
    "WebhookLogItem",
    "WebhookSecretReset",
    "WebhookUpdateRequest",
]

MAX_SUBSCRIPTION_EVENTS = 200
"""单个订阅允许的事件数量上限。"""


class WebhookCreateRequest(BaseSchema):
    """创建订阅请求。"""

    name: str = Field(min_length=1, max_length=128, description="订阅名称")
    url: str = Field(min_length=1, max_length=1024, description="回调地址（仅 http / https，不得指向内网 / 回环）")
    events: Annotated[
        ConcurrentStableList[str],
        CONTRACT_COLLECTION,
        Field(min_length=1, max_length=MAX_SUBSCRIPTION_EVENTS),
    ] = Field(description="订阅事件名集合（1~200 条，须为已登记的可订阅事件）")


class WebhookUpdateRequest(WebhookCreateRequest):
    """更新订阅请求（PUT 全量替换四项必填）。"""

    status: Literal["enabled", "disabled"] = Field(description="订阅状态（enabled / disabled）")


class WebhookItem(BaseSchema):
    """订阅列表 / 更新响应项（永不包含密钥明文与密文）。"""

    id: SnowflakeIdStr = Field(description="订阅主键（雪花 ID）")
    name: str = Field(description="订阅名称")
    url: str = Field(description="回调地址")
    events: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(description="订阅事件名集合")
    status: str = Field(description="状态（enabled / disabled）")
    fail_count: int = Field(ge=0, description="连续失败计数（推送成功清零）")
    created_at: datetime = Field(description="创建时间（UTC）")
    updated_at: datetime = Field(description="更新时间（UTC）")


class WebhookCreated(WebhookItem):
    """创建订阅响应（新密钥明文仅本次返回）。"""

    secret: str = Field(description="HMAC 签名密钥明文（仅本次返回；请妥善保存，后续接口不回显）")


class WebhookSecretReset(BaseSchema):
    """重置密钥响应（新密钥明文仅本次返回，旧密钥即时失效）。"""

    id: SnowflakeIdStr = Field(description="订阅主键（雪花 ID）")
    secret: str = Field(description="新签名密钥明文（仅本次返回；请妥善保存）")


class WebhookDeleted(BaseSchema):
    """删除订阅响应（软删除）。"""

    id: SnowflakeIdStr = Field(description="订阅主键（雪花 ID）")
    deleted: bool = Field(description="是否已删除（固定 true）")


class WebhookLogItem(BaseSchema):
    """推送记录响应项（载荷为脱敏截断后的 JSON 文本原值）。"""

    id: SnowflakeIdStr = Field(description="推送记录主键（雪花 ID）")
    webhook_id: SnowflakeIdStr = Field(description="订阅主键（雪花 ID）")
    event_id: str = Field(description="事件标识（幂等键）")
    event: str = Field(description="事件名（{域}.{动作}）")
    payload: str = Field(description="事件载荷快照（已脱敏、超 8192 字符截断的 JSON 文本）")
    url: str = Field(description="本次推送地址")
    status: str = Field(description="推送状态（pending / success / failed）")
    retry_count: int = Field(ge=0, description="已重试次数")
    next_retry_at: datetime | None = Field(default=None, description="下次重试时间（UTC；成功或耗尽为空）")
    error_msg: str | None = Field(default=None, description="最近一次失败摘要（脱敏截断 ≤512 字符）")
    occurred_at: datetime = Field(description="事件发生时间（UTC）")
    created_at: datetime = Field(description="写入时间（UTC）")
