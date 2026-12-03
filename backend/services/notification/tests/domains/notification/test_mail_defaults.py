"""内置邮件默认模板：只读清单、中英文两套文案与查找口径。

内置模板不物化种子行——读取先租户库、无同 code 行才回落本清单；因此清单本身必须是**不可变**的，
否则任何一次进程内修改都会让所有租户的默认文案跟着漂移。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_notification.domains.notification.mail_defaults import (
    BUILTIN_MAIL_TEMPLATES,
    MailTemplateDefault,
    find_builtin_mail_template,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3408)


class TestBuiltinCatalog(ServiceUnitCase):
    """内置清单的结构。"""

    def test_two_codes_in_insertion_order(self) -> None:
        """内置两条：审批待办 / 系统告警，插入序固定。"""
        assert list(BUILTIN_MAIL_TEMPLATES) == ["approval_todo", "system_alert"]

    def test_each_entry_has_zh_and_en(self) -> None:
        """每条都带中英文两套主题与正文，且主题含标题占位符。"""
        for default in BUILTIN_MAIL_TEMPLATES.values():
            assert set(default.i18n) == {"zh-CN", "en-US"}
            for texts in default.i18n.values():
                assert texts["subject"]
                assert "{{ title }}" in texts["subject"]
                assert "{{ content }}" in texts["content"]

    def test_entries_are_immutable(self) -> None:
        """清单与条目均不可变（改默认模板只能发版）。"""
        entry = BUILTIN_MAIL_TEMPLATES["approval_todo"]

        with pytest.raises(dataclasses.FrozenInstanceError):
            entry.name = "改名"  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(TypeError):
            entry.i18n["zh-CN"] = entry.i18n["en-US"]  # pyright: ignore[reportIndexIssue]

    def test_remark_marks_tenant_override(self) -> None:
        """备注写明「租户可覆盖」，避免运维误判为不可改。"""
        assert "租户可覆盖" in BUILTIN_MAIL_TEMPLATES["system_alert"].remark


class TestLookup(ServiceUnitCase):
    """按 code 查找。"""

    def test_hit_returns_entry(self) -> None:
        """命中返回同一条目（同一对象）。"""
        found = find_builtin_mail_template("approval_todo")

        assert found is BUILTIN_MAIL_TEMPLATES["approval_todo"]
        assert isinstance(found, MailTemplateDefault)

    def test_miss_returns_none(self) -> None:
        """未登记 code 返回 None（调用方据此抛 70301）。"""
        assert find_builtin_mail_template("not_registered") is None
