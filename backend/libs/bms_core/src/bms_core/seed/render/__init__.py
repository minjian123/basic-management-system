"""SQL 渲染层（16-4）：同一份声明与数据文件派生目标方言的可执行脚本。

分三段：解析与引用闭合（`renderer`）→ 方言字面量（`dialects`）→ 幂等守卫（语句模板）。
本层纯函数、无 IO；文件与清单落盘在 `ops.render_seed_sql`。
"""

from __future__ import annotations

from bms_core.seed.render.dialects import (
    IMPLEMENTED_DIALECTS,
    PLANNED_DIALECTS,
    BaseDialect,
    DialectNotImplementedError,
    UnknownDialectError,
    get_dialect,
    supported_dialects,
)
from bms_core.seed.render.manifest import RenderManifestEntry, dumps_render_manifest, text_sha256
from bms_core.seed.render.model import RenderedSeed
from bms_core.seed.render.renderer import RenderError, render_seed, script_row_id

__all__ = [
    "IMPLEMENTED_DIALECTS",
    "PLANNED_DIALECTS",
    "BaseDialect",
    "DialectNotImplementedError",
    "RenderError",
    "RenderManifestEntry",
    "RenderedSeed",
    "UnknownDialectError",
    "dumps_render_manifest",
    "get_dialect",
    "render_seed",
    "script_row_id",
    "supported_dialects",
    "text_sha256",
]
