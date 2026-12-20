"""用户仓储（Kiwi 3097）：按账号主键联系方式取数 / 导入预检 / 分页筛选 / 导出分批 / 不活跃候选。"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.user.repositories.user import UserRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3097)

_FAR_PAST = datetime(2020, 1, 1, 0, 0, 0)
_RECENT = datetime(2026, 11, 29, 0, 0, 0)
_NOW = datetime(2026, 11, 30, 0, 0, 0)
_THRESHOLD = datetime(2026, 6, 3, 0, 0, 0)
"""不活跃阈值（`_NOW` 往前 180 天），显式传入而非让源码取当前时刻。"""
_ABSENT_ID = 9_000_000_000_000_000_001


class TestUserLookup(PlatformTenantDbCase):
    """单条与批量取数。"""

    async def test_lookup_by_username_and_id(self) -> None:
        """按账号 / 主键命中同一行；不存在的主键返回 None。"""
        user = await self.create_user(suffix="lookup")
        repository = UserRepository(self.session)

        by_name = await repository.get_by_username(user.username)
        by_id = await repository.get_by_id(int(user.id))

        assert by_name is not None
        assert by_name.id == user.id
        assert by_id is not None
        assert by_id.username == user.username
        assert await repository.get_by_id(_ABSENT_ID) is None

    async def test_list_existing_usernames_skips_blank_collection(self) -> None:
        """空集合直接返回空，不查库。"""
        repository = UserRepository(self.session)

        assert not await repository.list_existing_usernames(ConcurrentStableList())

    async def test_list_existing_usernames_filters_hit(self) -> None:
        """只回带已存在账号（未登记的不出现）。"""
        hit = await self.create_user(suffix="existing")
        repository = UserRepository(self.session)

        found = await repository.list_existing_usernames(ConcurrentStableList((hit.username, self.ns.code("absent"))))

        assert list(found) == [hit.username]

    async def test_list_by_ids_skips_blank_collection(self) -> None:
        """空集合直接返回空清单。"""
        repository = UserRepository(self.session)

        assert not await repository.list_by_ids(ConcurrentStableList())

    async def test_list_by_ids_returns_matching_rows(self) -> None:
        """按主键集合批量取，未命中主键不占位。"""
        first = await self.create_user(suffix="batch-a")
        second = await self.create_user(suffix="batch-b")
        repository = UserRepository(self.session)

        rows = await repository.list_by_ids(ConcurrentStableList((int(first.id), int(second.id), _ABSENT_ID)))

        assert {row.id for row in rows} == {first.id, second.id}

    async def test_email_lookup_is_case_insensitive_and_takes_earliest(self) -> None:
        """邮箱大小写不敏感；多命中取主键最小的一条。"""
        email = f"{self.ns.code('mail')}@example.com"
        earlier = await self.create_user(suffix="mail-1", email=email)
        await self.create_user(suffix="mail-2", email=email.upper())
        repository = UserRepository(self.session)

        found = await repository.get_by_email(email.upper())

        assert found is not None
        assert found.id == earlier.id
        assert await repository.get_by_email(f"{self.ns.code('none')}@example.com") is None

    async def test_phone_lookup_is_exact(self) -> None:
        """手机号精确匹配（不做模糊）；号码按命名空间派生，避免撞他人行。"""
        phone = f"138{int(self.ns.prefix[2:], 16) % 100_000_000:08d}"
        user = await self.create_user(suffix="phone", phone=phone)
        repository = UserRepository(self.session)

        found = await repository.get_by_phone(phone)

        assert found is not None
        assert found.id == user.id
        assert await repository.get_by_phone("13800000002") is None


class TestUserFiltering(PlatformTenantDbCase):
    """筛选 / 统计 / 导出分批三处同口径。"""

    async def test_list_filtered_by_keyword_and_status(self) -> None:
        """关键字命中账号、状态精确过滤；两者同时生效。"""
        alpha = await self.create_user(suffix="filter-alpha")
        beta = await self.create_user(suffix="filter-beta", status="disabled")
        repository = UserRepository(self.session)
        query = BasePageQuery(page=1, size=10)

        by_keyword = await repository.list_filtered(query, keyword=alpha.username)
        by_status = await repository.list_filtered(query, status="disabled", ids=ConcurrentStableList((int(beta.id),)))

        assert [row.id for row in by_keyword] == [alpha.id]
        assert [row.id for row in by_status] == [beta.id]
        assert await repository.count_filtered(keyword=alpha.username) >= 1

    async def test_list_filtered_paginates_within_selected_ids(self) -> None:
        """分页在限定集合内推进，两页不重叠。"""
        users = [await self.create_user(suffix=f"page-{index}") for index in range(3)]
        ids = ConcurrentStableList(int(user.id) for user in users)
        repository = UserRepository(self.session)

        first_page = await repository.list_filtered(BasePageQuery(page=1, size=2), ids=ids)
        second_page = await repository.list_filtered(BasePageQuery(page=2, size=2), ids=ids)

        assert len(first_page) == 2
        assert len(second_page) == 1
        assert not {row.id for row in first_page} & {row.id for row in second_page}

    async def test_list_filtered_sorts_by_whitelisted_field(self) -> None:
        """排序按白名单字段生效（账号降序）。"""
        low = await self.create_user(suffix="sort-a")
        high = await self.create_user(suffix="sort-z")
        repository = UserRepository(self.session)

        rows = await repository.list_filtered(
            BasePageQuery(page=1, size=10, order_by="username", order=ConcurrentStableList(("desc",))),
            ids=ConcurrentStableList((int(low.id), int(high.id))),
        )

        assert [row.id for row in rows] == [high.id, low.id]

    async def test_role_filter_applies_to_list_count_and_export(self) -> None:
        """角色直接分配过滤在列表 / 统计 / 导出三处同口径。"""
        role = await self.create_role(suffix="filter-role")
        other_role = await self.create_role(suffix="filter-role-other")
        member = await self.create_user(suffix="filter-role-member")
        outsider = await self.create_user(suffix="filter-role-outsider")
        await self.create_user_role(role_id=int(role.id), user_id=int(member.id))
        await self.create_user_role(role_id=int(other_role.id), user_id=int(outsider.id))
        repository = UserRepository(self.session)
        query = BasePageQuery(page=1, size=10)

        await repository.flush()
        listed = await repository.list_filtered(query, role_id=int(role.id))
        count = await repository.count_filtered(role_id=int(role.id))
        exported = await repository.list_export_chunk(role_id=int(role.id))

        assert [int(row.id) for row in listed] == [int(member.id)]
        assert count == 1
        assert [int(row.id) for row in exported] == [int(member.id)]

    async def test_export_chunk_uses_offset_and_stable_id_order(self) -> None:
        """导出分批按偏移取数，忽略白名单外排序字段并按主键升序稳定。"""
        users = [await self.create_user(suffix=f"chunk-{index}") for index in range(3)]
        ids = ConcurrentStableList(sorted(int(user.id) for user in users))
        repository = UserRepository(self.session)

        chunk = await repository.list_export_chunk(ids=ids, order_by="email", order="desc", offset=1, limit=1)

        assert len(chunk) == 1
        assert chunk[0].id == ids[1]
        assert await repository.count_filtered(ids=ids) == 3


class TestUserInactiveCandidates(PlatformTenantDbCase):
    """不活跃候选：启用、未锁定、最近登录（或建号）早于阈值。"""

    async def test_candidates_cover_never_logged_in_and_stale(self) -> None:
        """从未登录且建号早 / 最近登录早两类都命中；停用与锁定未到期不命中。"""
        never = await self.create_user(suffix="inactive-never")
        never.created_at = _FAR_PAST
        stale = await self.create_user(suffix="inactive-stale")
        stale.last_login_at = _FAR_PAST
        active = await self.create_user(suffix="inactive-active")
        active.last_login_at = _RECENT
        disabled = await self.create_user(suffix="inactive-disabled", status="disabled")
        disabled.last_login_at = _FAR_PAST
        locked = await self.create_user(suffix="inactive-locked")
        locked.last_login_at = _FAR_PAST
        locked.locked_until = datetime(9999, 12, 31, 0, 0, 0)
        await self.db.flush()
        scoped = ConcurrentStableList(int(user.id) for user in (never, stale, active, disabled, locked))
        repository = UserRepository(self.session)

        candidates = await repository.list_inactive(_THRESHOLD, now=_NOW, user_ids=scoped)

        assert {row.id for row in candidates} == {never.id, stale.id}

    async def test_full_scan_includes_created_candidate(self) -> None:
        """不限定范围时按全表扫描（共享库只做包含性断言）。"""
        user = await self.create_user(suffix="inactive-full")
        user.last_login_at = _FAR_PAST
        await self.db.flush()
        repository = UserRepository(self.session)

        candidates = await repository.list_inactive(_THRESHOLD, now=_NOW)

        assert user.id in {row.id for row in candidates}
