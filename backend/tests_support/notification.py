"""通知服务用例支撑（第 80 批新建）：九张表的按命名空间造数 + 业务端口替身。

为什么单独一个文件：与 `file.py` / `report.py` / `tenant.py` 同构——每个服务的造数只服务本服务用例。
本服务的九张表（`sys_notification` / `sys_notice` / `sys_notice_read` / `sys_notice_i18n` /
`sys_mail_template` / `sys_mail_template_i18n` / `sys_mail_log` / `sys_sms_template` / `sys_sms_log`）
**全在 notification 服务租户库 `bms_notification_{code}`**，故这里只接 `DbSession`、不碰引擎与会话；
用例侧经 `NotificationDbCase.session` 传入。

口径：
- 每行都带用例命名空间派生的业务键（模板 code / 标题 / 收件地址），查询与断言一律限定该键；
- 只 `flush` 不 `commit`：事务边界归用例（服务层自己 `flush`，用例侧自己提交）；
- 替身只替**业务端口**（作业提交 / 发件箱 / 实时推送 / 偏好 / 收件人 / 服务调用客户端 / 租户源），
  不替引擎与会话（G7 零基线）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import TenantNotFoundError
from bms_core.db.keys import build_tenant_db_key
from bms_core.db.session import DbSession
from bms_core.db.tenant import TenantContext
from bms_core.events.base import EventEnvelope
from bms_core.notification.preference import NotificationPreference, default_notification_preference
from bms_core.servicecall.base import ServiceRequest, ServiceResponse
from bms_core.ws.base import RealtimeEvent
from bms_notification.domains.notification.models.mail import SysMailLog, SysMailTemplate, SysMailTemplateI18n
from bms_notification.domains.notification.models.notice import SysNotice, SysNoticeI18n, SysNoticeRead
from bms_notification.domains.notification.models.notification import SysNotification
from bms_notification.domains.notification.models.sms import SysSmsLog, SysSmsTemplate
from bms_notification.domains.notification.services.recipient import RecipientInfo

__all__ = [
    "FakeTenantLookup",
    "RecordingJobSubmitter",
    "RecordingOutbox",
    "RecordingRealtime",
    "StaticPreference",
    "StaticRecipient",
    "StubServiceClient",
    "demo_tenant",
    "seed_mail_log",
    "seed_mail_template",
    "seed_mail_template_i18n",
    "seed_notice",
    "seed_notice_i18n",
    "seed_notice_read",
    "seed_notification",
    "seed_sms_log",
    "seed_sms_template",
    "utc_now",
]

DEMO_TENANT_ID = 1001
"""演示租户主键（与 `tests_support/tenant_source` 的口径一致）。"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内 `DATETIME` 口径一致）。

    Returns:
        datetime: UTC naive 时间。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def demo_tenant() -> TenantContext:
    """演示租户上下文（`demo` ↔ 1001，库键按基座同一派生点）。

    Returns:
        TenantContext: 租户上下文。
    """
    return TenantContext(
        code="demo",
        db_key=build_tenant_db_key("demo"),
        name="演示租户",
        domain="demo.bms.example.com",
        tenant_id=DEMO_TENANT_ID,
    )


