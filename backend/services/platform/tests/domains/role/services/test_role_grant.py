# pyright: reportPrivateUsage=false
"""角色授权写面（Kiwi 3157）：目标校验与三类全量覆盖提交。

文件头关掉 `reportPrivateUsage`：`_ensure_targets_exist` 的「未登记授权类型跳过」与
`_match_field_whitelist` 的「字典标识不存在即拒」是两条防御分支，只有直测才能锁住。

`services/role_grant.py` 是角色授权唯一的写入口：授权三类（菜单 / 表单 / 权限码）、字段权限、数据
权限都是「先删后插 + 单事务 + 版本 +1」。授权目标校验要读**平台库元数据**（`sys_menu` / `sys_form` /
`sys_permission` / `sys_field`），角色与授权表在**租户库**，故本用例用双库会话层。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.core.exceptions import (
    ParamError,
    RoleFieldMismatchError,
    RoleNotFoundError,
    RoleScopeValueInvalidError,
    RoleTargetInvalidError,
)
from bms_core.models.platform.menu_form import SysMenu
from bms_core.models.platform.role import (
    NO_SOURCE_MENU_ID,
    PERM_TYPE_FORM,
    PERM_TYPE_MENU,
    PERM_TYPE_PERMISSION,
    POLICY_TYPE_EXTENSION,
    POLICY_TYPE_MATCH,
    POLICY_TYPE_REGION,
    POLICY_TYPE_SELECT,
    ROLE_TYPE_SECURITY,
)
from bms_core.permission.version import permission_version_key
from bms_core.scope.extensions import (
    DataScopeExtensionInfo,
    register_data_scope_extension,
    reset_data_scope_extensions,
)
from bms_platform.domains.role.repositories.role import (
    DataScopeRepository,
    RoleFieldRepository,
    RolePermissionRepository,
    RoleRepository,
    UserRoleRepository,
)
from bms_platform.domains.role.services.role_grant import (
    BUILTIN_MATCH_FIELDS,
    DataScopeGrantEntry,
    FieldGrantEntry,
    MenuMetadataChecker,
    PermissionGrantEntry,
    RoleGrantService,
)
from bms_platform.domains.role.services.separation import SeparationGuard
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3157)

_ABSENT_ID = 9_000_000_000_000_000_001


@dataclass(frozen=True)
class _Options:
    """`[data_scope].options` 的结构替身（只提供 `Mapping` 形态的选项容器）。"""

    options: ConcurrentStableDict[str, object]


class _SettingsProbe:
    """应用配置替身：只暴露 `data_scope.options`（用例改阈值，不碰全局 Settings）。"""

    auto_register = False

    def __init__(self, *, max_in_values: int) -> None:
        """初始化。

        Args:
            max_in_values: 数据选择勾选上限（<= 0 表示不限制）。
        """
        self.data_scope = _Options(options=ConcurrentStableDict({"max_in_values": max_in_values}))


def _ids(*values: int) -> ConcurrentStableSet[int]:
    """构造主键集合。

    Args:
        *values: 主键取值。

    Returns:
        ConcurrentStableSet[int]: 主键集合。
    """
    return ConcurrentStableSet(values)


def _empty_ids() -> ConcurrentStableSet[int]:
    """构造空主键集合。

    Returns:
        ConcurrentStableSet[int]: 空集合。
    """
    return ConcurrentStableSet()


def _select(*codes: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造「数据选择」策略配置。

    Args:
        codes: 勾选的字典项编码。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 配置行。
    """
    config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    for code in codes:
        config.add(ConcurrentStableDict({"item_code": code}))
    return config


class TestMenuMetadataChecker(PlatformDualDbCase):
    """平台库元数据校验器。"""

    async def test_existing_ids_empty_short_circuits(self) -> None:
        """空集合直接回空（不查库）。"""
        checker = MenuMetadataChecker(self.platform_session)

        assert not await checker.existing_ids(SysMenu, _empty_ids())

    async def test_existing_ids_hit_and_miss(self) -> None:
        """只回带真实存在的主键。"""
        menu = await self.create_menu(suffix="chk")
        checker = MenuMetadataChecker(self.platform_session)

        found = await checker.existing_ids(SysMenu, _ids(int(menu.id), _ABSENT_ID))

        assert set(found) == {int(menu.id)}

    async def test_form_field_pairs(self) -> None:
        """取表单 → 字段归属对（只含本表单的字段）。"""
        business_id = await self.create_business(suffix="chk-fp")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="chk-fp")
        checker = MenuMetadataChecker(self.platform_session)

        pairs = await checker.form_field_pairs(_ids(int(form.id)))

        assert (int(form.id), int(field.id)) in pairs

    async def test_form_field_pairs_empty(self) -> None:
        """空表单集合回空（不查库）。"""
        checker = MenuMetadataChecker(self.platform_session)

        assert not await checker.form_field_pairs(_empty_ids())


