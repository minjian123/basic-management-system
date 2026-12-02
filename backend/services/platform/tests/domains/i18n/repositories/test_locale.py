"""语言清单仓储（Kiwi 3227）：分页筛选、按键取（大小写不敏感）、计数、语言包存在性、默认标记。

`sys_i18n_locale` 在**租户库**，初始化通道已播种 `zh-CN`（默认）与 `en-US` 两行。故：
- 语言标识用命名空间派生 IETF 私有码（`qab-a1b2` 形态）隔离，不动种子行；
- `clear_default` 会改**所有人**的默认标记，用例真执行后立即 `rollback`（覆盖源码行、不留痕迹）；
- 「启用数」「是否有语言包」都是全表口径，断言只用「包含性 / 相对增量」。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.i18n import SysI18nLocale
from bms_platform.domains.i18n.repositories.locale import LocaleRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3227)


def _now() -> datetime:
    """当前 UTC 时间（naive，与仓储 `update_checked` / `clear_default` 入参一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


class TestLocaleRepositoryPage(PlatformTenantDbCase):
    """分页筛选（关键字 / 状态 / 回收站视图）。"""

    async def test_keyword_filters_own_row(self) -> None:
        """关键字匹配标识或名称，收敛到自己那行。"""
        locale = await self.create_locale(suffix="repo-kw")
        repo = LocaleRepository(self.session)

        by_code, _ = await repo.page_filtered(page=1, size=10, keyword=locale.code)

        assert [int(row.id) for row in by_code] == [int(locale.id)]

    async def test_status_filter_and_ordering(self) -> None:
        """状态精确过滤，排序按 sort 再按标识升序。"""
        locale = await self.create_locale(suffix="repo-status", status="disabled", sort=7)
        repo = LocaleRepository(self.session)

        rows, _ = await repo.page_filtered(page=1, size=100, status="disabled")
        keys = [(row.sort, row.code) for row in rows]

        assert int(locale.id) in [int(row.id) for row in rows]
        assert keys == sorted(keys)

    async def test_include_deleted_shows_trash_rows(self) -> None:
        """回收站视图能看到软删行。"""
        locale = await self.create_locale(suffix="repo-trash")
        repo = LocaleRepository(self.session)
        await repo.soft_delete(int(locale.id))
        await self.session.commit()

        visible, _ = await repo.page_filtered(page=1, size=10, keyword=locale.code)
        with_deleted, _ = await repo.page_filtered(page=1, size=10, keyword=locale.code, include_deleted=True)

        assert not visible
        assert [int(row.id) for row in with_deleted] == [int(locale.id)]


class TestLocaleRepositoryLookup(PlatformTenantDbCase):
    """按键取与计数与语言包存在性。"""

    async def test_get_by_code_is_case_insensitive(self) -> None:
        """按标识取大小写不敏感（入参首尾空白也归一）。"""
        locale = await self.create_locale(suffix="repo-case")
        repo = LocaleRepository(self.session)

        hit = await repo.get_by_code(f"  {locale.code.upper()}  ")

        assert hit is not None
        assert int(hit.id) == int(locale.id)
        assert await repo.get_by_code(self.locale_code("repo-absent")) is None

    async def test_count_enabled_includes_seeds(self) -> None:
        """启用数包含种子两行（全表口径，只断言下界）。"""
        await self.create_locale(suffix="repo-count")

        assert await LocaleRepository(self.session).count_enabled() >= 2

    async def test_has_messages_by_locale(self) -> None:
        """是否存在语言包行：造了文案的语言为真、没造为假。"""
        with_messages = await self.create_locale(suffix="repo-msg")
        empty = await self.create_locale(suffix="repo-nomsg")
        await self.create_message(msg_key=f"{self.slug('repo-locale')}.page.title", locale=with_messages.code)
        repo = LocaleRepository(self.session)

        assert await repo.has_messages(with_messages.code) is True
        assert await repo.has_messages(empty.code) is False

    async def test_clear_default_marks_others_false(self) -> None:
        """清默认标记：其它行的默认位被置假（真执行后立即回滚，不污染种子行）。"""
        repo = LocaleRepository(self.session)
        now = _now()

        await repo.clear_default(exclude_id=None, now=now)
        rows, _ = await repo.page_filtered(page=1, size=200, status="enabled")
        defaults = [row.code for row in rows if row.is_default]
        await self.session.rollback()

        assert not defaults

    async def test_clear_default_can_exclude_one_row(self) -> None:
        """清默认标记可排除指定主键：被排除的行不受影响（同样回滚收尾）。"""
        locale = await self.create_locale(suffix="repo-clear")
        code, item_id = locale.code, int(locale.id)
        repo = LocaleRepository(self.session)

        await repo.clear_default(exclude_id=item_id, now=_now())
        rows, _ = await repo.page_filtered(page=1, size=200, status="enabled")
        defaults = [row.code for row in rows if row.is_default]
        await self.session.rollback()

        assert code not in defaults


class TestLocaleRepositoryWrite(PlatformTenantDbCase):
    """乐观锁更新。"""

    async def test_update_checked_bumps_version(self) -> None:
        """版本匹配时更新成功并 +1。"""
        locale = await self.create_locale(suffix="repo-upd")
        expected = int(locale.version)
        repo = LocaleRepository(self.session)

        updated = await repo.update_checked(int(locale.id), expected_version=expected, now=_now(), name="改名")
        await self.session.commit()
        row = await self.session.get(SysI18nLocale, int(locale.id), populate_existing=True)

        assert updated is True
        assert row is not None
        assert row.name == "改名"
        assert row.version == expected + 1

    async def test_update_checked_rejects_stale_and_deleted(self) -> None:
        """版本不匹配与行已软删都返回 False。"""
        locale = await self.create_locale(suffix="repo-stale")
        repo = LocaleRepository(self.session)

        stale = await repo.update_checked(
            int(locale.id), expected_version=int(locale.version) + 5, now=_now(), name="并发"
        )
        await repo.soft_delete(int(locale.id))
        await self.session.commit()
        deleted = await repo.update_checked(
            int(locale.id), expected_version=int(locale.version), now=_now(), name="已删"
        )

        assert stale is False
        assert deleted is False

    async def test_page_returns_tuple_of_list_and_total(self) -> None:
        """分页返回（记录, 总数）二元组且记录是插入序集合类。"""
        rows, total = await LocaleRepository(self.session).page_filtered(page=1, size=5)

        assert isinstance(rows, ConcurrentStableList)
        assert isinstance(total, int)
        assert len(list(rows)) <= 5
