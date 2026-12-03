"""通知服务自有 i18n 附表登记：两条登记项与装载期幂等注册。

服务自有附表不进基座常量（基座不引用他人服务库表名），而是在装载期追加到完整台账；
台账是护栏与文档一致性校验的输入，登记项写错（表名 / 文案列）会让「多语言附表漏翻」永远查不出来。
"""

from __future__ import annotations

import pytest

from bms_core.i18n.attachments import ATTACHMENT_LANDED, all_attachments
from bms_notification.domains.notification.i18n_attachments import (
    NOTICE_I18N_ATTACHMENTS,
    register_notice_i18n_attachments,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3411)


class TestDeclarations(ServiceUnitCase):
    """两条登记项的字段。"""

    def test_notice_attachment(self) -> None:
        """公告附表：归属 `sys_notice`，文案列为标题 + 正文。"""
        item = NOTICE_I18N_ATTACHMENTS[0]

        assert (item.table, item.owner_table) == ("sys_notice_i18n", "sys_notice")
        assert list(item.text_columns) == ["title", "content"]
        assert item.status == ATTACHMENT_LANDED
        assert item.owner_task == "07_02 公告管理"

    def test_mail_template_attachment(self) -> None:
        """邮件模板附表：归属 `sys_mail_template`，文案列为主题 + 正文。"""
        item = NOTICE_I18N_ATTACHMENTS[1]

        assert (item.table, item.owner_table) == ("sys_mail_template_i18n", "sys_mail_template")
        assert list(item.text_columns) == ["subject", "content"]
        assert item.owner_task == "07_03 邮件与短信通知"


class TestRegistration(ServiceUnitCase):
    """装载期注册（幂等）。"""

    def test_registered_into_ledger(self) -> None:
        """导入即注册：两张附表出现在完整台账里，且归属表未被覆盖。"""
        tables = all_attachments()

        assert tables["sys_notice_i18n"].owner_table == "sys_notice"
        assert tables["sys_mail_template_i18n"].owner_table == "sys_mail_template"

    def test_repeat_registration_is_noop(self) -> None:
        """重复登记不报错也不产生第二条（装载多次仍只有一项）。"""
        register_notice_i18n_attachments()
        register_notice_i18n_attachments()

        assert all_attachments()["sys_notice_i18n"].table == "sys_notice_i18n"
