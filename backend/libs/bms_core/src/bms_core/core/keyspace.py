"""Redis 运行时键前缀（单一来源；默认 ``bms``，可按进程环境 / 调用方上下文覆盖）。

- 服务进程由环境变量 ``BMS_REDIS__KEY_PREFIX``（与 ``[redis].key_prefix`` 同源）指定运行级前缀，
  所有 Redis 键构造器统一经 ``runtime_key_prefix()`` 取前缀，宿主可按前缀精准清理；
- 单测默认环境未设置时仍为 ``bms``，既有键形断言零变化；
- 测试进程直连共享 Redis 写入键时可用 ``key_prefix_scope()`` 临时切换前缀，不污染进程其余用例。
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar, Token

__all__ = [
    "DEFAULT_KEY_PREFIX",
    "configure_runtime_key_prefix",
    "key_prefix_scope",
    "reset_runtime_key_prefix",
    "runtime_key_prefix",
]

DEFAULT_KEY_PREFIX = "bms"
"""缺省键前缀（与既有 key 空间规划一致）。"""

_ENV_KEY = "BMS_REDIS__KEY_PREFIX"
"""进程环境键名：宿主为每个服务子进程注入运行级前缀。"""

_CONFIGURED: ContextVar[str] = ContextVar("bms_configured_key_prefix", default=DEFAULT_KEY_PREFIX)
"""应用启动时从 `[redis].key_prefix` 固化的前缀（缺省 `bms` 时继续回退环境变量）。"""

_OVERRIDE: ContextVar[str | None] = ContextVar("bms_key_prefix_override", default=None)
"""调用方临时覆盖前缀（仅当前上下文 / 任务可见；None 表示未覆盖）。"""


def configure_runtime_key_prefix(prefix: str) -> Token[str]:
    """把运行级前缀固化到当前上下文（应用启动期按 `[redis].key_prefix` 调用）。

    Args:
        prefix: 配置的键前缀（空串回落缺省 ``bms``）。

    Returns:
        Token[str]: 恢复凭据（`reset` 供测试场景使用）。
    """
    return _CONFIGURED.set(prefix.strip() or DEFAULT_KEY_PREFIX)


def reset_runtime_key_prefix(token: Token[str]) -> None:
    """恢复应用启动前的前缀固化值。

    Args:
        token: `configure_runtime_key_prefix` 返回的恢复凭据。
    """
    _CONFIGURED.reset(token)


def runtime_key_prefix() -> str:
    """取当前运行级 Redis 键前缀。

    Returns:
        str: 前缀（上下文临时覆盖优先 → 应用启动固化值 → 进程环境 ``BMS_REDIS__KEY_PREFIX`` → 缺省 ``bms``）。
    """
    override = _OVERRIDE.get()
    if override is not None:
        return override
    configured = _CONFIGURED.get()
    if configured != DEFAULT_KEY_PREFIX:
        return configured
    raw = os.environ.get(_ENV_KEY, "").strip()
    return raw or DEFAULT_KEY_PREFIX


@contextmanager
def key_prefix_scope(prefix: str) -> Generator[None]:
    """在上下文内固定 Redis 键前缀（退出恢复原值）。

    Args:
        prefix: 本次作用域使用的键前缀（空串回落缺省 ``bms``）。

    Yields:
        None: 作用域生效期。
    """
    token = _OVERRIDE.set(prefix.strip() or DEFAULT_KEY_PREFIX)
    try:
        yield
    finally:
        _OVERRIDE.reset(token)