class TestRoleGrantListEntries(PlatformDualDbCase):
    """三类授权条目读取。"""

    def _service(self, *, guard: bool = False, settings: object | None = None) -> RoleGrantService:
        """构造授权服务。

        Args:
            guard: 是否注入三权校验器。
            settings: 配置替身（None 取进程单例）。

        Returns:
            RoleGrantService: 服务实例。
        """
        return RoleGrantService(
            RoleRepository(self.session),
            RolePermissionRepository(self.session),
            RoleFieldRepository(self.session),
            DataScopeRepository(self.session),
            MenuMetadataChecker(self.platform_session),
            self.uow,
            MemoryCacheRegion(),
            guard=SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if guard
            else None,
            settings=cast("Settings", settings) if settings is not None else None,
        )

    async def test_list_permission_entries(self) -> None:
        """回带授权条目；角色不存在（30041）。"""
        role = await self.create_role(suffix="gl1")
        await self.create_role_permission(role_id=int(role.id), target_id=11)
        service = self._service()

        entries = await service.list_permission_entries(int(role.id))

        assert [entry.target_id for entry in entries] == [11]
        with pytest.raises(RoleNotFoundError):
            await service.list_permission_entries(_ABSENT_ID)

    async def test_list_field_entries(self) -> None:
        """回带字段权限条目；角色不存在（30041）。"""
        role = await self.create_role(suffix="gl2")
        await self.create_role_field(role_id=int(role.id), form_id=21, field_id=22)
        service = self._service()

        entries = await service.list_field_entries(int(role.id))

        assert [(entry.form_id, entry.field_id) for entry in entries] == [(21, 22)]
        with pytest.raises(RoleNotFoundError):
            await service.list_field_entries(_ABSENT_ID)

    async def test_list_data_scope_entries(self) -> None:
        """回带数据权限条目；角色不存在（30041）。"""
        role = await self.create_role(suffix="gl3")
        await self.create_data_scope(role_id=int(role.id), data_source_key="dept")
        service = self._service()

        entries = await service.list_data_scope_entries(int(role.id))

        assert [entry.data_source_key for entry in entries] == ["dept"]
        with pytest.raises(RoleNotFoundError):
            await service.list_data_scope_entries(_ABSENT_ID)


