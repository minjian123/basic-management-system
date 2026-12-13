"""菜单表单服务（Kiwi 3301）：快照与缓存、四类元数据的增改删、锚点校验与留痕、同事务事件。

两条口径决定了本文件的结构：

- **快照只收启用态**：业务码 / 动作码 / 权限码 / 菜单 / 表单 / 按钮 / 字段任一层停用即从快照剔除，
  挂接链断裂（表单无业务码、按钮无权限码）同样跳过——这些分支只能靠**造停用行**触达；
- **写路径一个事务包住「探测 + 写 + 发件箱」**：事件断言走真发货箱（`SqlOutboxStore`，平台库），
  引用保护走真角色授权行（租户库），跨域探测实现由装配面 `build_menu_service` 给出。

缓存一律注入进程内 `MemoryCacheRegion`（不碰装配态缓存）：只有用例独占的 region 才能稳定断言
「命中不再回源」与「版本递增后失效」。
"""

# pyright: reportPrivateUsage=false
# 理由：本文件直接断言服务持有的仓储（`_menus` / `_forms` / `_buttons` / `_fields` / `_menu_forms`）
# 在写路径后的落库状态——仓储是服务的组合成员，用例经公开方法写入后只读它们，不替换不注入。

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.audit.base import AuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    ConflictError,
    MenuFieldKeyConflictError,
    MenuHelpKeyInvalidError,
    MenuI18nRequiredError,
    MenuNotFoundError,
    MenuPathConflictError,
    MenuReferencedError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu
from bms_core.models.platform.permission_meta import SysPermission
from bms_core.models.platform.role import PERM_TYPE_FORM, PERM_TYPE_MENU
from bms_core.outbox.store import SqlOutboxStore
from bms_platform.domains.menu_form.repositories.menu import MenuFormRepository
from bms_platform.domains.menu_form.schemas.menu import (
    FormCreateRequest,
    MenuCreateRequest,
    MenuUpdateRequest,
)
from bms_platform.domains.menu_form.services.menu import (
    CHANGED_BUTTON,
    CHANGED_FIELD,
    CHANGED_FORM,
    CHANGED_MENU,
    FORM_UPDATED_EVENT,
    MenuFormService,
)
from bms_platform.wiring import build_menu_service
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDualSessionCase
from tests_support.menu_form import seed_button, seed_field, seed_form, seed_menu, seed_menu_i18n
from tests_support.menu_metadata import outbox_payloads, outbox_types
from tests_support.role import (
    ensure_action,
    ensure_business,
    seed_permission,
    seed_role,
    seed_role_field,
    seed_role_permission,
)

pytestmark = pytest.mark.kiwi_id(3301)

_EMPTY_NAMES: ConcurrentStableDict[str, str] = ConcurrentStableDict()
"""空文案映射（缺必填语言时用于构造非法请求）。"""

_ABSENT_ID = 9_000_000_000_000_000_001
"""库里不存在的雪花量级主键（构造「不存在」分支）。"""


