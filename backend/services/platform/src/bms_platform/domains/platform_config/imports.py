"""系统参数导入定义（`configs`）：列集 / 预检 / 经 `ConfigAdminService` 写单行。

- 按 `config_key` 命中既有行即更新，未命中即新建；重复导入幂等。
- `is_overridden` 口径（2026-12-13 拍板，16-5）：新建行置 `true`；既有行仅在值变化时转覆盖态
  （与 `ConfigAdminService.update` 一致），种子 `update_when={is_overridden=false}` 因此不回写导入值。
- 全量原子由编排负责；本定义只做单行校验与写入。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from bms_core.config.base import BaseConfigSource
from bms_core.config.rules import (
    CONFIG_DEPENDS,
    infer_value_kind,
    is_config_key_valid,
    is_value_valid,
)
from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import BaseImportDefinition, ImportRowContext
from bms_core.transfer.importer import ParsedRow, RowError
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.schemas.config import ConfigCreateRequest, ConfigUpdateRequest
from bms_platform.domains.platform_config.services.config import ConfigAdminService

__all__ = ["ConfigImportDefinition"]

_STATUS_LABELS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "enabled": "enabled",
        "disabled": "disabled",
        "启用": "enabled",
        "禁用": "disabled",
    }
)
"""状态 label / 库值 → 库值。"""

_PLATFORM_DEFAULTS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    (item.config_key, item.value) for item in PLATFORM_CONFIG_DEFAULTS
)
"""平台默认值索引（推断值类型用；自建键按文本）。"""

_CONFIG_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (
        ColumnSpec(
            key="config_key",
            title="参数键",
            required=True,
            max_length=128,
            note="点分小写（小写字母开头，段内小写字母 / 数字 / 下划线）；库内唯一，已存在即更新",
            example="import.upload.max_rows",
        ),
        ColumnSpec(
            key="name",
            title="参数名",
            max_length=128,
            note="展示名称；空表示沿用既有值（新建为空）",
            example="单次导入行数上限",
        ),
        ColumnSpec(
            key="value",
            title="参数值",
            required=True,
            max_length=20000,
            note="文本承载；布尔参数填 true/false，整数填数字",
            example="50000",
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
            key="remark",
            title="备注",
            max_length=255,
            note="用途说明",
            example="业务导入一次性上限",
        ),
    )
)


@dataclass(frozen=True)
class _ConfigPreload(BaseValueObject):
    """参数导入预取：库内值 + 文件内首次出现行 + 重复键。"""

    db_values: ConcurrentStableFrozenDict[str, str]
    first_rows: ConcurrentStableFrozenDict[str, tuple[int, str]]
    duplicates: ConcurrentStableFrozenSet[str]


class ConfigImportDefinition(BaseImportDefinition):
    """系统参数导入定义（`configs`）。"""

    biz = "configs"
    title = "系统参数"
    write_permission = "config:manage"

    def __init__(self, *, service_factory: Callable[[DbSession, UnitOfWork], ConfigAdminService]) -> None:
        """初始化。

        Args:
            service_factory: 按会话 / 工作单元构造 `ConfigAdminService` 的工厂（服务根装配）。
        """
        self._service_factory = service_factory

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导入列集。

        Returns:
            ConcurrentStableFrozenList[ColumnSpec]: 固定列序。
        """
        return _CONFIG_COLUMNS

    async def preload(self, session: DbSession, rows: ConcurrentStableList[ParsedRow]) -> _ConfigPreload:
        """预取库内参数值并统计文件内首次出现行与重复键。

        Args:
            session: 当前会话（租户库）。
            rows: 全部数据行。

        Returns:
            _ConfigPreload: 库内值 + 首次出现行 + 重复键。
        """
        keys: ConcurrentStableList[str] = ConcurrentStableList()
        first_rows: ConcurrentStableDict[str, tuple[int, str]] = ConcurrentStableDict()
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for row in rows:
            raw = row.values.get("config_key")
            if not isinstance(raw, str):
                continue
            key = raw.strip()
            if not key:
                continue
            keys.add(key)
            counts.set(key, counts.get(key, 0) + 1)
            if key not in first_rows:
                first_rows.set(key, (row.row_no, str(row.values.get("value") or "").strip()))
        existing = await ConfigRepository(session).list_by_keys(keys)
        db_values = ConcurrentStableFrozenDict[str, str]((str(item.config_key), str(item.value)) for item in existing)
        duplicates = ConcurrentStableFrozenSet(key for key in keys if counts.get(key, 0) > 1)
        return _ConfigPreload(
            db_values=db_values,
            first_rows=ConcurrentStableFrozenDict[str, tuple[int, str]](first_rows),
            duplicates=duplicates,
        )

    async def validate_row(
        self,
        row: ParsedRow,
        preloaded: object,
        *,
        config: BaseConfigSource | None,
    ) -> ConcurrentStableFrozenList[RowError]:
        """参数行业务校验（键格式 / 值类型 / 状态 / 重复 / 依赖）。

        Args:
            row: 已通过通用校验的行。
            preloaded: `preload` 返回的 `_ConfigPreload`。
            config: 系统参数取数（本定义不依赖）。

        Returns:
            ConcurrentStableFrozenList[RowError]: 该行错误（空表示通过）。
        """
        del config
        state = cast("_ConfigPreload", preloaded)
        errors: ConcurrentStableList[RowError] = ConcurrentStableList()
        key = str(row.values.get("config_key") or "").strip()
        if not is_config_key_valid(key):
            errors.add(RowError(row=row.row_no, message="参数键格式非法", field="config_key"))
        value = str(row.values.get("value") or "").strip()
        if not is_value_valid(value, kind=infer_value_kind(_PLATFORM_DEFAULTS.get(key))):
            errors.add(RowError(row=row.row_no, message="参数值与平台默认值类型不符", field="value"))
        status = _STATUS_LABELS.get(str(row.values.get("status") or "enabled").strip())
        if status is None:
            errors.add(RowError(row=row.row_no, message="状态取值非法", field="status"))
        if key in state.duplicates:
            errors.add(RowError(row=row.row_no, message="参数键在文件内重复", field="config_key"))
        errors.extend(self._dependency_errors(row, key, state))
        return ConcurrentStableFrozenList(errors)

    def _dependency_errors(self, row: ParsedRow, key: str, state: _ConfigPreload) -> ConcurrentStableList[RowError]:
        """参数依赖校验（依赖键须在库内或本文件前行且取值为期望值）。

        Args:
            row: 当前行。
            key: 参数键。
            state: 预取结果。

        Returns:
            ConcurrentStableList[RowError]: 依赖错误（空表示满足）。
        """
        errors: ConcurrentStableList[RowError] = ConcurrentStableList()
        dependency = CONFIG_DEPENDS.get(key)
        if dependency is None:
            return errors
        first = state.first_rows.get(dependency.depends_on)
        if first is not None:
            if first[0] >= row.row_no:
                errors.add(
                    RowError(
                        row=row.row_no,
                        message=f"依赖参数须写在本行之前：{dependency.depends_on}",
                        field="config_key",
                    )
                )
                return errors
            resolved = first[1]
        else:
            resolved = state.db_values.get(dependency.depends_on)
        if not isinstance(resolved, str) or resolved.strip().lower() != dependency.expected:
            errors.add(
                RowError(
                    row=row.row_no,
                    message=f"参数依赖不满足：{dependency.depends_on} 须为 {dependency.expected}",
                    field="config_key",
                )
            )
        return errors

    async def write_row(self, row: ParsedRow, ctx: ImportRowContext) -> None:
        """写入单行参数（存在更新、不存在新建；审计与缓存失效归域服务）。

        Args:
            row: 已通过校验的行。
            ctx: 执行上下文。
        """
        service = self._service_factory(ctx.session, ctx.uow)
        repository = ConfigRepository(ctx.session)
        key = str(row.values.get("config_key") or "").strip()
        value = str(row.values.get("value") or "").strip()
        name = str(row.values.get("name") or "").strip() or None
        remark = row.values.get("remark")
        remark_text = None if remark is None else str(remark).strip() or None
        status = _STATUS_LABELS.get(str(row.values.get("status") or "enabled").strip(), "enabled")
        existing = await repository.get_by_key(key)
        if existing is None:
            await service.create(
                ConfigCreateRequest(
                    config_key=key,
                    value=value,
                    name=name,
                    remark=remark_text,
                    status=status,
                )
            )
            return
        await service.update(
            int(existing.id),
            ConfigUpdateRequest(
                value=value,
                name=name,
                remark=remark_text,
                status=status,
                version=int(existing.version),
            ),
        )
