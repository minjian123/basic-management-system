"""护栏反例（Kiwi 3509）：测试结构护栏在本仓规则段下确实拦得住「裸函数用例」。

口径同 `test_guard_premises`：用**预检实际加载的那份 `engkit.toml`** 跑反例。裸函数用例跑得通、
覆盖率也够，只有结构判据能拦——所以这条反例是「结构可审计」的最小证据。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from engkit.base import test_structure as guard
from engkit.config import Config, load

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3509)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓根（`backend/libs/bms_core/tests/testing/x.py` 向上五级）。"""

_BARE_FUNCTION_SOURCE = "def test_bare() -> None:\n    assert True\n"
"""模块级 `test_*` 函数（S1 反例）。"""

_BASE_CLASS_SOURCE = "class TestOk(UnitCase):\n    async def test_a(self) -> None:\n        assert True\n"
"""接入能力层的写法（不该报）。"""


class _GuardCase(UnitCase):
    """反例共用：加载本仓规则段并扫描一段源码。"""

    def rules(self) -> guard.TestStructureRules:
        """取本仓 `[rules.test_structure]`。

        Returns:
            TestStructureRules: 规则段（预检用的同一份）。

        Raises:
            AssertionError: 规则段缺失（说明 `engkit.toml` 结构变了）。
        """
        config: Config = load(_REPO_ROOT / "engkit.toml")
        rule = config.test_structure_rules
        assert rule is not None, "engkit.toml 缺 [rules.test_structure]，护栏无法生效"
        return rule

    def scan(self, source: str) -> ConcurrentStableList[guard.Hit]:
        """按仓规则扫描一段源码。

        Args:
            source: 源码文本（相对仓根路径只用于报告）。

        Returns:
            ConcurrentStableList[guard.Hit]: 命中清单。
        """
        rule = self.rules()
        known = frozenset(rule.case_bases)
        hits = guard.scan_file("backend/libs/bms_core/tests/testing/test_demo.py", source, rule, known)
        return ConcurrentStableList(hits)


class TestStructureGuard(_GuardCase):
    """裸函数用例被拦、接入基类的写法放行。"""

    async def test_bare_function_case_is_blocked(self) -> None:
        """裸函数用例被拦：错误码 S1，定位到函数定义行。"""
        hits = self.scan(_BARE_FUNCTION_SOURCE)

        assert [hit.code for hit in hits] == ["S1"]
        assert hits[0].lineno == 1

        assert self.scan(_BASE_CLASS_SOURCE) == []