class _ServiceCase(PlatformDualSessionCase):
    """本域服务用例的公共构造（平台库工作单元 + 租户库引用探测会话 + 独占缓存）。"""

    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """在双库会话之外再备一个进程内缓存（用例独占，避免与其他用例的版本号串扰）。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion()

    def service(
        self,
        *,
        audit: AuditCapturer | None = None,
        with_tenant: bool = True,
        cache: MemoryCacheRegion | None = None,
    ) -> MenuFormService:
        """构造菜单表单服务。

        Args:
            audit: 审计捕获器（None = 不留痕）。
            with_tenant: 是否注入租户库会话（False = 不探测角色授权引用）。
            cache: 缓存 Region（None = 本用例独占的内存 Region）。

        Returns:
            MenuFormService: 服务实例。
        """
        return build_menu_service(
            uow=DbUnitOfWork(self.platform_session),
            outbox=SqlOutboxStore(),
            cache=cache if cache is not None else self.cache,
            tenant_session=self.session if with_tenant else None,
            audit=audit,
        )

    def links(self) -> MenuFormRepository:
        """菜单表单关联仓储（只读断言用）。"""
        return MenuFormRepository(self.platform_session)

    def names(self, text: str = "测试菜单") -> ConcurrentStableDict[str, str]:
        """请求语言（默认语言 zh-CN）的文案映射。"""
        return ConcurrentStableDict({"zh-CN": text})

    def menu_anchor(self, suffix: str = "m") -> str:
        """拼一个合法的菜单级锚点（五段：产品 + 模块，其余空）。"""
        return f"platform:{self.slug(suffix)}:::"

    def form_anchor(self, suffix: str = "f") -> str:
        """拼一个合法的表单级锚点（产品 + 模块 + 表单）。"""
        return f"platform:{self.slug('m')}:{self.slug(suffix)}::"

    def field_anchor(self, suffix: str = "k") -> str:
        """拼一个合法的字段级锚点（产品 + 模块 + 表单 + 字段）。"""
        return f"platform:{self.slug('m')}:{self.slug('f')}:{self.slug(suffix)}:"

    def button_anchor(self, suffix: str = "act") -> str:
        """拼一个合法的按钮级锚点（产品 + 模块 + 表单 + 动作）。"""
        return f"platform:{self.slug('m')}:{self.slug('f')}::{self.slug(suffix)}"

    def menu_request(
        self,
        *,
        path: str | None = None,
        names: ConcurrentStableDict[str, str] | None = None,
        help_key: str | None = None,
        parent_id: int = 0,
    ) -> MenuCreateRequest:
        """菜单新增请求（字段与真实端点同形）。"""
        return MenuCreateRequest.model_validate(
            {
                "parent_id": parent_id,
                "path": path if path is not None else f"/{self.ns.code('p')}",
                "component": None,
                "icon": None,
                "sort": 0,
                "hidden": False,
                "status": "enabled",
                "help_key": help_key,
                "i18n": names if names is not None else self.names(),
            }
        )

    def update_request(
        self,
        *,
        path: str | None = None,
        names: ConcurrentStableDict[str, str] | None = None,
        help_key: str | None = None,
        parent_id: int = 0,
    ) -> MenuUpdateRequest:
        """菜单更新请求。"""
        return MenuUpdateRequest.model_validate(
            {
                "parent_id": parent_id,
                "path": path if path is not None else f"/{self.ns.code('p')}",
                "component": None,
                "icon": None,
                "sort": 0,
                "hidden": False,
                "status": "enabled",
                "help_key": help_key,
                "i18n": names if names is not None else self.names(),
            }
        )

    async def own_menu(self, *, suffix: str = "seed", status: str = "enabled") -> SysMenu:
        """造一个本用例的菜单（平台库，已提交）。"""
        return await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code(suffix)}",
            name=f"菜单-{suffix}",
            status=status,
        )

    async def own_business(self, *, suffix: str = "biz") -> int:
        """造一个本用例的业务码（平台库，已提交）。"""
        return await ensure_business(self.platform_session, code=self.slug(suffix))

    async def own_form(
        self,
        *,
        suffix: str = "biz",
        status: str = "enabled",
        help_key: str | None = None,
        menu_ids: ConcurrentStableList[int] | None = None,
    ) -> SysForm:
        """造一个本用例的表单（平台库，已提交）。"""
        business_id = await self.own_business(suffix=suffix)
        return await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=menu_ids,
            status=status,
            help_key=help_key,
        )

    async def own_permission(self, *, business_id: int, suffix: str = "act") -> int:
        """造一个本用例动作码下的权限码（平台库，已提交）。"""
        action_id = await ensure_action(self.platform_session, code=self.slug(suffix))
        row = await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        return int(row.id)

    async def events(self, aggregate_key: str) -> ConcurrentStableList[str]:
        """取发件箱里某聚合键的事件类型清单。"""
        return ConcurrentStableList(await outbox_types(aggregate_key))


class TestSnapshot(_ServiceCase):
    """未过滤元数据快照（只收启用态 + 挂接链完整）。"""

    async def test_snapshot_includes_enabled_chain(self) -> None:
        """启用链：菜单 → 表单（业务码）→ 按钮（权限码拼接）与字段。"""
        menu = await self.own_menu(suffix="snap")
        business_id = await self.own_business(suffix="snap-biz")
        form = await seed_form(
            self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)])
        )
        permission_id = await self.own_permission(business_id=business_id, suffix="snap-act")
        button = await seed_button(
            self.platform_session, form_id=int(form.id), permission_id=permission_id, name="保存"
        )
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("snapk"), name="字段")

        snapshot = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)

        mine = next(item for item in snapshot.menus if item.id == int(menu.id))
        loaded_form = next(item for item in mine.forms if item.id == int(form.id))
        assert loaded_form.business_code == self.slug("snap-biz")
        assert [item.id for item in loaded_form.buttons] == [int(button.id)]
        assert loaded_form.buttons[0].permission_code.endswith(f":{self.slug('snap-act')}")
        assert [item.id for item in loaded_form.fields] == [int(field.id)]

    async def test_snapshot_skips_disabled_and_broken_rows(self) -> None:
        """停用与断链一律跳过：停用菜单 / 停用表单 / 停用按钮 / 停用字段 / 表单无业务码。"""
        disabled_menu = await self.own_menu(suffix="off-menu", status="disabled")
        alive_menu = await self.own_menu(suffix="on-menu")
        business_id = await self.own_business(suffix="broken-biz")
        alive_form = await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=ConcurrentStableList([int(alive_menu.id)]),
        )
        permission_id = await self.own_permission(business_id=business_id, suffix="brk-act")
        off_button = await seed_button(
            self.platform_session, form_id=int(alive_form.id), permission_id=permission_id, status="disabled"
        )
        off_field = await seed_field(
            self.platform_session, form_id=int(alive_form.id), field_key=self.slug("offk"), status="disabled"
        )
        orphan_form = await seed_form(
            self.platform_session,
            business_id=_ABSENT_ID,
            menu_ids=ConcurrentStableList([int(alive_menu.id)]),
        )
        off_menu_form = await seed_form(
            self.platform_session,
            business_id=await self.own_business(suffix="off-form-biz"),
            menu_ids=ConcurrentStableList([int(alive_menu.id)]),
            status="disabled",
        )

        snapshot = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        ids = [item.id for item in snapshot.menus]
        alive = next(item for item in snapshot.menus if item.id == int(alive_menu.id))
        form_ids = [item.id for item in alive.forms]

        assert int(disabled_menu.id) not in ids
        assert int(alive_form.id) in form_ids
        assert int(orphan_form.id) not in form_ids
        assert int(off_menu_form.id) not in form_ids
        assert [item.id for item in alive.forms[form_ids.index(int(alive_form.id))].buttons] == []
        assert [item.id for item in alive.forms[form_ids.index(int(alive_form.id))].fields] == []
        assert int(off_button.id) > 0
        assert int(off_field.id) > 0

    async def test_snapshot_skips_permission_without_enabled_business(self) -> None:
        """按钮的权限码对应业务码停用：按钮从快照剔除。"""
        menu = await self.own_menu(suffix="perm-menu")
        business_id = await self.own_business(suffix="perm-biz")
        form = await seed_form(
            self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)])
        )
        disabled_business = await ensure_business(self.platform_session, code=self.slug("perm-off"), status="disabled")
        permission_id = await self.own_permission(business_id=business_id, suffix="perm-act")
        await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)
        hidden_permission = await self.own_permission(business_id=disabled_business, suffix="perm-act2")
        hidden_button = await seed_button(
            self.platform_session, form_id=int(form.id), permission_id=hidden_permission, name="隐藏按钮"
        )

        snapshot = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        menu_meta = next(item for item in snapshot.menus if item.id == int(menu.id))
        loaded = next(item for item in menu_meta.forms if item.id == int(form.id))
        button_ids = [item.id for item in loaded.buttons]

        assert int(hidden_button.id) not in button_ids
        assert len(button_ids) == 1

    async def test_snapshot_uses_menu_locale_with_fallback(self) -> None:
        """菜单名按语言取文案：请求语言无行时回退默认语言，两级都无时回退主表默认文案。"""
        row = await self.own_menu(suffix="i18n-menu")
        plain = await self.own_menu(suffix="i18n-plain")
        other = self.locale_code("a")
        await seed_menu_i18n(self.platform_session, menu_id=int(row.id), names=self.names("默认名"))
        business_id = await self.own_business(suffix="i18n-biz")
        await seed_form(self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(row.id)]))
        plain_business = await self.own_business(suffix="i18n-plain-biz")
        await seed_form(
            self.platform_session, business_id=plain_business, menu_ids=ConcurrentStableList([int(plain.id)])
        )

        hit = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        other_locale = await self.service().load_snapshot(locale=other, tenant_id=None, ttl=60)

        assert next(item for item in hit.menus if item.id == int(row.id)).name == "默认名"
        assert next(item for item in other_locale.menus if item.id == int(row.id)).name == "默认名"
        assert next(item for item in other_locale.menus if item.id == int(plain.id)).name == str(plain.name)

    async def test_snapshot_skips_button_with_disabled_permission(self) -> None:
        """按钮挂的权限码停用：按钮从快照剔除（权限码不启用即不可授权）。"""
        menu = await self.own_menu(suffix="poff-menu")
        business_id = await self.own_business(suffix="poff-biz")
        form = await seed_form(
            self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(menu.id)])
        )
        permission_id = await self.own_permission(business_id=business_id, suffix="poff-act")
        await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)
        permission = (
            (await self.platform_session.execute(select(SysPermission).where(SysPermission.id == permission_id)))
            .scalars()
            .first()
        )
        assert permission is not None
        permission.status = "disabled"
        await self.platform_session.commit()

        snapshot = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        menu_meta = next(item for item in snapshot.menus if item.id == int(menu.id))
        loaded = next(item for item in menu_meta.forms if item.id == int(form.id))

        assert list(loaded.buttons) == []


class TestCache(_ServiceCase):
    """快照缓存（命中不回源、版本递增即失效）。"""

    async def test_hit_serves_cached_snapshot(self) -> None:
        """同一 region 第二次装载走缓存：期间新增的菜单不出现。"""
        service = self.service()
        before = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        added = await self.own_menu(suffix="cache-new")
        business_id = await self.own_business(suffix="cache-biz")
        await seed_form(self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(added.id)]))

        hit = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)

        assert hit.version == before.version
        assert int(added.id) not in [item.id for item in hit.menus]

    async def test_invalidate_bumps_version_and_rebuilds(self) -> None:
        """`invalidate()` 递增版本号，下一次装载重新回源并看到新菜单。"""
        service = self.service()
        before = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)
        added = await self.own_menu(suffix="cache-bump")
        business_id = await self.own_business(suffix="cache-bump-biz")
        await seed_form(self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(added.id)]))

        await service.invalidate()
        after = await service.load_snapshot(locale="zh-CN", tenant_id=None, ttl=60)

        assert after.version == before.version + 1
        assert int(added.id) in [item.id for item in after.menus]

    async def test_version_starts_at_zero_on_fresh_region(self) -> None:
        """新 region 的版本号从 0 起（未初始化按 0）。"""
        assert await self.service().version() == 0


class TestReadSide(_ServiceCase):
    """维护视图读面。"""

    async def test_menu_tree_nests_children_and_backfills_locale(self) -> None:
        """树形挂接：父节点存在即成子节点；必填语言缺文案时以主表默认文案回填。"""
        root = await self.own_menu(suffix="tree-root")
        child = await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code('tree-child')}",
            name="子菜单",
            parent_id=int(root.id),
            sort=1,
        )

        tree = await self.service().list_menu_tree()
        node = next(item for item in tree.items if int(item.id) == int(root.id))

        assert [int(item.id) for item in node.children] == [int(child.id)]
        assert node.i18n["zh-CN"] == str(root.name)

    async def test_list_forms_filters_by_menu_and_aggregates_entries(self) -> None:
        """表单清单：`menu_id` 过滤、每行回带全部入口主键、无入口表单在全量里出现。"""
        first = await self.own_menu(suffix="lf-1")
        second = await self.own_menu(suffix="lf-2")
        linked = await self.own_form(suffix="lf-biz", menu_ids=ConcurrentStableList([int(first.id), int(second.id)]))
        orphan = await self.own_form(suffix="lf-orphan")
        service = self.service()

        filtered = await service.list_forms(int(first.id))
        everything = await service.list_forms(None)

        assert [int(item.id) for item in filtered.items] == [int(linked.id)]
        assert [int(item) for item in filtered.items[0].menu_ids] == [int(first.id), int(second.id)]
        assert int(orphan.id) in [int(item.id) for item in everything.items]

    async def test_list_buttons_and_fields_cover_both_modes(self) -> None:
        """按钮 / 字段清单支持「按表单」与「全量」两种取法。"""
        form = await self.own_form(suffix="list-biz")
        permission_id = await self.own_permission(
            business_id=await self.own_business(suffix="list-biz2"), suffix="list"
        )
        button = await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("listk"), name="字段")
        service = self.service()

        by_form_buttons = await service.list_buttons(int(form.id))
        all_buttons = await service.list_buttons(None)
        by_form_fields = await service.list_fields(int(form.id))
        all_fields = await service.list_fields(None)

        assert [int(item.id) for item in by_form_buttons.items] == [int(button.id)]
        assert int(button.id) in [int(item.id) for item in all_buttons.items]
        assert [int(item.id) for item in by_form_fields.items] == [int(field.id)]
        assert int(field.id) in [int(item.id) for item in all_fields.items]
        assert by_form_fields.items[0].i18n["zh-CN"] == "字段"


class TestMenuWrites(_ServiceCase):
    """菜单增改删。"""

    async def test_create_menu_requires_required_locale_name(self) -> None:
        """缺必填语言文案即拒（40208）。"""
        with pytest.raises(MenuI18nRequiredError):
            await self.service().create_menu(self.menu_request(names=ConcurrentStableDict()))

    async def test_create_menu_rejects_duplicate_path(self) -> None:
        """路径已被他人占用即拒（40203）。"""
        existing = await self.own_menu(suffix="dup")

        with pytest.raises(MenuPathConflictError):
            await self.service().create_menu(self.menu_request(path=str(existing.path)))

    async def test_create_menu_rejects_missing_parent(self) -> None:
        """父菜单不存在即拒（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().create_menu(self.menu_request(parent_id=_ABSENT_ID))

    async def test_create_menu_under_existing_parent(self) -> None:
        """父菜单存在：新菜单挂到其下（父子关系落库）。"""
        parent = await self.own_menu(suffix="parent-ok")
        parent_id = int(parent.id)

        row, _ = await self.service().create_menu(self.menu_request(parent_id=parent_id))

        assert int(row.parent_id) == parent_id

    async def test_create_menu_rejects_invalid_anchor(self) -> None:
        """锚点格式非法即拒（40211）。"""
        with pytest.raises(MenuHelpKeyInvalidError):
            await self.service().create_menu(self.menu_request(help_key="not-an-anchor"))

    async def test_create_menu_rejects_anchor_occupied_by_other_table(self) -> None:
        """锚点被其他节点占用即拒：直插一条带菜单形态锚点的表单行（仅测试构造跨表冲突）。"""
        anchor = self.menu_anchor("taken")
        await seed_form(
            self.platform_session,
            business_id=await self.own_business(suffix="anchor-biz"),
            help_key=anchor,
        )

        with pytest.raises(MenuHelpKeyInvalidError):
            await self.service().create_menu(self.menu_request(help_key=anchor))

    async def test_create_menu_writes_i18n_and_event(self) -> None:
        """成功后：多语言整份写入、发件箱事件入账、返回完整映射。"""
        names = ConcurrentStableDict({"zh-CN": "新增菜单"})

        row, out = await self.service().create_menu(self.menu_request(names=names))
        events = await self.events(f"menu:{int(row.id)}")

        assert out["zh-CN"] == "新增菜单"
        assert str(row.name) == "新增菜单"
        assert FORM_UPDATED_EVENT in events

    async def test_update_menu_rejects_missing_and_conflicting_path(self) -> None:
        """更新：不存在即拒；路径与他人冲突即拒。"""
        other = await self.own_menu(suffix="upd-other")
        mine = await self.own_menu(suffix="upd-mine")
        other_path = str(other.path)
        mine_id = int(mine.id)
        service = self.service()

        with pytest.raises(MenuNotFoundError):
            await service.update_menu(_ABSENT_ID + 1, self.update_request())
        with pytest.raises(MenuPathConflictError):
            await service.update_menu(mine_id, self.update_request(path=other_path))

    async def test_update_menu_rejects_missing_parent(self) -> None:
        """更新时父菜单不存在即拒。"""
        mine = await self.own_menu(suffix="upd-parent")
        mine_id = int(mine.id)

        with pytest.raises(MenuNotFoundError):
            await self.service().update_menu(mine_id, self.update_request(parent_id=_ABSENT_ID + 2))

    async def test_update_menu_recaptures_help_key(self) -> None:
        """更新改锚点时留痕（捕获器收到一条 help_key 变更）。"""
        mine = await self.own_menu(suffix="upd-anchor")
        audit = RecordingAudit()
        anchor = self.menu_anchor("upd")

        await self.service(audit=audit).update_menu(
            int(mine.id), self.update_request(path=str(mine.path), help_key=anchor)
        )

        assert len(audit.events) == 1
        table, model_id, changes = audit.events[0]
        assert (table, model_id) == ("sys_menu", int(mine.id))
        assert changes[0].new == anchor

    async def test_delete_menu_rejects_entries_children_and_grants(self) -> None:
        """删除：不存在 / 已挂表单 / 有子节点 / 已被角色授权，四种都拒。"""
        service = self.service()
        with pytest.raises(MenuNotFoundError):
            await service.delete_menu(_ABSENT_ID + 3)

        linked = await self.own_menu(suffix="del-linked")
        linked_id = int(linked.id)
        await self.own_form(suffix="del-biz", menu_ids=ConcurrentStableList([linked_id]))
        with pytest.raises(MenuReferencedError):
            await service.delete_menu(linked_id)

        parent = await self.own_menu(suffix="del-parent")
        parent_id = int(parent.id)
        await seed_menu(self.platform_session, path=f"/{self.ns.code('del-child')}", name="子", parent_id=parent_id)
        with pytest.raises(MenuReferencedError):
            await service.delete_menu(parent_id)

        granted = await self.own_menu(suffix="del-granted")
        granted_id = int(granted.id)
        role = await seed_role(self.session, code=self.slug("del-role"))
        await seed_role_permission(self.session, role_id=int(role.id), target_id=granted_id, perm_type=PERM_TYPE_MENU)
        with pytest.raises(MenuReferencedError):
            await service.delete_menu(granted_id)

    async def test_delete_menu_soft_deletes_with_i18n(self) -> None:
        """删除成功：主表与多语言附表一并软删、事件入账。"""
        mine = await self.own_menu(suffix="del-ok")
        await seed_menu_i18n(self.platform_session, menu_id=int(mine.id), names=self.names("待删"))
        service = self.service()

        await service.delete_menu(int(mine.id))

        assert await service._menus.get(int(mine.id)) is None
        assert int(mine.id) not in await service._menus.list_i18n_all(ConcurrentStableList([int(mine.id)]))
        assert FORM_UPDATED_EVENT in await self.events(f"menu:{int(mine.id)}")

    async def test_delete_menu_without_reference_probe(self) -> None:
        """未注入租户会话（不探测角色授权）时仍可删除未被授权的菜单。"""
        mine = await self.own_menu(suffix="del-noprobe")

        await self.service(with_tenant=False).delete_menu(int(mine.id))

        assert await self.service()._menus.get(int(mine.id)) is None


