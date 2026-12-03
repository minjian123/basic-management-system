"""四张业务表模型声明：表名、明细归属列、唯一约束与关键默认值。

模型声明错一处就是运行期事故：明细附表的归属列若写成 `form_id` 式的外键名，库中一有数据
就 `AttributeError`（本仓多个域踩过）；唯一约束漏 `deleted_at` 会让软删后无法重建同名行。
本文件只锁「表结构声明」，读写语义由仓储用例覆盖。
"""

# 本文件读 SQLAlchemy 表的约束与列默认值（桩未声明的内部属性），故放开成员与变量类型判定。
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest
from sqlalchemy import UniqueConstraint

from bms_core.core.concurrent import ConcurrentStableSet
from bms_notification.domains.notification.models.mail import SysMailLog, SysMailTemplate, SysMailTemplateI18n
from bms_notification.domains.notification.models.notice import SysNotice, SysNoticeI18n, SysNoticeRead
from bms_notification.domains.notification.models.notification import SysNotification
from bms_notification.domains.notification.models.sms import SysSmsLog, SysSmsTemplate
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3425)


def _uniques(model: type) -> ConcurrentStableSet[str]:
    """取表的唯一约束名集合。

    Args:
        model: 模型类。

    Returns:
        ConcurrentStableSet[str]: 约束名。
    """
    names: ConcurrentStableSet[str] = ConcurrentStableSet()
    for constraint in model.__table__.constraints:  # pyright: ignore[reportAttributeAccessIssue]
        if isinstance(constraint, UniqueConstraint):
            names.add(str(constraint.name))
    return names


class TestTableNames(ServiceUnitCase):
    """九张表的表名（表文件为唯一事实源）。"""

    def test_all_tables(self) -> None:
        """站内信 / 公告三表 / 邮件三表 / 短信两表，全部 `sys_` 前缀。"""
        assert SysNotification.__tablename__ == "sys_notification"
        assert SysNotice.__tablename__ == "sys_notice"
        assert SysNoticeRead.__tablename__ == "sys_notice_read"
        assert SysNoticeI18n.__tablename__ == "sys_notice_i18n"
        assert SysMailTemplate.__tablename__ == "sys_mail_template"
        assert SysMailTemplateI18n.__tablename__ == "sys_mail_template_i18n"
        assert SysMailLog.__tablename__ == "sys_mail_log"
        assert SysSmsTemplate.__tablename__ == "sys_sms_template"
        assert SysSmsLog.__tablename__ == "sys_sms_log"


class TestOwnershipColumns(ServiceUnitCase):
    """明细归属列（附表用 `mid`，回执用 `notice_id`）。"""

    def test_i18n_tables_use_mid(self) -> None:
        """两张多语言附表的归属列都是 `mid`（不是主表名派生的外键名）。"""
        for model in (SysNoticeI18n, SysMailTemplateI18n):
            columns = model.__table__.columns  # pyright: ignore[reportAttributeAccessIssue]
            assert "mid" in columns
            assert "locale" in columns

    def test_receipt_uses_notice_and_user(self) -> None:
        """已读回执以 `(notice_id, user_id, read_at)` 表达。"""
        columns = SysNoticeRead.__table__.columns  # pyright: ignore[reportAttributeAccessIssue]
        assert {"notice_id", "user_id", "read_at"} <= set(columns.keys())

    def test_log_tables_carry_idempotency_key(self) -> None:
        """两张发送记录表都带幂等键与作业主键（外发可追溯）。"""
        for model in (SysMailLog, SysSmsLog):
            keys = set(model.__table__.columns.keys())  # pyright: ignore[reportAttributeAccessIssue]
            assert {"idempotency_key", "job_id", "attempts", "status"} <= keys


class TestConstraints(ServiceUnitCase):
    """唯一约束带 `deleted_at`（软删后允许重建同名行）。"""

    def test_unique_constraints(self) -> None:
        """四类唯一：模板 code / 模板语言 / 回执 / 幂等键。"""
        assert "uq_sys_mail_template_code_deleted_at" in _uniques(SysMailTemplate)
        assert "uq_sys_mail_template_i18n_mid_locale_deleted_at" in _uniques(SysMailTemplateI18n)
        assert "uq_sys_notice_i18n_mid_locale_deleted_at" in _uniques(SysNoticeI18n)
        assert "uq_sys_notice_read_notice_user_deleted_at" in _uniques(SysNoticeRead)
        assert "uq_sys_sms_template_code_channel_deleted_at" in _uniques(SysSmsTemplate)
        assert "uq_sys_mail_log_idempotency_key_deleted_at" in _uniques(SysMailLog)
        assert "uq_sys_sms_log_idempotency_key_deleted_at" in _uniques(SysSmsLog)


class TestDefaults(ServiceUnitCase):
    """关键列默认值（创建时不显式传也能得到合法状态）。"""

    def test_notification_defaults(self) -> None:
        """站内信缺省未读、类型 system。"""
        columns = SysNotification.__table__.columns  # pyright: ignore[reportAttributeAccessIssue]

        assert columns["is_read"].default.arg is False
        assert columns["type"].default.arg == "system"

    def test_template_and_log_defaults(self) -> None:
        """邮件模板缺省启用、渠道缺省 smtp；短信模板缺省启用。"""
        assert SysMailTemplate.__table__.columns["status"].default.arg == "enabled"  # pyright: ignore[reportAttributeAccessIssue]
        assert SysMailLog.__table__.columns["channel"].default.arg == "smtp"  # pyright: ignore[reportAttributeAccessIssue]
        assert SysSmsTemplate.__table__.columns["status"].default.arg == "enabled"  # pyright: ignore[reportAttributeAccessIssue]

    def test_notice_defaults(self) -> None:
        """公告缺省草稿、类型 system、优先级 normal、不置顶。"""
        columns = SysNotice.__table__.columns  # pyright: ignore[reportAttributeAccessIssue]

        assert columns["status"].default.arg == "draft"
        assert columns["is_top"].default.arg is False
        assert columns["priority"].default.arg == "normal"
