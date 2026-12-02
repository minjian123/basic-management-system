"""语言包仓储（Kiwi 3228）：分页筛选（关键字 / 模块 / 语言 / 只看缺失 / 回收站）、按键取、乐观锁更新。

`sys_i18n_message` 在**租户库**，初始化通道已播种 584 行语言包（`zh-CN` / `en-US`）。故：文案 key 一律用
命名空间派生的「模块.页面.字段」形态隔离；「缺失」判定是 `value` 去空白为空（与前端派生口径一致）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.models.platform.i18n import SysI18nMessage
from bms_platform.domains.i18n.repositories.message import MessageRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3228)


def _now() -> datetime:
    """当前 UTC 时间（naive，与仓储 `update_checked` 入参一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


class TestMessageRepositoryPage(PlatformTenantDbCase):
    """分页筛选。"""

    async def test_keyword_and_module_prefix(self) -> None:
        """关键字匹配文案 key；模块前缀按 `模块.` 匹配。"""
        module = self.slug("repo-msg")
        await self.create_message(msg_key=f"{module}.page.title", value="标题")
        await self.create_message(msg_key=f"{module}.page.hint", value="提示")
        repo = MessageRepository(self.session)

        by_keyword, _ = await repo.page_filtered(page=1, size=10, keyword=f"{module}.page.title")
        by_module, _ = await repo.page_filtered(page=1, size=50, module=module)

        assert [row.msg_key for row in by_keyword] == [f"{module}.page.title"]
        assert len(list(by_module)) == 2

    async def test_locale_filter_is_case_insensitive(self) -> None:
        """语言过滤大小写不敏感（入参首尾空白归一）。"""
        module = self.slug("repo-case")
        await self.create_message(msg_key=f"{module}.page.title", locale="zh-CN")
        repo = MessageRepository(self.session)

        rows, _ = await repo.page_filtered(page=1, size=10, module=module, locale="  ZH-cn ")

        assert [row.msg_key for row in rows] == [f"{module}.page.title"]

    async def test_missing_only_matches_blank_values(self) -> None:
        """只看缺失：空白（空格 / 空串）算缺失，有文案的不算。"""
        module = self.slug("repo-missing")
        await self.create_message(msg_key=f"{module}.page.blank", value="")
        await self.create_message(msg_key=f"{module}.page.spaces", value="   ")
        await self.create_message(msg_key=f"{module}.page.filled", value="有文案")
        repo = MessageRepository(self.session)

        rows, _ = await repo.page_filtered(page=1, size=50, module=module, missing_only=True)

        assert {row.msg_key for row in rows} == {f"{module}.page.blank", f"{module}.page.spaces"}

    async def test_include_deleted_shows_trash_rows(self) -> None:
        """回收站视图含软删行。"""
        module = self.slug("repo-trash")
        message = await self.create_message(msg_key=f"{module}.page.title")
        repo = MessageRepository(self.session)
        await repo.soft_delete(int(message.id))
        await self.session.commit()

        visible, _ = await repo.page_filtered(page=1, size=10, module=module)
        with_deleted, _ = await repo.page_filtered(page=1, size=10, module=module, include_deleted=True)

        assert not visible
        assert [int(row.id) for row in with_deleted] == [int(message.id)]

    async def test_orders_by_key_then_locale(self) -> None:
        """排序：先文案 key 再语言，升序。"""
        module = self.slug("repo-order")
        await self.create_message(msg_key=f"{module}.page.b", locale="zh-CN")
        await self.create_message(msg_key=f"{module}.page.a", locale="zh-CN")

        rows, _ = await MessageRepository(self.session).page_filtered(page=1, size=10, module=module)
        keys = [(row.msg_key, row.locale) for row in rows]

        assert keys == sorted(keys)


class TestMessageRepositoryLookup(PlatformTenantDbCase):
    """按键取（含软删）与乐观锁更新。"""

    async def test_get_by_key_locale_hides_deleted(self) -> None:
        """按（key, locale）取活动行：命中返回、软删后 None。"""
        module = self.slug("repo-get")
        msg_key = f"{module}.page.title"
        message = await self.create_message(msg_key=msg_key, locale="zh-CN")
        repo = MessageRepository(self.session)

        hit = await repo.get_by_key_locale(msg_key, "ZH-cn")
        await repo.soft_delete(int(message.id))
        await self.session.commit()

        assert hit is not None
        assert int(hit.id) == int(message.id)
        assert await repo.get_by_key_locale(msg_key, "zh-CN") is None

    async def test_get_including_deleted(self) -> None:
        """含软删取：软删后仍能按主键取回。"""
        module = self.slug("repo-inc")
        message = await self.create_message(msg_key=f"{module}.page.title")
        repo = MessageRepository(self.session)
        await repo.soft_delete(int(message.id))
        await self.session.commit()

        row = await repo.get_including_deleted(int(message.id))

        assert row is not None
        assert row.deleted_at is not None
        assert await repo.get_including_deleted(9_000_000_000_000_000_004) is None

    async def test_update_checked_bumps_version(self) -> None:
        """版本匹配时更新成功并 +1；版本不匹配返回 False。"""
        module = self.slug("repo-upd")
        message = await self.create_message(msg_key=f"{module}.page.title", value="旧文案")
        expected = int(message.version)
        repo = MessageRepository(self.session)

        updated = await repo.update_checked(int(message.id), expected_version=expected, now=_now(), value="新文案")
        stale = await repo.update_checked(int(message.id), expected_version=expected, now=_now(), value="再改")
        await self.session.commit()
        row = await self.session.get(SysI18nMessage, int(message.id), populate_existing=True)

        assert updated is True
        assert stale is False
        assert row is not None
        assert row.value == "新文案"
        assert row.version == expected + 1
