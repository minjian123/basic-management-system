"""开放接口域表模型：网络回调订阅（`sys_webhook`）与推送记录（`sys_webhook_log`）。

- 两表落 `open` 服务租户库 `bms_open_{code}`（表归属 `owner=open`、`domain=open`、`datasource=tenant`），
  随 `open:tenant` 链幂等建表；表结构以《数据库设计》表文件 `sys_webhook.md` / `sys_webhook_log.md` 为唯一事实源。
- `events` / `payload` 用 `TEXT` 存 JSON 文本（应用侧读写解析，与 `sys_client` 多值字段同口径）；
  `secret` 只存密文（格式由 04 域加解密 provider 定，明文仅创建 / 重置响应回显一次）。
- `sys_webhook_log` 以 `(webhook_id, event_id, deleted_at)` 唯一兜底事件标识幂等（同订阅同事件一条推送记录）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel, SnowflakeId

__all__ = [
    "SysWebhook",
    "SysWebhookLog",
]


class SysWebhook(BaseModel):
    """网络回调订阅（`sys_webhook`）：回调地址 / 订阅事件集合 / 加密密钥 / 启停与连续失败计数。"""

    __tablename__ = "sys_webhook"
    __table_args__ = (Index("idx_sys_webhook_status", "status"),)

    name: Mapped[str] = mapped_column(String(128), comment="订阅名称")
    url: Mapped[str] = mapped_column(String(1024), comment="回调地址（仅 http / https，合法性由 04 域校验）")
    events: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="[]",
        comment="订阅事件名集合（JSON 数组文本；默认值由应用侧写）",
    )
    secret: Mapped[str] = mapped_column(
        String(255),
        comment="哈希消息认证码（HMAC）签名密钥密文（格式由 04 域提供方定；明文仅创建 / 重置时回显一次）",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="enabled",
        comment="状态（enabled / disabled；连续失败达阈值自动停用）",
    )
    fail_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="连续失败计数（推送成功清零）",
    )


class SysWebhookLog(BaseModel):
    """网络回调推送记录（`sys_webhook_log`）：订阅事件的推送状态、重试次数与错误摘要。"""

    __tablename__ = "sys_webhook_log"
    __table_args__ = (
        UniqueConstraint("webhook_id", "event_id", "deleted_at", name="uq_sys_webhook_log_webhook_event"),
        Index("idx_sys_webhook_log_webhook_occurred", "webhook_id", "occurred_at"),
        Index("idx_sys_webhook_log_status_occurred", "status", "occurred_at"),
        Index("idx_sys_webhook_log_status_next_retry", "status", "next_retry_at"),
    )

    webhook_id: Mapped[int] = mapped_column(
        SnowflakeId,
        nullable=False,
        comment="订阅标识（逻辑外键 → sys_webhook.id，同库）",
    )
    event_id: Mapped[str] = mapped_column(String(64), comment="事件标识（信封 event_id；幂等键）")
    event: Mapped[str] = mapped_column(String(128), comment="事件名（{域}.{动作}）")
    payload: Mapped[str] = mapped_column(Text, comment="事件载荷快照（脱敏、超 8192 字符截断后的 JSON 文本）")
    url: Mapped[str] = mapped_column(String(1024), comment="本次推送目标地址")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        comment="推送状态（pending / success / failed；pending + next_retry_at 表待重试）",
    )
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已重试次数")
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime,
        nullable=True,
        comment="下次重试时间（UTC；成功或重试耗尽为空）",
    )
    error_msg: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        comment="最近一次失败摘要（脱敏截断，≤512 字符）",
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime, comment="事件发生时间（UTC；查询与统计口径）")
