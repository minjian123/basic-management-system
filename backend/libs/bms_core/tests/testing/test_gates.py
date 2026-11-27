"""测试库访问门（Kiwi 2400）：门已退场，只验常量与空区间的契约。

重写口径：门是 SQLite 单写者时代的补丁，现由「并行档 PostgreSQL / 串行档单 worker」承担并发。
本文件只钉住**空实现的形状**：进入不抛错、不阻塞、不建锁文件，避免有人把锁逻辑加回来。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bms_core.testing import gates

pytestmark = pytest.mark.kiwi_id(2400)


def test_gate_constants_are_stable() -> None:
    """库身份常量是诊断与归一化的外部契约，值不得随意改。"""
    assert gates.PLATFORM_GATE == "platform"
    assert gates.TENANT_GATE == "tenant"


async def test_gate_scope_enters_without_lock() -> None:
    """`gate_scope` 空区间：读写意图都直接放行，且不产生任何返回值。"""
    async with gates.gate_scope(gates.PLATFORM_GATE, read_only=True) as entered:
        assert entered is None
    async with gates.gate_scope(gates.TENANT_GATE, read_only=False, wait=0.1) as entered:
        assert entered is None


async def test_write_window_enters_without_lock() -> None:
    """`write_window` 空上下文：调用方无需改形状即可继续用。"""
    async with gates.write_window(gates.TENANT_GATE) as entered:
        assert entered is None


def test_close_and_reset_are_noops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """会话收尾与用例隔离钩子仍是空实现，且不落锁文件。"""
    monkeypatch.chdir(tmp_path)

    gates.close_gates()
    gates.reset_gates()

    assert list(tmp_path.rglob("*.lock")) == []
