"""通知域接口契约：字段边界、默认值与闭集校验（四个契约模块）。

契约是 API 的第一道闸：闭集（邮件 / 短信模板状态、公告状态、发送状态）与长度边界在这里拦住，
漏一条就会把非法值送进库或送进厂商接口。本文件逐模块锁边界，运行期语义由端点 / 服务用例覆盖。
"""

# 本文件用 `ConcurrentStableDict` 拼装请求体再交给 pydantic（关键字展开的形状由模型定），
# 故放开实参与调用判定。
# pyright: reportArgumentType=false, reportCallIssue=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_notification.domains.notification.schemas.internal_send import InternalSendRequest, InternalSendResult
from bms_notification.domains.notification.schemas.mail import (
    MailLogItem,
    MailSendRequest,
    MailTemplateCreateRequest,
    MailTemplateListItem,
    MailTemplatePreviewRequest,
    MailTemplateTestRequest,
    MailTemplateUpdateRequest,
)
from bms_notification.domains.notification.schemas.notice import (
    NoticeCreateRequest,
    NoticeDetail,
    NoticeExpireRequest,
    NoticeListItem,
    NoticeReadStats,
    NoticeTextInput,
    NoticeUpdateRequest,
)
from bms_notification.domains.notification.schemas.sms import (
    SmsLogItem,
    SmsSendRequest,
    SmsTemplateCreateRequest,
    SmsTemplateDetail,
    SmsTemplateUpdateRequest,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3430)


def _titles(count: int) -> ConcurrentStableList[str]:
    """造 `count` 个厂商参数名。

    Args:
        count: 数量。

    Returns:
        ConcurrentStableList[str]: 参数名清单。
    """
    return ConcurrentStableList(f"k{index}" for index in range(count))


class TestInternalSend(ServiceUnitCase):
    """内部发送契约（服务间调用面）。"""

    def test_defaults(self) -> None:
        """标题 / 正文 / 参数默认空，事务性消息默认跳过渠道开关。"""
        req = InternalSendRequest(channel="email", recipient="a@example.com")

        assert (req.title, req.content, req.html) == ("", "", False)
        assert req.transactional is True
        assert len(req.params) == 0

    def test_channel_closed_set(self) -> None:
        """渠道只能是 email / sms。"""
        assert InternalSendRequest(channel="sms", recipient="13800000000").channel == "sms"
        with pytest.raises(ValidationError) as exc:
            InternalSendRequest(channel="push", recipient="x")

        assert "内部发送渠道非法" in str(exc.value)

    def test_recipient_and_idempotency_bounds(self) -> None:
        """收件地址非空且 ≤255，幂等键 ≤128。"""
        with pytest.raises(ValidationError):
            InternalSendRequest(channel="email", recipient="")
        with pytest.raises(ValidationError):
            InternalSendRequest(channel="email", recipient="a" * 256)
        with pytest.raises(ValidationError):
            InternalSendRequest(channel="email", recipient="a", idempotency_key="k" * 129)

    def test_result_requires_log_id(self) -> None:
        """结果必带发送记录主键（前端据此查记录）。"""
        result = InternalSendResult(log_id="123", status="pending")

        assert str(result.log_id) == "123"


