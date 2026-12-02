"""平台服务 services 层：动态菜单服务（`GET /api/v1/menus/my`）。

按当前用户权限过滤菜单树并下发表单元数据：

- **菜单可见**＝该菜单**入口授权**（`granted_menu_ids`）命中，或其所关联表单的**表单授权**（`granted_form_ids`）
  任一命中；目录节点（无表单）在其存在可见子节点时保留；
- **按钮**按权限码集合（`业务码:动作码`）标记 `visible`；
- **字段**按字段权限标记 `visible` / `editable`——字段权限授予存 `sys_role_field`（归角色管理 `02_03`），
  占位阶段按「默认全部可见可编辑」，真实收窄随 `02_04`；
- 菜单 `hidden` 仅隐藏侧栏入口，不剔除响应（路由可直达）。

未过滤的元数据经 `MenuFormService.load_snapshot`（按 locale 维度缓存、版本号失效）。
"""

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.objects import BaseFrameworkObject
from bms_core.permission.base import BasePermissionChecker
from bms_core.permission.snapshot import get_current_permission_snapshot
from bms_core.services.module_registry import module_for_business
from bms_platform.domains.menu_form.schemas.menu import (
    MyMenuButton,
    MyMenuField,
    MyMenuForm,
    MyMenuNode,
    MyMenuResponse,
)
from bms_platform.domains.menu_form.services.menu import MenuFormService, SnapshotForm, SnapshotMenu


