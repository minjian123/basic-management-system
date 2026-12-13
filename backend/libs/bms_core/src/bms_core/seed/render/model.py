"""渲染结果模型（16-4）：一个种子在一种方言下的脚本。

只承载文本与清单需要的元数据，不持有 SQLAlchemy 元数据对象；文件落盘由 `ops.render_seed_sql` 负责。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.objects import BaseValueObject

__all__ = ["RenderedSeed"]


@dataclass(frozen=True)
class RenderedSeed(BaseValueObject):
    """一个种子的单方言脚本（语句序即执行序）。"""

    name: str
    """种子名。"""

    dialect: str
    """方言名。"""

    declared_version: int
    """声明版本戳（写入台账）。"""

    content_hash: str
    """内容指纹（与执行器同一 `seed_fingerprint`）。"""

    statements: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """逐条语句（不含注释头；供用例逐条执行与排障）。"""

    text: str = ""
    """交付文本（中文注释头 + 语句，末尾换行）。"""
