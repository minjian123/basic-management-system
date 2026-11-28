"""主体链权限计算引擎（Kiwi 2639）：两段解析、层级判定、三层缓存协同、版本失效。

为什么这层要测：聚合口径错一处就是「给了菜单但看不到列表」或「没给按钮却能调接口」。三个具体点：
① 菜单授权要**连带**其关联表单（否则入口可见但内容取不到）；② 权限码授权必须经元数据索引解析，
未进索引的权限码**不计入**；③ 无角色时不能去取元数据（否则每个未授权用户都打一次全量元数据查询）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.permission.cache import PermissionCacheStore
from bms_core.permission.engine import (
    PERM_TYPE_FORM,
    PERM_TYPE_MENU,
    PERM_TYPE_PERMISSION,
    PLATFORM_TIER,
    ROLE_TYPE_SYSTEM,
    PermissionEngine,
    invalidate_permission_cache,
)
from bms_core.permission.field import FieldPermission
from bms_core.permission.snapshot import (
    TIER_PLATFORM_ADMIN,
    TIER_STANDARD,
    TIER_SYSTEM_ADMIN,
    PermissionSnapshot,
)
from bms_core.permission.sources import (
    BasePermissionDataSource,
    DataScopeRule,
    PermissionGrant,
    PermissionMetadata,
    PermissionSubjectData,
)
from bms_core.permission.version import permission_user_cache_key, permission_version_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2639)

TENANT = "1001"
"""租户主键（雪花 id 字符串）。"""


class _Source(BasePermissionDataSource):
    """数据来源替身：记录取数次数。"""

    def __init__(
        self,
        *,
        subject: PermissionSubjectData | None = None,
        metadata: PermissionMetadata | None = None,
    ) -> None:
        """初始化。

        Args:
            subject: 预置聚合输入（None 表示空集）。
            metadata: 预置元数据（None 表示空索引）。
        """
        self.subject = subject if subject is not None else PermissionSubjectData()
        self.metadata = metadata if metadata is not None else PermissionMetadata()
        self.subject_calls = 0
        self.metadata_calls = 0

    async def load_subject(self, *, user_id: int) -> PermissionSubjectData:
        """返回预置聚合输入并计数。

        Args:
            user_id: 用户主键（未使用）。

        Returns:
            PermissionSubjectData: 聚合输入。
        """
        del user_id
        self.subject_calls += 1
        return self.subject

    async def load_metadata(self, *, locale: str = DEFAULT_LOCALE) -> PermissionMetadata:
        """返回预置元数据并计数。

        Args:
            locale: 语言标识（未使用）。

        Returns:
            PermissionMetadata: 元数据索引。
        """
        del locale
        self.metadata_calls += 1
        return self.metadata


class _Cache:
    """缓存域替身（版本号计数器 + 删除，只实现引擎用到的异步方法）。"""

    def __init__(self, version: int | None = None) -> None:
        """初始化。

        Args:
            version: 预置版本号（None 表示未写过）。
        """
        self.values: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        self.increased = ConcurrentStableList[str]()
        self.deleted = ConcurrentStableList[str]()
        if version is not None:
            self.values.set(permission_version_key(TENANT), version)

    async def aget(self, key: str) -> object | None:
        """读版本号。

        Args:
            key: 缓存键。

        Returns:
            object | None: 值。
        """
        return self.values.get(key)

    async def aincrease(self, key: str) -> int:
        """版本号 +1 并记录。

        Args:
            key: 缓存键。

        Returns:
            int: 递增后版本。
        """
        self.increased.add(key)
        current = self.values.get(key)
        value = (current if isinstance(current, int) and not isinstance(current, bool) else 0) + 1
        self.values.set(key, value)
        return value

    async def adelete(self, key: str) -> bool:
        """删键并记录。

        Args:
            key: 缓存键。

        Returns:
            bool: 删到为 True。
        """
        self.deleted.add(key)
        return self.values.pop(key, None) is not None


def _engine(
    source: BasePermissionDataSource,
    *,
    cache: _Cache | None = None,
    store: PermissionCacheStore | None = None,
    **kwargs: Any,
) -> PermissionEngine:
    """构造引擎（缺省用独立缓存仓，避免用例互相看到快照）。

    Args:
        source: 数据来源。
        cache: 缓存域替身。
        store: 进程内缓存仓。
        **kwargs: 其余引擎参数。

    Returns:
        PermissionEngine: 引擎实例。
    """
    return PermissionEngine(
        source=source,
        cache=cast("Any", cache if cache is not None else _Cache()),
        store=store if store is not None else PermissionCacheStore(),
        **kwargs,
    )


def _subject(
    *,
    role_ids: ConcurrentStableSet[int] | None = None,
    role_types: ConcurrentStableDict[int, str] | None = None,
    grants: ConcurrentStableList[PermissionGrant] | None = None,
    scopes: ConcurrentStableList[DataScopeRule] | None = None,
    fields: ConcurrentStableList[FieldPermission] | None = None,
) -> PermissionSubjectData:
    """构造聚合输入。

    Args:
        role_ids: 角色主键。
        role_types: 角色类型映射。
        grants: 授权行。
        scopes: 数据范围规则。
        fields: 字段收窄项。

    Returns:
        PermissionSubjectData: 聚合输入。
    """
    return PermissionSubjectData(
        role_ids=role_ids if role_ids is not None else ConcurrentStableSet([1]),
        role_types=role_types if role_types is not None else ConcurrentStableDict({1: "custom"}),
        grants=grants if grants is not None else ConcurrentStableList(),
        data_scope_rules=scopes if scopes is not None else ConcurrentStableList(),
        field_perms=fields if fields is not None else ConcurrentStableList(),
    )


class TestVersion(UnitCase):
    """权限版本读取的类型口径。"""

    async def test_reads_integer_version(self) -> None:
        """缓存里是整数即取该值。"""
        engine = _engine(_Source(), cache=_Cache(version=7))
        assert await engine.current_version(TENANT) == 7

    async def test_missing_or_mistyped_version_is_zero(self) -> None:
        """未写过 / 布尔 / 字符串一律按 0（不回写缓存）。"""
        for raw in (None, True, "9"):
            cache = _Cache()
            if raw is not None:
                cache.values.set(permission_version_key(TENANT), raw)
            assert await _engine(_Source(), cache=cache).current_version(TENANT) == 0


class TestCacheLayers(UnitCase):
    """三层缓存协同：层3 命中、层1 命中、元数据跨用户共享、直算路径绕缓存。"""

    async def test_second_call_hits_snapshot_layer(self) -> None:
        """同一用户二次取快照不重复回源（层3 命中）。"""
        source = _Source(subject=_subject())
        engine = _engine(source)
        first = await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        second = await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        assert first is second
        assert (source.subject_calls, source.metadata_calls) == (1, 1)

    async def test_metadata_shared_between_users(self) -> None:
        """元数据按来源 + locale + 版本键控，不同用户共享一份（只取一次）。"""
        source = _Source(subject=_subject())
        engine = _engine(source)
        await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        await engine.snapshot_for(user_id=8, tenant_id=TENANT)
        assert (source.subject_calls, source.metadata_calls) == (2, 1)

    async def test_subject_layer_hit_skips_source(self) -> None:
        """层3 未命中但层1 有该用户条目时直接复用（不重复回源）。"""
        source = _Source(subject=_subject())
        store = PermissionCacheStore()
        engine = _engine(source, store=store)
        store.set_subject(source=engine._source_key, tenant_id=TENANT, user_id=7, version=0, value=_subject())
        snapshot = await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        assert source.subject_calls == 0
        assert snapshot.version == 0

    async def test_version_bump_invalidates_snapshot(self) -> None:
        """权限版本变化即换键：重新取数并写入新版本号。"""
        source = _Source(subject=_subject())
        cache = _Cache()
        engine = _engine(source, cache=cache)
        await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        cache.values.set(permission_version_key(TENANT), 1)
        snapshot = await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        assert snapshot.version == 1
        assert source.subject_calls == 2

    async def test_compute_bypasses_all_cache_layers(self) -> None:
        """`compute` 不读任何缓存（缓存回源与排障用）。"""
        source = _Source(subject=_subject())
        engine = _engine(source)
        await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        snapshot = await engine.compute(user_id=7, version=5)
        assert snapshot.version == 5
        assert (source.subject_calls, source.metadata_calls) == (2, 2)


class TestAggregation(UnitCase):
    """两段解析：菜单连带表单、表单直接授予、权限码经索引解析。"""

    async def test_menu_grant_carries_its_forms(self) -> None:
        """菜单授权连带其关联表单（入口可见性）。"""
        source = _Source(
            subject=_subject(grants=ConcurrentStableList([PermissionGrant(perm_type=PERM_TYPE_MENU, target_id=10)]))
        )
        source.metadata.menu_forms.set(10, ConcurrentStableList([100, 101]))
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert set(snapshot.granted_menu_ids) == {10}
        assert set(snapshot.granted_form_ids) == {100, 101}

    async def test_form_grant_is_direct(self) -> None:
        """表单授权直接计入（不经菜单）。"""
        source = _Source(
            subject=_subject(grants=ConcurrentStableList([PermissionGrant(perm_type=PERM_TYPE_FORM, target_id=20)]))
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert set(snapshot.granted_form_ids) == {20}
        assert set(snapshot.granted_menu_ids) == set()

    async def test_permission_code_resolved_through_index(self) -> None:
        """权限码授权经元数据索引解析为 `业务码:动作码`；未进索引的不计入。"""
        source = _Source(
            subject=_subject(
                grants=ConcurrentStableList(
                    [
                        PermissionGrant(perm_type=PERM_TYPE_PERMISSION, target_id=30),
                        PermissionGrant(perm_type=PERM_TYPE_PERMISSION, target_id=99),
                    ]
                )
            )
        )
        source.metadata.permission_codes.set(30, "sys:user:create")
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert set(snapshot.permission_codes) == {"sys:user:create"}

    async def test_unknown_perm_type_is_ignored(self) -> None:
        """未登记的授权类型不产生任何授权（不抛错）。"""
        source = _Source(
            subject=_subject(grants=ConcurrentStableList([PermissionGrant(perm_type="data", target_id=55)]))
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert not len(snapshot.permission_codes)
        assert not len(snapshot.granted_menu_ids)
        assert not len(snapshot.granted_form_ids)

    async def test_no_role_skips_metadata_query(self) -> None:
        """无角色即返回空聚合，且**不取元数据**（未授权用户不打全量元数据查询）。"""
        source = _Source(
            subject=_subject(
                role_ids=ConcurrentStableList(),
                role_types=ConcurrentStableDict(),
                grants=ConcurrentStableList([PermissionGrant(perm_type=PERM_TYPE_MENU, target_id=10)]),
            )
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert source.metadata_calls == 0
        assert not len(snapshot.granted_menu_ids)


class TestTierAndPayload(UnitCase):
    """层级判定与快照其余字段。"""

    async def test_system_role_gives_system_admin_tier(self) -> None:
        """命中豁免角色类型即为系统管理员层级。"""
        source = _Source(
            subject=_subject(
                role_ids=ConcurrentStableSet([2]),
                role_types=ConcurrentStableDict({2: ROLE_TYPE_SYSTEM}),
            )
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert (snapshot.tier, snapshot.exempt) == (TIER_SYSTEM_ADMIN, True)

    async def test_custom_exempt_types_are_honoured(self) -> None:
        """豁免层级按配置的角色类型判定（不写死 system）。"""
        source = _Source(
            subject=_subject(role_ids=ConcurrentStableSet([3]), role_types=ConcurrentStableDict({3: "ops"}))
        )
        engine = _engine(source, exempt_role_types=ConcurrentStableList(["ops"]))
        assert (await engine.compute(user_id=7, version=0)).tier == TIER_SYSTEM_ADMIN

    async def test_unknown_role_type_stays_standard(self) -> None:
        """角色类型缺失或未命中即标准层级。"""
        source = _Source(
            subject=_subject(role_ids=ConcurrentStableSet([4]), role_types=ConcurrentStableDict({9: "system"}))
        )
        assert (await _engine(source).compute(user_id=7, version=0)).tier == TIER_STANDARD

    async def test_data_scopes_and_field_perms_are_carried(self) -> None:
        """数据范围规则并集与字段收窄项原样进快照。"""
        source = _Source(
            subject=_subject(
                scopes=ConcurrentStableList(
                    [
                        DataScopeRule(
                            data_source_key="user",
                            policy_type="dept",
                            config=ConcurrentStableList([ConcurrentStableDict({"ids": [1, 2]})]),
                        ),
                        DataScopeRule(data_source_key="order", policy_type="self"),
                    ]
                ),
                fields=ConcurrentStableList([FieldPermission(form_id=1, field_key="phone", visible=False)]),
            )
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert [row.get("policy_type") for row in snapshot.data_scopes] == ["dept", "self"]
        assert [row.get("data_source_key") for row in snapshot.data_scopes] == ["user", "order"]
        assert len(cast("Any", snapshot.data_scopes[0].get("config"))) == 1
        assert snapshot.field_state(1, "phone") == (False, True)

    async def test_role_ids_copied_into_snapshot(self) -> None:
        """角色集合复制进快照（资源级 ACL 判定用）。"""
        source = _Source(
            subject=_subject(
                role_ids=ConcurrentStableSet([1, 2]),
                role_types=ConcurrentStableDict({1: "custom", 2: "custom"}),
            )
        )
        snapshot = await _engine(source).compute(user_id=7, version=0)
        assert set(snapshot.role_ids) == {1, 2}

    async def test_platform_tier_constant_matches_snapshot(self) -> None:
        """引擎导出的平台层层级与快照口径同值。"""
        assert PLATFORM_TIER == TIER_PLATFORM_ADMIN


class TestInvalidate(UnitCase):
    """失效：版本 +1 并按用户 / 全租户清理本进程条目。"""

    async def test_invalidate_users_bumps_version_and_drops_entries(self) -> None:
        """给定用户时版本 +1、清理其快照，并顺手删旧版本的兼容键。"""
        source = _Source()
        cache = _Cache()
        store = PermissionCacheStore()
        engine = _engine(source, cache=cache, store=store)
        await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        assert store.stats()["snapshot_items"] == 1
        version = await engine.invalidate(tenant_id=TENANT, user_ids=ConcurrentStableList([7]))
        assert version == 1
        assert cache.increased == ConcurrentStableList([permission_version_key(TENANT)])
        assert permission_user_cache_key(TENANT, 7, 0) in cache.deleted
        assert store.stats()["snapshot_items"] == 0

    async def test_invalidate_all_clears_every_snapshot(self) -> None:
        """不给用户时只版本 +1 并清空本进程全部快照（层1 用户条目保留）。"""
        source = _Source()
        store = PermissionCacheStore()
        engine = _engine(source, store=store)
        await engine.snapshot_for(user_id=7, tenant_id=TENANT)
        await engine.snapshot_for(user_id=8, tenant_id=TENANT)
        await engine.invalidate(tenant_id=TENANT)
        stats = store.stats()
        assert (stats["snapshot_items"], stats["subject_items"]) == (0, 2)

    async def test_module_helper_uses_process_store_by_default(self) -> None:
        """模块级助手不传缓存仓时用进程级单份实例（跨服务失效端点走这条）。"""
        cache = _Cache()
        version = await invalidate_permission_cache(cast("Any", cache), tenant_id=TENANT)
        assert version == 1
        assert cache.increased == ConcurrentStableList([permission_version_key(TENANT)])


class TestSnapshotShape(UnitCase):
    """快照字段口径（档位与版本号来自入参）。"""

    async def test_profile_and_version_come_from_engine_config(self) -> None:
        """档位取引擎配置、版本取入参（不参与判定，仅供排障）。"""
        snapshot: PermissionSnapshot = await _engine(_Source(), profile="enterprise").compute(user_id=7, version=42)
        assert (snapshot.profile, snapshot.version) == ("enterprise", 42)