class TestReplacePermissions(PlatformDualDbCase):
    """授权三类（菜单 / 表单 / 权限码）全量覆盖。"""

    def _service(self, *, guard: bool = False) -> RoleGrantService:
        """构造授权服务。

        Args:
            guard: 是否注入三权校验器。

        Returns:
            RoleGrantService: 服务实例。
        """
        return RoleGrantService(
            RoleRepository(self.session),
            RolePermissionRepository(self.session),
            RoleFieldRepository(self.session),
            DataScopeRepository(self.session),
            MenuMetadataChecker(self.platform_session),
            self.uow,
            MemoryCacheRegion(),
            guard=SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if guard
            else None,
        )

    async def test_replaces_all_and_bumps_version(self) -> None:
        """先删后插、回带重建条目、权限版本 +1。"""
        role = await self.create_role(suffix="rp1")
        menu = await self.create_menu(suffix="rp1")
        business_id = await self.create_business(suffix="rp1")
        form = await self.create_form(business_id=business_id, menu_id=int(menu.id))
        permission_id = await self.create_permission_code(business_id=business_id)
        await self.create_role_permission(role_id=int(role.id), target_id=999)
        cache = MemoryCacheRegion()
        service = RoleGrantService(
            RoleRepository(self.session),
            RolePermissionRepository(self.session),
            RoleFieldRepository(self.session),
            DataScopeRepository(self.session),
            MenuMetadataChecker(self.platform_session),
            self.uow,
            cache,
        )
        cache_key = permission_version_key(None)

        created = await service.replace_permissions(
            int(role.id),
            ConcurrentStableList(
                (
                    PermissionGrantEntry(perm_type=PERM_TYPE_MENU, target_id=int(menu.id)),
                    PermissionGrantEntry(perm_type=PERM_TYPE_FORM, target_id=int(form.id), source_menu_id=int(menu.id)),
                    PermissionGrantEntry(perm_type=PERM_TYPE_PERMISSION, target_id=permission_id),
                )
            ),
            tenant_id=None,
        )

        assert [entry.perm_type for entry in created] == [
            PERM_TYPE_MENU,
            PERM_TYPE_FORM,
            PERM_TYPE_PERMISSION,
        ]
        listed = await service.list_permission_entries(int(role.id))
        assert len(listed) == 3
        assert cache.get(cache_key) == 1

    async def test_rejects_unknown_perm_type(self) -> None:
        """授权类型非法（10001）。"""
        role = await self.create_role(suffix="rp2")

        with pytest.raises(ParamError):
            await self._service().replace_permissions(
                int(role.id),
                ConcurrentStableList((PermissionGrantEntry(perm_type="button", target_id=1),)),
                tenant_id=None,
            )

    async def test_rejects_duplicate_entry(self) -> None:
        """同类型同目标同来源重复（10001）。"""
        role = await self.create_role(suffix="rp3")
        menu = await self.create_menu(suffix="rp3")
        entry = PermissionGrantEntry(perm_type=PERM_TYPE_MENU, target_id=int(menu.id))

        with pytest.raises(ParamError):
            await self._service().replace_permissions(
                int(role.id), ConcurrentStableList((entry, entry)), tenant_id=None
            )

    async def test_rejects_source_menu_outside_batch(self) -> None:
        """来源菜单未在本次授权内（30046）。"""
        role = await self.create_role(suffix="rp4")
        business_id = await self.create_business(suffix="rp4")
        form = await self.create_form(business_id=business_id)

        with pytest.raises(RoleTargetInvalidError):
            await self._service().replace_permissions(
                int(role.id),
                ConcurrentStableList(
                    (PermissionGrantEntry(perm_type=PERM_TYPE_FORM, target_id=int(form.id), source_menu_id=12345),)
                ),
                tenant_id=None,
            )

    async def test_rejects_absent_target(self) -> None:
        """授权目标不存在（30046）。"""
        role = await self.create_role(suffix="rp5")

        with pytest.raises(RoleTargetInvalidError):
            await self._service().replace_permissions(
                int(role.id),
                ConcurrentStableList((PermissionGrantEntry(perm_type=PERM_TYPE_MENU, target_id=_ABSENT_ID),)),
                tenant_id=None,
            )

    async def test_rejects_absent_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().replace_permissions(_ABSENT_ID, ConcurrentStableList(), tenant_id=None)

    async def test_targets_check_skips_unregistered_perm_type(self) -> None:
        """授权类型不在目标模型表时跳过（防御分支：`_validate_perm_entries` 已收口三类，直测兜底）。"""
        await self._service()._ensure_targets_exist(
            ConcurrentStableList((PermissionGrantEntry(perm_type="invented", target_id=1),))
        )

    async def test_match_whitelist_rejects_absent_datasource(self) -> None:
        """匹配字段白名单在字典标识不存在时拒（防御分支直测）。"""
        with pytest.raises(RoleScopeValueInvalidError):
            self._service()._match_field_whitelist(self.ns.code("absent"))

    async def test_guard_allows_security_scope(self) -> None:
        """注入三权校验器时正常路径仍放行（无操作人上下文）。"""
        role = await self.create_role(suffix="rp6", role_type=ROLE_TYPE_SECURITY)
        menu = await self.create_menu(suffix="rp6")

        created = await self._service(guard=True).replace_permissions(
            int(role.id),
            ConcurrentStableList((PermissionGrantEntry(perm_type=PERM_TYPE_MENU, target_id=int(menu.id)),)),
            tenant_id=None,
        )

        assert len(created) == 1


