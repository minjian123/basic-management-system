"""动态菜单服务（Kiwi 3302）：入口可见性、模块门禁、按钮与字段标记、空目录裁剪。

可见性有三条独立来源，必须分别验：

1. **豁免主体**（系统管理员 / 平台管理员）→ 有表单即放行；
2. **入口授权**（`granted_menu_ids`）或**表单授权**（`granted_form_ids`）任一命中；
3. **模块门禁**：表单业务码映射到可勾选产品模块且该模块停用时，表单被过滤；过滤后无可见表单
   的入口不可见，目录节点再按「有无可见子节点」决定去留。

权限快照是**请求级全局**（contextvar），用例收尾必须复位，否则会污染同进程后续用例。
"""

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.outbox.null import NullOutboxStore
from bms_core.permission.base import BasePermissionChecker
from bms_core.permission.field import FieldPermission
from bms_core.permission.snapshot import PermissionSnapshot, set_current_permission_snapshot
from bms_core.services.module_registry import SERVICE_CATALOG, TENANT_OPTIONAL_MODULE_KEYS
from bms_platform.domains.menu_form.schemas.menu import MyMenuResponse
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.menu_form.services.my_menu import MyMenuService
from bms_platform.wiring import build_menu_service
from tests_support.cases import PlatformDualSessionCase
from tests_support.menu_form import seed_button, seed_field, seed_form, seed_menu
from tests_support.role import ensure_action, ensure_business, seed_permission

pytestmark = pytest.mark.kiwi_id(3302)

_TTL = 60


class _RecordingChecker(BasePermissionChecker):
    """权限检查器替身：只记录被问到的权限码，按给定集合判定。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, allowed: ConcurrentStableSet[str] | None = None) -> None:
        """初始化。

        Args:
            allowed: 允许的权限码集合（None = 全部允许）。
        """
        self.checked: ConcurrentStableList[str] = ConcurrentStableList()
        self._allowed = allowed

    def check(self, code: str) -> bool:
        """记录并判定权限码。"""
        self.checked.add(code)
        return True if self._allowed is None else code in self._allowed


class _MenuCase(PlatformDualSessionCase):
    """动态菜单用例的公共构造。"""

    cache: MemoryCacheRegion

    async def setup_layer(self) -> None:
        """备独占缓存并清空权限快照（进入干净的请求态）。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion()
        set_current_permission_snapshot(None)

    async def cleanup_layer(self) -> None:
        """复位权限快照后再交还基类栈（进程级全局必须清）。"""
        set_current_permission_snapshot(None)
        await super().cleanup_layer()

    def metadata(self) -> MenuFormService:
        """构造菜单元数据服务（平台库主语料 + 租户库引用探测）。"""
        return build_menu_service(
            uow=DbUnitOfWork(self.platform_session),
            outbox=NullOutboxStore(),
            cache=self.cache,
            tenant_session=self.session,
        )

    def service(self, *, checker: BasePermissionChecker | None = None) -> MyMenuService:
        """构造动态菜单服务。

        Args:
            checker: 权限检查器（None = 恒允许的替身）。

        Returns:
            MyMenuService: 服务实例。
        """
        return MyMenuService(metadata=self.metadata(), checker=checker if checker is not None else _RecordingChecker())

    async def tree(
        self,
        *,
        checker: BasePermissionChecker | None = None,
        module_states: ConcurrentStableDict[str, str] | None = None,
    ) -> MyMenuResponse:
        """构建动态菜单（语言固定 zh-CN、租户位取命名空间）。"""
        return await self.service(checker=checker).build(
            locale="zh-CN",
            tenant_id=self.ns.prefix,
            ttl=_TTL,
            module_states=module_states,
        )

    async def own_entry(
        self,
        *,
        suffix: str,
        business_suffix: str | None = None,
        form_status: str = "enabled",
    ) -> tuple[int, int]:
        """造一个「菜单 + 表单」入口，返回（菜单主键, 表单主键）。"""
        menu = await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code(suffix)}",
            name=f"菜单-{suffix}",
        )
        business_id = await ensure_business(self.platform_session, code=self.slug(business_suffix or suffix))
        form = await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=ConcurrentStableList([int(menu.id)]),
            status=form_status,
        )
        return int(menu.id), int(form.id)

    async def own_permission_code(self, *, suffix: str) -> str:
        """造一个权限码并返回其 `业务码:动作码` 形态。"""
        business_code = self.slug(suffix)
        business_id = await ensure_business(self.platform_session, code=business_code)
        action_id = await ensure_action(self.platform_session, code=self.slug(f"{suffix}-act"))
        await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        return f"{business_code}:{self.slug(f'{suffix}-act')}"