class TestMailContracts(ServiceUnitCase):
    """邮件契约（模板 code 形态 / 状态闭集 / 发送记录状态）。"""

    def test_template_code_pattern_and_status(self) -> None:
        """code 须小写字母开头 2~64 位；状态两态。"""
        ok = MailTemplateCreateRequest(code="ab", name="x", i18n={"zh-CN": {"subject": "s", "content": "c"}})
        assert ok.status == "enabled"

        with pytest.raises(ValidationError):
            MailTemplateCreateRequest(code="Bad", name="x", i18n={"zh-CN": {"subject": "s", "content": "c"}})
        with pytest.raises(ValidationError):
            MailTemplateCreateRequest(
                code="ab", name="x", status="weird", i18n={"zh-CN": {"subject": "s", "content": "c"}}
            )

    def test_update_all_optional_but_status_closed(self) -> None:
        """编辑全字段可选；显式非法状态仍拒（None 表示不改）。"""
        empty = MailTemplateUpdateRequest()

        assert empty.name is None and empty.status is None
        assert MailTemplateUpdateRequest(status="disabled").status == "disabled"
        with pytest.raises(ValidationError):
            MailTemplateUpdateRequest(status="weird")

    def test_send_request_defaults(self) -> None:
        """发送默认非事务性（跳过渠道开关的行为要显式声明）。"""
        req = MailSendRequest(template_code="approval_todo")

        assert req.transactional is False
        assert len(req.params) == 0
        assert req.recipient is None

    def test_log_item_status_and_attempts(self) -> None:
        """记录状态闭集、尝试次数非负。"""
        item = MailLogItem(
            id="1",
            channel="smtp",
            status="success",
            attempts=2,
            created_at="2026-12-03T10:00:00",
        )
        assert item.recipient is None

        with pytest.raises(ValidationError):
            MailLogItem(id="1", channel="smtp", status="weird", attempts=0, created_at="2026-12-03T10:00:00")
        with pytest.raises(ValidationError):
            MailLogItem(id="1", channel="smtp", status="success", attempts=-1, created_at="2026-12-03T10:00:00")

    def test_list_item_builtin_has_no_id(self) -> None:
        """内置默认为无主键行（编辑入口据此禁用）。"""
        item = MailTemplateListItem(code="approval_todo", name="x", status="enabled", source="builtin", subject="s")

        assert item.id is None
        assert item.updated_at is None

    def test_preview_and_test_payloads(self) -> None:
        """预览按 code（形态校验）；渲染测试参数默认空。"""
        assert MailTemplatePreviewRequest(code="approval_todo").params == {}

        with pytest.raises(ValidationError):
            MailTemplatePreviewRequest(code="Bad")
        with pytest.raises(ValidationError):
            MailTemplateTestRequest(locale="x" * 17)


class TestNoticeContracts(ServiceUnitCase):
    """公告契约（多语言必填 / 空值校验 / 状态闭集 / 扫描上限）。"""

    def test_create_requires_i18n_and_defaults(self) -> None:
        """多语言必填；类型 / 优先级 / 直接发布有默认值。"""
        req = NoticeCreateRequest(i18n={"zh-CN": {"title": "t"}})

        assert req.type == "system"
        assert req.priority == "normal"
        assert req.publish is True

        with pytest.raises(ValidationError):
            NoticeCreateRequest()

    def test_text_input_bounds(self) -> None:
        """单语言标题非空且 ≤256；正文 ≤60000。"""
        with pytest.raises(ValidationError):
            NoticeTextInput(title="")
        with pytest.raises(ValidationError):
            NoticeTextInput(title="t" * 257)

    def test_update_rejects_blank_type_and_priority(self) -> None:
        """编辑时显式传空串即拒（值域由选项集复核）。"""
        with pytest.raises(ValidationError):
            NoticeUpdateRequest(type="   ")
        with pytest.raises(ValidationError):
            NoticeUpdateRequest(priority="")

        assert NoticeUpdateRequest().type is None

    def test_list_item_status_closed_set(self) -> None:
        """列表行状态闭集（前后端状态渲染同源）。"""
        with pytest.raises(ValidationError):
            NoticeListItem(
                id="1",
                title="t",
                type="system",
                priority="normal",
                is_top=False,
                status="archived",
                publish_at="2026-12-03T10:00:00",
                created_at="2026-12-03T10:00:00",
                updated_at="2026-12-03T10:00:00",
            )

    def test_detail_defaults(self) -> None:
        """详情正文默认空、多语言映射默认不返回（普通用户视角）。"""
        detail = NoticeDetail(
            id="1",
            title="t",
            type="system",
            priority="normal",
            is_top=False,
            status="published",
            publish_at="2026-12-03T10:00:00",
            created_at="2026-12-03T10:00:00",
            updated_at="2026-12-03T10:00:00",
        )

        assert detail.content == ""
        assert detail.i18n is None

    def test_stats_non_negative(self) -> None:
        """统计三项非负（未读由服务层夹到 0）。"""
        stats = NoticeReadStats(notice_id="1", audience_count=5, read_count=2, unread_count=3)

        assert stats.unread_count == 3
        with pytest.raises(ValidationError):
            NoticeReadStats(notice_id="1", audience_count=-1, read_count=0, unread_count=0)

    def test_expire_limit_bounds(self) -> None:
        """单批上限 1~1000，缺省 200。"""
        assert NoticeExpireRequest().limit == 200

        with pytest.raises(ValidationError):
            NoticeExpireRequest(limit=0)
        with pytest.raises(ValidationError):
            NoticeExpireRequest(limit=1001)


