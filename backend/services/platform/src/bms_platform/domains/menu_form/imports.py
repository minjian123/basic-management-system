"""菜单导入定义（`menus`）：列集 / 预检 / 经 `MenuFormService` 写单行（平台库）。

- 按 `path` 命中既有菜单即更新，未命中即新建；重复导入幂等。
- 父菜单可引用库内或本文件前一行（行序增量），不自动建父；越序即行级错误。
- `business_code` / `action_codes` 只引用既有码：复用既有表单并幂等挂接菜单，按钮已存在即跳过。
- 目标库为平台库（`db_scope=platform`）：编排按此选择平台库工作单元与作业库。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from itertools import chain
from typing import cast

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.exceptions import MenuHelpKeyInvalidError, ParamError
from bms_core.core.objects import BaseValueObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.help.anchors import HelpAnchorKind, validate_help_key
from bms_core.repositories.help_anchor import load_help_anchor_index
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import BaseImportDefinition, ImportRowContext
from bms_core.transfer.importer import ParsedRow, RowError
from bms_platform.domains.menu_form.repositories.menu import ButtonRepository, MenuRepository
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.permission_meta.public import (
    ActionRepository,
    BusinessRepository,
    PermissionRepository,
)

__all__ = ["MenuImportDefinition"]

_STATUS_LABELS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "enabled": "enabled",
        "disabled": "disabled",
        "启用": "enabled",
        "禁用": "disabled",
    }
)
"""状态 label / 库值 → 库值。"""

_MULTI_SEPARATORS = (",", "，", "、", "|", ";")
"""多值单元格分隔符（与导入导出多值口径一致）。"""

_MENU_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (
        ColumnSpec(
            key="path",
            title="菜单路径",
            required=True,
            max_length=255,
            pattern=r"^/.+",
            note="/ 开头的前端路由；库内唯一，已存在即更新",
            example="/system/config",
        ),
        ColumnSpec(
            key="name",
            title="菜单名",
            required=True,
            max_length=128,
            note="租户默认语言菜单名",
            example="系统参数",
        ),
        ColumnSpec(
            key="name_en",
            title="英文名",
            max_length=128,
            note="写入多语言附表（en-US）；空表示不写",
            example="System Config",
        ),
        ColumnSpec(
            key="parent_path",
            title="父菜单路径",
            max_length=255,
            note="父菜单路由；空为根；可引用本文件前面的行",
            example="/system",
        ),
        ColumnSpec(
            key="component",
            title="组件标识",
            max_length=255,
            note="视图组件标识；空为目录节点",
            example="system/config/index",
        ),
        ColumnSpec(
            key="icon",
            title="图标",
            max_length=64,
            note="完整 icon key",
            example="SettingOutlined",
        ),
        ColumnSpec(
            key="sort",
            title="排序",
            value_type="int",
            note="同级排序（升序），默认 0",
            example="10",
        ),
        ColumnSpec(
            key="hidden",
            title="隐藏",
            value_type="bool",
            note="true/false 或 是/否；空=否",
            example="false",
        ),
        ColumnSpec(
            key="status",
            title="状态",
            max_length=16,
            choices=ConcurrentStableFrozenList(("enabled", "disabled", "启用", "禁用")),
            note="enabled/disabled 或 启用/禁用；空=启用",
            example="启用",
        ),
        ColumnSpec(
            key="help_key",
            title="帮助锚点",
            max_length=255,
            note="五段冒号式（产品:模块:表单:字段:动作）；须全局唯一",
            example="platform:system:config::",
        ),
        ColumnSpec(
            key="business_code",
            title="业务码",
            max_length=64,
            note="既有业务码；填写时挂接表单入口，缺码即行级错误",
            example="config",
        ),
        ColumnSpec(
            key="action_codes",
            title="动作码",
            max_length=255,
            note="逗号分隔的既有动作码；与业务码一起挂按钮",
            example="create,update,delete",
        ),
    )
)


@dataclass(frozen=True)
class _MenuPreload(BaseValueObject):
    """菜单导入预取：库内菜单 / 业务码 / 动作权限组合 / 锚点占用 / 文件内重复。"""

    menu_ids: ConcurrentStableFrozenDict[str, int]
    menu_help_keys: ConcurrentStableFrozenDict[str, str]
    business_ids: ConcurrentStableFrozenDict[str, int]
    action_permissions: ConcurrentStableFrozenDict[tuple[int, str], int]
    anchors: ConcurrentStableFrozenSet[str]
    first_rows: ConcurrentStableFrozenDict[str, int]
    duplicate_paths: ConcurrentStableFrozenSet[str]
    help_key_first_rows: ConcurrentStableFrozenDict[str, int]
    duplicate_help_keys: ConcurrentStableFrozenSet[str]


class MenuImportDefinition(BaseImportDefinition):
    """菜单导入定义（`menus`）。"""

    biz = "menus"
    title = "菜单"
    write_permissions = ConcurrentStableFrozenList(("menu:create", "menu:update"))
    db_scope = "platform"

    def __init__(self, *, service_factory: Callable[[DbSession, UnitOfWork], MenuFormService]) -> None:
        """初始化。

        Args:
            service_factory: 按会话 / 工作单元构造 `MenuFormService` 的工厂（服务根装配）。
        """
        self._service_factory = service_factory
        self._written: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        self._state: _MenuPreload | None = None

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导入列集。

        Returns:
            ConcurrentStableFrozenList[ColumnSpec]: 固定列序。
        """
        return _MENU_COLUMNS

    async def preload(self, session: DbSession, rows: ConcurrentStableList[ParsedRow]) -> _MenuPreload:
        """预取库内菜单 / 业务码 / 权限组合 / 锚点占用，并统计文件内重复与首次出现行。

        Args:
            session: 平台库会话。
            rows: 全部数据行。

        Returns:
            _MenuPreload: 预取结果。
        """
        menus = await MenuRepository(session).list_all()
        menu_ids = ConcurrentStableFrozenDict[str, int]((str(row.path), int(row.id)) for row in menus)
        menu_help_keys = ConcurrentStableFrozenDict[str, str](
            (str(row.path), str(row.help_key)) for row in menus if row.help_key
        )
        businesses = await BusinessRepository(session).list_all()
        business_ids = ConcurrentStableFrozenDict[str, int](
            (str(row.code), int(row.id)) for row in businesses if str(row.status) == "enabled"
        )
        action_permissions = await self._load_action_permissions(session)
        anchors = await self._load_occupied_anchors(session)

        first_rows: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        path_counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        help_key_first_rows: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        help_key_counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for row in rows:
            path = str(row.values.get("path") or "").strip()
            if path:
                path_counts.set(path, path_counts.get(path, 0) + 1)
                if path not in first_rows:
                    first_rows.set(path, row.row_no)
            help_key = str(row.values.get("help_key") or "").strip()
            if help_key:
                help_key_counts.set(help_key, help_key_counts.get(help_key, 0) + 1)
                if help_key not in help_key_first_rows:
                    help_key_first_rows.set(help_key, row.row_no)
        state = _MenuPreload(
            menu_ids=menu_ids,
            menu_help_keys=menu_help_keys,
            business_ids=business_ids,
            action_permissions=action_permissions,
            anchors=anchors,
            first_rows=ConcurrentStableFrozenDict[str, int](first_rows),
            duplicate_paths=ConcurrentStableFrozenSet(path for path in path_counts if path_counts.get(path, 0) > 1),
            help_key_first_rows=ConcurrentStableFrozenDict[str, int](help_key_first_rows),
            duplicate_help_keys=ConcurrentStableFrozenSet(
                key for key in help_key_counts if help_key_counts.get(key, 0) > 1
            ),
        )
        self._state = state
        return state

    @staticmethod
    async def _load_action_permissions(session: DbSession) -> ConcurrentStableFrozenDict[tuple[int, str], int]:
        """装载「(业务码 ID, 动作码) → 权限码 ID」（仅启用组合）。

        Args:
            session: 平台库会话。

        Returns:
            ConcurrentStableFrozenDict[tuple[int, str], int]: 权限组合索引。
        """
        actions = await ActionRepository(session).list_all()
        action_code_by_id = ConcurrentStableFrozenDict[int, str]((int(row.id), str(row.code)) for row in actions)
        permissions = await PermissionRepository(session).list_all()
        result = ConcurrentStableDict[tuple[int, str], int]()
        for permission in permissions:
            if str(permission.status) != "enabled":
                continue
            code = action_code_by_id.get(int(permission.action_id))
            if code is None:  # pragma: no cover - 权限组合引用的动作码由字典链保证存在，仅防御
                continue
            result.set((int(permission.business_id), code), int(permission.id))
        return ConcurrentStableFrozenDict[tuple[int, str], int](result)

    @staticmethod
    async def _load_occupied_anchors(session: DbSession) -> ConcurrentStableFrozenSet[str]:
        """装载已占用锚点集合（五表全局唯一性的预检依据）。

        Args:
            session: 平台库会话。

        Returns:
            ConcurrentStableFrozenSet[str]: 已登记锚点值集合。
        """
        index = await load_help_anchor_index(session)
        values: ConcurrentStableList[str] = ConcurrentStableList()
        for menu_anchor in index.menus:
            values.add(menu_anchor.help_key)
        for value in chain(index.forms.values(), index.fields.values(), index.buttons.values(), index.actions.values()):
            values.add(str(value))
        return ConcurrentStableFrozenSet(values)

    async def validate_row(
        self,
        row: ParsedRow,
        preloaded: object,
        *,
        config: BaseConfigSource | None,
    ) -> ConcurrentStableFrozenList[RowError]:
        """菜单行业务校验（父路径 / 业务码 / 动作码 / 锚点 / 重复 / 行序）。

        Args:
            row: 已通过通用校验的行。
            preloaded: `preload` 返回的 `_MenuPreload`。
            config: 系统参数取数（本定义不依赖）。

        Returns:
            ConcurrentStableFrozenList[RowError]: 该行错误（空表示通过）。
        """
        del config
        state = cast("_MenuPreload", preloaded)
        errors: ConcurrentStableList[RowError] = ConcurrentStableList()
        path = str(row.values.get("path") or "").strip()
        if path in state.duplicate_paths and state.first_rows.get(path) != row.row_no:
            errors.add(RowError(row=row.row_no, message="菜单路径在文件内重复", field="path"))
        self._check_parent(row, state, errors)
        self._check_help_key(row, path, state, errors)
        business_id = self._check_business(row, state, errors)
        if business_id is not None:
            self._check_actions(row, business_id, state, errors)
        return ConcurrentStableFrozenList(errors)

    @staticmethod
    def _check_parent(row: ParsedRow, state: _MenuPreload, errors: ConcurrentStableList[RowError]) -> None:
        """校验父菜单存在且按行序在前。

        Args:
            row: 当前行。
            state: 预取结果。
            errors: 错误收集器。
        """
        parent = str(row.values.get("parent_path") or "").strip()
        if not parent:
            return
        if state.menu_ids.get(parent) is not None:
            return
        first = state.first_rows.get(parent)
        if first is None:
            errors.add(RowError(row=row.row_no, message=f"父菜单不存在：{parent}", field="parent_path"))
            return
        if first >= row.row_no:
            errors.add(RowError(row=row.row_no, message=f"父菜单须写在本行之前：{parent}", field="parent_path"))

    @staticmethod
    def _check_help_key(
        row: ParsedRow,
        path: str,
        state: _MenuPreload,
        errors: ConcurrentStableList[RowError],
    ) -> None:
        """校验锚点格式、跨表唯一与文件内重复。

        Args:
            row: 当前行。
            path: 当前菜单路径。
            state: 预取结果。
            errors: 错误收集器。
        """
        raw = str(row.values.get("help_key") or "").strip()
        if not raw:
            return
        try:
            value = validate_help_key(raw, kind=HelpAnchorKind.MENU)
        except MenuHelpKeyInvalidError as exc:
            errors.add(RowError(row=row.row_no, message=str(exc), field="help_key"))
            return
        assert value is not None
        own = state.menu_help_keys.get(path)
        if value in state.anchors and value != own:
            errors.add(RowError(row=row.row_no, message=f"帮助锚点已被占用：{value}", field="help_key"))
        first = state.help_key_first_rows.get(value)
        if first is not None and first < row.row_no:
            errors.add(RowError(row=row.row_no, message="帮助锚点在文件内重复", field="help_key"))

    @staticmethod
    def _check_business(row: ParsedRow, state: _MenuPreload, errors: ConcurrentStableList[RowError]) -> int | None:
        """校验业务码存在且与动作码搭配合法。

        Args:
            row: 当前行。
            state: 预取结果。
            errors: 错误收集器。

        Returns:
            int | None: 业务码 ID（未填写返回 None）。
        """
        code = str(row.values.get("business_code") or "").strip()
        action_codes = _split_codes(str(row.values.get("action_codes") or ""))
        if not code:
            if action_codes:
                errors.add(RowError(row=row.row_no, message="填写动作码时必须填写业务码", field="action_codes"))
            return None
        business_id = state.business_ids.get(code)
        if business_id is None:
            errors.add(RowError(row=row.row_no, message=f"业务码不存在或未启用：{code}", field="business_code"))
        return business_id

    @staticmethod
    def _check_actions(
        row: ParsedRow,
        business_id: int,
        state: _MenuPreload,
        errors: ConcurrentStableList[RowError],
    ) -> None:
        """校验动作码在本业务码下有启用权限组合。

        Args:
            row: 当前行。
            business_id: 业务码 ID。
            state: 预取结果。
            errors: 错误收集器。
        """
        for code in _split_codes(str(row.values.get("action_codes") or "")):
            if (business_id, code) not in state.action_permissions:
                errors.add(RowError(row=row.row_no, message=f"权限组合不存在或未启用：{code}", field="action_codes"))

    async def write_row(self, row: ParsedRow, ctx: ImportRowContext) -> None:
        """写入单行菜单（存在更新、不存在新建；再挂业务入口与按钮）。

        Args:
            row: 已通过校验的行。
            ctx: 执行上下文。
        """
        service = self._service_factory(ctx.session, ctx.uow)
        path = str(row.values.get("path") or "").strip()
        parent_path = str(row.values.get("parent_path") or "").strip()
        parent_id = 0 if not parent_path else self._resolve_parent(path, parent_path)
        i18n = _i18n_of(row)
        status = _STATUS_LABELS.get(str(row.values.get("status") or "enabled").strip(), "enabled")
        menu = await service.upsert_menu_for_import(
            path=path,
            i18n=i18n,
            parent_id=parent_id,
            component=_optional_text(row.values.get("component")),
            icon=_optional_text(row.values.get("icon")),
            sort=int(str(row.values.get("sort") or 0)),
            hidden=bool(row.values.get("hidden") or False),
            status=status,
            help_key=_optional_text(row.values.get("help_key")),
        )
        self._written.set(path, int(menu.id))
        business_code = str(row.values.get("business_code") or "").strip()
        if business_code:
            await self._attach_business(row, service, int(menu.id), business_code, ctx.session)

    def _resolve_parent(self, path: str, parent_path: str) -> int:
        """解析父菜单 ID（本文件已写优先，其次库内预取）。

        Args:
            path: 当前菜单路径（错误提示用）。
            parent_path: 父菜单路径。

        Returns:
            int: 父菜单 ID。

        Raises:
            ParamError: 父菜单不可解析（预检后并发变更）。
        """
        written = self._written.get(parent_path)
        if written is not None:
            return written
        if self._state is not None:
            existing = self._state.menu_ids.get(parent_path)
            if existing is not None:
                return existing
        raise ParamError(  # pragma: no cover - 预检已保证父路径可解析，仅并发窗口防御
            f"父菜单不可解析（预检后变更）：{parent_path}（{path}）"
        )

    async def _attach_business(
        self,
        row: ParsedRow,
        service: MenuFormService,
        menu_id: int,
        business_code: str,
        session: DbSession,
    ) -> None:
        """挂接业务码表单入口并按动作码创建按钮（幂等）。

        Args:
            row: 当前行。
            service: 菜单表单服务。
            menu_id: 菜单 ID。
            business_code: 业务码。
            session: 平台库会话。
        """
        business = await BusinessRepository(session).get_by_code(business_code)
        if business is None:  # pragma: no cover - 预检已保证业务码存在，仅并发窗口防御
            raise ParamError(f"业务码不存在：{business_code}")
        form = await service.ensure_form_for_menu(menu_id=menu_id, business_id=int(business.id))
        action_repo = ActionRepository(session)
        permission_repo = PermissionRepository(session)
        button_repo = ButtonRepository(session)
        for code in _split_codes(str(row.values.get("action_codes") or "")):
            action = await action_repo.get_by_code(code)
            if action is None:  # pragma: no cover - 预检已保证动作码存在，仅并发窗口防御
                raise ParamError(f"动作码不存在：{code}")
            permission = await permission_repo.get_by_pair(int(business.id), int(action.id))
            if permission is None:  # pragma: no cover - 预检已保证权限组合存在，仅并发窗口防御
                raise ParamError(f"权限组合不存在：{business_code}:{code}")
            if await button_repo.get_by_form_permission(int(form.id), int(permission.id)) is not None:
                continue
            await service.create_button(
                form_id=int(form.id),
                permission_id=int(permission.id),
                name=await _action_name(action_repo, int(action.id), code),
                type="toolbar",
                sort=0,
                status="enabled",
            )


