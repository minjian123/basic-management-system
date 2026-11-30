"""i18n 附表登记台账（Kiwi 2906）。

为什么钉住：台账是「哪些表挂 i18n 附表」的唯一代码侧事实源，护栏脚本按它断言模型层每张
`*_i18n` 表都已登记且文案列一致。两处口径错了就漏表：
① 平台台账只登记归属 platform 的表；服务自有附表必须经 `register_i18n_attachments()` 在装载期追加，
   基座不得直接引用他人服务库表名；
② `landed` / `pending` 必须能分辨——`pending` 的文案列是与任务约定的**预期列**，建表时要回填。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.i18n.attachments import (
    ATTACHMENT_LANDED,
    ATTACHMENT_PENDING,
    I18N_ATTACHMENTS,
    MID_COLUMN,
    I18nAttachment,
    all_attachments,
    landed_attachments,
    pending_attachments,
    register_i18n_attachments,
    reset_i18n_attachments,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2906)


def _service_attachment(status: str = ATTACHMENT_PENDING) -> I18nAttachment:
    """构造一条服务自有附表登记项（表名不与平台台账冲突）。

    Args:
        status: 落地状态。

    Returns:
        I18nAttachment: 登记项。
    """
    return I18nAttachment(
        table="sys_notice_i18n",
        owner_table="sys_notice",
        text_columns=ConcurrentStableList(("title", "content")),
        status=status,
        owner_task="通知公告",
    )


class _AttachmentCase(UnitCase):
    """公共前置：每例清空服务注册表，避免用例间串味。"""

    async def setup_layer(self) -> None:
        """清空服务注册表。"""
        await super().setup_layer()
        reset_i18n_attachments()

    async def cleanup_layer(self) -> None:
        """收尾同样清空（不影响平台常量）。"""
        reset_i18n_attachments()
        await super().cleanup_layer()


class TestPlatformLedger(_AttachmentCase):
    """平台台账常量：内容与形状。"""

    def test_registers_nine_platform_tables(self) -> None:
        """九张平台侧附表已登记（新增附表须同步登记，否则护栏脚本漏判）。"""
        assert len(I18N_ATTACHMENTS) == 9

    def test_entries_carry_owner_and_columns(self) -> None:
        """每条都带主表与文案列（多列附表如帮助文章有 title + content）；归属列固定 `mid`，不再逐表登记。"""
        article = I18N_ATTACHMENTS["sys_help_article_i18n"]

        assert article.owner_table == "sys_help_article"
        assert MID_COLUMN == "mid"
        assert not hasattr(article, "key_column")
        assert list(article.text_columns) == ["title", "content"]
        assert article.status == ATTACHMENT_LANDED

    def test_all_platform_entries_are_landed(self) -> None:
        """平台台账当前全部已落库（无待落地项）。"""
        assert all(item.status == ATTACHMENT_LANDED for item in I18N_ATTACHMENTS.values())


class TestServiceRegistry(_AttachmentCase):
    """服务装载期追加登记。"""

    def test_register_appends_after_platform(self) -> None:
        """服务项追加在平台项之后（完整台账顺序稳定）。"""
        register_i18n_attachments(ConcurrentStableList((_service_attachment(),)))

        merged = all_attachments()

        assert len(merged) == 10
        assert list(merged)[-1] == "sys_notice_i18n"
        assert "sys_notice_i18n" not in I18N_ATTACHMENTS

    def test_register_is_idempotent_per_table(self) -> None:
        """同表重复登记不产生重复项（以最后一次为准）。"""
        register_i18n_attachments(ConcurrentStableList((_service_attachment(),)))
        register_i18n_attachments(ConcurrentStableList((_service_attachment(status=ATTACHMENT_LANDED),)))

        merged = all_attachments()

        assert len(merged) == 10
        assert merged["sys_notice_i18n"].status == ATTACHMENT_LANDED

    def test_reset_clears_service_entries_only(self) -> None:
        """复位只清服务项，平台常量不受影响。"""
        register_i18n_attachments(ConcurrentStableList((_service_attachment(),)))

        reset_i18n_attachments()

        assert len(all_attachments()) == 9
        assert len(I18N_ATTACHMENTS) == 9


class TestStatusFilters(_AttachmentCase):
    """按落地状态过滤。"""

    def test_landed_filter_excludes_pending(self) -> None:
        """待落地项不进已落库清单。"""
        register_i18n_attachments(ConcurrentStableList((_service_attachment(),)))

        landed = landed_attachments()

        assert len(landed) == 9
        assert all(item.status == ATTACHMENT_LANDED for item in landed)

    def test_pending_filter_picks_service_item(self) -> None:
        """待落地清单只含 pending 项。"""
        assert not pending_attachments()

        register_i18n_attachments(ConcurrentStableList((_service_attachment(),)))

        pending = pending_attachments()
        assert len(pending) == 1
        assert pending[0].table == "sys_notice_i18n"

    def test_landed_service_entry_leaves_pending_empty(self) -> None:
        """服务项已落库时待落地清单仍为空。"""
        register_i18n_attachments(ConcurrentStableList((_service_attachment(status=ATTACHMENT_LANDED),)))

        assert not pending_attachments()
        assert len(landed_attachments()) == 10
