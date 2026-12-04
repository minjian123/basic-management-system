"""护栏反例（Kiwi 3509）：测试库隔离护栏在本仓规则段下确实拦得住自建库与清他人数据。

口径同 `test_guard_premises`：用**预检实际加载的那份 `engkit.toml`** 跑反例，而不是 engkit 的
内置向量——规则段被改宽时自测不会红，只有仓侧反例会红。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from engkit.base import test_db_isolation as guard
from engkit.config import Config, load

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3509)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓根（`backend/libs/bms_core/tests/testing/x.py` 向上五级）。"""

_SELF_BUILT_DB_SOURCE = 'def test_engine():\n    return create_async_engine("sqlite+aiosqlite:///tmp/t.db")\n'
"""自建库：连接串字面量 + 直接构造引擎（同一行两处命中）。"""

_UNFILTERED_DELETE_SOURCE = (
    "from sqlalchemy import delete\n"
    "\n"
    "from bms_core.models.platform.user import SysUser\n"
    "\n"
    "\n"
    "async def test_wipe(session):\n"
    "    await session.execute(delete(SysUser))\n"
)
"""清他人数据：`delete()` 不带 `where`（单库叠加下会删掉别人的行）。"""


class _GuardCase(UnitCase):
    """反例共用：加载本仓规则段并扫描一段源码。"""

    def rules(self) -> guard.TestDbIsolationRules:
        """取本仓 `[rules.test_db_isolation]`。

        Returns:
            TestDbIsolationRules: 规则段（预检用的同一份）。

        Raises:
            AssertionError: 规则段缺失（说明 `engkit.toml` 结构变了）。
        """
        config: Config = load(_REPO_ROOT / "engkit.toml")
        rule = config.test_db_isolation_rules
        assert rule is not None, "engkit.toml 缺 [rules.test_db_isolation]，护栏无法生效"
        return rule

    def scan(self, source: str) -> ConcurrentStableList[guard.Hit]:
        """按仓规则扫描一段源码。

        Args:
            source: 源码文本（相对仓根路径只用于报告）。

        Returns:
            ConcurrentStableList[guard.Hit]: 命中清单。
        """
        hits = guard.scan_hits("backend/libs/bms_core/tests/testing/test_demo.py", source, self.rules())
        return ConcurrentStableList(hits)


class TestDbIsolationGuard(_GuardCase):
    """自建库与清他人数据两类反模式能被拦。"""

    async def test_self_built_database_is_blocked(self) -> None:
        """自建库被拦：字面量与引擎构造都落在第 2 行。"""
        hits = self.scan(_SELF_BUILT_DB_SOURCE)

        assert {hit.code for hit in hits} == {"G1"}
        assert {hit.lineno for hit in hits} == {2}

    async def test_unfiltered_delete_is_blocked(self) -> None:
        """无 `where` 的 `delete()` 被拦：错误码 G3，定位到第 7 行。"""
        hits = self.scan(_UNFILTERED_DELETE_SOURCE)

        assert [hit.code for hit in hits] == ["G3"]
        assert hits[0].lineno == 7
        assert "where" in hits[0].message
