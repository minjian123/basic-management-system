"""权限元数据服务构造（Kiwi 3207）：只读口径构造菜单表单服务、空发件箱。

权限聚合要的「菜单 → 表单 → 权限码」元数据在**平台库**，故本域按平台库会话构造 `MenuFormService`；
只读路径不得产生发件箱副作用，故构造时注入 `NullOutboxStore`。本文件直接对构造结果与一次真实
快照装载做断言（快照读的是装配态平台库真表）。
"""

# pyright: reportPrivateUsage=false
# 理由：本文件断言「构造时注入的只读发件箱实现」——该属性是构造契约的一部分（只读路径无副作用），
# 没有公开访问器；不改装配态、不写库，故直读私有属性是最小代价的验证手段。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.outbox.null import NullOutboxStore
from bms_platform.domains.menu_form.public import MenuFormService
from bms_platform.domains.permission_meta.permission.metadata import build_menu_metadata_service
from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3207)

_LOCALE = "zh-CN"


class TestMenuMetadataService(PlatformSessionCase):
    """按平台库会话构造只读菜单表单服务。"""

    async def test_builds_service_with_null_outbox(self) -> None:
        """构造结果类型正确，且发件箱实现是空实现（只读路径不产生事件）。"""
        service = build_menu_metadata_service(self.session, self.app.state.cache)

        assert isinstance(service, MenuFormService)
        assert isinstance(service._outbox, NullOutboxStore)

    async def test_loads_snapshot_from_shared_db(self) -> None:
        """装载未过滤的菜单快照：版本为整数、菜单落在插入序并发集合类。"""
        service = build_menu_metadata_service(self.session, self.app.state.cache)

        snapshot = await service.load_snapshot(locale=_LOCALE, tenant_id=None, ttl=5)

        assert isinstance(snapshot.version, int)
        assert isinstance(snapshot.menus, ConcurrentStableList)

    async def test_snapshot_is_cached_between_calls(self) -> None:
        """同一语言与租户位二次装载命中缓存：版本与菜单主键序列一致。"""
        service = build_menu_metadata_service(self.session, self.app.state.cache)

        first = await service.load_snapshot(locale=_LOCALE, tenant_id=None, ttl=30)
        second = await service.load_snapshot(locale=_LOCALE, tenant_id=None, ttl=30)

        assert first.version == second.version
        assert [menu.id for menu in first.menus] == [menu.id for menu in second.menus]
