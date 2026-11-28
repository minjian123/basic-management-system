"""权限快照（Kiwi 2637）：命中判定、豁免、字段收窄、载荷往返与写时校验。

为什么这层要测：快照是「一次计算、四处消费」的载体——校验、菜单可见性、数据范围注入、字段权限都读它。
两条口径最容易错：① 豁免层级（超管 / 系统管理员）必须恒真，否则超管会被自己的权限表锁死；
② 字段收窄是**多项求交**（同一字段多条收窄时任一不可编辑即不可编辑），做成覆盖就会放行本该拒的写。
载荷往返必须容错：缓存里的旧结构或外部写入的脏值不能把整份快照打废。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError
from bms_core.permission.field import FieldPermission
from bms_core.permission.profile import DEFAULT_PROFILE
from bms_core.permission.snapshot import (
    EXEMPT_TIERS,
    TIER_PLATFORM_ADMIN,
    TIER_STANDARD,
    TIER_SYSTEM_ADMIN,
    PermissionSnapshot,
    _as_field_permission,
    _as_list,
    _as_stable,
    assert_fields_writable,
    get_current_permission_snapshot,
    set_current_permission_snapshot,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2637)


def _snapshot(**kwargs: Any) -> PermissionSnapshot:
    """构造快照（只覆盖用例关心的字段）。

    Args:
        **kwargs: 字段覆盖。

    Returns:
        PermissionSnapshot: 快照。
    """
    return PermissionSnapshot(**kwargs)


class TestSnapshotBasics(UnitCase):
    """命中判定、豁免层级与字段收窄。"""

    async def test_holds_and_exempt(self) -> None:
        """权限码按集合命中；豁免层级只有两个。"""
        snapshot = _snapshot(permission_codes=ConcurrentStableSet({"sys:user:create"}))
        assert snapshot.holds("sys:user:create") is True
        assert snapshot.holds("sys:user:delete") is False
        assert list(EXEMPT_TIERS) == [TIER_SYSTEM_ADMIN, TIER_PLATFORM_ADMIN]
        assert _snapshot(tier=TIER_STANDARD).exempt is False
        assert _snapshot(tier=TIER_SYSTEM_ADMIN).exempt is True
        assert _snapshot(tier=TIER_PLATFORM_ADMIN).exempt is True

    async def test_field_state_defaults_open(self) -> None:
        """无收窄项时返回 None（默认全开）。"""
        snapshot = _snapshot()
        assert snapshot.field_state(1, "name") is None

    async def test_field_state_intersects_multiple_items(self) -> None:
        """同一字段多条收窄取交集（任一不可见 / 不可编辑即收窄）。"""
        snapshot = _snapshot(
            field_perms=ConcurrentStableList(
                [
                    FieldPermission(form_id=1, field_key="name", visible=True, editable=False),
                    FieldPermission(form_id=1, field_key="name", visible=False, editable=True),
                    FieldPermission(form_id=2, field_key="name", visible=True, editable=True),
                ]
            )
        )
        assert snapshot.field_state(1, "name") == (False, False)
        assert snapshot.field_state(2, "name") == (True, True)
        assert snapshot.field_state(3, "name") is None


class TestPayloadRoundTrip(UnitCase):
    """载荷往返与容错解析。"""

    async def test_round_trip_preserves_all_fields(self) -> None:
        """全部字段经载荷往返不变。"""
        original = _snapshot(
            version=5,
            profile=DEFAULT_PROFILE,
            tier=TIER_SYSTEM_ADMIN,
            permission_codes=ConcurrentStableSet({"a:b"}),
            granted_menu_ids=ConcurrentStableSet({1, 2}),
            granted_form_ids=ConcurrentStableSet({3}),
            role_ids=ConcurrentStableSet({7}),
            data_scopes=ConcurrentStableList([ConcurrentStableDict({"policy": "dept"})]),
            field_perms=ConcurrentStableList([FieldPermission(form_id=1, field_key="name", editable=False)]),
            extensions=ConcurrentStableDict({"k": "v"}),
        )
        payload = original.to_payload()
        restored = PermissionSnapshot.from_payload(payload)
        assert restored.version == 5
        assert restored.tier == TIER_SYSTEM_ADMIN
        assert set(restored.permission_codes) == {"a:b"}
        assert (set(restored.granted_menu_ids), set(restored.granted_form_ids), set(restored.role_ids)) == (
            {1, 2},
            {3},
            {7},
        )
        assert [dict(item) for item in restored.data_scopes] == [{"policy": "dept"}]
        assert restored.field_state(1, "name") == (True, False)
        assert dict(restored.extensions) == {"k": "v"}

    async def test_from_payload_tolerates_dirty_values(self) -> None:
        """非映射载荷回落默认快照；类型不符的项被丢弃。"""
        empty = PermissionSnapshot.from_payload("not-a-mapping")
        assert (empty.version, empty.profile, empty.tier) == (0, DEFAULT_PROFILE, TIER_STANDARD)
        assert (len(empty.permission_codes), len(empty.role_ids)) == (0, 0)

        dirty = ConcurrentStableDict(
            {
                "version": "5",
                "profile": 1,
                "tier": None,
                "permission_codes": ["a:b", 2],
                "role_ids": [True, 7],
                "granted_menu_ids": [1, "x"],
                "data_scopes": [{"policy": "dept"}, 3],
                "field_perms": [{"form_id": 1, "field_key": "name", "editable": False}],
            }
        )
        restored = PermissionSnapshot.from_payload(dirty)
        assert (restored.version, restored.profile, restored.tier) == (0, DEFAULT_PROFILE, TIER_STANDARD)
        assert set(restored.permission_codes) == {"a:b"}
        assert set(restored.role_ids) == {7}
        assert set(restored.granted_menu_ids) == {1}
        # 非映射的规则项规整为空映射（不丢条目数量）
        assert len(restored.data_scopes) == 2
        assert dict(restored.data_scopes[1]) == {}
        assert restored.field_state(1, "name") == (True, False)


class TestNormalizers(UnitCase):
    """三个容错规整助手。"""

    async def test_as_list_accepts_three_shapes(self) -> None:
        """保序列表 / 内置列表 / 元组都接受，其余返回空。"""
        assert list(_as_list(ConcurrentStableList([1]))) == [1]
        assert list(_as_list([1, 2])) == [1, 2]
        assert list(_as_list((3,))) == [3]
        assert _as_list("1,2") == ConcurrentStableList()
        assert _as_list(None) == ConcurrentStableList()

    async def test_as_stable_stringifies_keys(self) -> None:
        """映射键统一字符串化；非映射返回空映射。"""
        assert dict(_as_stable({1: "a"})) == {"1": "a"}
        assert _as_stable([1]) == ConcurrentStableDict()

    async def test_as_field_permission_defaults(self) -> None:
        """缺字段容错：主键 0、字段键空串、可见可编辑默认开。"""
        permission = _as_field_permission({"form_id": True, "field_key": 5})
        assert (permission.form_id, permission.field_key) == (0, "")
        assert (permission.visible, permission.editable) == (True, True)
        explicit = _as_field_permission({"form_id": 2, "field_key": "x", "visible": False, "editable": False})
        assert (explicit.form_id, explicit.field_key, explicit.visible, explicit.editable) == (2, "x", False, False)


class TestCurrentSnapshot(UnitCase):
    """当前快照的读写与清空。"""

    async def test_set_get_and_clear(self) -> None:
        """写入后可读，置 None 即清空。"""
        token_state = get_current_permission_snapshot()
        try:
            snapshot = _snapshot(version=1)
            set_current_permission_snapshot(snapshot)
            assert get_current_permission_snapshot() is snapshot
            set_current_permission_snapshot(None)
            assert get_current_permission_snapshot() is None
        finally:
            set_current_permission_snapshot(token_state)


class TestFieldsWritable(UnitCase):
    """写时字段校验：无快照与豁免放行，不可编辑即拒。"""

    async def test_allows_without_snapshot_or_when_exempt(self) -> None:
        """未预加载与豁免层级都放行（字段粒度之外由鉴权链负责）。"""
        set_current_permission_snapshot(None)
        assert assert_fields_writable(form_id=1, values=ConcurrentStableDict({"name": "x"})) is None
        set_current_permission_snapshot(_snapshot(tier=TIER_SYSTEM_ADMIN))
        assert assert_fields_writable(form_id=1, values=ConcurrentStableDict({"name": "x"})) is None
        set_current_permission_snapshot(None)

    async def test_rejects_non_editable_fields(self) -> None:
        """含不可编辑字段即拒，并列出全部被拒字段。"""
        set_current_permission_snapshot(
            _snapshot(
                field_perms=ConcurrentStableList(
                    [
                        FieldPermission(form_id=1, field_key="name", editable=False),
                        FieldPermission(form_id=1, field_key="code", editable=False),
                    ]
                )
            )
        )
        try:
            with pytest.raises(PermissionError, match="字段不可编辑：name, code"):
                assert_fields_writable(form_id=1, values=ConcurrentStableDict({"name": "x", "code": "y", "memo": "z"}))
            # 只写可编辑字段则放行
            assert assert_fields_writable(form_id=1, values=ConcurrentStableDict({"memo": "z"})) is None
        finally:
            set_current_permission_snapshot(None)

    async def test_invisible_but_editable_does_not_block_write(self) -> None:
        """只收窄可见性不影响写入（两个维度独立）。"""
        set_current_permission_snapshot(
            _snapshot(
                field_perms=ConcurrentStableList(
                    [FieldPermission(form_id=1, field_key="memo", visible=False, editable=True)]
                )
            )
        )
        try:
            assert assert_fields_writable(form_id=1, values=ConcurrentStableDict({"memo": "z"})) is None
            assert cast("Any", get_current_permission_snapshot()).field_state(1, "memo") == (False, True)
        finally:
            set_current_permission_snapshot(None)