def _split_codes(raw: str) -> ConcurrentStableList[str]:
    """拆分多值单元格（去空、去重、保序）。

    Args:
        raw: 原始文本。

    Returns:
        ConcurrentStableList[str]: 动作码清单。
    """
    normalized = raw
    for separator in _MULTI_SEPARATORS:
        normalized = normalized.replace(separator, "|")
    codes: ConcurrentStableList[str] = ConcurrentStableList()
    for part in normalized.split("|"):
        code = part.strip()
        if code and code not in codes:
            codes.add(code)
    return codes


def _i18n_of(row: ParsedRow) -> ConcurrentStableDict[str, str]:
    """构造菜单多语言映射（默认语言菜单名 + 可选英文名）。

    Args:
        row: 数据行。

    Returns:
        ConcurrentStableDict[str, str]: 语言 → 文案。
    """
    from bms_core.i18n.base import get_default_locale

    names = ConcurrentStableDict[str, str]()
    names.set(get_default_locale(), str(row.values.get("name") or "").strip())
    name_en = str(row.values.get("name_en") or "").strip()
    if name_en:
        names.set("en-US", name_en)
    return names


def _optional_text(value: object) -> str | None:
    """空值归一为 None。

    Args:
        value: 原始值。

    Returns:
        str | None: 去空白后的文本；空返回 None。
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


async def _action_name(repository: ActionRepository, action_id: int, fallback: str) -> str:
    """取动作码默认语言名（缺失回落动作码本身）。

    Args:
        repository: 动作码仓储。
        action_id: 动作码主键。
        fallback: 兜底文本。

    Returns:
        str: 动作码名称。
    """
    from bms_core.i18n.base import get_default_locale

    texts = await repository.list_i18n_all(ConcurrentStableList((action_id,)))
    by_locale = texts.get(action_id)
    if by_locale:
        name = by_locale.get(get_default_locale())
        if name:
            return str(name)
    return fallback
