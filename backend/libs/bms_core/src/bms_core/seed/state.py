"""四态判定（16-3）：按「库中台账 + 声明指纹 + 声明版本」决定这一项怎么处理。

判定表（详设 §4）：

| 库中台账 | 声明指纹 | 声明版本 | 判定 |
| --- | --- | --- | --- |
| 无 | 任意 | 任意 | `EXECUTE`（首次应用） |
| 有 | 一致 | 相同 | `SKIP`（不写库、不写台账） |
| 有 | 一致 | 更高 | `VERSION_ONLY`（幂等执行，数据不变，台账版本刷新） |
| 有 | 不一致 | 更高 | `EXECUTE`（写入并更新台账） |
| 有 | 不一致 | 相同或更低 | `CONFLICT`（拒绝并给差异） |

版本**更低**单独归一种冲突原因（回退），提示「恢复版本或提升到大于已应用版本」，不和内容漂移混在一起。

判定在**预检阶段**先做一次（快速失败、不浪费 XA），在**分支内**再读一次台账复核；两次不一致
（并发改库）以分支内为准，冲突即回滚。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from bms_core.core.objects import BaseValueObject

__all__ = ["Decision", "LedgerState", "Verdict", "decide"]


class Decision(StrEnum):
    """四态判定结果（另含版本回退的拒绝原因由 `Verdict.reason` 表达）。"""

    EXECUTE = "execute"
    """执行（首次应用 / 内容已变且版本已升）。"""

    SKIP = "skip"
    """跳过（指纹与版本都一致）。"""

    VERSION_ONLY = "version_only"
    """指纹一致但版本已升：幂等执行，数据不变，台账版本刷新。"""

    CONFLICT = "conflict"
    """拒绝（内容已变但版本未升 / 版本回退）。"""


@dataclass(frozen=True)
class LedgerState(BaseValueObject):
    """库中台账的应用态（只取判定需要的两列）。"""

    declared_version: int
    """已应用的声明版本。"""

    content_hash: str
    """已应用内容的指纹。"""


@dataclass(frozen=True)
class Verdict(BaseValueObject):
    """判定结论。"""

    decision: Decision
    """四态之一。"""

    reason: str = ""
    """判定理由（中文，进报告与冲突明细）。"""


def decide(*, applied: LedgerState | None, content_hash: str, declared_version: int) -> Verdict:
    """按库中台账判定这一次该怎么处理。

    Args:
        applied: 库中台账（`None` 表示未应用；软删除行调用方须视为未应用传入 `None`）。
        content_hash: 声明的内容指纹。
        declared_version: 声明的版本戳。

    Returns:
        Verdict: 判定结论与理由。
    """
    if applied is None:
        return Verdict(decision=Decision.EXECUTE, reason="首次应用（库中无台账）")
    if declared_version < applied.declared_version:
        return Verdict(
            decision=Decision.CONFLICT,
            reason=(
                f"版本回退（声明 {declared_version} < 已应用 {applied.declared_version}）："
                "请恢复版本或提升到大于已应用版本"
            ),
        )
    if content_hash == applied.content_hash:
        if declared_version == applied.declared_version:
            return Verdict(decision=Decision.SKIP, reason=f"指纹与版本一致（v{declared_version}）")
        return Verdict(
            decision=Decision.VERSION_ONLY,
            reason=f"指纹一致、版本已升（{applied.declared_version} → {declared_version}）",
        )
    if declared_version > applied.declared_version:
        return Verdict(
            decision=Decision.EXECUTE,
            reason=f"内容已变且版本已升（{applied.declared_version} → {declared_version}）",
        )
    return Verdict(
        decision=Decision.CONFLICT,
        reason=f"内容已变但版本未升（仍为 v{declared_version}）：须提升版本后重试",
    )
