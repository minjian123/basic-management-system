"""保持域缓存缺口回归（Kiwi 3660；01_02）：字典 / 参数 / 国际化 / 权限。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.dict.cache import MemoryDictCacheRegion
from bms_core.i18n.cache import MemoryI18nCacheRegion
from bms_core.i18n.locale import LocaleInfo
from bms_core.permission.cache import PermissionCacheStore
from bms_core.permission.sources import PermissionSubjectData
from bms_core.permission.version import permission_version_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3660)


class TestKeepDomainsWalkthrough(UnitCase):
    """既有三防协议不被本轮破坏（保持不重写）。"""

    async def test_dict_version_empty_result_and_lock(self) -> None:
        """字典：租户版本键、空结果短 TTL 载荷、同键互斥锁与令牌释放。"""
        cache = MemoryDictCacheRegion()
        assert await cache.aversion("t1") == 0
        assert await cache.aincrease_version("t1") == 1
        assert await cache.aversion("t2") == 0
        empty_payload: object = {"version": 1, "items": [], "has_more": False, "total": 0}
        await cache.aset_type("t1", "zh-CN", "status", empty_payload, 30)
        assert await cache.aget_type("t1", "zh-CN", "status") == empty_payload
        await cache.adrop_type("t1", "zh-CN", "status")
        assert await cache.aget_type("t1", "zh-CN", "status") is None
        assert await cache.alock("t1", "zh-CN", "status", "token", 5) is True
        assert await cache.alock("t1", "zh-CN", "status", "other", 5) is False
        assert await cache.arelease_lock("t1", "zh-CN", "status", "other") is False
        assert await cache.arelease_lock("t1", "zh-CN", "status", "token") is True
        assert cache.version_cache_key("t1").endswith(":dict:version")
        assert cache.lock_cache_key("t1", "zh-CN", "status").endswith(":dict:lock:zh-CN:status")

    async def test_config_version_entry_and_missing_marker(self) -> None:
        """系统参数：版本不符丢弃、缺失键负缓存读为不存在。"""
        cache = MemoryConfigCacheRegion()
        await cache.aset_value_at("t1", "site.name", "BMS", 1, 60)
        entry = await cache.aget_entry("t1", "site.name", 1)
        assert entry is not None
        assert entry.value == "BMS"
        assert await cache.aget_entry("t1", "site.name", 2) is None
        await cache.aset_missing("t1", "absent.key", 1, 30)
        missing = await cache.aget_entry("t1", "absent.key", 1)
        assert missing is not None and missing.missing is True
        assert await cache.aget_value_at("t1", "absent.key", 1) is None
        assert cache.version_key("t1").endswith(":config:version")
        await cache.adrop_value("t1", "site.name")
        assert await cache.aget_entry("t1", "site.name", 1) is None

    async def test_i18n_versioned_payloads_and_empty_messages(self) -> None:
        """国际化：版本载荷比对、空语言包缓存与清单往返。"""
        cache = MemoryI18nCacheRegion()
        messages: ConcurrentStableDict[str, str] = ConcurrentStableDict({"a.b": "甲"})
        await cache.aset_messages("t1", "zh-CN", messages, version=1, ttl=60)
        loaded = await cache.aget_messages("t1", "zh-CN", version=1)
        assert loaded is not None and dict(loaded) == {"a.b": "甲"}
        assert await cache.aget_messages("t1", "zh-CN", version=2) is None
        await cache.aset_messages("t1", "en-US", ConcurrentStableDict(), version=1, ttl=60)
        empty = await cache.aget_messages("t1", "en-US", version=1)
        assert empty is not None and len(empty) == 0
        locales: ConcurrentStableList[LocaleInfo] = ConcurrentStableList(
            (LocaleInfo(code="zh-CN", name="中文", rtl=False, is_default=True, status="enabled", sort=1),)
        )
        await cache.aset_locales("t1", locales, version=1, ttl=60)
        assert await cache.aget_locales("t1", version=1) is not None
        assert await cache.aget_locales("t1", version=2) is None
        assert await cache.aincrease_version("t1") == 1
        assert await cache.aversion("t1") == 1
        await cache.adrop_messages("t1", "zh-CN")
        assert await cache.aget_messages("t1", "zh-CN", version=1) is None
        await cache.adrop_locales("t1")
        assert await cache.aget_locales("t1", version=1) is None

    async def test_permission_versioned_snapshot_store(self) -> None:
        """权限：版本换键快照隔离、用户失效清理与版本键口径。"""
        store = PermissionCacheStore(snapshot_ttl=60)
        subject = PermissionSubjectData(role_ids=ConcurrentStableSet([7]))
        store.set_subject(source="rbac", tenant_id="t1", user_id=7, version=1, value=subject)
        assert store.get_subject(source="rbac", tenant_id="t1", user_id=7, version=1) is not None
        assert store.get_subject(source="rbac", tenant_id="t1", user_id=7, version=2) is None
        assert store.invalidate_user(tenant_id="t1", user_id=7) == 1
        assert store.get_subject(source="rbac", tenant_id="t1", user_id=7, version=1) is None
        assert permission_version_key("t1").endswith(":permission:version")