class TestFormWrites(_ServiceCase):
    """表单增改删。"""

    async def test_create_form_rejects_missing_menu_and_business(self) -> None:
        """菜单入口或业务码不存在即拒（40201）。"""
        service = self.service()
        business_id = await self.own_business(suffix="cf-biz")

        with pytest.raises(MenuNotFoundError):
            await service.create_form(
                menu_ids=ConcurrentStableList([_ABSENT_ID + 4]),
                business_id=business_id,
                component=None,
                status="enabled",
            )

        await self.own_menu(suffix="cf-menu")
        with pytest.raises(MenuNotFoundError):
            await service.create_form(
                menu_ids=ConcurrentStableList(),
                business_id=_ABSENT_ID + 5,
                component=None,
                status="enabled",
            )

    async def test_create_form_rejects_duplicate_business(self) -> None:
        """业务码已被其它表单挂接（1:1）即拒。"""
        business_id = await self.own_business(suffix="cf-dup")
        await seed_form(self.platform_session, business_id=business_id)

        with pytest.raises(ConflictError):
            await self.service().create_form(
                menu_ids=ConcurrentStableList(),
                business_id=business_id,
                component=None,
                status="enabled",
            )

    async def test_ensure_form_for_menu_reuses_existing_form_and_link(self) -> None:
        """已有表单 + 已关联即复用，不重复建关联（导入反复挂同一菜单）。"""
        menu = await self.own_menu(suffix="ef-menu")
        business_id = await self.own_business(suffix="ef-biz")
        form = await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=ConcurrentStableList([int(menu.id)]),
        )
        await self.platform_session.commit()

        result = await self.service().ensure_form_for_menu(menu_id=int(menu.id), business_id=business_id)

        assert int(result.id) == int(form.id)
        links = await self.links().list_by_form(int(form.id))
        assert [int(link.menu_id) for link in links] == [int(menu.id)]

    async def test_create_form_links_deduped_entries(self) -> None:
        """新增表单：重复入口去重保序后逐条挂接，事件按表单聚合。"""
        menu = await self.own_menu(suffix="cf-link")
        business_id = await self.own_business(suffix="cf-link-biz")

        row = await self.service().create_form(
            menu_ids=ConcurrentStableList([int(menu.id), int(menu.id)]),
            business_id=business_id,
            component="demo/index",
            status="enabled",
        )
        links = await self.links().list_by_form(int(row.id))

        assert [int(link.menu_id) for link in links] == [int(menu.id)]
        assert FORM_UPDATED_EVENT in await self.events(f"form:{int(row.id)}")

    async def test_update_form_replaces_entries(self) -> None:
        """更新表单：入口关联全量替换（旧入口解除、新入口挂上）。"""
        first = await self.own_menu(suffix="uf-1")
        second = await self.own_menu(suffix="uf-2")
        business_id = await self.own_business(suffix="uf-biz")
        form = await seed_form(
            self.platform_session, business_id=business_id, menu_ids=ConcurrentStableList([int(first.id)])
        )

        updated = await self.service().update_form(
            int(form.id),
            menu_ids=ConcurrentStableList([int(second.id)]),
            business_id=business_id,
            component=None,
            status="enabled",
        )
        links = await self.links().list_by_form(int(form.id))

        assert int(updated.id) == int(form.id)
        assert [int(link.menu_id) for link in links] == [int(second.id)]

    async def test_update_form_rejects_missing_and_business_conflict(self) -> None:
        """更新：表单不存在 / 业务码被他人占用，两种都拒。"""
        mine = await self.own_form(suffix="uf-mine")
        mine_id = int(mine.id)
        other_business = await self.own_business(suffix="uf-other")
        await seed_form(self.platform_session, business_id=other_business)
        service = self.service()

        with pytest.raises(MenuNotFoundError):
            await service.update_form(
                _ABSENT_ID + 6,
                menu_ids=ConcurrentStableList(),
                business_id=other_business,
                component=None,
                status="enabled",
            )
        with pytest.raises(ConflictError):
            await service.update_form(
                mine_id,
                menu_ids=ConcurrentStableList(),
                business_id=other_business,
                component=None,
                status="enabled",
            )

    async def test_update_form_rejects_missing_business(self) -> None:
        """更新：目标业务码不存在即拒（40201）。"""
        mine = await self.own_form(suffix="uf-nobiz")
        mine_id = int(mine.id)

        with pytest.raises(MenuNotFoundError):
            await self.service().update_form(
                mine_id,
                menu_ids=ConcurrentStableList(),
                business_id=_ABSENT_ID + 21,
                component=None,
                status="enabled",
            )

    async def test_delete_form_rejects_children_grants_and_field_grants(self) -> None:
        """删除：不存在 / 有按钮 / 有字段 / 角色表单授权 / 角色字段权限，五种都拒。"""
        service = self.service()
        with pytest.raises(MenuNotFoundError):
            await service.delete_form(_ABSENT_ID + 7)

        with_button = await self.own_form(suffix="df-btn")
        with_button_id = int(with_button.id)
        permission_id = await self.own_permission(business_id=await self.own_business(suffix="df-btn2"), suffix="df")
        await seed_button(self.platform_session, form_id=with_button_id, permission_id=permission_id)
        with pytest.raises(MenuReferencedError):
            await service.delete_form(with_button_id)

        with_field = await self.own_form(suffix="df-fld")
        with_field_id = int(with_field.id)
        await seed_field(self.platform_session, form_id=with_field_id, field_key=self.slug("dfk"))
        with pytest.raises(MenuReferencedError):
            await service.delete_form(with_field_id)

        granted = await self.own_form(suffix="df-grant")
        granted_id = int(granted.id)
        role = await seed_role(self.session, code=self.slug("df-role"))
        await seed_role_permission(self.session, role_id=int(role.id), target_id=granted_id, perm_type=PERM_TYPE_FORM)
        with pytest.raises(MenuReferencedError):
            await service.delete_form(granted_id)

        field_granted = await self.own_form(suffix="df-fgrant")
        field_granted_id = int(field_granted.id)
        # 不造 sys_field 行：先过「无按钮 / 字段」这道闸，才走得到「角色字段权限」引用探测
        await seed_role_field(self.session, role_id=int(role.id), form_id=field_granted_id, field_id=_ABSENT_ID + 22)
        with pytest.raises(MenuReferencedError):
            await service.delete_form(field_granted_id)

    async def test_delete_form_soft_deletes_and_unlinks(self) -> None:
        """删除成功：表单软删、入口关联全部解除。"""
        menu = await self.own_menu(suffix="df-ok")
        form = await self.own_form(suffix="df-ok-biz", menu_ids=ConcurrentStableList([int(menu.id)]))
        service = self.service()

        await service.delete_form(int(form.id))

        assert await service._forms.get(int(form.id)) is None
        assert [int(link.form_id) for link in await self.links().list_by_menu(int(menu.id))] == []