class TestVisibility(_MenuCase):
    """入口可见性三条来源。"""

    async def test_no_snapshot_means_pass_through(self) -> None:
        """快照未装载（后台 / 服务身份）：有表单即放行。"""
        menu_id, _ = await self.own_entry(suffix="pass")

        tree = await self.tree()

        assert menu_id in [int(node.id) for node in tree.menus]

    async def test_exempt_tier_sees_every_entry(self) -> None:
        """豁免主体（系统管理员）：不查授权集合即放行。"""
        menu_id, _ = await self.own_entry(suffix="exempt")
        set_current_permission_snapshot(PermissionSnapshot(tier="system_admin"))

        tree = await self.tree()

        assert menu_id in [int(node.id) for node in tree.menus]

    async def test_menu_grant_keeps_entry(self) -> None:
        """入口授权命中：保留。"""
        menu_id, _ = await self.own_entry(suffix="grant-menu")
        set_current_permission_snapshot(PermissionSnapshot(granted_menu_ids=ConcurrentStableSet([menu_id])))

        tree = await self.tree()

        assert menu_id in [int(node.id) for node in tree.menus]

    async def test_form_grant_keeps_entry(self) -> None:
        """表单授权命中（双轨之一）：保留。"""
        menu_id, form_id = await self.own_entry(suffix="grant-form")
        set_current_permission_snapshot(PermissionSnapshot(granted_form_ids=ConcurrentStableSet([form_id])))

        tree = await self.tree()

        assert menu_id in [int(node.id) for node in tree.menus]

    async def test_ungranted_entry_is_dropped(self) -> None:
        """两种授权都不命中：入口不可见。"""
        menu_id, _ = await self.own_entry(suffix="ungranted")
        set_current_permission_snapshot(PermissionSnapshot())

        tree = await self.tree()

        assert menu_id not in [int(node.id) for node in tree.menus]

    async def test_disabled_form_entry_is_dropped(self) -> None:
        """表单停用：快照里没有该表单 → 入口不可见。"""
        menu_id, _ = await self.own_entry(suffix="off-form", form_status="disabled")

        tree = await self.tree()

        assert menu_id not in [int(node.id) for node in tree.menus]


class TestModuleGate(_MenuCase):
    """模块门禁（可勾选产品模块停用即隐藏）。"""

    async def _sample_business(self) -> tuple[str, str]:
        """取一条「产品业务码 → 可勾选模块」的真实映射。"""
        record = next(
            item for item in SERVICE_CATALOG if item.business_code and item.module_key in TENANT_OPTIONAL_MODULE_KEYS
        )
        return str(record.business_code), record.module_key

    async def test_disabled_module_hides_entry(self) -> None:
        """模块停用：该业务码下的表单被过滤，入口随之不可见。"""
        business_code, module_key = await self._sample_business()
        menu = await seed_menu(self.platform_session, path=f"/{self.ns.code('mod-off')}", name="模块菜单")
        business_id = await ensure_business(self.platform_session, code=business_code)
        await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=ConcurrentStableList([int(menu.id)]),
        )
        states: ConcurrentStableDict[str, str] = ConcurrentStableDict({module_key: "disabled"})

        tree = await self.tree(module_states=states)

        assert int(menu.id) not in [int(node.id) for node in tree.menus]

    async def test_enabled_module_keeps_entry(self) -> None:
        """模块启用（或未给状态）：入口保留。"""
        business_code, module_key = await self._sample_business()
        menu = await seed_menu(self.platform_session, path=f"/{self.ns.code('mod-on')}", name="模块菜单")
        business_id = await ensure_business(self.platform_session, code=business_code)
        await seed_form(
            self.platform_session,
            business_id=business_id,
            menu_ids=ConcurrentStableList([int(menu.id)]),
        )
        states: ConcurrentStableDict[str, str] = ConcurrentStableDict({module_key: "enabled"})

        tree = await self.tree(module_states=states)

        assert int(menu.id) in [int(node.id) for node in tree.menus]

    async def test_non_product_business_is_always_allowed(self) -> None:
        """非产品业务码（不映射模块）：门禁放行。"""
        menu_id, _ = await self.own_entry(suffix="non-product")
        states: ConcurrentStableDict[str, str] = ConcurrentStableDict({"pur": "disabled"})

        tree = await self.tree(module_states=states)

        assert menu_id in [int(node.id) for node in tree.menus]