class MyMenuService(BaseFrameworkObject):
    """动态菜单服务（过滤 + 权限标记）。"""

    def __init__(self, *, metadata: MenuFormService, checker: BasePermissionChecker) -> None:
        """初始化。

        Args:
            metadata: 菜单元数据服务（快照装载）。
            checker: 权限检查器（应用装配；当前占位实现恒允许）。
        """
        self._metadata = metadata
        self._checker = checker
        self._module_states: ConcurrentStableDict[str, str] = ConcurrentStableDict()

    async def build(
        self,
        *,
        locale: str,
        tenant_id: str | None,
        ttl: int,
        module_states: ConcurrentStableDict[str, str] | None = None,
    ) -> MyMenuResponse:
        """构建当前用户的动态菜单响应。

        Args:
            locale: 语言标识。
            tenant_id: 租户主键字符串（缓存键租户位）。
            ttl: 元数据缓存有效期（秒）。
            module_states: 租户模块状态映射（模块标识 → enabled/disabled；缺省不按模块过滤）。

        Returns:
            MyMenuResponse: 菜单树 + 表单元数据 + 权限码集合。
        """
        self._module_states = module_states if module_states is not None else ConcurrentStableDict()
        snapshot = await self._metadata.load_snapshot(locale=locale, tenant_id=tenant_id, ttl=ttl)
        permissions = ConcurrentStableList(
            code for code in tuple(snapshot.permission_codes) if self._checker.check(code)
        )
        nodes = ConcurrentStableDict[int, MyMenuNode](
            {menu.id: self._to_node(menu) for menu in snapshot.menus if self._is_link_visible(menu)}
        )
        children_by_parent = ConcurrentStableDict[int, ConcurrentStableList[MyMenuNode]]()
        for menu in snapshot.menus:
            node = nodes.get(menu.id)
            if node is None:
                continue
            bucket = children_by_parent.get(menu.parent_id)
            if bucket is None:
                bucket = ConcurrentStableList[MyMenuNode]()
                children_by_parent.set(menu.parent_id, bucket)
            bucket.add(node)
        for menu_id, node in nodes.items():
            bucket = children_by_parent.get(menu_id)
            node.children = ConcurrentStableList(bucket) if bucket is not None else ConcurrentStableList()
        roots = ConcurrentStableList(
            node for menu in snapshot.menus if (node := nodes.get(menu.id)) is not None and menu.parent_id not in nodes
        )
        return MyMenuResponse(
            locale=snapshot.locale,
            version=snapshot.version,
            permissions=permissions,
            menus=self._prune_empty(roots),
        )

    def _is_link_visible(self, menu: SnapshotMenu) -> bool:
        """入口可见性判定（目录节点由「存在可见子节点」决定）。

        可见＝菜单入口授权命中，或其所关联表单的**表单授权**任一命中（双轨：入口授权独立于权限码）。
        占位实现 / 未预加载快照按放行；豁免层级（系统管理员 / 平台层）放行。

        Args:
            menu: 菜单快照。

        Returns:
            bool: 是否保留该节点。
        """
        if not menu.forms:
            return True
        forms = self._visible_forms(menu)
        if not forms:
            return False
        snapshot = get_current_permission_snapshot()
        if snapshot is None or snapshot.exempt:
            return True
        if menu.id in snapshot.granted_menu_ids:
            return True
        return any(form.id in snapshot.granted_form_ids for form in forms)

    def _visible_forms(self, menu: SnapshotMenu) -> ConcurrentStableList[SnapshotForm]:
        """按租户模块状态过滤表单（产品模块停用 / 未开通即隐藏）。

        Args:
            menu: 菜单快照。

        Returns:
            ConcurrentStableList[SnapshotForm]: 可见表单。
        """
        return ConcurrentStableList(form for form in menu.forms if self._module_allows(form.business_code))

    def _module_allows(self, business_code: str | None) -> bool:
        """判定表单业务码所属模块是否允许（非产品业务恒允许）。

        Args:
            business_code: 业务码。

        Returns:
            bool: 允许为 True。
        """
        if not business_code:  # pragma: no branch - 防御：快照的业务码由启用业务码派生，库内不会为空
            return True  # pragma: no cover - 同上
        module_key = module_for_business(business_code)
        if module_key is None:
            return True
        return self._module_states.get(module_key) == "enabled"

    def _to_node(self, menu: SnapshotMenu) -> MyMenuNode:
        """菜单快照 → 动态菜单节点（含表单 / 按钮 / 字段标记）。

        Args:
            menu: 菜单快照。

        Returns:
            MyMenuNode: 动态菜单节点。
        """
        return MyMenuNode(
            id=menu.id,
            parent_id=menu.parent_id,
            name=menu.name,
            path=menu.path,
            component=menu.component,
            icon=menu.icon,
            sort=menu.sort,
            hidden=menu.hidden,
            help_key=menu.help_key,
            forms=ConcurrentStableList(self._to_form(menu.id, form) for form in self._visible_forms(menu)),
            children=ConcurrentStableList(),
        )

    def _to_form(self, menu_id: int, form: SnapshotForm) -> MyMenuForm:
        """表单快照 → 动态菜单表单元数据（按动作 / 字段权限标记）。

        Args:
            menu_id: 关联的菜单入口 ID。
            form: 表单快照。

        Returns:
            MyMenuForm: 表单元数据。
        """
        return MyMenuForm(
            id=form.id,
            menu_id=menu_id,
            business_id=form.business_id,
            business_code=form.business_code,
            component=form.component,
            help_key=form.help_key,
            buttons=ConcurrentStableList(
                MyMenuButton(
                    id=button.id,
                    permission_id=button.permission_id,
                    permission_code=button.permission_code,
                    name=button.name,
                    type=button.type,
                    sort=button.sort,
                    visible=self._checker.check(button.permission_code),
                    help_key=button.help_key,
                )
                for button in form.buttons
            ),
            fields=self._to_fields(form),
        )

    @staticmethod
    def _to_fields(form: SnapshotForm) -> ConcurrentStableList[MyMenuField]:
        """表单元数据字段（按**权限快照**的字段收窄标记 `visible` / `editable`）。

        字段权限口径见 `bms_core.permission.field`：默认全开、只登记收窄项、多角色从严
        （快照内的合并结果）。快照未预加载（占位实现 / 服务身份）时按全开处置。

        Args:
            form: 表单快照。

        Returns:
            ConcurrentStableList[MyMenuField]: 字段元数据列表。
        """
        snapshot = get_current_permission_snapshot()
        result: ConcurrentStableList[MyMenuField] = ConcurrentStableList()
        for field in form.fields:
            visible = True
            editable = True
            if snapshot is not None and not snapshot.exempt:
                state = snapshot.field_state(form.id, field.field_key)
                if state is not None:
                    visible, editable = state
            result.add(
                MyMenuField(
                    id=field.id,
                    field_key=field.field_key,
                    name=field.name,
                    type=field.type,
                    sort=field.sort,
                    visible=visible,
                    editable=editable,
                    help_key=field.help_key,
                )
            )
        return result

    @staticmethod
    def _prune_empty(nodes: ConcurrentStableList[MyMenuNode]) -> ConcurrentStableList[MyMenuNode]:
        """剔除无表单且无可见子节点的目录节点（挂接链断裂即不可见）。

        Args:
            nodes: 待裁剪的节点列表。

        Returns:
            ConcurrentStableList[MyMenuNode]: 裁剪后的节点列表。
        """
        kept = ConcurrentStableList[MyMenuNode]()
        for node in nodes:
            node.children = MyMenuService._prune_empty(node.children)
            if node.forms or node.children:
                kept.add(node)
        return kept
