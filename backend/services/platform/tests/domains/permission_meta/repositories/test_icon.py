"""图标仓储（Kiwi 3210）：筛选清单、按码取、多语言读写。

`sys_icon` / `sys_icon_i18n` 在**租户库**（`TABLE_OWNERSHIP`），并在初始化通道里没有种子（实测 0 行），
故本文件全部行都是用例自造、断言可精确限定；图标码用 `slug()` 派生，避开并行 worker 撞键。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_platform.domains.permission_meta.repositories.icon import IconRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3210)


class TestIconRepository(PlatformTenantDbCase):
    """图标仓储（租户库）。"""

    async def test_list_filtered_without_filters_contains_own_row(self) -> None:
        """无过滤列示：主键升序且包含本用例造的行。"""
        icon = await self.create_icon(suffix="all")

        rows = await IconRepository(self.session).list_filtered()
        ids = [int(row.id) for row in rows]

        assert int(icon.id) in ids
        assert ids == sorted(ids)

    async def test_list_filtered_by_category_and_status(self) -> None:
        """分组与状态精确过滤：命中自己那行、不会带出另一分组的行。"""
        category = self.ns.code("cat")
        icon = await self.create_icon(suffix="cat", category=category)
        await self.create_icon(suffix="cat-off", category=category, status="disabled")
        await self.create_icon(suffix="other", category=self.ns.code("other"))
        repo = IconRepository(self.session)

        by_category = await repo.list_filtered(category=category)
        enabled = await repo.list_filtered(category=category, status="active")

        assert int(icon.id) in [int(row.id) for row in by_category]
        assert [int(row.id) for row in enabled] == [int(icon.id)]

    async def test_list_filtered_by_keyword_matches_code_name_and_tags(self) -> None:
        """关键字模糊匹配图标键 / 名称 / 标签三处。"""
        marker = self.slug("kw")
        icon = await self.create_icon(suffix="kw", name=f"名称-{marker}", tags=f"{marker}_tag")
        repo = IconRepository(self.session)

        by_code = await repo.list_filtered(keyword=marker)
        by_name = await repo.list_filtered(keyword=f"名称-{marker}")
        by_tags = await repo.list_filtered(keyword=f"{marker}_tag")

        for rows in (by_code, by_name, by_tags):
            assert int(icon.id) in [int(row.id) for row in rows]

    async def test_get_by_code_hit_and_miss(self) -> None:
        """按图标键取：命中返回行、未命中返回 None。"""
        icon = await self.create_icon(suffix="get")
        repo = IconRepository(self.session)

        assert int((await repo.get_by_code(icon.code)).id) == int(icon.id)  # pyright: ignore[reportOptionalMemberAccess]
        assert await repo.get_by_code(self.slug("absent")) is None

    async def test_get_deleted_by_code(self) -> None:
        """软删后：活动查询取不到、软删专用查询取得到。"""
        icon = await self.create_icon(suffix="del")
        repo = IconRepository(self.session)

        await repo.soft_delete(int(icon.id))
        await self.session.commit()

        assert await repo.get_by_code(icon.code) is None
        deleted = await repo.get_deleted_by_code(icon.code)
        assert deleted is not None
        assert int(deleted.id) == int(icon.id)

    async def test_i18n_all_and_replace(self) -> None:
        """全部语言装载与整表替换（旧语言行软删）。"""
        icon = await self.create_icon(suffix="i18n")
        await self.create_icon_names(
            icon_id=int(icon.id),
            names=ConcurrentStableFrozenDict({"zh-CN": "中文名", "en-US": "英文名"}),
        )
        repo = IconRepository(self.session)

        before = await repo.list_i18n_all(ConcurrentStableList([int(icon.id)]))
        await repo.replace_i18n(int(icon.id), ConcurrentStableDict({"en-US": "新英文名"}))
        await self.session.commit()
        after = await repo.list_i18n_all(ConcurrentStableList([int(icon.id)]))

        assert dict(before[int(icon.id)]) == {"zh-CN": "中文名", "en-US": "英文名"}
        assert dict(after[int(icon.id)]) == {"en-US": "新英文名"}

    async def test_soft_delete_i18n_clears_rows(self) -> None:
        """附表软删后全部语言装载为空。"""
        icon = await self.create_icon(suffix="i18n-del")
        await self.create_icon_names(
            icon_id=int(icon.id),
            names=ConcurrentStableFrozenDict({"zh-CN": "待删"}),
        )
        repo = IconRepository(self.session)

        await repo.soft_delete_i18n(int(icon.id))
        await self.session.commit()

        assert not await repo.list_i18n_all(ConcurrentStableList([int(icon.id)]))
