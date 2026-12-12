"""数据包清单（16-1）：把声明记录投影成可独立读取的 `manifest.json`。

**用途**：交付物清单与三方对账（声明 / 数据文件 / 生成物）。清单是**投影**，不是第二份声明；
字段全部来自 `SeedRecord`，不在此处新增口径。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.objects import BaseValueObject
from bms_core.services.module_registry import SeedRecord

__all__ = ["ManifestEntry", "build_manifest", "dumps_manifest"]


@dataclass(frozen=True)
class ManifestEntry(BaseValueObject):
    """清单一项（一个种子）。"""

    name: str
    kind: str
    db_kind: str
    owner_level: str
    declared_version: int
    policy: str
    environments: ConcurrentStableFrozenList[str]
    data_file: str
    renderable: bool
    code_reason: str


def build_manifest(records: ConcurrentStableFrozenList[SeedRecord]) -> ConcurrentStableFrozenList[ManifestEntry]:
    """按（库类别, 归属层级, 种子名）稳定排序生成清单。

    Args:
        records: 合并后的种子记录（已通过声明校验）。

    Returns:
        ConcurrentStableFrozenList[ManifestEntry]: 清单项（顺序确定，便于 diff）。
    """
    entries: ConcurrentStableList[ManifestEntry] = ConcurrentStableList()
    for record in sorted(records, key=lambda item: (item.db_kind, item.owner_level, item.name)):
        entries.add(
            ManifestEntry(
                name=record.name,
                kind=record.kind,
                db_kind=record.db_kind,
                owner_level=record.owner_level,
                declared_version=record.declared_version,
                policy=record.policy,
                environments=record.environments,
                data_file=record.data_file,
                renderable=record.kind == "data",
                code_reason=record.code_reason,
            )
        )
    return ConcurrentStableFrozenList(entries)


def dumps_manifest(entries: ConcurrentStableFrozenList[ManifestEntry]) -> str:
    """序列化清单（UTF-8、键排序、两空格缩进、末尾换行）。

    Args:
        entries: 清单项。

    Returns:
        str: JSON 文本。
    """
    payload = [
        {
            "name": entry.name,
            "kind": entry.kind,
            "db_kind": entry.db_kind,
            "owner_level": entry.owner_level,
            "declared_version": entry.declared_version,
            "policy": entry.policy,
            "environments": list(entry.environments),
            "data_file": entry.data_file,
            "renderable": entry.renderable,
            "code_reason": entry.code_reason,
        }
        for entry in entries
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
