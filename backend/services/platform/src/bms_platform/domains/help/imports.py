"""帮助元数据导入定义（`help-meta`）：列集 / 预检 / 经 `HelpImportService` 写单行（租户库）。

- 只导元数据（分类 / 标题 / 锚点 / 状态 / 置顶），不含正文；正文由产品帮助包提供。
- `source_key` 与包内稳定键同一套：命中包行即更新元数据并置 `metadata_locked`，未命中则建
  `tenant` 占位行，包装载按同键接管并只补正文。
- 分类不自动建、锚点须已登记；`published` 行级报错（正文为空）。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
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
from bms_core.help.anchors import HelpAnchorKind, validate_help_key
from bms_core.help.values import (
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    TARGET_TYPE_ACTION,
    TARGET_TYPE_FIELD,
    TARGET_TYPE_FORM,
    TARGET_TYPE_MODULE,
)
from bms_core.i18n.base import get_default_locale
from bms_core.models.platform.help import SysHelpArticle
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import BaseImportDefinition, ImportRowContext
from bms_core.transfer.importer import ParsedRow, RowError
from bms_platform.domains.help.services.imports import HelpImportService

__all__ = ["HelpMetaImportDefinition"]

_SOURCE_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
"""包内稳定键形态（小写字母 / 数字开头，允许点 / 下划线 / 连字符）。"""

_KIND_TARGET_TYPES: ConcurrentStableDict[HelpAnchorKind, str] = ConcurrentStableDict(
    {
        HelpAnchorKind.MENU: TARGET_TYPE_MODULE,
        HelpAnchorKind.FORM: TARGET_TYPE_FORM,
        HelpAnchorKind.FIELD: TARGET_TYPE_FIELD,
        HelpAnchorKind.BUTTON: TARGET_TYPE_ACTION,
        HelpAnchorKind.ACTION: TARGET_TYPE_ACTION,
    }
)
"""锚点节点类型 → 文章目标类型。"""

_STATUS_LABELS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        ARTICLE_STATUS_DRAFT: ARTICLE_STATUS_DRAFT,
        ARTICLE_STATUS_OFFLINE: ARTICLE_STATUS_OFFLINE,
        "草稿": ARTICLE_STATUS_DRAFT,
        "下架": ARTICLE_STATUS_OFFLINE,
    }
)
"""状态 label / 库值 → 库值（`published` 另给专属错误）。"""

_HELP_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (
        ColumnSpec(
            key="source_key",
            title="包内稳定键",
            required=True,
            max_length=128,
            pattern=_SOURCE_KEY_PATTERN.pattern,
            note="与产品帮助包的 source_key 同一套；库内唯一，已存在即更新",
            example="config-guide",
        ),
        ColumnSpec(
            key="category_path",
            title="分类路径",
            required=True,
            max_length=256,
            note="用 / 分隔的逐级分类路径；分类须已存在（不自动创建）",
            example="系统管理/参数",
        ),
        ColumnSpec(
            key="title",
            title="标题",
            required=True,
            max_length=256,
            note="租户默认语言标题",
            example="系统参数使用说明",
        ),
        ColumnSpec(
            key="title_en",
            title="英文标题",
            max_length=256,
            note="写入多语言附表（en-US）；空表示不写",
            example="System Config Guide",
        ),
        ColumnSpec(
            key="anchor",
            title="帮助锚点",
            max_length=255,
            note="已登记的五段冒号式锚点；空表示不挂页面入口",
            example="platform:system:config::",
        ),
        ColumnSpec(
            key="status",
            title="状态",
            max_length=16,
            choices=ConcurrentStableFrozenList(
                (ARTICLE_STATUS_DRAFT, ARTICLE_STATUS_OFFLINE, ARTICLE_STATUS_PUBLISHED, "草稿", "下架")
            ),
            note="draft / offline（或 草稿 / 下架）；published 因正文为空不允许",
            example="草稿",
        ),
        ColumnSpec(
            key="is_top",
            title="置顶",
            value_type="bool",
            note="true/false 或 是/否；空=否",
            example="false",
        ),
    )
)


@dataclass(frozen=True)
class _HelpPreload(BaseValueObject):
    """帮助导入预取：分类路径 / 既有文章 / 锚点 / 文件内重复。"""

    category_paths: ConcurrentStableFrozenDict[str, int]
    articles: ConcurrentStableFrozenDict[str, SysHelpArticle]
    anchors: ConcurrentStableFrozenDict[str, HelpAnchorKind]
    first_rows: ConcurrentStableFrozenDict[str, int]
    duplicates: ConcurrentStableFrozenSet[str]


class HelpMetaImportDefinition(BaseImportDefinition):
    """帮助元数据导入定义（`help-meta`）。"""

    biz = "help-meta"
    title = "帮助元数据"
    write_permission = "help:manage"
    db_scope = "tenant"

    def __init__(self, *, service_factory: Callable[[DbSession], HelpImportService]) -> None:
        """初始化。

        Args:
            service_factory: 按租户会话构造 `HelpImportService` 的工厂（服务根装配）。
        """
        self._service_factory = service_factory

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导入列集。

        Returns:
            ConcurrentStableFrozenList[ColumnSpec]: 固定列序。
        """
        return _HELP_COLUMNS

    async def preload(self, session: DbSession, rows: ConcurrentStableList[ParsedRow]) -> _HelpPreload:
        """预取分类路径 / 既有文章 / 锚点，并统计文件内重复。

        Args:
            session: 租户库会话。
            rows: 全部数据行。

        Returns:
            _HelpPreload: 预取结果。
        """
        service = self._service_factory(session)
        keys: ConcurrentStableList[str] = ConcurrentStableList()
        first_rows: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
        for row in rows:
            raw = row.values.get("source_key")
            if not isinstance(raw, str):
                continue
            key = raw.strip()
            if not key:
                continue
            keys.add(key)
            counts.set(key, counts.get(key, 0) + 1)
            if key not in first_rows:
                first_rows.set(key, row.row_no)
        return _HelpPreload(
            category_paths=await service.category_paths(),
            articles=await service.load_articles(keys),
            anchors=await service.load_anchors(),
            first_rows=ConcurrentStableFrozenDict[str, int](first_rows),
            duplicates=ConcurrentStableFrozenSet(key for key in keys if counts.get(key, 0) > 1),
        )

    async def validate_row(
        self,
        row: ParsedRow,
        preloaded: object,
        *,
        config: BaseConfigSource | None,
    ) -> ConcurrentStableFrozenList[RowError]:
        """帮助元数据行业务校验（分类 / 状态 / 锚点 / 重复）。

        Args:
            row: 已通过通用校验的行。
            preloaded: `preload` 返回的 `_HelpPreload`。
            config: 系统参数取数（本定义不依赖）。

        Returns:
            ConcurrentStableFrozenList[RowError]: 该行错误（空表示通过）。
        """
        del config
        state = cast("_HelpPreload", preloaded)
        errors: ConcurrentStableList[RowError] = ConcurrentStableList()
        source_key = str(row.values.get("source_key") or "").strip()
        if source_key in state.duplicates and state.first_rows.get(source_key) != row.row_no:
            errors.add(RowError(row=row.row_no, message="包内稳定键在文件内重复", field="source_key"))
        category_path = str(row.values.get("category_path") or "").strip()
        problem = _category_problem(category_path, state.category_paths)
        if problem is not None:
            errors.add(RowError(row=row.row_no, message=problem, field="category_path"))
        status = str(row.values.get("status") or ARTICLE_STATUS_DRAFT).strip()
        if status == ARTICLE_STATUS_PUBLISHED:
            errors.add(RowError(row=row.row_no, message="正文为空，请先装载内容包再发布", field="status"))
        elif status not in _STATUS_LABELS:
            errors.add(  # pragma: no cover - 通用校验已按 choices 拦截，仅防御
                RowError(row=row.row_no, message="状态取值非法", field="status")
            )
        anchor = str(row.values.get("anchor") or "").strip()
        if anchor:
            anchor_problem = _anchor_problem(anchor, state.anchors)
            if anchor_problem is not None:
                errors.add(RowError(row=row.row_no, message=anchor_problem, field="anchor"))
        return ConcurrentStableFrozenList(errors)

    async def write_row(self, row: ParsedRow, ctx: ImportRowContext) -> None:
        """写入单行帮助元数据（存在更新、不存在建占位行；正文不写）。

        Args:
            row: 已通过校验的行。
            ctx: 执行上下文。
        """
        service = self._service_factory(ctx.session)
        category_path = str(row.values.get("category_path") or "").strip()
        category_id = await _require_category(service, category_path)
        anchor = str(row.values.get("anchor") or "").strip()
        targets: ConcurrentStableFrozenList[tuple[str, str]] = ConcurrentStableFrozenList()
        if anchor:
            anchors = await service.load_anchors()
            kind = anchors.get(anchor)
            if kind is None:  # pragma: no cover - 预检已拦截；并发移除锚点才会到此
                raise MenuHelpKeyInvalidError(f"帮助锚点不存在：{anchor}")
            targets = ConcurrentStableFrozenList(((_KIND_TARGET_TYPES[kind], anchor),))
        titles = ConcurrentStableDict[str, str]()
        titles.set(get_default_locale(), str(row.values.get("title") or "").strip())
        title_en = str(row.values.get("title_en") or "").strip()
        if title_en:
            titles.set("en-US", title_en)
        status = _STATUS_LABELS.get(str(row.values.get("status") or ARTICLE_STATUS_DRAFT).strip(), ARTICLE_STATUS_DRAFT)
        await service.upsert_meta(
            source_key=str(row.values.get("source_key") or "").strip(),
            category_id=category_id,
            title=str(row.values.get("title") or "").strip(),
            titles=titles,
            status=status,
            is_top=bool(row.values.get("is_top") or False),
            targets=targets,
            author_id=ctx.actor,
        )


