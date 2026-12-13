"""拒绝时的差异报告（16-3）：按「表 / 自然键 / 列 / 库中值 / 声明值」逐项列全。

**只报告、不修复**：指纹冲突不自动覆盖，因为自动修复会把客户的改动抹掉。报告进 CLI 输出与执行
记录，敏感列以 `***` 掩码。

两类结构差异另行列出：

- `missing_rows`：声明有、库中无（`insert_only` 之外的首次执行不算差异，这里只在拒绝场景用于说明
  「即使版本升了也还有这些行没落」）；
- `unexpected_rows`：库中有、声明无（仅 `retirable` 口径下列出待清退行）。

口径与字段定义见 16-3 详设 §5；结构化契约供 16-4 的脚本形态复用，渲染文本只做人读。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject

__all__ = [
    "SENSITIVE_HINTS",
    "SeedDiff",
    "SeedDiffReport",
    "diff_row",
    "mask_value",
]

SENSITIVE_HINTS = ("password", "secret", "token", "private_key", "api_key", "credential")
"""列名命中即掩码（口令 / 密钥类列不入日志；按列名判定，不依赖数据文件占位）。"""


def mask_value(column: str, value: object) -> object:
    """按列名掩码敏感值。

    Args:
        column: 列名。
        value: 库中值或声明值。

    Returns:
        object: 原值或掩码后的 `***`。
    """
    lowered = column.lower()
    return "***" if any(hint in lowered for hint in SENSITIVE_HINTS) else value


@dataclass(frozen=True)
class SeedDiff(BaseValueObject):
    """一列差异（同一行同一列）。"""

    table: str
    """目标表。"""

    key: ConcurrentStableFrozenDict[str, object]
    """自然键（列 = 值；渲染与排序一律按列名升序）。"""

    column: str
    """差异列。"""

    db_value: object = None
    """库中值（敏感列已掩码）。"""

    declared_value: object = None
    """声明值（敏感列已掩码）。"""


@dataclass(frozen=True)
class SeedDiffReport(BaseValueObject):
    """一个种子的差异报告（拒绝时一次列全）。"""

    name: str
    """种子名。"""

    diffs: ConcurrentStableFrozenList[SeedDiff] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """逐列差异。"""

    missing_rows: ConcurrentStableFrozenList[ConcurrentStableFrozenDict[str, object]] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """声明有、库中无的行（自然键）。"""

    unexpected_rows: ConcurrentStableFrozenList[ConcurrentStableFrozenDict[str, object]] = dataclass_field(
        default_factory=lambda: ConcurrentStableFrozenList()
    )
    """库中有、声明无的行（仅 `retirable` 口径的待清退行）。"""

    def render(self) -> ConcurrentStableFrozenList[str]:
        """渲染成人读明细（一行一条，冲突摘要用）。

        Returns:
            ConcurrentStableFrozenList[str]: 明细行（空表示无差异）。
        """
        lines: ConcurrentStableList[str] = ConcurrentStableList()
        for item in self.diffs:
            lines.add(
                f"种子 {self.name}：{item.table}（{_key_text(item.key)}）{item.column} "
                f"库中 {item.db_value!r} / 声明 {item.declared_value!r}"
            )
        for key in self.missing_rows:
            lines.add(f"种子 {self.name}：{_key_text(key)} 库中缺行（声明有、库中无）")
        for key in self.unexpected_rows:
            lines.add(f"种子 {self.name}：{_key_text(key)} 清单外行待清退（声明无、库中有）")
        return ConcurrentStableFrozenList(lines)


def diff_row(
    *,
    table: str,
    key: ConcurrentStableFrozenDict[str, object],
    declared: ConcurrentStableFrozenDict[str, object],
    db_row: ConcurrentStableFrozenDict[str, object],
    preserve: ConcurrentStableFrozenList[str],
) -> ConcurrentStableFrozenList[SeedDiff]:
    """比对一行声明值与库中值（跳过保留列），返回逐列差异。

    Args:
        table: 目标表。
        key: 自然键（原样带入差异，便于定位）。
        declared: 声明值（已解析 `$ref` / `$secret`）。
        db_row: 库中行（列 → 值）。
        preserve: 不参与比对的保留列。

    Returns:
        ConcurrentStableFrozenList[SeedDiff]: 差异列表（空表示一致）。
    """
    diffs: ConcurrentStableList[SeedDiff] = ConcurrentStableList()
    for column, want in declared.items():
        if column in preserve:
            continue
        actual = db_row.get(column)
        if actual != want:
            diffs.add(
                SeedDiff(
                    table=table,
                    key=key,
                    column=column,
                    db_value=mask_value(column, actual),
                    declared_value=mask_value(column, want),
                )
            )
    return ConcurrentStableFrozenList(diffs)


def _key_text(key: ConcurrentStableFrozenDict[str, object]) -> str:
    """把自然键渲染成「列=值、…」（按列名升序，稳定）。"""
    return "、".join(f"{column}={key[column]!r}" for column in sorted(key))
