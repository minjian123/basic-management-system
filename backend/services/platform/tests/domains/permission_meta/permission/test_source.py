"""权限数据来源（Kiwi 3208）：主体链取数、授权与数据范围与字段收窄、元数据索引。

平台是权限数据的**所有者**：角色域五表在租户库、菜单 / 权限码元数据在平台库。数据来源只做取数与映射，
聚合 / 快照 / 缓存全在基座引擎——故断言看「取回的原始数据」，不看算好的结果。会话由来源自己按租户上下文
开合（`session_scope`），用例只需把装配态的引擎注册表与两个工厂交进去。
"""

# pyright: reportPrivateUsage=false
# 理由：`_stable_rows` 是「脏 JSON 容错」的纯函数，没有公开入口；脏值（非序列 / 字符串 / 非映射项）只能经
# 它直接验，走真库需要把非法结构写进 JSON 列（等于造脏数据）。另断言 partial 绑定参数同 test_checker。
# pyright: reportArgumentType=false, reportUnknownLambdaType=false
# 理由：数据来源的两个工厂在本文件用「无注解 lambda」充当（真实工厂需要请求级会话）；类型参数与替身形状
# 都由装配态决定，静态层看不到——被测边界正是「工厂回调拿到什么」。
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# 理由：同上，替身工厂的形参无注解，推导出的类型部分未知；只在本文件内传递。

from __future__ import annotations

from functools import partial
from types import SimpleNamespace

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.models.platform.role import PERM_TYPE_MENU, POLICY_TYPE_SELECT
from bms_core.permission.field import BaseFieldPermissionProvider, FieldPermission
from bms_platform.domains.permission_meta.permission.source import (
    PlatformPermissionDataSource,
    _index_metadata,
    _stable_rows,
)
from bms_platform.wiring import role_grant, role_resolvers
from tests_support.cases import PlatformDualSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3208)

_FORM_ID = 4_242


class _FixedFieldProvider(BaseFieldPermissionProvider):
    """字段权限求值替身：固定回一条收窄项（业务端口，不是引擎 / 会话替身）。"""

    auto_register: bool = False

    async def resolve(
        self, *, role_ids: ConcurrentStableSet[int], form_ids: ConcurrentStableSet[int]
    ) -> ConcurrentStableList[FieldPermission]:
        """固定返回一条不可见不可编辑的收窄项（不去重、不查库）。"""
        del role_ids, form_ids
        return ConcurrentStableList(
            [FieldPermission(form_id=_FORM_ID, field_key="name", visible=False, editable=False)]
        )


class TestPermissionDataSourceSubject(PlatformDualSessionCase):
    """按用户取聚合输入（租户库角色域真表）。"""

    def _source(self, *, with_field_provider: bool = False) -> PlatformPermissionDataSource:
        """构造数据来源（真实引擎注册表 + 装配态解析器 / 授权读面工厂）。"""
        factory = (lambda tenant_session, platform_session: _FixedFieldProvider()) if with_field_provider else None
        return PlatformPermissionDataSource(
            registry=self.app.state.engine_registry,
            cache=self.app.state.cache,
            resolvers_factory=partial(role_resolvers, service_client=self.app.state.service_client),
            grants_factory=role_grant,
            field_provider_factory=factory,
            ttl=5,
        )

    async def test_subject_without_roles_is_empty(self) -> None:
        """无角色用户：只回空角色集合，不触发后续取数。"""
        user = await self.create_user(suffix="src-norole")

        data = await self._source().load_subject(user_id=int(user.id))

        assert not data.role_ids
        assert not data.role_types
        assert not data.grants

    async def test_subject_collects_grants_and_scopes(self) -> None:
        """有角色：回带角色类型、菜单授权与数据范围规则。"""
        user = await self.create_user(suffix="src-role")
        role = await self.create_role(suffix="src-role")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        await self.create_role_permission(role_id=int(role.id), target_id=7, perm_type=PERM_TYPE_MENU)
        await self.create_data_scope(
            role_id=int(role.id),
            data_source_key="dept",
            policy_type=POLICY_TYPE_SELECT,
            config=ConcurrentStableFrozenList([ConcurrentStableDict({"dept_id": 1})]),
        )

        data = await self._source().load_subject(user_id=int(user.id))

        assert data.role_ids == ConcurrentStableSet([int(role.id)]) or int(role.id) in data.role_ids
        assert data.role_types[int(role.id)] == role.role_type
        assert [(item.perm_type, item.target_id) for item in data.grants] == [(PERM_TYPE_MENU, 7)]
        assert data.data_scope_rules[0].data_source_key == "dept"
        assert dict(data.data_scope_rules[0].config[0]) == {"dept_id": 1}

    async def test_subject_ignores_unknown_permission_type(self) -> None:
        """授权类型不在三类（菜单 / 表单 / 权限码）时被过滤掉。"""
        user = await self.create_user(suffix="src-unknown")
        role = await self.create_role(suffix="src-unknown")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        await self.create_role_permission(role_id=int(role.id), target_id=9, perm_type="button")

        data = await self._source().load_subject(user_id=int(user.id))

        assert not data.grants

    async def test_subject_applies_field_provider(self) -> None:
        """登记了字段权限工厂时求值收窄项；未登记时字段全开（空集合）。"""
        user = await self.create_user(suffix="src-field")
        role = await self.create_role(suffix="src-field")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        narrowed = await self._source(with_field_provider=True).load_subject(user_id=int(user.id))
        open_all = await self._source().load_subject(user_id=int(user.id))

        assert [(item.form_id, item.field_key, item.visible) for item in narrowed.field_perms] == [
            (_FORM_ID, "name", False)
        ]
        assert not open_all.field_perms


