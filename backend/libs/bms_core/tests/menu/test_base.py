"""菜单域缓存键与常量（Kiwi 2781）：版本键 / 菜单树键与状态取值。

为什么钉住：菜单树与表单元数据按「租户 + 语言 + 版本」缓存，写操作递增全局版本键即让旧键自然过期；
键形态错一位（版本键带租户、树键漏语言）会出现「改了菜单某些节点不刷新」或「跨语言串文案」。
"""

from __future__ import annotations

import pytest

from bms_core import menu
from bms_core.cache.base import build_cache_key
from bms_core.menu.base import (
    BUTTON_TYPES,
    DEFAULT_MENU_TREE_CACHE_TTL,
    MENU_CACHE_DOMAIN,
    MENU_STATUSES,
    MENU_TREE_CACHE_TTL_KEY,
    menu_tree_key,
    menu_version_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2781)


class TestCacheKeys(UnitCase):
    """缓存键构造。"""

    async def test_version_key_is_global(self) -> None:
        """版本键恒为全局（`bms:global:menu:version`）。"""
        assert menu_version_key() == "bms:global:menu:version"
        assert menu_version_key() == build_cache_key(tenant=None, domain=MENU_CACHE_DOMAIN, business_key="version")

    async def test_tree_key_follows_tenant_and_locale(self) -> None:
        """树键带租户位与「语言 + 版本」业务键。"""
        assert menu_tree_key(None, "zh-CN", 3) == "bms:global:menu:zh-CN:3"
        assert menu_tree_key("t1", "en-US", 7) == "bms:t1:menu:en-US:7"


class TestConstants(UnitCase):
    """域常量与配置键。"""

    async def test_constants(self) -> None:
        """域名 / TTL 参数键与缺省 TTL / 状态与按钮形态取值。"""
        assert MENU_CACHE_DOMAIN == "menu"
        assert MENU_TREE_CACHE_TTL_KEY == "menu.tree_cache_ttl"
        assert DEFAULT_MENU_TREE_CACHE_TTL == 300
        assert tuple(MENU_STATUSES) == ("enabled", "disabled")
        assert tuple(BUTTON_TYPES) == ("toolbar", "interface")

    async def test_package_exports_match_base(self) -> None:
        """域公共出口导出的符号与 `menu.base` 同源。"""
        assert menu.menu_tree_key is menu_tree_key
        assert menu.menu_version_key is menu_version_key
        assert tuple(menu.MENU_STATUSES) == tuple(MENU_STATUSES)
        assert set(menu.__all__) >= {"BUTTON_TYPES", "MENU_CACHE_DOMAIN", "menu_tree_key", "menu_version_key"}