# --------------------------------------------------------------------------- #
# 造数
# --------------------------------------------------------------------------- #
async def seed_notification(
    session: DbSession,
    *,
    user_id: int,
    title: str,
    content: str = "",
    notification_type: str = "system",
    biz_type: str | None = None,
    biz_id: str | None = None,
    is_read: bool = False,
) -> SysNotification:
    """造一条站内信（`sys_notification`）。

    Args:
        session: 租户库会话。
        user_id: 收件用户主键。
        title: 标题。
        content: 正文。
        notification_type: 通知类型（`system` / `approval` / `alert` / `import`）。
        biz_type: 业务类型。
        biz_id: 业务标识。
        is_read: 是否已读。

    Returns:
        SysNotification: 已 flush 的行。
    """
    row = SysNotification(
        user_id=user_id,
        title=title,
        content=content,
        type=notification_type,
        biz_type=biz_type,
        biz_id=biz_id,
        is_read=is_read,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_notice(
    session: DbSession,
    *,
    title: str,
    content: str = "<p>正文</p>",
    notice_type: str = "system",
    priority: str = "normal",
    is_top: bool = False,
    status: str = "published",
    publish_at: datetime | None = None,
    expire_at: datetime | None = None,
) -> SysNotice:
    """造一条公告（`sys_notice`）。

    Args:
        session: 租户库会话。
        title: 标题（默认语言派生快照）。
        content: 正文 HTML。
        notice_type: 公告类型（选项集值）。
        priority: 优先级（选项集值）。
        is_top: 是否置顶。
        status: 状态（`draft` / `published` / `offline`）。
        publish_at: 发布时间（缺省过去一分钟，保证「已发布且可见」）。
        expire_at: 过期时间（可空）。

    Returns:
        SysNotice: 已 flush 的行。
    """
    row = SysNotice(
        title=title,
        content=content,
        type=notice_type,
        priority=priority,
        is_top=is_top,
        publish_at=publish_at if publish_at is not None else utc_now() - timedelta(minutes=1),
        expire_at=expire_at,
        status=status,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_notice_i18n(
    session: DbSession, *, mid: int, locale: str, title: str, content: str = ""
) -> SysNoticeI18n:
    """造一条公告多语言附表（`sys_notice_i18n`）。

    Args:
        session: 租户库会话。
        mid: 主表主键。
        locale: 语言标识。
        title: 该语言标题。
        content: 该语言正文。

    Returns:
        SysNoticeI18n: 已 flush 的行。
    """
    row = SysNoticeI18n(mid=mid, locale=locale, title=title, content=content)
    session.add(row)
    await session.flush()
    return row


async def seed_notice_read(
    session: DbSession, *, notice_id: int, user_id: int, read_at: datetime | None = None
) -> SysNoticeRead:
    """造一条公告已读回执（`sys_notice_read`）。

    Args:
        session: 租户库会话。
        notice_id: 公告主键。
        user_id: 阅读用户主键。
        read_at: 阅读时间（缺省当前）。

    Returns:
        SysNoticeRead: 已 flush 的行。
    """
    row = SysNoticeRead(notice_id=notice_id, user_id=user_id, read_at=read_at or utc_now())
    session.add(row)
    await session.flush()
    return row


async def seed_mail_template(
    session: DbSession,
    *,
    code: str,
    name: str = "测试邮件模板",
    subject: str = "主题",
    content: str = "<p>正文</p>",
    status: str = "enabled",
    remark: str | None = None,
) -> SysMailTemplate:
    """造一条邮件模板（`sys_mail_template`）。

    Args:
        session: 租户库会话。
        code: 模板 code（租户内唯一）。
        name: 模板名称。
        subject: 默认语言主题。
        content: 默认语言正文。
        status: 状态（`enabled` / `disabled`）。
        remark: 备注。

    Returns:
        SysMailTemplate: 已 flush 的行。
    """
    row = SysMailTemplate(code=code, name=name, subject=subject, content=content, status=status, remark=remark)
    session.add(row)
    await session.flush()
    return row


async def seed_mail_template_i18n(
    session: DbSession, *, mid: int, locale: str, subject: str, content: str = ""
) -> SysMailTemplateI18n:
    """造一条邮件模板多语言附表（`sys_mail_template_i18n`）。

    Args:
        session: 租户库会话。
        mid: 主表主键（明细归属列）。
        locale: 语言标识。
        subject: 该语言主题。
        content: 该语言正文。

    Returns:
        SysMailTemplateI18n: 已 flush 的行。
    """
    row = SysMailTemplateI18n(mid=mid, locale=locale, subject=subject, content=content)
    session.add(row)
    await session.flush()
    return row


async def seed_mail_log(
    session: DbSession,
    *,
    recipient: str | None = None,
    subject: str | None = None,
    template_code: str | None = None,
    status: str = "pending",
    error_msg: str | None = None,
    attempts: int = 0,
    locale: str | None = None,
    user_id: int | None = None,
    idempotency_key: str | None = None,
    sent_at: datetime | None = None,
) -> SysMailLog:
    """造一条邮件发送记录（`sys_mail_log`）。

    Args:
        session: 租户库会话。
        recipient: 收件邮箱。
        subject: 渲染后的主题。
        template_code: 模板 code。
        status: 状态（`pending` / `success` / `failed` / `skipped`）。
        error_msg: 失败原因。
        attempts: 已尝试次数。
        locale: 渲染语言。
        user_id: 收件用户主键。
        idempotency_key: 幂等键。
        sent_at: 发送成功时间。

    Returns:
        SysMailLog: 已 flush 的行。
    """
    row = SysMailLog(
        recipient=recipient,
        subject=subject,
        template_code=template_code,
        status=status,
        error_msg=error_msg,
        attempts=attempts,
        locale=locale,
        user_id=user_id,
        idempotency_key=idempotency_key,
        sent_at=sent_at,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_sms_template(
    session: DbSession,
    *,
    code: str,
    channel: str = "aliyun",
    name: str = "测试短信模板",
    content: str = "验证码 {{ code }}",
    scene: str = "notify",
    provider_template_id: str | None = None,
    provider_param_keys: ConcurrentStableList[str] | None = None,
    status: str = "enabled",
    remark: str | None = None,
) -> SysSmsTemplate:
    """造一条短信模板（`sys_sms_template`）。

    Args:
        session: 租户库会话。
        code: 模板 code（与渠道组合唯一）。
        channel: 渠道（`aliyun` / `tencent`）。
        name: 模板名称。
        content: 正文 Jinja2。
        scene: 场景（选项集值）。
        provider_template_id: 厂商模板 ID。
        provider_param_keys: 厂商参数名顺序。
        status: 状态（`enabled` / `disabled`）。
        remark: 备注。

    Returns:
        SysSmsTemplate: 已 flush 的行。
    """
    row = SysSmsTemplate(
        code=code,
        channel=channel,
        name=name,
        content=content,
        scene=scene,
        provider_template_id=provider_template_id,
        provider_param_keys=(
            json.dumps(list(provider_param_keys), ensure_ascii=False) if provider_param_keys else None
        ),
        status=status,
        remark=remark,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_sms_log(
    session: DbSession,
    *,
    recipient: str | None = None,
    channel: str = "aliyun",
    template_code: str | None = None,
    scene: str | None = None,
    content: str | None = None,
    status: str = "pending",
    error_msg: str | None = None,
    attempts: int = 0,
    user_id: int | None = None,
    idempotency_key: str | None = None,
    sent_at: datetime | None = None,
) -> SysSmsLog:
    """造一条短信发送记录（`sys_sms_log`）。

    Args:
        session: 租户库会话。
        recipient: 收件手机号。
        channel: 实际发送渠道。
        template_code: 模板 code。
        scene: 场景。
        content: 脱敏后的正文。
        status: 状态（`pending` / `success` / `failed` / `skipped`）。
        error_msg: 失败原因。
        attempts: 已尝试次数。
        user_id: 收件用户主键。
        idempotency_key: 幂等键。
        sent_at: 发送成功时间。

    Returns:
        SysSmsLog: 已 flush 的行。
    """
    row = SysSmsLog(
        recipient=recipient,
        channel=channel,
        template_code=template_code,
        scene=scene,
        content=content,
        status=status,
        error_msg=error_msg,
        attempts=attempts,
        user_id=user_id,
        idempotency_key=idempotency_key,
        sent_at=sent_at,
    )
    session.add(row)
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# 业务端口替身（只替端口，不替引擎 / 会话）
# --------------------------------------------------------------------------- #
class RecordingOutbox:
    """记录型发件箱：只实现 `enqueue`（用例只关心「发了哪些事件」）。"""

    def __init__(self) -> None:
        """初始化（事件清单为空）。"""
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        """记录一条事件信封。

        Args:
            session: 会话（本替身不落库）。
            event: 事件信封。

        Returns:
            str: 伪事件 id（按记录序）。
        """
        del session
        self.events.add(event)
        return f"rec-{len(self.events)}"

    def types(self) -> ConcurrentStableList[str]:
        """已记录事件的事件类型清单。

        Returns:
            ConcurrentStableList[str]: 事件类型（保持发送序）。
        """
        return ConcurrentStableList(item.event_type for item in self.events)

    def last(self) -> EventEnvelope:
        """最后一条事件（用例断言载荷用）。

        Returns:
            EventEnvelope: 事件信封。

        Raises:
            IndexError: 没有任何事件。
        """
        return self.events[-1]


class RecordingRealtime:
    """记录型实时推送（只实现 `emit` / `join` / `leave`）。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            error: 配置后 `emit` 一律抛该异常（验证「推送失败只告警」）。
        """
        self.events: ConcurrentStableList[RealtimeEvent] = ConcurrentStableList()
        self.joined: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
        self._error = error

    async def emit(self, event: RealtimeEvent) -> None:
        """记录一次推送（按需抛错）。

        Args:
            event: 推送事件。

        Raises:
            Exception: 构造时配置的错误。
        """
        self.events.add(event)
        if self._error is not None:
            raise self._error

    async def join(self, session_id: str, room: str) -> None:
        """记录加入房间。

        Args:
            session_id: 会话标识。
            room: 房间。
        """
        self.joined.add((session_id, room))

    async def leave(self, session_id: str, room: str) -> None:
        """记录离开房间。

        Args:
            session_id: 会话标识。
            room: 房间。
        """
        self.joined.add((session_id, f"-{room}"))

    def names(self) -> ConcurrentStableList[str]:
        """已推送事件名清单。

        Returns:
            ConcurrentStableList[str]: 事件名（保持发送序）。
        """
        return ConcurrentStableList(item.event for item in self.events)


class RecordingJobSubmitter:
    """记录型作业提交器（业务端口替身）：回伪作业主键并记录负载。"""

    def __init__(self, *, start_id: int = 900001) -> None:
        """初始化。

        Args:
            start_id: 首个伪作业主键（后续递增）。
        """
        self.records: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self._next = start_id

    async def submit(
        self,
        session: DbSession,
        *,
        job_type: str,
        payload: ConcurrentStableDict[str, object],
        tenant_id: int | None,
    ) -> int:
        """记录一次提交并回伪主键。

        Args:
            session: 会话（本替身不落库）。
            job_type: 作业类型。
            payload: 作业负载。
            tenant_id: 租户主键。

        Returns:
            int: 伪作业主键。
        """
        del session
        self.records.add(ConcurrentStableDict({"job_type": job_type, "payload": payload, "tenant_id": tenant_id}))
        job_id = self._next
        self._next += 1
        return job_id

    def types(self) -> ConcurrentStableList[str]:
        """已提交作业的类型清单。

        Returns:
            ConcurrentStableList[str]: 作业类型（保持提交序）。
        """
        return ConcurrentStableList(str(item["job_type"]) for item in self.records)


class StaticPreference:
    """固定通知偏好读取（业务端口替身）：恒回同一份偏好。"""

    def __init__(self, preference: object | None = None, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            preference: 要回的偏好（缺省「全渠道开启、无免打扰」；也接受同形状替身）。
            error: 配置后 `load` 一律抛该异常。
        """
        self.preference = preference or default_notification_preference()
        self.loaded: ConcurrentStableList[int] = ConcurrentStableList()
        self._error = error

    async def load(self, user_id: int) -> NotificationPreference:
        """回固定偏好。

        Args:
            user_id: 收件用户主键。

        Returns:
            NotificationPreference: 偏好（或同形状替身）。

        Raises:
            Exception: 构造时配置的错误。
        """
        self.loaded.add(user_id)
        if self._error is not None:
            raise self._error
        return cast("NotificationPreference", self.preference)


class StaticRecipient:
    """固定收件人解析（业务端口替身）：回固定地址，或抛错。"""

    def __init__(self, info: RecipientInfo | None = None, *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            info: 要回的 `RecipientInfo`（缺省全空）。
            error: 配置后 `resolve` 一律抛该异常。
        """
        self.info = info
        self.error = error
        self.requested: ConcurrentStableList[int] = ConcurrentStableList()

    async def resolve(self, user_id: int) -> RecipientInfo:
        """回固定收件人信息。

        Args:
            user_id: 收件用户主键。

        Returns:
            RecipientInfo: 收件人信息。

        Raises:
            Exception: 构造时配置的错误。
        """
        self.requested.add(user_id)
        if self.error is not None:
            raise self.error
        return self.info if self.info is not None else RecipientInfo()


class StubServiceClient:
    """记录型服务调用客户端（业务端口替身）：回固定响应或抛错。"""

    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: object | None = None,
        error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（序列化为 UTF-8 JSON；None 表示空体）。
            error: 配置后 `call` 一律抛该异常。
        """
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()
        self._status = status_code
        self._payload = payload
        self._error = error

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录一次调用并回固定响应。

        Args:
            request: 服务调用请求。

        Returns:
            ServiceResponse: 固定响应。

        Raises:
            Exception: 构造时配置的错误。
        """
        self.requests.add(request)
        if self._error is not None:
            raise self._error
        content = b"" if self._payload is None else json.dumps(self._payload, ensure_ascii=False).encode("utf-8")
        return ServiceResponse(status_code=self._status, content=content)


class FakeTenantLookup:
    """测试替身租户源：按主键回固定租户，未知主键抛 `TenantNotFoundError`。"""

    def __init__(self, tenants: ConcurrentStableList[TenantContext] | None = None) -> None:
        """初始化。

        Args:
            tenants: 可解析的租户（缺省只有演示租户）。
        """
        self.tenants = tenants if tenants is not None else ConcurrentStableList((demo_tenant(),))
        self.lookups: ConcurrentStableList[str] = ConcurrentStableList()

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按租户主键取上下文。

        Args:
            tenant_id: 租户主键（十进制字符串）。
            readonly: 只读标记（本替身忽略）。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            TenantNotFoundError: 主键未知。
        """
        del readonly
        self.lookups.add(tenant_id)
        for tenant in self.tenants:
            if tenant.tenant_id is not None and str(tenant.tenant_id) == tenant_id:
                return tenant
        raise TenantNotFoundError(f"未知租户主键：{tenant_id}")
