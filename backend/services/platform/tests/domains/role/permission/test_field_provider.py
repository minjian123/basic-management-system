"""角色字段权限 provider（Kiwi 3149）：两库合流、表单过滤与多角色从严。

`permission/field_provider.py` 是基础版字段权限求值器：收窄项在租户库（`sys_role_field`），字段键在
平台库（`sys_field`）——一次求值要同时读两边，故用双库会话层（`PlatformDualDbCase`）。
"""

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.exceptions import ConflictError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.outbox.null import NullOutboxStore
from bms_core.permission.field import DEFAULT_FIELD_PERMISSION_PROVIDER_KEY, BaseFieldPermissionProvider
from bms_platform.domains.menu_form.repositories.menu import (
    ButtonRepository,
    FieldRepository,
    FormRepository,
    MenuFormRepository,
    MenuRepository,
)
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.permission_meta.repositories.business import (
    ActionRepository,
    BusinessRepository,
    PermissionRepository,
)
from bms_platform.domains.role.permission.field_provider import (
    StaticFieldPermissionProvider,
    build_static_field_provider,
)
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3149)


class TestStaticFieldPermissionProvider(PlatformDualDbCase):
    """收窄项求值。"""

    async def test_empty_role_ids_returns_empty(self) -> None:
        """无角色直接返回空（不查两库）。"""
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        assert not await provider.resolve(role_ids=ConcurrentStableSet(), form_ids=ConcurrentStableSet())

    async def test_no_narrowing_rows_returns_empty(self) -> None:
        """角色存在但无字段权限行时返回空（`rows` 空分支）。"""
        role = await self.create_role(suffix="nf")
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        assert not await provider.resolve(role_ids=ConcurrentStableSet({int(role.id)}), form_ids=ConcurrentStableSet())

    async def test_resolves_narrowing_entry(self) -> None:
        """一条收窄项按 `(表单, 字段键)` 回带可见 / 可编辑两态。"""
        business_id = await self.create_business(suffix="fp1")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="amount")
        role = await self.create_role(suffix="fp1")
        await self.create_role_field(
            role_id=int(role.id), form_id=int(form.id), field_id=int(field.id), visible=False, editable=False
        )
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        permissions = await provider.resolve(
            role_ids=ConcurrentStableSet({int(role.id)}), form_ids=ConcurrentStableSet()
        )

        assert len(permissions) == 1
        entry = permissions[0]
        assert (entry.form_id, entry.field_key, entry.visible, entry.editable) == (
            int(form.id),
            self.ns.code("amount"),
            False,
            False,
        )

    async def test_form_filter_skips_other_forms(self) -> None:
        """给定表单集合时，集合外表单的收窄项被跳过。"""
        business_id = await self.create_business(suffix="fp2")
        wanted = await self.create_form(business_id=business_id)
        other = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(wanted.id), suffix="f")
        role = await self.create_role(suffix="fp2")
        await self.create_role_field(
            role_id=int(role.id), form_id=int(wanted.id), field_id=int(field.id), visible=False
        )
        await self.create_role_field(role_id=int(role.id), form_id=int(other.id), field_id=int(field.id), visible=False)
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        permissions = await provider.resolve(
            role_ids=ConcurrentStableSet({int(role.id)}), form_ids=ConcurrentStableSet({int(wanted.id)})
        )

        assert [entry.form_id for entry in permissions] == [int(wanted.id)]

    async def test_unknown_field_id_is_skipped(self) -> None:
        """字段主键在平台库查不到键时跳过（两库不同步的脏行不报错）。"""
        business_id = await self.create_business(suffix="fp3")
        form = await self.create_form(business_id=business_id)
        role = await self.create_role(suffix="fp3")
        await self.create_role_field(
            role_id=int(role.id), form_id=int(form.id), field_id=self.user_id() + 1, visible=False
        )
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        assert not await provider.resolve(role_ids=ConcurrentStableSet({int(role.id)}), form_ids=ConcurrentStableSet())

    async def test_multi_role_narrowing_takes_logical_and(self) -> None:
        """多角色命中同一字段时取逻辑与（任一角色不可见即不可见、不可编辑即不可编辑）。"""
        business_id = await self.create_business(suffix="fp4")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="secret")
        first = await self.create_role(suffix="fp4a")
        second = await self.create_role(suffix="fp4b")
        await self.create_role_field(
            role_id=int(first.id), form_id=int(form.id), field_id=int(field.id), visible=False, editable=False
        )
        await self.create_role_field(
            role_id=int(second.id), form_id=int(form.id), field_id=int(field.id), visible=True, editable=False
        )
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        permissions = await provider.resolve(
            role_ids=ConcurrentStableSet({int(first.id), int(second.id)}), form_ids=ConcurrentStableSet()
        )

        assert len(permissions) == 1
        assert (permissions[0].visible, permissions[0].editable) == (False, False)

    async def test_multi_role_visible_only_when_all_allow(self) -> None:
        """两角色都可见可编辑时结果可见可编辑（逻辑与的另一侧）。"""
        business_id = await self.create_business(suffix="fp5")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="open")
        first = await self.create_role(suffix="fp5a")
        second = await self.create_role(suffix="fp5b")
        await self.create_role_field(role_id=int(first.id), form_id=int(form.id), field_id=int(field.id))
        await self.create_role_field(role_id=int(second.id), form_id=int(form.id), field_id=int(field.id))
        provider = StaticFieldPermissionProvider(self.session, self.platform_session)

        permissions = await provider.resolve(
            role_ids=ConcurrentStableSet({int(first.id), int(second.id)}), form_ids=ConcurrentStableSet()
        )

        assert len(permissions) == 1
        assert (permissions[0].visible, permissions[0].editable) == (True, True)


