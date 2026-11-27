"""跨进程测试锁（Kiwi 2508）：锁已退场，只验空区间的契约。

重写口径：并发由档位承担（并行档 PostgreSQL / 串行档单 worker），`file_lock` 只保留签名。
本文件钉住「不建文件、不等待、不抛超时」三条，防止锁逻辑被悄悄加回来。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bms_core.testing.locks import DEFAULT_TIMEOUT, file_lock

pytestmark = pytest.mark.kiwi_id(2508)


def test_default_timeout_constant_is_kept() -> None:
    """常量保留给调用点；值本身不参与任何等待。"""
    assert DEFAULT_TIMEOUT == 10.0


def test_file_lock_enters_without_creating_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """空区间：进入退出都成功，且不在测试目录留下 `.lock`。"""
    monkeypatch.chdir(tmp_path)

    with file_lock("probe-lock"):
        pass
    with file_lock("probe-lock", timeout=0.01):
        pass

    assert list(tmp_path.rglob("*.lock")) == []


def test_file_lock_is_reentrant_across_nesting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同一锁名嵌套进入不再有互斥语义（空实现天然可重入）——直接验证不会自锁。"""
    monkeypatch.chdir(tmp_path)

    with file_lock("nested"), file_lock("nested"):
        entered = True

    assert entered is True