class TestButtonWrites(_ServiceCase):
    """按钮增改删。"""

    async def test_create_button_validation_chain(self) -> None:
        """新增按钮：表单不存在 / 权限码不存在 / 业务不一致 / 同表单同权限码重复，四种都拒。"""
        form = await self.own_form(suffix="cb-biz")
        business_id = int(form.business_id)
        form_id = int(form.id)
        permission_id = await self.own_permission(business_id=business_id, suffix="cb-act")
        other_business = await self.own_business(suffix="cb-other")
        other_permission = await self.own_permission(business_id=other_business, suffix="cb-act2")
        service = self.service()

        with pytest.raises(MenuNotFoundError):
            await service.create_button(
                form_id=_ABSENT_ID + 8,
                permission_id=permission_id,
                name="新",
                type="toolbar",
                sort=0,
                status="enabled",
            )
        with pytest.raises(MenuNotFoundError):
            await service.create_button(
                form_id=form_id,
                permission_id=_ABSENT_ID + 9,
                name="新",
                type="toolbar",
                sort=0,
                status="enabled",
            )
        with pytest.raises(ConflictError):
            await service.create_button(
                form_id=form_id,
                permission_id=other_permission,
                name="新",
                type="toolbar",
                sort=0,
                status="enabled",
            )

        await seed_button(self.platform_session, form_id=form_id, permission_id=permission_id)
        with pytest.raises(ConflictError):
            await service.create_button(
                form_id=form_id,
                permission_id=permission_id,
                name="新",
                type="toolbar",
                sort=0,
                status="enabled",
            )

    async def test_create_button_writes_event(self) -> None:
        """新增按钮成功：事件按表单聚合、记录所属表单。"""
        form = await self.own_form(suffix="cb-ok")
        permission_id = await self.own_permission(business_id=int(form.business_id), suffix="cb-ok-act")

        row = await self.service().create_button(
            form_id=int(form.id),
            permission_id=permission_id,
            name="保存",
            type="toolbar",
            sort=1,
            status="enabled",
            help_key=self.button_anchor("cb"),
        )

        assert int(row.mid) == int(form.id)
        assert FORM_UPDATED_EVENT in await self.events(f"form:{int(form.id)}")

    async def test_update_button_validations(self) -> None:
        """更新按钮：不存在 / 权限码不存在 / 业务不一致 / 撞同表单同权限码。"""
        form = await self.own_form(suffix="ub-biz")
        business_id = int(form.business_id)
        first = await self.own_permission(business_id=business_id, suffix="ub-act1")
        second = await self.own_permission(business_id=business_id, suffix="ub-act2")
        other_permission = await self.own_permission(
            business_id=await self.own_business(suffix="ub-other"), suffix="ub-act3"
        )
        button = await seed_button(self.platform_session, form_id=int(form.id), permission_id=first)
        await seed_button(self.platform_session, form_id=int(form.id), permission_id=second)
        button_id = int(button.id)
        service = self.service()

        with pytest.raises(MenuNotFoundError):
            await service.update_button(
                _ABSENT_ID + 10, permission_id=first, name="改", type="toolbar", sort=0, status="enabled"
            )
        with pytest.raises(MenuNotFoundError):
            await service.update_button(
                button_id,
                permission_id=_ABSENT_ID + 11,
                name="改",
                type="toolbar",
                sort=0,
                status="enabled",
            )
        with pytest.raises(ConflictError):
            await service.update_button(
                button_id,
                permission_id=other_permission,
                name="改",
                type="toolbar",
                sort=0,
                status="enabled",
            )
        with pytest.raises(ConflictError):
            await service.update_button(
                button_id, permission_id=second, name="改", type="toolbar", sort=0, status="enabled"
            )

    async def test_update_button_without_form_skips_business_check(self) -> None:
        """按钮指向的表单已不存在：跳过业务一致性校验。"""
        business_id = await self.own_business(suffix="ub-orphan")
        permission_id = await self.own_permission(business_id=business_id, suffix="ub-orphan-act")
        orphan = await seed_button(self.platform_session, form_id=_ABSENT_ID + 12, permission_id=permission_id)

        updated = await self.service().update_button(
            int(orphan.id),
            permission_id=permission_id,
            name="改名",
            type="interface",
            sort=2,
            status="enabled",
        )

        assert str(updated.name) == "改名"

    async def test_update_button_recaptures_anchor(self) -> None:
        """更新改锚点时留痕。"""
        form = await self.own_form(suffix="ub-anchor")
        permission_id = await self.own_permission(business_id=int(form.business_id), suffix="ub-anchor-act")
        button = await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id)
        audit = RecordingAudit()
        anchor = self.button_anchor("uba")

        await self.service(audit=audit).update_button(
            int(button.id),
            permission_id=permission_id,
            name="改名",
            type="toolbar",
            sort=0,
            status="enabled",
            help_key=anchor,
        )

        assert audit.events[0][0] == "sys_button"
        assert audit.events[0][2][0].new == anchor

    async def test_delete_button_and_missing(self) -> None:
        """删除按钮：不存在即拒；成功时软删并写事件（含表单已不存在的孤儿按钮）。"""
        form = await self.own_form(suffix="db-biz")
        form_id = int(form.id)
        permission_id = await self.own_permission(business_id=int(form.business_id), suffix="db-act")
        button = await seed_button(self.platform_session, form_id=form_id, permission_id=permission_id)
        orphan = await seed_button(
            self.platform_session, form_id=_ABSENT_ID + 13, permission_id=permission_id, name="孤儿"
        )
        button_id = int(button.id)
        orphan_id = int(orphan.id)
        service = self.service()

        with pytest.raises(MenuNotFoundError):
            await service.delete_button(_ABSENT_ID + 14)

        await service.delete_button(button_id)
        await service.delete_button(orphan_id)

        assert await service._buttons.get(button_id) is None
        assert FORM_UPDATED_EVENT in await self.events(f"form:{form_id}")