def _category_problem(path: str, paths: ConcurrentStableFrozenDict[str, int]) -> str | None:
    """校验分类路径逐级存在（不自动建）。

    Args:
        path: 分类路径（`/` 分隔）。
        paths: 已存在路径 → 主键。

    Returns:
        str | None: 问题描述；可解析返回 None。
    """
    if not path:  # pragma: no cover - 必填已由通用校验拦截，仅防御
        return "分类路径必填"
    current: ConcurrentStableList[str] = ConcurrentStableList()
    for part in path.split("/"):
        name = part.strip()
        if not name:
            return f"分类路径存在空段：{path}"
        current.add(name)
        prefix = "/".join(current)
        if prefix not in paths:
            return f"分类不存在：{prefix}"
    return None


def _anchor_problem(anchor: str, anchors: ConcurrentStableFrozenDict[str, HelpAnchorKind]) -> str | None:
    """校验锚点已登记且形态合法。

    Args:
        anchor: 锚点值。
        anchors: 锚点值 → 节点类型。

    Returns:
        str | None: 问题描述；合法返回 None。
    """
    kind = anchors.get(anchor)
    if kind is None:
        return f"帮助锚点不存在：{anchor}"
    try:
        validate_help_key(anchor, kind=kind)
    except MenuHelpKeyInvalidError as exc:  # pragma: no cover - 锚点索引只收已登记且合法的锚点，仅防御
        return str(exc)
    return None


async def _require_category(service: HelpImportService, path: str) -> int:
    """取分类主键（预检后并发变更即报错）。

    Args:
        service: 帮助导入服务。
        path: 分类路径。

    Returns:
        int: 分类主键。

    Raises:
        ParamError: 分类不存在（并发窗口，防御）。
    """
    paths = await service.category_paths()
    category_id = paths.get(path)
    if category_id is None:  # pragma: no cover - 预检已拦截；并发删除分类才会到此
        raise ParamError(f"分类不存在：{path}")
    return category_id