class TestMarkers(_MenuCase):
    """按钮与字段的权限标记。"""

    async def test_button_visibility_follows_checker(self) -> None:
        """按钮 `visible` 取自权限码判定；`permission_code` 原样下发。"""
        menu_id, form_id = await self.own_entry(suffix="btn")
        business_id = await ensure_business(self.platform_session, code=self.slug("btn-biz"))
        action_id = await ensure_action(self.platform_session, code=self.slug("btn-act"))
        permission = await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        button = await seed_button(
            self.platform_session, form_id=form_id, permission_id=int(permission.id), name="保存"
        )
        allowed = ConcurrentStableSet([f"{self.slug('btn-biz')}:{self.slug('btn-act')}"])

        tree = await self.tree(checker=_RecordingChecker(allowed))
        node = next(node for node in tree.menus if int(node.id) == menu_id)
        loaded = next(item for item in node.forms if int(item.id) == form_id)

        assert [int(item.id) for item in loaded.buttons] == [int(button.id)]
        assert loaded.buttons[0].visible is True
        assert loaded.buttons[0].permission_code == f"{self.slug('btn-biz')}:{self.slug('btn-act')}"

    async def test_button_hidden_when_not_held(self) -> None:
        """未持有该权限码：`visible=False`（按钮仍下发，由前端置灰）。"""
        menu_id, form_id = await self.own_entry(suffix="btn-hide")
        business_id = await ensure_business(self.platform_session, code=self.slug("btn-hide-biz"))
        action_id = await ensure_action(self.platform_session, code=self.slug("btn-hide-act"))
        permission = await seed_permission(self.platform_session, business_id=business_id, action_id=action_id)
        await seed_button(self.platform_session, form_id=form_id, permission_id=int(permission.id), name="删除")

        tree = await self.tree(checker=_RecordingChecker(ConcurrentStableSet()))
        node = next(node for node in tree.menus if int(node.id) == menu_id)
        loaded = next(item for item in node.forms if int(item.id) == form_id)

        assert loaded.buttons[0].visible is False

    async def test_field_state_narrowed_by_snapshot(self) -> None:
        """字段收窄：快照里登记了可见 / 可编辑态即按它下发。"""
        menu_id, form_id = await self.own_entry(suffix="field")
        field = await seed_field(self.platform_session, form_id=form_id, field_key=self.slug("fkey"), name="金额")
        snapshot = PermissionSnapshot(
            granted_menu_ids=ConcurrentStableSet([menu_id]),
            field_perms=ConcurrentStableList(
                [FieldPermission(form_id=form_id, field_key=str(field.field_key), visible=True, editable=False)]
            ),
        )
        set_current_permission_snapshot(snapshot)

        tree = await self.tree()
        node = next(node for node in tree.menus if int(node.id) == menu_id)
        loaded = next(item for item in node.forms if int(item.id) == form_id)
        marker = next(item for item in loaded.fields if int(item.id) == int(field.id))

        assert marker.visible is True
        assert marker.editable is False

    async def test_field_open_under_standard_snapshot(self) -> None:
        """普通主体（非豁免）+ 字段无收窄项：字段仍按全开下发。"""
        menu_id, form_id = await self.own_entry(suffix="field-open-snap")
        await seed_field(self.platform_session, form_id=form_id, field_key=self.slug("fkey3"), name="备注")
        set_current_permission_snapshot(PermissionSnapshot(granted_menu_ids=ConcurrentStableSet([menu_id])))

        tree = await self.tree()
        node = next(node for node in tree.menus if int(node.id) == menu_id)
        loaded = next(item for item in node.forms if int(item.id) == form_id)

        assert loaded.fields[0].visible is True
        assert loaded.fields[0].editable is True

    async def test_field_defaults_open_without_narrowing(self) -> None:
        """无收窄项：字段默认可见可编辑。"""
        menu_id, form_id = await self.own_entry(suffix="field-open")
        await seed_field(self.platform_session, form_id=form_id, field_key=self.slug("fkey2"), name="备注")

        tree = await self.tree()
        node = next(node for node in tree.menus if int(node.id) == menu_id)
        loaded = next(item for item in node.forms if int(item.id) == form_id)

        assert loaded.fields[0].visible is True
        assert loaded.fields[0].editable is True


class TestTreeShape(_MenuCase):
    """树形挂接、目录裁剪与权限码集合。"""

    async def test_children_attach_to_existing_parent(self) -> None:
        """父节点在树里即成子节点。"""
        parent_id, _ = await self.own_entry(suffix="parent")
        child = await seed_menu(
            self.platform_session,
            path=f"/{self.ns.code('child')}",
            name="子菜单",
            parent_id=parent_id,
        )
        child_business = await ensure_business(self.platform_session, code=self.slug("child-biz"))
        await seed_form(
            self.platform_session,
            business_id=child_business,
            menu_ids=ConcurrentStableList([int(child.id)]),
        )

        tree = await self.tree()
        node = next(node for node in tree.menus if int(node.id) == parent_id)

        assert [int(item.id) for item in node.children] == [int(child.id)]

    async def test_empty_directory_is_pruned(self) -> None:
        """既无表单又无可见子节点的目录被剔除。"""
        directory = await seed_menu(self.platform_session, path=f"/{self.ns.code('dir')}", name="空目录")

        tree = await self.tree()

        assert int(directory.id) not in [int(node.id) for node in tree.menus]

    async def test_permissions_list_follows_checker(self) -> None:
        """下发的权限码集合 = 快照全集 ∩ 检查器通过项。"""
        code = await self.own_permission_code(suffix="perm")

        tree = await self.tree(checker=_RecordingChecker(ConcurrentStableSet([code])))

        assert list(tree.permissions) == [code]

    async def test_locale_and_version_are_echoed(self) -> None:
        """响应回带语言与元数据版本（缓存键的两个维度）。"""
        await self.own_entry(suffix="echo")

        tree = await self.tree()

        assert tree.locale == "zh-CN"
        assert tree.version >= 0

    async def test_disabled_menu_is_absent(self) -> None:
        """菜单停用：不出现在动态菜单里。"""
        menu = await seed_menu(
            self.platform_session, path=f"/{self.ns.code('off-menu')}", name="停用菜单", status="disabled"
        )

        tree = await self.tree()

        assert int(menu.id) not in [int(node.id) for node in tree.menus]
