"""审计能力域：开放接口调用审计记录端口与默认结构化日志实现（02_02）。

- `OpenCallAuditRecord`：开放接口调用审计记录（字段与 `sys_open_log` 表口径对齐；不承载密钥 / 令牌 /
  请求体敏感值）；
- `OpenCallAuditRecorder`：审计记录端口（`record` 异步）；默认实现 `LoggingOpenCallAuditRecorder` 以结构化
  日志事件 `open_call_audit` 输出；`open.call.logged` 事件契约、发件箱与 platform `audit-chain` 消费落
  `sys_open_log` 由 03_02 接入替换 / 扩展本端口；
- `sanitize_audit_error_msg`：错误摘要经既有日志脱敏（`mask_sensitive`）并截断 512 字符（不另起第二套脱敏）；
- `get_open_call_audit_recorder`：依赖注入提供者（应用状态可覆盖，默认无状态日志实现）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from fastapi import Request

from bms_core.core.logging import get_logger, mask_sensitive
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject

__all__ = [
    "AUDIT_ERROR_MSG_MAX_LENGTH",
    "LoggingOpenCallAuditRecorder",
    "OpenCallAuditRecord",
    "OpenCallAuditRecorder",
    "get_open_call_audit_recorder",
    "sanitize_audit_error_msg",
]

AUDIT_ERROR_MSG_MAX_LENGTH = 512
"""错误摘要最大长度（与 `sys_open_log.error_msg` 字段口径一致）。"""

_LOGGER = get_logger("bms")


@dataclass(frozen=True)
class OpenCallAuditRecord(BaseValueObject):
    """开放接口调用审计记录（字段对齐 `sys_open_log`，不含敏感原值）。"""

    event_id: str
    """事件幂等键（调用方生成，如 `uuid4().hex`）。"""

    method: str
    """HTTP 方法。"""

    status: int
    """HTTP 状态码（成功 200；失败按异常 HTTP 状态）。"""

    occurred_at: datetime
    """事件发生时间（UTC naive）。"""

    tenant_id: str = ""
    """租户主键十进制字符串（未解析到租户为空串）。"""

    client_id: str = ""
    """调用方客户端业务标识（请求未提供为空串）。"""

    path: str = ""
    """请求路径（不含查询串）。"""

    ip: str = ""
    """来源 IP（解析失败为空串）。"""

    cost_time: int = 0
    """耗时（毫秒）。"""

    error_code: str = ""
    """业务错误码十进制字符串（成功为空串）。"""

    error_msg: str = ""
    """错误摘要（脱敏并截断 512 字符；成功为空串）。"""


def sanitize_audit_error_msg(message: str | None) -> str:
    """脱敏并截断错误摘要（复用既有脱敏实现，截断 512 字符）。

    Args:
        message: 原始错误摘要（可为 None / 空串）。

    Returns:
        str: 脱敏截断后的摘要；空入参为空串。
    """
    if not message:
        return ""
    masked = mask_sensitive(message)
    text = masked if isinstance(masked, str) else str(masked)
    return text.strip()[:AUDIT_ERROR_MSG_MAX_LENGTH]


class OpenCallAuditRecorder(BaseFrameworkObject, ABC):
    """开放接口调用审计记录端口（03_02 以事件发件箱 / 落库实现替换或扩展）。"""

    @abstractmethod
    async def record(self, record: OpenCallAuditRecord) -> None:
        """产出 / 记录一条开放调用审计记录。

        Args:
            record: 开放调用审计记录（不含密钥 / 令牌明文）。
        """


class LoggingOpenCallAuditRecorder(OpenCallAuditRecorder):
    """默认审计记录实现：以结构化日志事件 `open_call_audit` 输出（无状态、不落库）。"""

    async def record(self, record: OpenCallAuditRecord) -> None:
        """写结构化日志事件（字段即记录字段，不含敏感原值）。

        Args:
            record: 开放调用审计记录。
        """
        _LOGGER.info(
            "open_call_audit",
            event_id=record.event_id,
            tenant_id=record.tenant_id,
            client_id=record.client_id,
            method=record.method,
            path=record.path,
            ip=record.ip,
            status=record.status,
            cost_time=record.cost_time,
            error_code=record.error_code,
            error_msg=record.error_msg,
            occurred_at=record.occurred_at.isoformat(),
        )


def get_open_call_audit_recorder(request: Request) -> OpenCallAuditRecorder:
    """取开放调用审计记录器（应用状态可覆盖，默认结构化日志实现）。

    Args:
        request: 请求对象。

    Returns:
        OpenCallAuditRecorder: 审计记录器实例。
    """
    assembled = getattr(request.app.state, "open_call_audit_recorder", None)
    if assembled is not None:
        return cast("OpenCallAuditRecorder", assembled)
    return LoggingOpenCallAuditRecorder()