class TestPermissionDataSourceMetadata(PlatformDualSessionCase):
    """元数据索引（平台库菜单快照 → 菜单表单 / 权限码两张索引）。"""

    async def test_load_metadata_indexes(self) -> None:
        """返回版本号与两张索引（共享平台库有菜单数据，只做结构性断言）。"""
        metadata = await self._source_metadata().load_metadata(locale="zh-CN")

        assert isinstance(metadata.version, int)
        assert isinstance(metadata.menu_forms, ConcurrentStableDict)
        assert isinstance(metadata.permission_codes, ConcurrentStableDict)

    def _source_metadata(self) -> PlatformPermissionDataSource:
        """只构造元数据路径需要的能力（解析器 / 授权读面不会用到）。"""
        return PlatformPermissionDataSource(
            registry=self.app.state.engine_registry,
            cache=self.app.state.cache,
            resolvers_factory=lambda session: ConcurrentStableList(),
            grants_factory=role_grant,
            ttl=5,
        )


class TestStableRows(PlatformUnitCase):
    """数据范围配置的脏值容错（纯函数）。"""

    async def test_non_sequence_and_text_return_empty(self) -> None:
        """非序列与字符串一律回空（字符串不是「行列表」）。"""
        assert not _stable_rows(None)
        assert not _stable_rows(123)
        assert not _stable_rows("dept")

    async def test_skips_non_mapping_items_and_casts_keys(self) -> None:
        """跳过非映射项，其余按字符串键规整为保序映射。"""
        rows = _stable_rows([ConcurrentStableDict({"a": 1}), "bad", 2])  # pyright: ignore[reportArgumentType]

        assert len(list(rows)) == 1
        assert dict(rows[0]) == {"a": 1}


class TestIndexMetadata(PlatformUnitCase):
    """快照 → 索引（菜单 → 表单 ID、按钮权限码 → 权限码字符串）。"""

    async def test_indexes_menus_and_permission_codes(self) -> None:
        """有表单的菜单进 menu_forms；按钮权限码进 permission_codes。"""
        button = SimpleNamespace(permission_id=11, permission_code="biz:query")
        form = SimpleNamespace(id=5, buttons=ConcurrentStableList([button]))
        menu = SimpleNamespace(id=3, forms=ConcurrentStableList([form]))
        empty_menu = SimpleNamespace(id=4, forms=ConcurrentStableList())
        snapshot = SimpleNamespace(version=8, menus=ConcurrentStableList([menu, empty_menu]))

        metadata = _index_metadata(snapshot)  # pyright: ignore[reportArgumentType]

        assert metadata.version == 8
        assert list(metadata.menu_forms.get(3) or ()) == [5]
        assert 4 not in metadata.menu_forms
        assert metadata.permission_codes.get(11) == "biz:query"
