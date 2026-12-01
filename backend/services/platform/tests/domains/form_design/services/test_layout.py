"""表单定制服务（Kiwi 3180）：三层读写、层级恢复默认、生效解析与缓存失效。

布局 / 属性 / 自建字段都在租户库，平台库的元数据与字段权限经端口注入。本用例用真库真会话造层级行，
元数据与字段权限以端口替身注入（只回形状），逐条验证「层级组合校验」「整份覆盖」「超管判定」
「权限剔除」与「写后失效缓存」五条口径。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import pytest

from bms_core.cache.base import CacheRegion
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    FormAttrInvalidError,
    FormLayoutInvalidError,
    FormNotCustomizableError,
)
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.optionset.base import OptionItem
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.optionset.manifest import ManifestOptionSet, OptionSetRecord
from bms_core.outbox.base import BaseOutboxStore
from bms_platform.domains.form_design.ports import FormMetadataPort, PermissionPort, RolePort
from bms_platform.domains.form_design.repositories.adapters import OptionSetAdapter
from bms_platform.domains.form_design.repositories.field_ext_i18n import FieldExtI18nRepository
from bms_platform.domains.form_design.repositories.layout import (
    FieldAttrRepository,
    FieldExtRepository,
    FormLayoutRepository,
)
from bms_platform.domains.form_design.services.layout import (
    CACHE_DOMAIN,
    FORM_UPDATED_EVENT,
    FormDesignService,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3180)

_OPTION_SET_KEY = "bms.form_design.layout.status"
"""本用例独占的选项集标识。"""


@dataclass(frozen=True)
class _FieldView:
    """平台字段快照替身。"""

    field_key: str
    name: str
    type: str = "input"
    sort: int = 0
    status: str = "enabled"


@dataclass(frozen=True)
class _Snapshot:
    """表单元数据快照替身。"""

    form_code: str
    form_id: int = 1
    table_name: str | None = "sys_role"
    fields: ConcurrentStableFrozenList[_FieldView] = field(
        default_factory=lambda: ConcurrentStableFrozenList[_FieldView]()
    )


class _MetadataPort:
    """元数据读面替身（exists=False 模拟不可定制）。"""

    def __init__(
        self,
        *,
        fields: ConcurrentStableFrozenList[_FieldView] | None = None,
        exists: bool = True,
    ) -> None:
        """初始化。

        Args:
            fields: 平台字段清单。
            exists: 业务码是否存在。
        """
        self._fields = (
            fields if fields is not None else ConcurrentStableFrozenList((_FieldView(field_key="name", name="名称"),))
        )
        self._exists = exists

    async def load(self, form_code: str) -> _Snapshot | None:
        """回带构造时给定的快照。

        Args:
            form_code: 表单标识。

        Returns:
            _Snapshot | None: 快照。
        """
        if not self._exists:
            return None
        return _Snapshot(form_code=form_code, fields=self._fields)


class _PermissionPort:
    """字段权限读面替身。"""

    def __init__(self, narrowing: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] | None = None) -> None:
        """初始化。

        Args:
            narrowing: 单字段的收窄项清单（None 表示无收窄）。
        """
        self._narrowing = narrowing if narrowing is not None else ConcurrentStableFrozenList()

    async def resolve(
        self,
        *,
        form_id: int,
        role_ids: ConcurrentStableList[int],
    ) -> ConcurrentStableDict[str, ConcurrentStableFrozenList[ConcurrentStableDict[str, object]]]:
        """按字段键回带构造时给定的收窄项。

        Args:
            form_id: 表单主键。
            role_ids: 角色集。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableFrozenList[ConcurrentStableDict[str, object]]]: 收窄项。
        """
        del form_id, role_ids
        if not self._narrowing:
            return ConcurrentStableDict()
        narrowed: ConcurrentStableDict[str, ConcurrentStableFrozenList[ConcurrentStableDict[str, object]]] = (
            ConcurrentStableDict()
        )
        narrowed.set(
            "name",
            cast("ConcurrentStableFrozenList[ConcurrentStableDict[str, object]]", self._narrowing),
        )
        return narrowed


class _RolePort:
    """角色集读面替身。"""

    def __init__(self, pairs: ConcurrentStableList[tuple[str, int]] | None = None) -> None:
        """初始化。

        Args:
            pairs: 角色类型与主键（None 表示无角色）。
        """
        self._pairs = pairs if pairs is not None else ConcurrentStableFrozenList()

    async def roles_of_user(self, user_id: int) -> ConcurrentStableList[tuple[str, int]]:
        """回带构造时给定的角色集。

        Args:
            user_id: 用户主键。

        Returns:
            ConcurrentStableList[tuple[str, int]]: 角色集。
        """
        del user_id
        return ConcurrentStableList(self._pairs)


class _OutboxStore:
    """发件箱替身：只记录入队信封。"""

    def __init__(self) -> None:
        """初始化空信封清单。"""
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, envelope: EventEnvelope) -> None:
        """记录信封。

        Args:
            session: 会话（替身忽略）。
            envelope: 事件信封。
        """
        del session
        self.events.add(envelope)


def _option_sets() -> OptionSetAdapter:
    """登记本用例的选项集并包成端口。

    Returns:
        OptionSetAdapter: 选项集端口。
    """
    registry = LocalOptionSetRegistry()
    registry.register(
        ManifestOptionSet(
            OptionSetRecord(
                option_set_key=_OPTION_SET_KEY,
                name="测试状态",
                items=ConcurrentStableFrozenList(
                    (OptionItem(value="enabled", label="启用"), OptionItem(value="disabled", label="停用"))
                ),
            )
        )
    )
    return OptionSetAdapter(registry)


def _layout_config(*keys: str) -> ConcurrentStableDict[str, object]:
    """构造一份最小布局配置。

    Args:
        *keys: 分区内字段键。

    Returns:
        ConcurrentStableDict[str, object]: 布局配置。
    """
    return ConcurrentStableDict(
        {
            "main": ConcurrentStableDict(
                {
                    "sections": ConcurrentStableList(
                        (
                            ConcurrentStableDict(
                                {
                                    "key": "s1",
                                    "title": "基本信息",
                                    "columns": 2,
                                    "fields": ConcurrentStableList(ConcurrentStableDict({"key": key}) for key in keys),
                                }
                            ),
                        )
                    )
                }
            )
        }
    )


class TestFormDesignService(PlatformTenantDbCase):
    """布局 / 属性服务。"""

    def _service(
        self,
        *,
        metadata: _MetadataPort | None = None,
        permissions: _PermissionPort | None = None,
        roles: _RolePort | None = None,
        outbox: _OutboxStore | None = None,
        cache: CacheRegion | None = None,
    ) -> FormDesignService:
        """构造表单定制服务（依赖全真仓储 + 端口替身）。

        Args:
            metadata: 元数据读面替身。
            permissions: 字段权限读面替身（None 表示不叠加）。
            roles: 角色集读面替身（None 表示无读面）。
            outbox: 发件箱替身。
            cache: 缓存 Region（None 用进程内实现）。

        Returns:
            FormDesignService: 服务实例。
        """
        return FormDesignService(
            session=self.session,
            uow=self.uow,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            ext_i18n=FieldExtI18nRepository(self.session),
            metadata=cast("FormMetadataPort", metadata or _MetadataPort()),
            permissions=cast("PermissionPort", permissions) if permissions is not None else None,
            roles=cast("RolePort", roles) if roles is not None else None,
            option_sets=_option_sets(),
            cache=cache or MemoryCacheRegion(domain=CACHE_DOMAIN),
            outbox=cast("BaseOutboxStore", outbox or _OutboxStore()),
            tenant="ns_tenant",
        )

    async def test_list_levels_requires_customizable_form(self) -> None:
        """业务码不可定制时拒（40401）。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(exists=False)).list_levels(self.slug("absent"))

    async def test_list_levels_returns_three_groups(self) -> None:
        """三层布局 / 属性 / 自建字段一并回。"""
        form_code = self.slug("levels")
        await self.create_form_layout(form_code=form_code, scope="tenant")
        await self.create_form_field_attr(form_code=form_code, field_key="name")
        await self.create_ext_field(form_code=form_code, suffix="f")

        layouts, attrs, ext_rows = await self._service().list_levels(form_code)

        assert [row.scope for row in layouts] == ["tenant"]
        assert [row.field_key for row in attrs] == ["name"]
        assert [row.field_key for row in ext_rows] == [self.slug("f")]

    async def test_effect_falls_back_to_empty_grid(self) -> None:
        """无任何层级配置时回空栅格（来源 empty、回退标记真）。"""
        form_code = self.slug("effect1")

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert (assembled.source, assembled.fallback) == ("empty", True)
        assert [item["key"] for item in assembled.fields] == ["name"]

    async def test_effect_hits_tenant_layer(self) -> None:
        """租户覆盖命中（来源 tenant）。"""
        form_code = self.slug("effect2")
        await self.create_form_layout(form_code=form_code, scope="tenant", layout_config=_layout_config("name"))

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert (assembled.source, assembled.fallback) == ("tenant", False)

    async def test_effect_applies_permission_narrowing(self) -> None:
        """字段权限收窄：不可见字段从清单与引用中剔除，可编辑标记随响应下发。"""
        form_code = self.slug("effect3")
        await self.create_form_layout(form_code=form_code, scope="tenant", layout_config=_layout_config("name"))
        permissions = _PermissionPort(
            ConcurrentStableFrozenList(
                (
                    ConcurrentStableDict({"visible": False, "editable": True}),
                    ConcurrentStableDict({"visible": True, "editable": False}),
                )
            )
        )

        assembled = await self._service(permissions=permissions).effect(
            form_code, level="role", role_types=ConcurrentStableList((("custom", 1),))
        )

        assert [item["key"] for item in assembled.fields] == []
        assert dict(assembled.permissions["name"]) == {"visible": False, "editable": False}

    async def test_effect_keeps_visible_narrowing(self) -> None:
        """收窄项 `visible=True` 只记可编辑标记、不进不可见集合。"""
        form_code = self.slug("effect6")
        await self.create_form_layout(form_code=form_code, scope="tenant", layout_config=_layout_config("name"))
        permissions = _PermissionPort(
            ConcurrentStableFrozenList((ConcurrentStableDict({"visible": True, "editable": False}),))
        )

        assembled = await self._service(permissions=permissions).effect(
            form_code, level="role", role_types=ConcurrentStableList((("custom", 1),))
        )

        assert [item["key"] for item in assembled.fields] == ["name"]
        assert dict(assembled.permissions["name"]) == {"visible": True, "editable": False}

    async def test_effect_option_sets_from_duplicate_ext(self) -> None:
        """两个自建字段用同一选项集时只解析一次快照（标识去重）。"""
        form_code = self.slug("effect7")
        await self.create_ext_field(
            form_code=form_code, suffix="a", field_type="option", option_set_key=_OPTION_SET_KEY
        )
        await self.create_ext_field(
            form_code=form_code, suffix="b", field_type="option", option_set_key=_OPTION_SET_KEY
        )

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert [item["optionSetKey"] for item in assembled.option_sets] == [_OPTION_SET_KEY]

    async def test_effect_ignores_non_object_attrs(self) -> None:
        """属性行 JSON 非对象（数组）时跳过选项集解析（坏配置不阻断渲染）。"""
        form_code = self.slug("effect8")
        await self.create_form_field_attr(form_code=form_code, field_key="name", attrs=[])

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert not assembled.option_sets

    async def test_effect_collects_option_sets(self) -> None:
        """自建字段与属性里的选项集标识去重解析成快照。"""
        form_code = self.slug("effect4")
        await self.create_ext_field(
            form_code=form_code, suffix="f", field_type="option", option_set_key=_OPTION_SET_KEY
        )
        await self.create_form_field_attr(
            form_code=form_code, field_key="name", attrs={"optionSetKey": _OPTION_SET_KEY}
        )

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert [item["optionSetKey"] for item in assembled.option_sets] == [_OPTION_SET_KEY]

    async def test_role_types_reads_port(self) -> None:
        """有读面时按用户取角色集；无用户 / 无读面回空。"""
        service = self._service(roles=_RolePort(ConcurrentStableFrozenList((("custom", 3),))))

        assert list(await service.role_types(1)) == [("custom", 3)]
        assert not await service.role_types(None)
        assert not await self._service().role_types(1)

    async def test_save_layout_creates_then_overwrites(self) -> None:
        """同层级整份覆盖：首次建行、再次覆盖、并发事件与缓存失效各一次。"""
        form_code = self.slug("save1")
        outbox = _OutboxStore()
        service = self._service(outbox=outbox)

        created = await service.save_layout(
            form_code=form_code, scope="tenant", role_id=0, layout_config=_layout_config("name")
        )
        updated = await service.save_layout(
            form_code=form_code, scope="tenant", role_id=0, layout_config=_layout_config()
        )

        assert created.id == updated.id
        assert [event.event_type for event in outbox.events] == [FORM_UPDATED_EVENT, FORM_UPDATED_EVENT]
        assert dict(outbox.events[0].payload)["changed_type"] == "layout"

    async def test_save_layout_rejects_bad_scope(self) -> None:
        """层级非法 / 角色层级缺角色 / 非角色层级带角色（40403）。"""
        service = self._service()
        form_code = self.slug("save2")

        with pytest.raises(FormLayoutInvalidError):
            await service.save_layout(form_code=form_code, scope="unknown", role_id=0, layout_config=_layout_config())
        with pytest.raises(FormLayoutInvalidError):
            await service.save_layout(form_code=form_code, scope="role", role_id=0, layout_config=_layout_config())
        with pytest.raises(FormLayoutInvalidError):
            await service.save_layout(form_code=form_code, scope="tenant", role_id=5, layout_config=_layout_config())

    async def test_save_layout_requires_platform_admin(self) -> None:
        """平台层级写操作要求平台超管（30001）。"""
        form_code = self.slug("save3")
        service = self._service(roles=_RolePort(ConcurrentStableFrozenList((("custom", 1),))))

        with pytest.raises(BizPermissionError):
            await service.save_layout(
                form_code=form_code,
                scope="platform",
                role_id=0,
                layout_config=_layout_config("name"),
                require_platform_admin=True,
                user_id=1,
            )

    async def test_save_layout_allows_platform_admin(self) -> None:
        """平台超管可维护平台默认层级。"""
        form_code = self.slug("save4")
        service = self._service(roles=_RolePort(ConcurrentStableFrozenList((("platform_admin", 9),))))

        row = await service.save_layout(
            form_code=form_code,
            scope="platform",
            role_id=0,
            layout_config=_layout_config("name"),
            require_platform_admin=True,
            user_id=1,
        )

        assert (row.scope, row.role_id) == ("platform", 0)

    async def test_save_layout_requires_customizable_form(self) -> None:
        """业务码不可定制时拒（40401），在写事务之前判定。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(exists=False)).save_layout(
                form_code=self.slug("save5"), scope="tenant", role_id=0, layout_config=_layout_config()
            )

    async def test_save_attrs_replaces_level(self) -> None:
        """属性整份覆盖：旧键被清、按传入序重建、发事件。"""
        form_code = self.slug("attrs1")
        await self.create_form_field_attr(form_code=form_code, field_key="old", scope="tenant")
        outbox = _OutboxStore()

        rows = await self._service(outbox=outbox).save_attrs(
            form_code=form_code,
            scope="tenant",
            role_id=0,
            items=ConcurrentStableList((("name", {"required": True}, "input"),)),
        )

        assert [row.field_key for row in rows] == ["name"]
        assert dict(outbox.events[0].payload)["changed_type"] == "attr"
        remaining = await self._service().list_levels(form_code)
        assert [row.field_key for row in remaining[1]] == ["name"]

    async def test_save_attrs_requires_customizable_form(self) -> None:
        """业务码不可定制时拒（40401），在写事务之前判定。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(exists=False)).save_attrs(
                form_code=self.slug("attrs0"), scope="tenant", role_id=0, items=ConcurrentStableList()
            )

    async def test_save_attrs_with_registered_option_set(self) -> None:
        """属性带已登记选项集时按值域校验默认值（枚举字段必须配选项集来源）。"""
        rows = await self._service().save_attrs(
            form_code=self.slug("attrs5"),
            scope="tenant",
            role_id=0,
            items=ConcurrentStableList(
                (("kind", {"optionSetKey": _OPTION_SET_KEY, "defaultValue": "enabled"}, "option"),)
            ),
        )

        assert [row.field_key for row in rows] == ["kind"]

    async def test_save_attrs_platform_layer_allows_admin(self) -> None:
        """平台层级属性写入对平台超管放行。"""
        rows = await self._service(roles=_RolePort(ConcurrentStableList((("platform_admin", 9),)))).save_attrs(
            form_code=self.slug("attrs6"),
            scope="platform",
            role_id=0,
            items=ConcurrentStableList((("name", {}, "input"),)),
            require_platform_admin=True,
            user_id=1,
        )

        assert [row.field_key for row in rows] == ["name"]

    async def test_effect_option_sets_from_attrs_only(self) -> None:
        """只有属性（无自建字段）带选项集标识时也解析成快照。"""
        form_code = self.slug("effect5")
        await self.create_form_field_attr(
            form_code=form_code, field_key="name", attrs={"optionSetKey": _OPTION_SET_KEY}
        )

        assembled = await self._service().effect(form_code, level="role", role_types=ConcurrentStableList())

        assert [item["optionSetKey"] for item in assembled.option_sets] == [_OPTION_SET_KEY]

    async def test_save_attrs_rejects_invalid_attrs(self) -> None:
        """属性非法（如长度规则缺上下限）时拒（40408）。"""
        with pytest.raises(FormAttrInvalidError):
            await self._service().save_attrs(
                form_code=self.slug("attrs2"),
                scope="tenant",
                role_id=0,
                items=ConcurrentStableList((("name", {"rules": [{"kind": "length"}]}, "input"),)),
            )

    async def test_delete_layout_by_id(self) -> None:
        """按主键删布局：不存在回 None、存在回（行, 是否删到）。"""
        form_code = self.slug("del1")
        row = await self.create_form_layout(form_code=form_code, scope="tenant")
        service = self._service()

        assert await service.delete_layout_by_id(9_000_000_000_000_000_001) is None
        deleted = await service.delete_layout_by_id(int(row.id))

        assert deleted is not None
        assert deleted[1] is True
        assert not await FormLayoutRepository(self.session).list_by_form(form_code)

    async def test_delete_platform_layout_requires_admin(self) -> None:
        """删除平台层级布局同样判平台超管（30001）。"""
        form_code = self.slug("del2")
        row = await self.create_form_layout(form_code=form_code, scope="platform")
        service = self._service(roles=_RolePort(ConcurrentStableFrozenList((("custom", 1),))))

        with pytest.raises(BizPermissionError):
            await service.delete_layout_by_id(int(row.id), require_platform_admin_check=True, user_id=1)

    async def test_delete_attrs_by_id(self) -> None:
        """按主键删属性层级：不存在回 None、存在清该层。"""
        form_code = self.slug("del3")
        row = await self.create_form_field_attr(form_code=form_code, field_key="name")
        service = self._service()

        assert await service.delete_attrs_by_id(9_000_000_000_000_000_002) is None
        deleted = await service.delete_attrs_by_id(int(row.id))

        assert deleted is not None
        assert deleted[1] is True
        assert not await FieldAttrRepository(self.session).list_by_form(form_code)

    async def test_delete_platform_attrs_requires_admin(self) -> None:
        """删除平台层级属性同样判平台超管。"""
        form_code = self.slug("del4")
        row = await self.create_form_field_attr(form_code=form_code, field_key="name", scope="platform")
        service = self._service(roles=_RolePort(ConcurrentStableFrozenList((("custom", 1),))))

        with pytest.raises(BizPermissionError):
            await service.delete_attrs_by_id(int(row.id), require_platform_admin_check=True, user_id=1)

    async def test_config_accessors_normalise(self) -> None:
        """布局与属性的库内文本经访问器归一（坏 JSON 容错）。"""
        form_code = self.slug("norm")
        layout = await self.create_form_layout(
            form_code=form_code, scope="tenant", layout_config=_layout_config("name")
        )
        attr_row = await self.create_form_field_attr(form_code=form_code, field_key="name", attrs={"required": True})
        service = self._service()

        main = cast("ConcurrentStableDict[str, object]", service.layout_config_of(layout)["main"])
        assert main["sections"]
        assert dict(service.attrs_of(attr_row)) == {"required": True}

    async def test_ext_field_service_shares_dependencies(self) -> None:
        """自建字段服务复用同一会话 / 元数据 / 选项集（构造即成功）。"""
        from bms_core.lock.base import BaseDistributedLock

        class _Lock:
            """锁替身（本用例只验证构造，不取锁）。"""

        service = self._service()

        ext_service = service.ext_field_service(cast("BaseDistributedLock", _Lock()))

        assert ext_service is not None

    async def test_invalidate_form_clears_cache(self) -> None:
        """失效回调清布局 / 字段两键并递增版本（缓存不可用时只告警）。"""
        cache = MemoryCacheRegion(domain=CACHE_DOMAIN)
        service = self._service(cache=cache)
        layout_key = cache.build_key("layout:ns_form", tenant="ns_tenant")
        await cache.aset(layout_key, {"main": {}}, 60)

        await service.invalidate_form("ns_form")

        assert await cache.aget(layout_key) is None
        assert await cache.aget(cache.build_key("version", tenant="ns_tenant")) == 1

    async def test_delete_layout_twice_is_idempotent(self) -> None:
        """同一行连续删除两次：第二次取不到行即回 None（不抛错）。"""
        form_code = self.slug("lock")
        row = await self.create_form_layout(form_code=form_code, scope="tenant")
        service = self._service()

        first = await service.delete_layout_by_id(int(row.id))
        second = await service.delete_layout_by_id(int(row.id))

        assert first is not None
        assert second is None
