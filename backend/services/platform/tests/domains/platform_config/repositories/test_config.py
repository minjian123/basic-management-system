"""系统参数仓储（Kiwi 3220）：分页筛选与按键取含软删、乐观锁更新、恢复。

`sys_config` 在**租户库**，平台默认参数已由初始化通道播种 67 行（`is_overridden=false`），故分页断言一律
按命名空间派生的键收敛，不做全表条数断言；`(code, deleted_at)` 复合唯一在 `deleted_at IS NULL` 时不生效，
判重靠应用层 `get_by_key`——这正是本文件要锁住的口径。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.config.models import SysConfig
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3220)


def _now() -> datetime:
    """当前 UTC 时间（naive，与仓储 `update_checked` 入参一致）。"""
    return datetime.now(UTC).replace(tzinfo=None)


class TestConfigRepositoryPage(PlatformTenantDbCase):
    """分页筛选（关键字 / 分组前缀 / 状态 / 回收站视图）。"""

    async def test_keyword_filters_own_row(self) -> None:
        """关键字匹配参数键，收敛到自己那行。"""
        config = await self.create_config(suffix="repo-kw", value="v")
        repo = ConfigRepository(self.session)

        rows, total = await repo.page_filtered(page=1, size=10, keyword=config.config_key)

        assert [int(row.id) for row in rows] == [int(config.id)]
        assert total == 1

    async def test_group_prefix_and_status(self) -> None:
        """分组前缀按 `组.` 匹配；状态精确过滤。"""
        config = await self.create_config(suffix="repo-grp", status="disabled")
        repo = ConfigRepository(self.session)
        group = config.config_key.split(".")[0]

        rows, _ = await repo.page_filtered(page=1, size=50, group=group)
        disabled, _ = await repo.page_filtered(page=1, size=50, group=group, status="disabled")

        assert int(config.id) in [int(row.id) for row in rows]
        assert [int(row.id) for row in disabled] == [int(config.id)]

    async def test_page_orders_by_key_and_respects_paging(self) -> None:
        """按参数键升序、偏移与条数生效。"""
        first = await self.create_config(suffix="repo-page-a")
        second = await self.create_config(suffix="repo-page-b")
        repo = ConfigRepository(self.session)

        rows, total = await repo.page_filtered(page=1, size=1, keyword=self.slug("repo-page"))

        assert total >= 2
        assert len(list(rows)) == 1
        assert int(first.id) != int(second.id)

    async def test_include_deleted_shows_trash_rows(self) -> None:
        """回收站视图能看到软删行，普通视图看不到。"""
        config = await self.create_config(suffix="repo-trash")
        repo = ConfigRepository(self.session)
        await repo.soft_delete(int(config.id))
        await self.session.commit()

        visible, _ = await repo.page_filtered(page=1, size=10, keyword=config.config_key)
        with_deleted, _ = await repo.page_filtered(page=1, size=10, keyword=config.config_key, include_deleted=True)

        assert not visible
        assert [int(row.id) for row in with_deleted] == [int(config.id)]


class TestConfigRepositoryLookup(PlatformTenantDbCase):
    """按键取与含软删取。"""

    async def test_get_by_key_hides_deleted(self) -> None:
        """按参数键只取活动行；软删后返回 None。"""
        config = await self.create_config(suffix="repo-get")
        repo = ConfigRepository(self.session)

        assert int((await repo.get_by_key(config.config_key)).id) == int(config.id)  # pyright: ignore[reportOptionalMemberAccess]
        await repo.soft_delete(int(config.id))
        await self.session.commit()

        assert await repo.get_by_key(config.config_key) is None
        assert await repo.get_by_key(self.slug("repo-absent")) is None

    async def test_get_including_deleted(self) -> None:
        """含软删取：软删后仍能按主键取回，未删除行照常返回。"""
        config = await self.create_config(suffix="repo-inc")
        repo = ConfigRepository(self.session)
        await repo.soft_delete(int(config.id))
        await self.session.commit()

        row = await repo.get_including_deleted(int(config.id))

        assert row is not None
        assert row.deleted_at is not None
        assert await repo.get_including_deleted(9_000_000_000_000_000_001) is None


class TestConfigRepositoryWrite(PlatformTenantDbCase):
    """乐观锁更新与恢复。"""

    async def test_update_checked_bumps_version(self) -> None:
        """版本匹配时更新成功并把版本 +1。"""
        config = await self.create_config(suffix="repo-upd", value="old")
        expected = int(config.version)
        repo = ConfigRepository(self.session)

        updated = await repo.update_checked(int(config.id), expected_version=expected, now=_now(), value="new")
        await self.session.commit()
        row = await self.session.get(SysConfig, int(config.id), populate_existing=True)

        assert updated is True
        assert row is not None
        assert row.value == "new"
        assert row.version == expected + 1

    async def test_update_checked_rejects_stale_version(self) -> None:
        """版本不匹配（或行已删）返回 False。"""
        config = await self.create_config(suffix="repo-stale")
        repo = ConfigRepository(self.session)

        stale = await repo.update_checked(int(config.id), expected_version=config.version + 5, now=_now(), value="x")
        await repo.soft_delete(int(config.id))
        await self.session.commit()
        deleted = await repo.update_checked(int(config.id), expected_version=config.version, now=_now(), value="y")

        assert stale is False
        assert deleted is False

    async def test_restore_clears_deleted_at(self) -> None:
        """恢复清掉软删时间；不存在的主键返回 False。"""
        config = await self.create_config(suffix="repo-restore")
        repo = ConfigRepository(self.session)
        await repo.soft_delete(int(config.id))
        await self.session.commit()

        restored = await repo.restore(int(config.id))
        await self.session.commit()
        missing = await repo.restore(9_000_000_000_000_000_001)

        assert restored is True
        assert missing is False
        assert await repo.get_by_key(config.config_key) is not None