class TestSmsContracts(ServiceUnitCase):
    """短信契约（渠道 / 场景 / 状态 / 厂商参数名）。"""

    def test_create_defaults_and_closed_sets(self) -> None:
        """渠道缺省阿里云、场景缺省通知、状态缺省启用。"""
        req = SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文")

        assert (req.channel, req.scene, req.status) == ("aliyun", "notify", "enabled")

        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文", channel="wechat")
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文", scene="unknown")
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文", status="weird")

    def test_code_bounds(self) -> None:
        """code 至少 2 位且小写字母开头。"""
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="a", name="x", content="正文")
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="Ab", name="x", content="正文")

    def test_provider_param_keys(self) -> None:
        """厂商参数名：≤20 个、非空、不重复。"""
        ok = SmsTemplateCreateRequest(
            code="sms_ab",
            name="x",
            content="正文",
            provider_param_keys=ConcurrentStableList(["code", " minutes "]),
        )
        assert list(ok.provider_param_keys) == ["code", "minutes"]

        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文", provider_param_keys=_titles(21))
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(
                code="sms_ab", name="x", content="正文", provider_param_keys=ConcurrentStableList([" "])
            )
        with pytest.raises(ValidationError):
            SmsTemplateCreateRequest(
                code="sms_ab",
                name="x",
                content="正文",
                provider_param_keys=ConcurrentStableList(["code", "code"]),
            )

    def test_update_optional_and_closed(self) -> None:
        """编辑全可选；非法场景 / 状态仍拒。"""
        assert SmsTemplateUpdateRequest().content is None
        with pytest.raises(ValidationError):
            SmsTemplateUpdateRequest(scene="unknown")
        with pytest.raises(ValidationError):
            SmsTemplateUpdateRequest(status="weird")

    def test_send_and_log_contracts(self) -> None:
        """发送 code 至少 2 位；记录状态闭集。"""
        with pytest.raises(ValidationError):
            SmsSendRequest(template_code="a")
        with pytest.raises(ValidationError):
            SmsLogItem(id="1", channel="aliyun", status="weird", attempts=0, created_at="2026-12-03T10:00:00")

    def test_detail_defaults(self) -> None:
        """详情正文默认空、厂商参数顺序默认空清单。"""
        detail = SmsTemplateDetail(
            code="sms_ab", name="x", channel="aliyun", scene="code", status="enabled", source="tenant"
        )

        assert detail.content == ""
        assert len(detail.provider_param_keys) == 0
        assert detail.provider_template_id is None


class TestExplicitValidValues(ServiceUnitCase):
    """显式传合法值：校验器的「通过」分支（缺省值不触发校验）。"""

    def test_mail_status_enabled(self) -> None:
        """邮件模板显式 enabled 通过校验。"""
        req = MailTemplateCreateRequest(
            code="ab", name="x", status="enabled", i18n={"zh-CN": {"subject": "s", "content": "c"}}
        )

        assert req.status == "enabled"

    def test_notice_update_explicit_values(self) -> None:
        """公告编辑显式类型 / 优先级通过校验。"""
        req = NoticeUpdateRequest(type="policy", priority="high")

        assert (req.type, req.priority) == ("policy", "high")

    def test_sms_status_enabled(self) -> None:
        """短信模板新建与编辑显式 enabled 通过校验。"""
        created = SmsTemplateCreateRequest(code="sms_ab", name="x", content="正文", status="enabled")
        updated = SmsTemplateUpdateRequest(status="enabled")

        assert (created.status, updated.status) == ("enabled", "enabled")
