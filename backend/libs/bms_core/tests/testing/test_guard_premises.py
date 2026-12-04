"""护栏反例（Kiwi 3509）：测试前提护栏在本仓规则段下确实拦得住反模式。

为什么在仓内再写一遍：engkit 的 `--self-test` 走的是**内置向量与内置规则**，不覆盖本仓
`engkit.toml` 的规则段——规则段被改宽（如把 `total` 从整表口径里去掉）、或判据被收窄过头
（连真违规也放过）时，自测照样全绿，而预检已形同虚设。本文件用**预检实际加载的那份配置**
跑反例，证明「能拦住」这件事在仓侧成立。

反例之外还留一条**误判回归**：`row.state = ...`（ORM 行属性）与 `self.state = ...`（测试类
自有字段）不属于装配状态，第 83 批曾因判据只看末段而被迫改写成绕道代码。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from engkit.base import test_premises as guard
from engkit.config import Config, load

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3509)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓根（`backend/libs/bms_core/tests/testing/x.py` 向上五级）。"""

_WHOLE_TABLE_SOURCE = (
    "async def test_list(client):\n    body = (await client.get('/x')).json()\n    assert body['data']['total'] == 0\n"
)
"""整表口径断言（无 `# premise: own-data` 前提）。"""

_ASSEMBLED_STATE_SOURCE = "async def test_metrics(self):\n    self.app.state.metrics = object()\n"
"""写装配态应用状态（真违规）。"""

_ORM_ROW_STATE_SOURCE = (
    'async def test_flip(self, row):\n    row.state = "active"\n    self.state = 1\n    self.state.counter = 1\n'
)
"""ORM 行状态字段与测试类自有状态（收窄后不该报）。"""


class _GuardCase(UnitCase):
    """反例共用：加载本仓规则段并扫描一段源码。"""

    def rules(self) -> guard.TestPremisesRules:
        """取本仓 `[rules.test_premises]`。

        Returns:
            TestPremisesRules: 规则段（预检用的同一份）。

        Raises:
            AssertionError: 规则段缺失（说明 `engkit.toml` 结构变了）。
        """
        config: Config = load(_REPO_ROOT / "engkit.toml")
        rule = config.test_premises_rules
        assert rule is not None, "engkit.toml 缺 [rules.test_premises]，护栏无法生效"
        return rule

    def scan(self, source: str) -> ConcurrentStableList[guard.Hit]:
        """按仓规则扫描一段源码。

        Args:
            source: 源码文本（相对仓根路径不影响判定，仅用于报告）。

        Returns:
            ConcurrentStableList[guard.Hit]: 命中清单。
        """
        hits = guard.scan_hits("backend/libs/bms_core/tests/testing/test_demo.py", source, self.rules())
        return ConcurrentStableList(hits)


class TestPremisesGuard(_GuardCase):
    """四类反模式能被拦、两类合法写法不被误判。"""

    async def test_whole_table_assertion_is_blocked(self) -> None:
        """整表口径断言被拦：错误码 P1，定位到断言行（第 3 行）。"""
        hits = self.scan(_WHOLE_TABLE_SOURCE)

        assert [hit.code for hit in hits] == ["P1"]
        assert hits[0].lineno == 3
        assert "total" in hits[0].message

    async def test_assembled_state_write_is_blocked(self) -> None:
        """装配态状态写被拦；ORM 行属性与测试类自有字段不误判。"""
        hits = self.scan(_ASSEMBLED_STATE_SOURCE)

        assert [hit.code for hit in hits] == ["P5"]
        assert hits[0].lineno == 2

        assert self.scan(_ORM_ROW_STATE_SOURCE) == []
