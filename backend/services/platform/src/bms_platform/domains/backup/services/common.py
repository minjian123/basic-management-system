"""备份域公共服务辅助：幂等键校验（05_01 手动触发 / 05_03 恢复演练登记共用）。"""

from __future__ import annotations

import re

from bms_core.core.exceptions import ParamError

__all__ = ["IDEMPOTENCY_KEY_MAX_LENGTH", "validate_idempotency_key"]

IDEMPOTENCY_KEY_MAX_LENGTH = 64
"""请求头幂等键最大长度（去空白后 1~64 字符）。"""

_IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]+$")


def validate_idempotency_key(raw: str | None) -> str | None:
    """校验请求头幂等键（去首尾空白后 1~64、字符集受限；空串视为未携带）。

    Args:
        raw: 原始请求头值。

    Returns:
        str | None: 归一化幂等键；未携带返回 None。

    Raises:
        ParamError: 形态非法（`10001`）。
    """
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        return None
    if len(key) > IDEMPOTENCY_KEY_MAX_LENGTH or not _IDEMPOTENCY_KEY_PATTERN.fullmatch(key):
        raise ParamError("幂等键须为 1~64 位字母数字或 . _ : -")
    return key