class TestReplaceFields(PlatformDualDbCase):
    """字段权限全量覆盖。"""

    def _service(self, *, guard: bool = False) -> RoleGrantService:
        """构造授权服务。

        Args:
            guard: 是否注入三权校验器。

        Returns:
            RoleGrantService: 服务实例。
        """
        return RoleGrantService(
            RoleRepository(self.session),
            RolePermissionRepository(self.session),
            RoleFieldRepository(self.session),
            DataScopeRepository(self.session),
            MenuMetadataChecker(self.platform_session),
            self.uow,
            MemoryCacheRegion(),
            guard=SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if guard
            else None,
        )

    async def test_replaces_fields(self) -> None:
        """全量覆盖成功，回带两态。"""
        role = await self.create_role(suffix="rf1")
        business_id = await self.create_business(suffix="rf1")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="rf1")

        created = await self._service().replace_fields(
            int(role.id),
            ConcurrentStableList(
                (FieldGrantEntry(form_id=int(form.id), field_id=int(field.id), visible=False, editable=False),)
            ),
            tenant_id=None,
        )

        assert [(entry.visible, entry.editable) for entry in created] == [(False, False)]

    async def test_rejects_invisible_but_editable(self) -> None:
        """不可见即不可编辑（10001）。"""
        role = await self.create_role(suffix="rf2")

        with pytest.raises(ParamError):
            await self._service().replace_fields(
                int(role.id),
                ConcurrentStableList((FieldGrantEntry(form_id=1, field_id=2, visible=False, editable=True),)),
                tenant_id=None,
            )

    async def test_rejects_duplicate_field_entry(self) -> None:
        """同表单同字段同来源重复（10001）。"""
        role = await self.create_role(suffix="rf3")
        entry = FieldGrantEntry(form_id=1, field_id=2, source_menu_id=NO_SOURCE_MENU_ID)

        with pytest.raises(ParamError):
            await self._service().replace_fields(int(role.id), ConcurrentStableList((entry, entry)), tenant_id=None)

    async def test_rejects_field_not_in_form(self) -> None:
        """字段不属于该表单（30049）。"""
        role = await self.create_role(suffix="rf4")
        business_id = await self.create_business(suffix="rf4")
        form = await self.create_form(business_id=business_id)

        with pytest.raises(RoleFieldMismatchError):
            await self._service().replace_fields(
                int(role.id),
                ConcurrentStableList((FieldGrantEntry(form_id=int(form.id), field_id=_ABSENT_ID),)),
                tenant_id=None,
            )

    async def test_rejects_absent_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().replace_fields(_ABSENT_ID, ConcurrentStableList(), tenant_id=None)

    async def test_guard_allows_normal_path(self) -> None:
        """注入三权校验器时正常路径放行。"""
        role = await self.create_role(suffix="rf5")
        business_id = await self.create_business(suffix="rf5")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="rf5")

        created = await self._service(guard=True).replace_fields(
            int(role.id),
            ConcurrentStableList((FieldGrantEntry(form_id=int(form.id), field_id=int(field.id)),)),
            tenant_id=None,
        )

        assert len(created) == 1


