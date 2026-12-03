"""通知域常量与公共出口：四个常量模块的取值、闭集顺序与出口同源。

为什么单独一个文件：常量是**业务闭集**（状态 / 动作 / 渠道 / 场景），错误的值会静默流进事件载荷与
库列；`public.py` 又是跨域唯一引用面（D2），必须与源模块**同一对象**而不是同名副本。
"""

from __future__ import annotations

import re

import pytest

from bms_core.notification.types import NOTIFICATION_TYPE_APPROVAL, NOTIFICATION_TYPES
from bms_notification.domains.notification import delivery_constants as delivery
from bms_notification.domains.notification import mail_constants as mail
from bms_notification.domains.notification import notice_constants as notice
from bms_notification.domains.notification import public
from bms_notification.domains.notification import sms_constants as sms
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3407)


class TestDeliveryConstants(ServiceUnitCase):
    """外发公共常量（状态四态 / 限长 / 作业类型）。"""

    def test_status_closed_set_and_order(self) -> None:
        """日志状态只有四态且插入序固定（pending → success → failed → skipped）。"""
        assert list(delivery.DELIVERY_STATUSES) == ["pending", "success", "failed", "skipped"]
        assert delivery.DELIVERY_STATUS_PENDING == "pending"
        assert delivery.DELIVERY_STATUS_SKIPPED == "skipped"

    def test_limits_and_job_types(self) -> None:
        """错误摘要 / 幂等键上限与两条作业类型（与平台清单一致）。"""
        assert delivery.DELIVERY_ERROR_MAX_LENGTH == 512
        assert delivery.DELIVERY_IDEMPOTENCY_KEY_MAX_LENGTH == 128
        assert delivery.DELIVERY_ATTEMPTS_DEFAULT == 0
        assert delivery.MAIL_LOG_CHANNEL == "smtp"
        assert delivery.MAIL_JOB_TYPE == "notification.mail.send"
        assert delivery.SMS_JOB_TYPE == "notification.sms.send"

    def test_template_byte_limits_match_render_limits(self) -> None:
        """渲染输出上限与模板正文上限同口径（邮件 60000 / 短信 2000 字节）。"""
        assert delivery.MAIL_TEMPLATE_CONTENT_MAX_BYTES == 60000
        assert delivery.MAIL_RENDER_MAX_BYTES == delivery.MAIL_TEMPLATE_CONTENT_MAX_BYTES
        assert delivery.SMS_TEMPLATE_CONTENT_MAX_BYTES == 2000
        assert delivery.SMS_RENDER_MAX_BYTES == delivery.SMS_TEMPLATE_CONTENT_MAX_BYTES
        assert delivery.MAIL_SUBJECT_MAX_LENGTH == 256


class TestMailConstants(ServiceUnitCase):
    """邮件模板常量（状态 / 来源 / code 规则 / 字段上限）。"""

    def test_status_and_source_values(self) -> None:
        """状态两态与来源两值固定（来源用于列表区分租户行与内置默认）。"""
        assert list(mail.MAIL_TEMPLATE_STATUSES) == ["enabled", "disabled"]
        assert mail.MAIL_TEMPLATE_SOURCE_TENANT == "tenant"
        assert mail.MAIL_TEMPLATE_SOURCE_BUILTIN == "builtin"

    def test_code_pattern_accepts_and_rejects(self) -> None:
        """code 规则：小写字母开头、2~64 位，允许点分 / 下划线 / 连字符。"""
        pattern = re.compile(mail.MAIL_TEMPLATE_CODE_PATTERN)

        assert pattern.fullmatch("approval_todo")
        assert pattern.fullmatch("biz.order.paid")
        assert pattern.fullmatch("a1")

        assert pattern.fullmatch("A1") is None
        assert pattern.fullmatch("1a") is None
        assert pattern.fullmatch("a") is None

    def test_field_limits(self) -> None:
        """名称 / 备注 / 主题 / 正文字节上限。"""
        assert mail.MAIL_TEMPLATE_NAME_MAX_LENGTH == 128
        assert mail.MAIL_TEMPLATE_REMARK_MAX_LENGTH == 255
        assert mail.MAIL_TEMPLATE_SUBJECT_MAX_LENGTH == 256
        assert mail.MAIL_TEMPLATE_CONTENT_MAX_BYTES == 60000


