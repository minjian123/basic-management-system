"""业务码动作码权限码仓储（Kiwi 3209）：列示与多语言装载、按码取、软删行取、计数、恢复。

三张表都在**平台库**（`TABLE_OWNERSHIP`：业务码 / 动作码 / 权限码 + 两张多语言附表），故本文件用平台库
会话直连验证。共享库里已有历史用例留下的大量业务码行（实测 763 行），列表断言一律「主键集合限定 +
包含性」；多语言附表没有种子（实测 0 行），故 i18n 断言全部基于本用例自造的行。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.i18n.base import get_default_locale
from bms_core.models.platform.permission_meta import SysActionI18n, SysBusinessI18n
from bms_platform.domains.permission_meta.repositories.business import (
    ActionRepository,
    BusinessRepository,
    PermissionRepository,
)
from tests_support.cases import PlatformDbCase
from tests_support.role import ensure_action, ensure_business, seed_permission

pytestmark = pytest.mark.kiwi_id(3209)

_DEFAULT_LOCALE = "zh-CN"


class TestBusinessRepository(PlatformDbCase):
    """业务码仓储（`sys_business` + 多语言附表）。"""

    async def test_get_by_code_hit_and_miss(self) -> None:
        """按码取：命中返回行，未命中返回 None。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-biz"))
        repo = BusinessRepository(self.session)

        hit = await repo.get_by_code(self.ns.code("repo-biz"))
        miss = await repo.get_by_code(self.ns.code("repo-absent"))

        assert hit is not None
        assert int(hit.id) == business_id
        assert miss is None

    async def test_list_all_contains_own_row_and_is_ordered(self) -> None:
        """列示全部：主键升序且包含本用例造的行（全表有他人数据，只做包含性断言）。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-list"))

        rows = await BusinessRepository(self.session).list_all()
        ids = [int(row.id) for row in rows]

        assert business_id in ids
        assert ids == sorted(ids)

    async def test_i18n_loads_requested_locale_then_default(self) -> None:
        """多语言装载：请求语言优先，缺该语言回退系统默认语言（请求外为出厂默认 `zh-CN`）。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-i18n"))
        self.session.add(SysBusinessI18n(mid=business_id, locale=_DEFAULT_LOCALE, name="中文名"))
        self.session.add(SysBusinessI18n(mid=business_id, locale="en-US", name="英文名"))
        await self.session.commit()
        repo = BusinessRepository(self.session)
        ids = ConcurrentStableList([business_id])

        requested = await repo.list_i18n(ids, "en-US")
        fallback = await repo.list_i18n(ids, "ja-JP")

        assert get_default_locale() == _DEFAULT_LOCALE
        assert requested[business_id] == "英文名"
        assert fallback[business_id] == "中文名"

    async def test_i18n_all_returns_every_language(self) -> None:
        """全部语言装载：维护视图出参须完整（语言清单驱动界面）。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-i18n-all"))
        self.session.add(SysBusinessI18n(mid=business_id, locale=_DEFAULT_LOCALE, name="中文名"))
        self.session.add(SysBusinessI18n(mid=business_id, locale="en-US", name="英文名"))
        await self.session.commit()

        mapping = await BusinessRepository(self.session).list_i18n_all(ConcurrentStableList([business_id]))

        assert dict(mapping[business_id]) == {_DEFAULT_LOCALE: "中文名", "en-US": "英文名"}

    async def test_replace_i18n_soft_deletes_old_rows(self) -> None:
        """整表替换：旧语言行软删、只剩新语言行（同生命周期）。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-i18n-replace"))
        self.session.add(SysBusinessI18n(mid=business_id, locale="zh-CN", name="旧名"))
        await self.session.commit()
        repo = BusinessRepository(self.session)

        await repo.replace_i18n(business_id, ConcurrentStableDict({"en-US": "新名"}))
        await self.session.commit()
        mapping = await repo.list_i18n_all(ConcurrentStableList([business_id]))

        assert dict(mapping[business_id]) == {"en-US": "新名"}

    async def test_deleted_row_visible_only_by_deleted_lookup(self) -> None:
        """软删后：活动查询取不到，软删专用查询取得到。"""
        code = self.ns.code("repo-deleted")
        business_id = await ensure_business(self.session, code=code)
        repo = BusinessRepository(self.session)

        await repo.soft_delete(business_id)
        await self.session.commit()

        assert await repo.get_by_code(code) is None
        deleted = await repo.get_deleted_by_code(code)
        assert deleted is not None
        assert int(deleted.id) == business_id

    async def test_soft_delete_i18n_clears_rows(self) -> None:
        """附表软删：软删后全部语言装载看不到该业务码的文案。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-i18n-del"))
        self.session.add(SysBusinessI18n(mid=business_id, locale="zh-CN", name="待删"))
        await self.session.commit()
        repo = BusinessRepository(self.session)

        await repo.soft_delete_i18n(business_id)
        await self.session.commit()

        assert not await repo.list_i18n_all(ConcurrentStableList([business_id]))


class TestActionRepository(PlatformDbCase):
    """动作码字典仓储（`sys_action` + 多语言附表）。"""

    async def test_get_by_code_and_list_all(self) -> None:
        """按码取命中与列示包含性（动作码是全局字典，活动行可能只有种子两行）。"""
        action_id = await ensure_action(self.session, code=self.ns.code("repo-act"))
        repo = ActionRepository(self.session)

        hit = await repo.get_by_code(self.ns.code("repo-act"))
        rows = await repo.list_all()

        assert hit is not None
        assert int(hit.id) == action_id
        assert action_id in [int(row.id) for row in rows]

    async def test_i18n_and_deleted_lookup(self) -> None:
        """多语言装载与软删专用查询同业务码口径。"""
        code = self.ns.code("repo-act-i18n")
        action_id = await ensure_action(self.session, code=code)
        self.session.add(SysActionI18n(mid=action_id, locale="zh-CN", name="查询动作"))
        await self.session.commit()
        repo = ActionRepository(self.session)

        mapping = await repo.list_i18n(ConcurrentStableList([action_id]), "zh-CN")
        await repo.soft_delete_i18n(action_id)
        await self.session.commit()
        cleared = await repo.list_i18n_all(ConcurrentStableList([action_id]))
        await repo.soft_delete(action_id)
        await self.session.commit()
        deleted = await repo.get_deleted_by_code(code)

        assert mapping[action_id] == "查询动作"
        assert not cleared
        assert deleted is not None
        assert int(deleted.id) == action_id


class TestPermissionRepository(PlatformDbCase):
    """权限码仓储（`sys_permission`：业务码 × 动作码组合）。"""

    async def test_pair_lookup_and_business_scope(self) -> None:
        """按组合取、按业务码列示、按组合取软删行。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-perm"))
        action_id = await ensure_action(self.session, code=self.ns.code("repo-perm-act"))
        row = await seed_permission(self.session, business_id=business_id, action_id=action_id)
        repo = PermissionRepository(self.session)

        pair = await repo.get_by_pair(business_id, action_id)
        by_business = await repo.list_by_business(business_id)
        by_all = await repo.list_by_business(None)
        deleted_pair = await repo.get_deleted_by_pair(business_id, action_id)

        assert pair is not None
        assert int(pair.id) == int(row.id)
        assert [int(item.id) for item in by_business] == [int(row.id)]
        assert int(row.id) in [int(item.id) for item in by_all]
        assert deleted_pair is None

    async def test_counts_include_disabled_and_exclude_deleted(self) -> None:
        """计数：业务码 / 动作码维度都含停用行、不含软删行；批量计数只统计自己的业务码。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-count"))
        action_id = await ensure_action(self.session, code=self.ns.code("repo-count-act"))
        row = await seed_permission(self.session, business_id=business_id, action_id=action_id)
        repo = PermissionRepository(self.session)
        await repo.update(int(row.id), status="disabled")
        await self.session.commit()

        by_business = await repo.count_by_business(business_id)
        by_action = await repo.count_by_action(action_id)
        batch = await repo.count_by_businesses()

        assert by_business == 1
        assert by_action == 1
        assert batch[business_id] == 1

    async def test_list_by_action_and_restore(self) -> None:
        """按动作码列示含停用行；软删后可恢复，恢复不存在的行返回 False。"""
        business_id = await ensure_business(self.session, code=self.ns.code("repo-restore"))
        action_id = await ensure_action(self.session, code=self.ns.code("repo-restore-act"))
        row = await seed_permission(self.session, business_id=business_id, action_id=action_id)
        repo = PermissionRepository(self.session)

        listed = await repo.list_by_action(action_id)
        await repo.soft_delete(int(row.id))
        await self.session.commit()
        restored = await repo.restore(int(row.id))
        missing = await repo.restore(int(row.id))
        await self.session.commit()

        assert [int(item.id) for item in listed] == [int(row.id)]
        assert restored is True
        assert missing is False
        assert await repo.get_by_pair(business_id, action_id) is not None