class TestReplaceDataScopes(PlatformDualDbCase):
    """数据权限全量覆盖与四类策略校验。"""

    def _service(self, *, guard: bool = False, settings: object | None = None) -> RoleGrantService:
        """构造授权服务。

        Args:
            guard: 是否注入三权校验器。
            settings: 配置替身（None 取进程单例）。

        Returns:
            RoleGrantService: 服务实例。
        """
        return RoleGrantService(
            RoleRepository(self.session),
            RolePermissionRepository(self.session),
            RoleFieldRepository(self.session),
            DataScopeRepository(self.session),
            MenuMetadataChecker(self.platform_session),
            self.uow,
            MemoryCacheRegion(),
            guard=SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if guard
            else None,
            settings=cast("Settings", settings) if settings is not None else None,
        )

    async def test_select_policy_success(self) -> None:
        """数据选择策略成功落库（配置原样回带）。"""
        role = await self.create_role(suffix="rs1")

        created = await self._service().replace_data_scopes(
            int(role.id),
            ConcurrentStableList(
                (
                    DataScopeGrantEntry(
                        data_source_key="role",
                        policy_type=POLICY_TYPE_SELECT,
                        config=_select("a", "b"),
                    ),
                )
            ),
            tenant_id=None,
        )

        assert len(created) == 1
        assert [dict(item) for item in created[0].config] == [{"item_code": "a"}, {"item_code": "b"}]

    async def test_select_accepts_legacy_item_code(self) -> None:
        """兼容前端历史键 `itemCode`。"""
        role = await self.create_role(suffix="rs2")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"itemCode": "legacy"})]
        )

        created = await self._service().replace_data_scopes(
            int(role.id),
            ConcurrentStableList(
                (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_SELECT, config=config),)
            ),
            tenant_id=None,
        )

        assert len(created) == 1

    async def test_select_rejects_missing_item_code(self) -> None:
        """数据选择项缺 `item_code`（30047）。"""
        role = await self.create_role(suffix="rs3")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"other": "x"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_SELECT, config=config),)
                ),
                tenant_id=None,
            )

    async def test_select_rejects_over_limit(self) -> None:
        """勾选数超过配置阈值（30047，引导改用其它策略）。"""
        role = await self.create_role(suffix="rs4")

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service(settings=_SettingsProbe(max_in_values=2)).replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (
                        DataScopeGrantEntry(
                            data_source_key="role",
                            policy_type=POLICY_TYPE_SELECT,
                            config=_select("a", "b", "c"),
                        ),
                    )
                ),
                tenant_id=None,
            )

    async def test_region_success(self) -> None:
        """数据区域起止合法即通过。"""
        role = await self.create_role(suffix="rs5")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"start": "a", "end": "z"})]
        )

        created = await self._service().replace_data_scopes(
            int(role.id),
            ConcurrentStableList(
                (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_REGION, config=config),)
            ),
            tenant_id=None,
        )

        assert len(created) == 1

    async def test_region_rejects_missing_end(self) -> None:
        """数据区域缺结束值（30047）。"""
        role = await self.create_role(suffix="rs6")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"start": "a"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_REGION, config=config),)
                ),
                tenant_id=None,
            )

    async def test_region_rejects_incomparable(self) -> None:
        """数据区域起止不可比较（30047）。"""
        role = await self.create_role(suffix="rs7")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"start": 1, "end": "z"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_REGION, config=config),)
                ),
                tenant_id=None,
            )

    async def test_region_rejects_inverted(self) -> None:
        """数据区域开始大于结束（30047）。"""
        role = await self.create_role(suffix="rs8")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"start": "z", "end": "a"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_REGION, config=config),)
                ),
                tenant_id=None,
            )

    async def test_match_success_with_builtin_field(self) -> None:
        """内置三字段（code / name / remark）可直接用于匹配。"""
        role = await self.create_role(suffix="rs9")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"field": "code", "pattern": "A*"})]
        )

        created = await self._service().replace_data_scopes(
            int(role.id),
            ConcurrentStableList(
                (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_MATCH, config=config),)
            ),
            tenant_id=None,
        )

        assert len(created) == 1
        assert "code" in list(BUILTIN_MATCH_FIELDS)

    async def test_match_rejects_unknown_field(self) -> None:
        """匹配字段不在白名单（30047）。"""
        role = await self.create_role(suffix="rs10")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"field": "unknown", "pattern": "A*"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_MATCH, config=config),)
                ),
                tenant_id=None,
            )

    async def test_match_rejects_invalid_pattern(self) -> None:
        """匹配值含非法字符（30047）。"""
        role = await self.create_role(suffix="rs11")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"field": "code", "pattern": "a/b"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_MATCH, config=config),)
                ),
                tenant_id=None,
            )

    async def test_extension_requires_registration(self) -> None:
        """扩展权限未注册（30047）。"""
        role = await self.create_role(suffix="rs12")
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"key": "not-registered"})]
        )

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_EXTENSION, config=config),)
                ),
                tenant_id=None,
            )

    async def test_extension_registered_passes(self) -> None:
        """扩展权限已注册即通过（注册表收尾复位）。"""
        role = await self.create_role(suffix="rs13")
        register_data_scope_extension(DataScopeExtensionInfo(key=self.ns.code("ext"), label="测试扩展"))
        config: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            [ConcurrentStableDict({"key": self.ns.code("ext")})]
        )
        try:
            created = await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_EXTENSION, config=config),)
                ),
                tenant_id=None,
            )
        finally:
            reset_data_scope_extensions()

        assert len(created) == 1

    async def test_rejects_unknown_policy(self) -> None:
        """策略非法（30047）。"""
        role = await self.create_role(suffix="rs14")

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (DataScopeGrantEntry(data_source_key="role", policy_type="invented", config=_select("a")),)
                ),
                tenant_id=None,
            )

    async def test_rejects_unknown_datasource(self) -> None:
        """字典标识不存在（30047）。"""
        role = await self.create_role(suffix="rs15")

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id),
                ConcurrentStableList(
                    (
                        DataScopeGrantEntry(
                            data_source_key=self.ns.code("absent"),
                            policy_type=POLICY_TYPE_SELECT,
                            config=_select("a"),
                        ),
                    )
                ),
                tenant_id=None,
            )

    async def test_rejects_duplicate_source_and_policy(self) -> None:
        """同字典同策略只允许一条（30047）。"""
        role = await self.create_role(suffix="rs16")
        entry = DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_SELECT, config=_select("a"))

        with pytest.raises(RoleScopeValueInvalidError):
            await self._service().replace_data_scopes(
                int(role.id), ConcurrentStableList((entry, entry)), tenant_id=None
            )

    async def test_rejects_absent_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().replace_data_scopes(_ABSENT_ID, ConcurrentStableList(), tenant_id=None)

    async def test_guard_allows_normal_path(self) -> None:
        """注入三权校验器时正常路径放行。"""
        role = await self.create_role(suffix="rs17")

        created = await self._service(guard=True).replace_data_scopes(
            int(role.id),
            ConcurrentStableList(
                (DataScopeGrantEntry(data_source_key="role", policy_type=POLICY_TYPE_SELECT, config=_select("a")),)
            ),
            tenant_id=None,
        )

        assert len(created) == 1