class TestFieldProviderFactory(PlatformDualDbCase):
    """工厂与登记键。"""

    async def test_factory_builds_provider_with_default_key(self) -> None:
        """工厂返回 provider 实例且 key 为默认登记键。"""
        provider = build_static_field_provider(self.session, self.platform_session)

        assert isinstance(provider, StaticFieldPermissionProvider)
        assert isinstance(provider, BaseFieldPermissionProvider)
        assert provider.key == DEFAULT_FIELD_PERMISSION_PROVIDER_KEY


class TestMenuMetadataOwnership(PlatformDualDbCase):
    """元数据快照与按钮 / 字段清单的归属列（`mid`）。

    为什么放在本文件：`StaticFieldPermissionProvider` 解析字段键（`sys_field.mid → field_key`）与
    权限快照的字段 / 按钮分桶同源——两处都按**明细归属列 `mid`** 关联表单。本类顺带把上游同一口径
    锁住（快照构建、清单映射与按钮 / 字段的改删都不得再退回 `form_id`）。
    """

    def _service(self) -> MenuFormService:
        """构造菜单表单服务（平台库工作单元 + 平台库仓储）。

        Returns:
            MenuFormService: 服务实例。
        """
        session = self.platform_session
        return MenuFormService(
            uow=DbUnitOfWork(session),
            businesses=BusinessRepository(session),
            actions=ActionRepository(session),
            permissions=PermissionRepository(session),
            menus=MenuRepository(session),
            forms=FormRepository(session),
            menu_forms=MenuFormRepository(session),
            buttons=ButtonRepository(session),
            fields=FieldRepository(session),
            outbox=NullOutboxStore(),
            cache=MemoryCacheRegion(),
        )

    async def test_snapshot_builds_and_listing_uses_mid(self) -> None:
        """经服务建钮建字段（写入传 `mid`），快照构建与两份清单都回带表单主键。"""
        business_id = await self.create_business(suffix="own1")
        form = await self.create_form(business_id=business_id)
        permission_id = await self.create_permission_code(business_id=business_id)
        service = self._service()
        await service.create_field(
            form_id=int(form.id),
            field_key=self.ns.code("own1"),
            type="input",
            sort=1,
            status="enabled",
            i18n=ConcurrentStableDict({"zh-CN": "字段一", "en": "Field One"}),
        )
        await service.create_button(
            form_id=int(form.id),
            permission_id=permission_id,
            name="按钮一",
            type="toolbar",
            sort=1,
            status="enabled",
        )
        await service.invalidate()

        snapshot = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=0)
        buttons = await service.list_buttons(int(form.id))
        fields = await service.list_fields(int(form.id))

        assert snapshot.version >= 1
        assert [int(item.form_id) for item in buttons.items] == [int(form.id)]
        assert [int(item.form_id) for item in fields.items] == [int(form.id)]

    async def test_update_and_delete_button(self) -> None:
        """按钮改 / 删按 `mid` 找到所属表单（发布事件带表单主键）。"""
        business_id = await self.create_business(suffix="own2")
        form = await self.create_form(business_id=business_id)
        permission_id = await self.create_permission_code(business_id=business_id)
        service = self._service()
        button = await service.create_button(
            form_id=int(form.id),
            permission_id=permission_id,
            name="改前按钮",
            type="toolbar",
            sort=1,
            status="enabled",
        )

        updated = await service.update_button(
            int(button.id),
            permission_id=permission_id,
            name="改后按钮",
            type="interface",
            sort=2,
            status="enabled",
        )
        await service.delete_button(int(button.id))
        listed = await service.list_buttons(int(form.id))

        assert updated.name == "改后按钮"
        assert [int(item.id) for item in listed.items] == []

    async def test_update_button_rejects_duplicate_permission(self) -> None:
        """同表单同权限码已被别的按钮占用时拒绝改（唯一性探测按 `mid` 命中）。"""
        business_id = await self.create_business(suffix="own4")
        form = await self.create_form(business_id=business_id)
        first_perm = await self.create_permission_code(business_id=business_id)
        second_perm = await self.create_permission_code(business_id=business_id, action_code="manage")
        service = self._service()
        first = await service.create_button(
            form_id=int(form.id),
            permission_id=first_perm,
            name="甲按钮",
            type="toolbar",
            sort=1,
            status="enabled",
        )
        await service.create_button(
            form_id=int(form.id),
            permission_id=second_perm,
            name="乙按钮",
            type="toolbar",
            sort=2,
            status="enabled",
        )

        with pytest.raises(ConflictError):
            await service.update_button(
                int(first.id),
                permission_id=second_perm,
                name="甲按钮",
                type="toolbar",
                sort=1,
                status="enabled",
            )

    async def test_update_and_delete_field(self) -> None:
        """字段改 / 删按 `mid` 找到所属表单（改后清单仍回带表单归属）。"""
        business_id = await self.create_business(suffix="own3")
        form = await self.create_form(business_id=business_id)
        service = self._service()
        field, _ = await service.create_field(
            form_id=int(form.id),
            field_key=self.ns.code("own3"),
            type="input",
            sort=1,
            status="enabled",
            i18n=ConcurrentStableDict({"zh-CN": "字段三", "en": "Field Three"}),
        )
        names: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "改后字段", "en": "Renamed"})

        updated, i18n = await service.update_field(int(field.id), type="input", sort=3, status="enabled", i18n=names)
        await service.delete_field(int(field.id))
        listed = await service.list_fields(int(form.id))

        assert updated.name == "改后字段"
        assert i18n.get("zh-CN") == "改后字段"
        assert [int(item.id) for item in listed.items] == []
