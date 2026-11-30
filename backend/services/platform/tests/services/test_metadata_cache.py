"""元数据缓存版本助手（Kiwi 3082）：TTL 参数回落、版本读取与双版本递增。

菜单 / 表单 / 按钮 / 字段 / 权限码是同一份权限快照的解析输入：任一变更必须让菜单树缓存与权限
快照**同时**失效，只递增一侧会让已缓存的权限码集滞后一个 TTL。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.config.base import BaseConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.db.tenant import current_tenant_id_str
from bms_core.dict.base import current_dict_locale
from bms_core.menu import DEFAULT_MENU_TREE_CACHE_TTL, MENU_TREE_CACHE_TTL_KEY, menu_version_key
from bms_core.permission.version import permission_version_key
from bms_platform.services.metadata_cache import bump_metadata_version, menu_cache_ttl, metadata_version
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3082)


class _ConfigProbe:
    """系统参数取数替身（只回答固定值，不连库）。"""

    auto_register = False

    def __init__(self, value: str) -> None:
        """初始化。

        Args:
            value: 任意参数键都返回该值。
        """
        self._value = value

    async def get(self, key: str, default: str = "") -> str:
        """返回固定值。

        Args:
            key: 参数键。
            default: 缺省值（不使用）。

        Returns:
            str: 固定值。
        """
        assert key == MENU_TREE_CACHE_TTL_KEY
        return self._value


def _probe(value: str) -> BaseConfigSource:
    """把参数取数替身按契约类型交给被测函数（替身只实现 `get`）。

    Args:
        value: 固定返回值。

    Returns:
        BaseConfigSource: 参数取数端口。
    """
    return cast("BaseConfigSource", _ConfigProbe(value))


def _cache() -> MemoryCacheRegion:
    """进程内缓存 Region（每用例独立，互不串版本）。

    Returns:
        MemoryCacheRegion: 缓存 Region。
    """
    return MemoryCacheRegion(domain="metadata-cache-test", max_items=8)


class TestMenuCacheTtl(PlatformUnitCase):
    """TTL 参数取数与容错。"""

    async def test_free_text_source_falls_back_to_default(self) -> None:
        """参数源没有该键（返回缺省空串）时回落代码缺省值。"""
        assert await menu_cache_ttl(NullConfigSource()) == DEFAULT_MENU_TREE_CACHE_TTL

    async def test_positive_value_used(self) -> None:
        """合法正整数原样使用。"""
        assert await menu_cache_ttl(_probe("120")) == 120

    async def test_non_numeric_falls_back(self) -> None:
        """非整数回落缺省值（不抛错，避免元数据整体不可用）。"""
        assert await menu_cache_ttl(_probe("abc")) == DEFAULT_MENU_TREE_CACHE_TTL

    async def test_low_value_clamped_to_one(self) -> None:
        """零 / 负值夹到 1 秒（缓存不能永不过期）。"""
        assert await menu_cache_ttl(_probe("0")) == 1
        assert await menu_cache_ttl(_probe("-9")) == 1


class TestMetadataVersion(PlatformUnitCase):
    """版本号读取与双版本递增。"""

    async def test_uninitialized_version_is_zero(self) -> None:
        """未初始化按 0；存入非整数同样按 0（脏值不参与比较）。"""
        cache = _cache()
        assert await metadata_version(cache) == 0

        await cache.aset(menu_version_key(), "not-int")
        assert await metadata_version(cache) == 0

    async def test_bump_increases_menu_and_permission_versions(self) -> None:
        """递增后菜单版本与权限版本同时前进，并清进程内元数据索引。"""
        cache = _cache()
        token = current_dict_locale.set("en-US")
        try:
            await bump_metadata_version(cache)

            assert await metadata_version(cache) == 1
            # 权限版本键的租户位取请求上下文（无租户上下文时为缺省位）
            permission_version = await cache.aget(permission_version_key(current_tenant_id_str()))
            assert permission_version == 1
        finally:
            current_dict_locale.reset(token)

    async def test_bump_from_existing_version(self) -> None:
        """已有版本从原值继续前推（不重置为 1）。"""
        cache = _cache()
        await cache.aset(menu_version_key(), 7)

        await bump_metadata_version(cache)

        assert await metadata_version(cache) == 8
