"""权限三层进程内缓存仓（Kiwi 2640）：LRU 与 TTL、规则元素预算与引用计数、闲置注销、进程级单份实例。

为什么这层要测：判定在每次接口与每次数据增删改查的必经路径上，缓存仓一旦失准就是两类事故：
① **漏失效**——改了权限但旧快照还在用（这里靠版本换键 + 键索引按用户清理）；② **内存失控**——
一条超大集合 `in`（例如部门树几千个 id）就能把单进程撑爆（这里靠元素预算 + 零引用优先淘汰）。
两者的分支都在本层，且都不在业务路径上，只能靠用例造。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.permission import cache as cache_module
from bms_core.permission.cache import (
    DEFAULT_METADATA_CACHE_MAX_ITEMS,
    DEFAULT_RULE_CACHE_MAX_ELEMENTS,
    DEFAULT_SNAPSHOT_CACHE_MAX_ITEMS,
    DEFAULT_SUBJECT_CACHE_MAX_ITEMS,
    OPTION_METADATA_CACHE_MAX_ITEMS,
    OPTION_RULE_CACHE_MAX_ELEMENTS,
    OPTION_RULE_CACHE_MAX_ITEMS,
    OPTION_SNAPSHOT_CACHE_MAX_ITEMS,
    OPTION_SUBJECT_CACHE_MAX_ITEMS,
    PermissionCacheStore,
    _Layer,
    _layer_of,
    _rule_fingerprint,
    configure_permission_cache_store,
    current_permission_cache_store,
    int_option,
    reset_permission_cache_store,
)
from bms_core.permission.field import FieldPermission
from bms_core.permission.snapshot import PermissionSnapshot
from bms_core.permission.sources import PermissionMetadata, PermissionSubjectData
from bms_core.permission.version import permission_rule_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2640)

TENANT = "1001"
"""租户主键（雪花 id 字符串）。"""

SOURCE = "rbac"
"""数据来源标识。"""


def _subject(user_id: int = 7) -> PermissionSubjectData:
    """构造最小聚合输入。

    Args:
        user_id: 用户主键（仅用于让数据可区分）。

    Returns:
        PermissionSubjectData: 聚合输入。
    """
    return PermissionSubjectData(role_ids=ConcurrentStableSet([user_id]))


def _snapshot(*, policy_type: str = "dept", config: object | None = None) -> PermissionSnapshot:
    """构造带一条数据范围规则的用户快照。

    Args:
        policy_type: 策略类型。
        config: 规则配置（None 表示空列表）。

    Returns:
        PermissionSnapshot: 用户快照。
    """
    row: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    row.set("data_source_key", "user")
    row.set("policy_type", policy_type)
    row.set("config", config if config is not None else ConcurrentStableList([ConcurrentStableDict({"ids": [1]})]))
    snapshot = PermissionSnapshot()
    snapshot.data_scopes.add(row)
    snapshot.field_perms.add(FieldPermission(form_id=1, field_key="phone", visible=False))
    return snapshot


@contextmanager
def _process_stores_isolated() -> Generator[None]:
    """隔离进程级缓存仓注册表（先快照、收尾原样还原，避免污染同进程其它用例）。

    Yields:
        None: 隔离期间。
    """
    saved: ConcurrentStableList[tuple[str, Any]] = ConcurrentStableList(
        (key, cache_module._STORES.get(key)) for key in cache_module._STORES
    )
    saved_all: ConcurrentStableList[Any] = ConcurrentStableList(cache_module._ALL_STORES)
    try:
        yield
    finally:
        cache_module._ALL_STORES.clear()
        for store in saved_all:
            cache_module._ALL_STORES.add(store)
        for key in tuple(cache_module._STORES):
            cache_module._STORES.delete(key)
        for key, value in saved:
            cache_module._STORES.set(key, value)


class TestHelpers(UnitCase):
    """键段解析与整数选项。"""

    async def test_layer_and_fingerprint_from_key(self) -> None:
        """层级段取第二段、规则段取第三段（引用计数与层2 完整键对齐用）。"""
        assert _layer_of(f"{SOURCE}|rule|dept|dept|abc") == "rule"
        assert _layer_of(f"{SOURCE}|snapshot|global|7|0") == "snapshot"
        assert _rule_fingerprint(f"{SOURCE}|rule|dept|dept|abc") == "dept|dept|abc"

    async def test_int_option_reads_mapping(self) -> None:
        """映射里的整数原样返回，缺键 / 非映射 / 布尔 / 字符串回落缺省。"""
        options = ConcurrentStableDict({"max": 9, "flag": True, "text": "9"})
        assert int_option(options, "max", 1) == 9
        assert int_option(options, "missing", 3) == 3
        assert int_option(options, "flag", 3) == 3
        assert int_option(options, "text", 3) == 3
        assert int_option(None, "max", 5) == 5
        assert int_option("not-a-mapping", "max", 5) == 5


class TestSingleLayer(UnitCase):
    """单层容器：TTL、LRU 顺序、超限淘汰、删除与清空（调用方持锁，本类不加锁）。"""

    async def test_put_get_and_holds(self) -> None:
        """写入后可读、可判存在；删除后不可读。"""
        layer = _Layer(name="demo", max_items=2, ttl=0)
        layer.put("a", 1, 100.0)
        assert layer.holds("a") is True
        assert layer.get("a", 100.0) == 1
        assert layer.delete("a") is True
        assert layer.delete("a") is False
        assert layer.get("a", 100.0) is None
        assert len(layer) == 0

    async def test_ttl_expiry_deletes_entry(self) -> None:
        """过期条目读取即删（下次按未命中处理）。"""
        layer = _Layer(name="demo", max_items=2, ttl=5)
        layer.put("a", 1, 100.0)
        assert layer.get("a", 106.0) is None
        assert layer.holds("a") is False

    async def test_get_refreshes_lru_order(self) -> None:
        """命中刷新顺序：被读过的条目不会先被淘汰。"""
        layer = _Layer(name="demo", max_items=2, ttl=0)
        layer.set("a", 1, 100.0)
        layer.set("b", 2, 100.0)
        assert layer.get("a", 100.0) == 1
        evicted = layer.set("c", 3, 100.0)
        assert evicted == ConcurrentStableList(["b"])
        assert (layer.holds("a"), layer.holds("c")) == (True, True)

    async def test_set_evicts_beyond_capacity(self) -> None:
        """超上限按 LRU 淘汰并回报被淘汰的键（供调用方同步账目）。"""
        layer = _Layer(name="demo", max_items=1, ttl=0)
        assert layer.set("a", 1, 100.0) == ConcurrentStableList()
        assert layer.set("b", 2, 100.0) == ConcurrentStableList(["a"])
        assert len(layer) == 1

    async def test_capacity_and_ttl_are_floored(self) -> None:
        """上限最小 1、TTL 负值按不过期（配置写错也不炸）。"""
        layer = _Layer(name="demo", max_items=0, ttl=-5)
        assert (layer.max_items, layer.ttl) == (1, 0)
        layer.put("a", 1, 100.0)
        assert layer.get("a", 10**9) == 1

    async def test_clear_reports_count(self) -> None:
        """清空回报条数。"""
        layer = _Layer(name="demo", max_items=5, ttl=0)
        layer.put("a", 1, 0.0)
        layer.put("b", 2, 0.0)
        assert layer.clear() == 2
        assert len(layer) == 0


class TestLayerOne(UnitCase):
    """层1：用户聚合输入与元数据索引。"""

    async def test_subject_roundtrip(self) -> None:
        """写入后可读；不同版本 / 租户 / 用户互不串味。"""
        store = PermissionCacheStore()
        store.set_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_subject())
        assert store.get_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is not None
        assert store.get_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=1) is None
        assert store.get_subject(source=SOURCE, tenant_id="2002", user_id=7, version=0) is None
        assert store.get_subject(source=SOURCE, tenant_id=TENANT, user_id=8, version=0) is None

    async def test_metadata_roundtrip(self) -> None:
        """元数据按来源 + locale + 版本键控。"""
        store = PermissionCacheStore()
        store.set_metadata(source=SOURCE, locale="zh-CN", version=0, value=PermissionMetadata())
        assert store.get_metadata(source=SOURCE, locale="zh-CN", version=0) is not None
        assert store.get_metadata(source=SOURCE, locale="en-US", version=0) is None


class TestLayerTwo(UnitCase):
    """层2：规则物化结果、元素预算、引用计数与账目回冲。"""

    async def test_elements_default_to_condition_count(self) -> None:
        """未给元素数时按条件条数计量（`Sized` 口径）。"""
        store = PermissionCacheStore()
        store.set_rule(
            source=SOURCE,
            rule_key="dept|dept|fp",
            value=ConcurrentStableList([ConcurrentStableDict({"ids": [1]})]),
        )
        assert store.stats()["rule_elements"] == 1

    async def test_same_key_overwrite_resets_accounts(self) -> None:
        """同键覆盖先冲旧账（重复写入不会把元素数累加）。"""
        store = PermissionCacheStore()
        for _ in range(2):
            store.set_rule(source=SOURCE, rule_key="dept|dept|fp", value=ConcurrentStableList(), elements=5)
        stats = store.stats()
        assert (stats["rule_items"], stats["rule_elements"]) == (1, 5)

    async def test_zero_budget_disables_rule_cache(self) -> None:
        """元素预算置 0 即完全不缓存规则结果（用于极端省内存部署）。"""
        store = PermissionCacheStore(rule_max_elements=0)
        store.set_rule(source=SOURCE, rule_key="dept|dept|fp", value=ConcurrentStableList(), elements=1)
        assert store.stats()["rule_items"] == 0

    async def test_single_oversized_rule_is_not_kept(self) -> None:
        """单条超预算的规则写入即被同一轮收敛清掉（不缓存，保证内存不被一条大集合撑爆）。"""
        store = PermissionCacheStore(rule_max_elements=10)
        store.set_rule(source=SOURCE, rule_key="dept|dept|big", value=ConcurrentStableList(), elements=99)
        stats = store.stats()
        assert (stats["rule_items"], stats["rule_elements"]) == (0, 0)
        assert stats["rule_evicted_total"] == 1

    async def test_capacity_prefers_unreferenced_victim(self) -> None:
        """超条目上限时优先淘汰**零引用**规则（被快照引用的先留着）。"""
        store = PermissionCacheStore(rule_max_items=2)
        store.set_rule(source=SOURCE, rule_key="a|dept|f1", value=ConcurrentStableList(), elements=1)
        store.set_rule(source=SOURCE, rule_key="b|dept|f2", value=ConcurrentStableList(), elements=1)
        store._rule_refs.set("a|dept|f1", 1)
        store.set_rule(source=SOURCE, rule_key="c|dept|f3", value=ConcurrentStableList(), elements=1)
        assert store.get_rule(source=SOURCE, rule_key="a|dept|f1") is not None
        assert store.get_rule(source=SOURCE, rule_key="b|dept|f2") is None
        assert store.get_rule(source=SOURCE, rule_key="c|dept|f3") is not None

    async def test_all_referenced_falls_back_to_lru(self) -> None:
        """全部被引用时退化为 LRU（牺牲最久未用，后续命中重算）。"""
        store = PermissionCacheStore(rule_max_items=2)
        store.set_rule(source=SOURCE, rule_key="a|dept|f1", value=ConcurrentStableList(), elements=1)
        store.set_rule(source=SOURCE, rule_key="b|dept|f2", value=ConcurrentStableList(), elements=1)
        store._rule_refs.set("a|dept|f1", 1)
        store._rule_refs.set("b|dept|f2", 1)
        store.set_rule(source=SOURCE, rule_key="c|dept|f3", value=ConcurrentStableList(), elements=1)
        assert store.get_rule(source=SOURCE, rule_key="a|dept|f1") is None
        assert store.get_rule(source=SOURCE, rule_key="b|dept|f2") is not None

    async def test_expired_rule_refunds_accounts(self) -> None:
        """规则条目 TTL 过期时读取即删，并把元素 / 字节账目回冲。"""
        store = PermissionCacheStore(snapshot_ttl=5)
        store.set_rule(source=SOURCE, rule_key="dept|dept|fp", value=ConcurrentStableList(), elements=3)
        self.monkeypatch.setattr(cache_module, "monotonic", lambda: 10**9)
        assert store.get_rule(source=SOURCE, rule_key="dept|dept|fp") is None
        stats = store.stats()
        assert (stats["rule_items"], stats["rule_elements"], stats["rule_estimated_bytes"]) == (0, 0, 0)

    async def test_rejections_are_counted(self) -> None:
        """超阈拒绝与非法规则各记一个计数（运维据此区分「值太多」与「写错了」）。"""
        store = PermissionCacheStore()
        store.record_oversized_rule()
        store.record_invalid_rule()
        store.record_invalid_rule()
        stats = store.stats()
        assert (stats["oversized_rejections"], stats["invalid_rule_rejections"]) == (1, 2)


class TestLayerThree(UnitCase):
    """层3：用户快照、活动时间、规则引用计数。"""

    async def test_snapshot_roundtrip_marks_active(self) -> None:
        """写入后可读，并把用户记为活跃。"""
        store = PermissionCacheStore()
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is not None
        assert store.stats()["active_users"] == 1

    async def test_miss_is_none(self) -> None:
        """未写入即未命中（不产生活动记录）。"""
        store = PermissionCacheStore()
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None
        assert store.stats()["active_users"] == 0

    async def test_global_tenant_key_is_separate(self) -> None:
        """无租户上下文走 `global` 键位，与具体租户隔离。"""
        store = PermissionCacheStore()
        store.set_snapshot(source=SOURCE, tenant_id=None, user_id=7, version=0, value=_snapshot())
        assert store.get_snapshot(source=SOURCE, tenant_id=None, user_id=7, version=0) is not None
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None

    async def test_rules_are_retained_and_released(self) -> None:
        """快照持有规则引用：两个用户同规则计 2，逐个注销后归零并移除。"""
        store = PermissionCacheStore()
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=8, version=0, value=_snapshot())
        assert store.stats()["rule_refs"] == 1
        rule_key = permission_rule_key(
            data_source_key="user",
            policy_type="dept",
            config=ConcurrentStableList([ConcurrentStableDict({"ids": [1]})]),
        )
        assert rule_key is not None
        assert store._rule_refs.get(rule_key) == 2
        store.invalidate_user(tenant_id=TENANT, user_id=7)
        assert store._rule_refs.get(rule_key) == 1
        store.invalidate_user(tenant_id=TENANT, user_id=8)
        assert rule_key not in store._rule_refs

    async def test_rule_without_policy_is_skipped(self) -> None:
        """规则行缺策略类型 / 策略为空时不登记引用（这些规则本就不进层2）。"""
        store = PermissionCacheStore()
        for policy_type in ("", "dept"):
            snapshot = _snapshot(policy_type=policy_type)
            if not policy_type:
                snapshot.data_scopes[0].set("policy_type", None)
            store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=snapshot)
        assert store.stats()["rule_refs"] == 1

    async def test_unserialisable_config_is_skipped(self) -> None:
        """规则配置含不可序列化值时算不出指纹，不登记引用（与层2 键控同源）。"""
        store = PermissionCacheStore()
        store.set_snapshot(
            source=SOURCE,
            tenant_id=TENANT,
            user_id=7,
            version=0,
            value=_snapshot(config=ConcurrentStableList([object()])),
        )
        assert store.stats()["rule_refs"] == 0

    async def test_overwrite_same_key_keeps_single_reference(self) -> None:
        """同键覆盖只保留一份引用（先释放旧引用再登记新的）。"""
        store = PermissionCacheStore()
        for _ in range(2):
            store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        assert store.stats()["rule_refs"] == 1

    async def test_snapshot_eviction_releases_references(self) -> None:
        """层3 超上限淘汰时同步释放被淘汰快照的规则引用。"""
        store = PermissionCacheStore(snapshot_max_items=1)
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        assert store.stats()["rule_refs"] == 1
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=8, version=0, value=_snapshot())
        stats = store.stats()
        assert (stats["snapshot_items"], stats["rule_refs"]) == (1, 1)

    async def test_expired_snapshot_releases_references(self) -> None:
        """快照 TTL 过期后读取即释放其规则引用。"""
        store = PermissionCacheStore(snapshot_ttl=5)
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        self.monkeypatch.setattr(cache_module, "monotonic", lambda: 10**9)
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None
        assert store.stats()["rule_refs"] == 0


class TestMaintenance(UnitCase):
    """维护：按用户 / 全租户失效、元数据清理、闲置注销、统计与复位。"""

    async def test_invalidate_user_clears_both_layers(self) -> None:
        """按用户清理层1 与层3，返回条目数，且不影响其它用户。"""
        store = PermissionCacheStore()
        for user_id in (7, 8):
            store.set_subject(source=SOURCE, tenant_id=TENANT, user_id=user_id, version=0, value=_subject())
            store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=user_id, version=0, value=_snapshot())
        removed = store.invalidate_user(tenant_id=TENANT, user_id=7)
        assert removed == 2
        assert store.get_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=8, version=0) is not None

    async def test_invalidate_user_filters_by_source(self) -> None:
        """按来源过滤：指定来源只清该来源下的条目，None 清全部来源。"""
        store = PermissionCacheStore()
        for source in (SOURCE, "other"):
            store.set_snapshot(source=source, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        assert store.invalidate_user(tenant_id=TENANT, user_id=7, source=SOURCE) == 1
        assert store.get_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is None
        assert store.get_snapshot(source="other", tenant_id=TENANT, user_id=7, version=0) is not None
        assert store.invalidate_user(tenant_id=TENANT, user_id=7) == 1
        assert store.stats()["snapshot_items"] == 0

    async def test_invalidate_drops_subject_only_user(self) -> None:
        """只有层1 条目（还没算过快照）的用户也能被清理（无活动记录分支）。"""
        store = PermissionCacheStore()
        store.set_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_subject())
        assert store.stats()["active_users"] == 0
        assert store.invalidate_user(tenant_id=TENANT, user_id=7) == 1

    async def test_invalidate_metadata_clears_layer_one(self) -> None:
        """元数据变更即时清理（元数据已由版本换键，这里只是提前释放内存）。"""
        store = PermissionCacheStore()
        store.set_metadata(source=SOURCE, locale="zh-CN", version=0, value=PermissionMetadata())
        assert store.invalidate_metadata() == 1
        assert store.get_metadata(source=SOURCE, locale="zh-CN", version=0) is None

    async def test_clear_snapshots_keeps_subject_layer(self) -> None:
        """全租户失效只清快照：层1 用户条目保留，其键索引与活动记录按需收缩。"""
        store = PermissionCacheStore()
        store.set_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_subject())
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=8, version=0, value=_snapshot())
        assert store.clear_snapshots() == 2
        stats = store.stats()
        assert (stats["snapshot_items"], stats["subject_items"], stats["active_users"]) == (0, 1, 1)
        assert stats["rule_refs"] == 0
        # 只剩层1 的用户（7）仍可取回聚合输入
        assert store.get_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0) is not None

    async def test_sweep_idle_evicts_by_inactivity(self) -> None:
        """闲置超过阈值的用户被注销；阈值非正即不注销。"""
        store = PermissionCacheStore()
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=8, version=0, value=_snapshot())
        assert store.sweep_idle(0) == 0
        now = cache_module.monotonic()
        assert store.sweep_idle(10, now=now) == 0
        assert store.sweep_idle(10, now=now + 60) == 2
        assert store.stats()["active_users"] == 0

    async def test_stats_and_reset(self) -> None:
        """统计覆盖三层与账目；复位清空全部条目与计数（保留容量配置）。"""
        store = PermissionCacheStore()
        store.set_subject(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_subject())
        store.set_metadata(source=SOURCE, locale="zh-CN", version=0, value=PermissionMetadata())
        store.set_rule(source=SOURCE, rule_key="dept|dept|fp", value=ConcurrentStableList(), elements=2)
        store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
        store.record_oversized_rule()
        stats = store.stats()
        assert (stats["subject_items"], stats["metadata_items"], stats["rule_items"]) == (1, 1, 1)
        assert (stats["snapshot_items"], stats["rule_elements"], stats["oversized_rejections"]) == (1, 2, 1)
        assert stats["snapshot_max_items"] == DEFAULT_SNAPSHOT_CACHE_MAX_ITEMS
        assert stats["rule_max_elements"] == DEFAULT_RULE_CACHE_MAX_ELEMENTS

        store.reset()
        cleared = store.stats()
        assert (cleared["subject_items"], cleared["metadata_items"], cleared["rule_items"]) == (0, 0, 0)
        assert (cleared["snapshot_items"], cleared["active_users"], cleared["rule_refs"]) == (0, 0, 0)
        assert (cleared["rule_elements"], cleared["rule_evicted_total"]) == (0, 0)
        assert cleared["oversized_rejections"] == 0


class TestProcessStore(UnitCase):
    """进程级单份实例：惰性创建、按配置重建、全实例复位。"""

    async def test_lazy_single_instance(self) -> None:
        """首次访问即创建，其后返回同一实例。"""
        with _process_stores_isolated():
            reset_permission_cache_store()
            first = current_permission_cache_store()
            assert current_permission_cache_store() is first

    async def test_configure_rebuilds_with_options(self) -> None:
        """按配置重建：选项逐项落到新实例，并登记为当前实例。"""
        options = ConcurrentStableDict(
            {
                OPTION_SUBJECT_CACHE_MAX_ITEMS: 11,
                OPTION_METADATA_CACHE_MAX_ITEMS: 3,
                OPTION_RULE_CACHE_MAX_ITEMS: 22,
                OPTION_RULE_CACHE_MAX_ELEMENTS: 33,
                OPTION_SNAPSHOT_CACHE_MAX_ITEMS: 44,
            }
        )
        with _process_stores_isolated():
            store = configure_permission_cache_store(options, snapshot_ttl=77)
            assert current_permission_cache_store() is store
            stats = store.stats()
            assert stats["subject_max_items"] == 11
            assert stats["metadata_max_items"] == 3
            assert stats["rule_max_items"] == 22
            assert stats["rule_max_elements"] == 33
            assert stats["snapshot_max_items"] == 44

    async def test_configure_falls_back_on_empty_options(self) -> None:
        """无选项即按缺省容量重建。"""
        with _process_stores_isolated():
            store = configure_permission_cache_store(ConcurrentStableDict())
            stats = store.stats()
            assert stats["subject_max_items"] == DEFAULT_SUBJECT_CACHE_MAX_ITEMS
            assert stats["metadata_max_items"] == DEFAULT_METADATA_CACHE_MAX_ITEMS

    async def test_reset_clears_every_created_instance(self) -> None:
        """复位清本进程创建过的**全部**实例（多服务同进程装配时各自的仓都要清）。"""
        with _process_stores_isolated():
            first = configure_permission_cache_store(ConcurrentStableDict())
            second = configure_permission_cache_store(ConcurrentStableDict())
            for store in (first, second):
                store.set_snapshot(source=SOURCE, tenant_id=TENANT, user_id=7, version=0, value=_snapshot())
                store.set_metadata(source=SOURCE, locale="zh-CN", version=0, value=PermissionMetadata())
            reset_permission_cache_store()
            for store in (first, second):
                stats = store.stats()
                assert (stats["snapshot_items"], stats["metadata_items"]) == (0, 0)
            rebuilt = current_permission_cache_store()
            assert rebuilt not in (first, second)