class TestNoticeConstants(ServiceUnitCase):
    """公告常量（三态 / 三动作 / 事件名 / 选项集 / 默认值）。"""

    def test_statuses_and_actions_are_frozen_closed_sets(self) -> None:
        """状态与动作是不可变闭集，且顺序即展示序。"""
        assert list(notice.NOTICE_STATUSES) == ["draft", "published", "offline"]
        assert list(notice.NOTICE_ACTIONS) == ["published", "updated", "offline"]
        with pytest.raises(TypeError):
            notice.NOTICE_STATUSES.add("archived")  # pyright: ignore[reportAttributeAccessIssue]

    def test_event_name_and_option_sets(self) -> None:
        """事件名与两个可增长选项集标识（值域只在清单维护）。"""
        assert notice.NOTICE_EVENT == "sys.notice.published"
        assert notice.NOTICE_TYPE_OPTION_SET == "bms.notice.type"
        assert notice.NOTICE_PRIORITY_OPTION_SET == "bms.notice.priority"

    def test_defaults_are_option_set_members(self) -> None:
        """默认类型 / 优先级落在选项集缺省项上（创建时不需要显式传）。"""
        assert notice.NOTICE_TYPE_DEFAULT == "system"
        assert notice.NOTICE_PRIORITY_DEFAULT == "normal"


class TestSmsConstants(ServiceUnitCase):
    """短信常量（渠道 / 场景 / 内置模板 code / 限长）。"""

    def test_channels_and_scenes(self) -> None:
        """渠道二选一、场景三值，场景缺省为通知。"""
        assert list(sms.SMS_CHANNELS) == ["aliyun", "tencent"]
        assert list(sms.SMS_SCENES) == ["code", "alert", "notify"]
        assert sms.SMS_SCENE_DEFAULT == sms.SMS_SCENE_NOTIFY
        assert sms.SMS_SCENE_OPTION_SET == "bms.sms.scene"

    def test_builtin_template_codes_and_statuses(self) -> None:
        """内置事务性模板两个 code 与状态两态。"""
        assert sms.SMS_TEMPLATE_CODE_CAPTCHA == "sms_captcha"
        assert sms.SMS_TEMPLATE_CODE_PASSWORD_RESET == "sms_password_reset"
        assert list(sms.SMS_TEMPLATE_STATUSES) == ["enabled", "disabled"]

    def test_field_limits(self) -> None:
        """名称 / 备注 / 厂商模板 ID / 正文字节上限。"""
        assert sms.SMS_TEMPLATE_NAME_MAX_LENGTH == 128
        assert sms.SMS_TEMPLATE_REMARK_MAX_LENGTH == 255
        assert sms.SMS_TEMPLATE_PROVIDER_MAX_LENGTH == 64
        assert sms.SMS_TEMPLATE_CONTENT_MAX_BYTES == 2000


class TestPublicExports(ServiceUnitCase):
    """域公共出口：导出面完整且与源模块同一对象（不是副本）。"""

    def test_export_symbols_are_same_objects(self) -> None:
        """关键符号与源模块同一对象（改一处即全生效，避免「同名副本」漂移）。"""
        assert public.MAIL_JOB_TYPE is delivery.MAIL_JOB_TYPE
        assert public.SMS_JOB_TYPE is delivery.SMS_JOB_TYPE
        assert public.NOTICE_STATUSES is notice.NOTICE_STATUSES
        assert public.NOTICE_ACTIONS is notice.NOTICE_ACTIONS
        assert public.SMS_CHANNELS is sms.SMS_CHANNELS
        assert public.SMS_SCENES is sms.SMS_SCENES
        assert public.SMS_TEMPLATE_CODE_CAPTCHA is sms.SMS_TEMPLATE_CODE_CAPTCHA

    def test_notification_types_reexported(self) -> None:
        """通知类型与基座同一份定义（四类闭集）。"""
        assert public.NOTIFICATION_TYPES is NOTIFICATION_TYPES
        assert public.NOTIFICATION_TYPE_APPROVAL == NOTIFICATION_TYPE_APPROVAL
        assert len(NOTIFICATION_TYPES) == 4

    def test_export_surface_matches_all(self) -> None:
        """`__all__` 列出的符号全部可解析（漏一个即为 D2 出口缺陷）。"""
        assert len(public.__all__) == 14
        for name in public.__all__:
            assert getattr(public, name) is not None