class TestFieldWrites(_ServiceCase):
    """字段增改删。"""

    async def test_create_field_validations(self) -> None:
        """新增字段：缺必填语言 / 表单不存在 / 字段键重复，三种都拒。"""
        service = self.service()
        with pytest.raises(MenuI18nRequiredError):
            await service.create_field(
                form_id=1,
                field_key=self.slug("fk"),
                type="input",
                sort=0,
                status="enabled",
                i18n=ConcurrentStableDict(),
            )

        with pytest.raises(MenuNotFoundError):
            await service.create_field(
                form_id=_ABSENT_ID + 15,
                field_key=self.slug("fk"),
                type="input",
                sort=0,
                status="enabled",
                i18n=self.names("字段"),
            )

        form = await self.own_form(suffix="cfld-biz")
        key = self.slug("cfldk")
        await seed_field(self.platform_session, form_id=int(form.id), field_key=key)
        with pytest.raises(MenuFieldKeyConflictError):
            await service.create_field(
                form_id=int(form.id),
                field_key=key,
                type="input",
                sort=0,
                status="enabled",
                i18n=self.names("字段"),
            )

    async def test_create_field_writes_i18n(self) -> None:
        """新增字段成功：主表名由文案派生、多语言整份写入、事件入账。"""
        form = await self.own_form(suffix="cfld-ok")
        names = ConcurrentStableDict({"zh-CN": "名称"})

        row, out = await self.service().create_field(
            form_id=int(form.id),
            field_key=self.slug("ok"),
            type="input",
            sort=1,
            status="enabled",
            i18n=names,
            help_key=self.field_anchor("ok"),
        )

        assert str(row.name) == "名称"
        assert out["zh-CN"] == "名称"
        assert FORM_UPDATED_EVENT in await self.events(f"form:{int(form.id)}")

    async def test_update_field_validations_and_success(self) -> None:
        """更新字段：不存在即拒；成功时重派生名并留痕。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().update_field(
                _ABSENT_ID + 16,
                type="input",
                sort=0,
                status="enabled",
                i18n=self.names("字段"),
            )

        form = await self.own_form(suffix="ufld-biz")
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("ufldk"), name="旧名")
        audit = RecordingAudit()
        names = ConcurrentStableDict({"zh-CN": "新名"})

        updated, out = await self.service(audit=audit).update_field(
            int(field.id),
            type="textarea",
            sort=3,
            status="disabled",
            i18n=names,
            help_key=self.field_anchor("ufld"),
        )

        assert str(updated.name) == "新名"
        assert out["zh-CN"] == "新名"
        assert audit.events[0][0] == "sys_field"

    async def test_update_field_without_form(self) -> None:
        """字段指向的表单已不存在：跳过业务码回带。"""
        orphan = await seed_field(self.platform_session, form_id=_ABSENT_ID + 17, field_key=self.slug("orphan"))

        updated, _ = await self.service().update_field(
            int(orphan.id),
            type="input",
            sort=0,
            status="enabled",
            i18n=self.names("孤儿字段"),
        )

        assert str(updated.name) == "孤儿字段"

    async def test_delete_field_validations_and_success(self) -> None:
        """删除字段：不存在即拒；成功时连带软删多语言，孤儿字段亦可删。"""
        service = self.service()
        with pytest.raises(MenuNotFoundError):
            await service.delete_field(_ABSENT_ID + 18)

        form = await self.own_form(suffix="dfld-biz")
        field = await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("dfldk"))
        orphan = await seed_field(self.platform_session, form_id=_ABSENT_ID + 19, field_key=self.slug("orphand"))

        await service.delete_field(int(field.id))
        await service.delete_field(int(orphan.id))

        assert await service._fields.get(int(field.id)) is None
        assert FORM_UPDATED_EVENT in await self.events(f"form:{int(form.id)}")


class TestAnchorCapture(_ServiceCase):
    """锚点留痕的四种形态。"""

    async def test_no_capture_without_audit(self) -> None:
        """未注入捕获器：改锚点正常落库。"""
        mine = await self.own_menu(suffix="cap-none")
        anchor = self.menu_anchor("cap")

        updated, _ = await self.service().update_menu(
            int(mine.id), self.update_request(path=str(mine.path), help_key=anchor)
        )

        assert str(updated.help_key) == anchor

    async def test_no_capture_when_anchor_unchanged(self) -> None:
        """锚点未变：捕获器不收到事件。"""
        anchor = self.menu_anchor("cap-same")
        names = self.names("同名")
        row, _ = await self.service().create_menu(self.menu_request(names=names, help_key=anchor))
        audit = RecordingAudit()

        await self.service(audit=audit).update_menu(
            int(row.id), self.update_request(path=str(row.path), names=names, help_key=anchor)
        )

        assert list(audit.events) == []

    async def test_capture_failure_only_warns(self) -> None:
        """捕获器抛错只告警：业务写照样成功。"""
        mine = await self.own_menu(suffix="cap-fail")
        anchor = self.menu_anchor("cap-fail")

        updated, _ = await self.service(audit=RecordingAudit(fail=True)).update_menu(
            int(mine.id), self.update_request(path=str(mine.path), help_key=anchor)
        )

        assert str(updated.help_key) == anchor

    async def test_anchor_change_is_captured(self) -> None:
        """锚点变化：捕获器收到（表名 / 记录主键 / 新旧值）。"""
        mine = await self.own_menu(suffix="cap-ok")
        audit = RecordingAudit()
        anchor = self.menu_anchor("cap-ok")

        await self.service(audit=audit).update_menu(
            int(mine.id), self.update_request(path=str(mine.path), help_key=anchor)
        )

        table, model_id, changes = audit.events[0]
        assert (table, model_id) == ("sys_menu", int(mine.id))
        assert (changes[0].old, changes[0].new) == (None, anchor)


class TestInternals(_ServiceCase):
    """私有助手（去重、事件类别与快照元信息）。"""

    async def test_dedupe_keeps_first_order(self) -> None:
        """入口清单去重保序。"""
        deduped = MenuFormService._dedupe(ConcurrentStableList([3, 1, 3, 2, 1]))

        assert list(deduped) == [3, 1, 2]

    async def test_event_payload_marks_changed_kind(self) -> None:
        """四类变更事件都用 `sys.form.updated`，载荷里的类别覆盖四种对象。"""
        menu = await self.own_menu(suffix="evt-menu")
        business_id = await self.own_business(suffix="evt-biz")
        service = self.service()
        form = await service.create_form(
            menu_ids=ConcurrentStableList([int(menu.id)]),
            business_id=business_id,
            component=None,
            status="enabled",
        )
        permission_id = await self.own_permission(business_id=business_id, suffix="evt-act")
        await service.create_button(
            form_id=int(form.id),
            permission_id=permission_id,
            name="按钮",
            type="toolbar",
            sort=0,
            status="enabled",
        )
        await service.create_field(
            form_id=int(form.id),
            field_key=self.slug("evtk"),
            type="input",
            sort=0,
            status="enabled",
            i18n=self.names("字段"),
        )

        payloads = await outbox_payloads(FORM_UPDATED_EVENT)
        kinds = {str(payload.get("changed_type")) for payload in payloads}

        assert {CHANGED_MENU, CHANGED_FORM, CHANGED_BUTTON, CHANGED_FIELD} <= kinds

    async def test_form_item_carries_timestamps_and_status(self) -> None:
        """表单行的创建 / 更新时间在写入后即有值（ORM 默认值生效）。"""
        form = await self.own_form(suffix="ts-biz")
        service = self.service()

        listing = await service.list_forms(None)
        row = next(item for item in listing.items if int(item.id) == int(form.id))

        assert row.created_at is not None
        assert row.updated_at is not None
        assert row.status == "enabled"

    async def test_menu_snapshot_reports_locale_and_version(self) -> None:
        """快照回带语言与版本号（缓存键的两个维度）。"""
        await self.own_menu(suffix="snap-meta")

        snapshot = await self.service().load_snapshot(locale="zh-CN", tenant_id=None, ttl=30)

        assert snapshot.locale == "zh-CN"
        assert snapshot.version == 0
        assert isinstance(snapshot.permission_codes, ConcurrentStableList)

    async def test_buttons_of_orphan_form_carry_owner_id(self) -> None:
        """孤儿按钮（表单已不存在）在列表里仍回带归属主键。"""
        permission_id = await self.own_permission(business_id=await self.own_business(suffix="orphan-btn"), suffix="ob")
        button = await seed_button(self.platform_session, form_id=_ABSENT_ID + 20, permission_id=permission_id)
        service = self.service()

        listing = await service.list_buttons(None)
        row = next(item for item in listing.items if int(item.id) == int(button.id))

        assert int(row.form_id) == _ABSENT_ID + 20

    async def test_form_create_request_helper_matches_contract(self) -> None:
        """端点同形请求：默认入口清单为空、业务主键必填。"""
        request = FormCreateRequest(business_id=1)

        assert list(request.menu_ids) == []
        assert int(request.business_id) == 1

    async def test_menu_types(self) -> None:
        """服务与仓储的公开类型可直接用于断言（导入面自洽）。"""
        assert isinstance(await self.own_menu(suffix="types"), SysMenu)
        assert isinstance(await self.own_form(suffix="types-biz"), SysForm)
        form = await self.own_form(suffix="types-biz2")
        permission_id = await self.own_permission(business_id=int(form.business_id), suffix="types")
        assert isinstance(
            await seed_button(self.platform_session, form_id=int(form.id), permission_id=permission_id), SysButton
        )
        assert isinstance(
            await seed_field(self.platform_session, form_id=int(form.id), field_key=self.slug("tk")), SysField
        )
