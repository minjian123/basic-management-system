"""种子分支处理器（Kiwi 3083）：代码种子入口登记、重复登记幂等与统计探针登记。

种子分支是「运维初始化」用途，与业务编排（用户 / 角色保存）职责不同，但共用同一张分支注册表；
统计探针按种子声明的目标表生成，未知表名只警示不阻断。数据种子（`seed-menu` / `seed-config` /
`seed-tasks` / `seed-dashboard`）由声明动态注册，不在本清单内。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.services.module_registry import SeedRecord
from bms_core.transaction.base import BranchHandlerRegistry
from bms_platform.services.seed_branch_handlers import SEED_OPS, register_seed_handlers, register_seed_stats
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3083)


class _ParticipantProbe:
    """事务参与方替身：只记录登记的探针（不参与真实两阶段事务）。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化。"""
        self.probes: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    def register_stats_probe(self, op: str, probe: object) -> None:
        """记录一条探针登记。

        Args:
            op: 分支操作名。
            probe: 探针实例。
        """
        self.probes.set(op, probe)


def _record(name: str, *, tables: ConcurrentStableFrozenDict[str, str]) -> SeedRecord:
    """构造一条种子登记记录。

    Args:
        name: 种子名（同时作分支操作名）。
        tables: 目标表 → 自然键。

    Returns:
        SeedRecord: 种子记录。
    """
    return SeedRecord(
        name=name,
        module="bms_platform.seeds.demo",
        entry="run",
        service="platform",
        op=name,
        tables=tables,
    )


class TestRegisterSeedHandlers(PlatformUnitCase):
    """代码种子分支（名单含语言包）的登记。"""

    def test_all_seed_ops_registered(self) -> None:
        """清单内每个操作名都可解析到处理器，且返回同一个注册表。"""
        registry = BranchHandlerRegistry()

        returned = register_seed_handlers(registry)

        assert returned is registry
        assert len(SEED_OPS) == 8
        registered = set(registry.ops())
        assert set(SEED_OPS) <= registered
        # 国际语言包种子随注册表一并登记，但未进 `SEED_OPS` 对外清单（源码口径，见偏差记录）
        assert "seed-i18n" in registered
        assert len(registered) == 9
        for op in registered:
            assert registry.resolve(op) is not None

    def test_register_twice_is_idempotent(self) -> None:
        """重复登记不新增条目（已存在即跳过）。"""
        registry = BranchHandlerRegistry()
        register_seed_handlers(registry)
        first = list(registry.ops())

        register_seed_handlers(registry)

        assert list(registry.ops()) == first

    def test_keeps_preexisting_handler(self) -> None:
        """业务分支先登记时不被种子登记覆盖（同表共存）。"""
        registry = BranchHandlerRegistry()
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def business_handler(session: object, args: object) -> None:
            calls.add("business")

        registry.register(SEED_OPS[0], business_handler)
        register_seed_handlers(registry)

        assert registry.resolve(SEED_OPS[0]) is business_handler
        assert len(registry.ops()) == 9


class TestRegisterSeedStats(PlatformUnitCase):
    """统计探针登记（含未知表名的软失败）。"""

    def test_participant_without_method_is_skipped(self) -> None:
        """参与方没有 `register_stats_probe` 时静默跳过（不抛错）。"""
        records = ConcurrentStableList((_record("seed-a", tables=ConcurrentStableFrozenDict()),))

        warnings = register_seed_stats(object(), records)

        assert not warnings

    def test_known_table_registers_probe(self) -> None:
        """已知表生成探针并按操作名登记。"""
        participant = _ParticipantProbe()
        records = ConcurrentStableList(
            (_record("seed-known", tables=ConcurrentStableFrozenDict({"sys_user": "username"})),)
        )

        warnings = register_seed_stats(participant, records)

        assert not warnings
        assert set(participant.probes) == {"seed-known"}

    def test_unknown_table_warns_and_skips(self) -> None:
        """未知表名记一条警示并跳过该项（不阻断其它种子）。"""
        participant = _ParticipantProbe()
        records = ConcurrentStableList(
            (
                _record("seed-known", tables=ConcurrentStableFrozenDict({"sys_user": "username"})),
                _record("seed-unknown", tables=ConcurrentStableFrozenDict({"no_such_table": "code"})),
            )
        )

        warnings = register_seed_stats(participant, records)

        assert set(participant.probes) == {"seed-known"}
        assert len(warnings) == 1
        assert "no_such_table" in warnings[0]

    def test_record_without_tables_registers_nothing(self) -> None:
        """未声明目标表的种子不登记探针。"""
        participant = _ParticipantProbe()

        warnings = register_seed_stats(
            participant, ConcurrentStableList((_record("seed-empty", tables=ConcurrentStableFrozenDict()),))
        )

        assert not warnings
        assert not participant.probes


class TestSeedOpsShape(PlatformUnitCase):
    """操作名清单形态。"""

    def test_ops_are_platform_seed_names(self) -> None:
        """清单元素均为 `seed-` 前缀的稳定短标识且无重复。"""
        assert len(set(SEED_OPS)) == len(SEED_OPS)
        for op in SEED_OPS:
            assert op.startswith("seed-")
            assert op == op.lower()
