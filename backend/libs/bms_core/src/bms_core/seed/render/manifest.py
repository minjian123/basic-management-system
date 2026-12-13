"""渲染清单（16-4）：把每个种子在每种方言下的生成物投影成可独立读取的 `render-manifest.json`。

**为什么单独一份**：16-1 的 `deploy/initdata/manifest.json` 是「声明 / 数据文件」清单；本清单是
「生成物」清单，带 `sql_file` / `sql_sha256` / 内容指纹。两份清单各自 `--check`，职责不混。

**不写生成时间**：同内容同字节，`--check` 才能只按内容判定漂移，代码评审也能看到真实差异。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject

__all__ = ["RenderManifestEntry", "dumps_render_manifest", "text_sha256"]


@dataclass(frozen=True)
class RenderManifestEntry(BaseValueObject):
    """清单一项：一个种子在一种方言下的生成物（`kind=code` 的 `dialect` / `sql_file` 为空）。"""

    name: str
    """种子名。"""

    dialect: str
    """方言名（代码例外为空串）。"""

    db_kind: str
    """库类别（`platform` / `tenant`）。"""

    owner_level: str
    """归属层级（`platform` / `service` / `product`）。"""

    declared_version: int
    """声明版本戳。"""

    policy: str
    """幂等口径（代码例外为空串）。"""

    content_hash: str
    """内容指纹（与执行器同一 `seed_fingerprint`）。"""

    sql_file: str
    """生成物路径（相对 `deploy/initdata/`；代码例外为空串）。"""

    sql_sha256: str
    """脚本文本字节 SHA-256（代码例外为空串）。"""

    renderable: bool
    """是否可渲染（仅 `kind=data` 为 True）。"""

    code_reason: str
    """代码例外理由（`kind=code` 必填）。"""


def text_sha256(text: str) -> str:
    """计算文本 UTF-8 字节的 SHA-256（小写十六进制）。

    Args:
        text: 文本。

    Returns:
        str: 64 位十六进制摘要。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dumps_render_manifest(entries: ConcurrentStableFrozenList[RenderManifestEntry]) -> str:
    """序列化渲染清单（UTF-8、键排序、两空格缩进、末尾换行）。

    Args:
        entries: 清单项（调用方按 `(方言, 库类别, 归属, 种子名)` 稳定排序）。

    Returns:
        str: JSON 文本。
    """
    payload: ConcurrentStableList[object] = ConcurrentStableList()
    for entry in entries:
        payload.add(
            {
                "name": entry.name,
                "dialect": entry.dialect,
                "db_kind": entry.db_kind,
                "owner_level": entry.owner_level,
                "declared_version": entry.declared_version,
                "policy": entry.policy,
                "content_hash": entry.content_hash,
                "sql_file": entry.sql_file,
                "sql_sha256": entry.sql_sha256,
                "renderable": entry.renderable,
                "code_reason": entry.code_reason,
            }
        )
    return json.dumps(list(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
