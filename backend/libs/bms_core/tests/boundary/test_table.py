"""表级归属守卫（Kiwi 2730）：执行前判定、计数、模式处置与监听生命周期。

为什么钉住：这是「运行期真的会拦」的那一层。四条口径错一条就直接出事：① `off` 与空服务必须完全跳过
（不解析 SQL，零开销）；② `warn` 只计数不拦（渐进治理，先摸清存量）；③ `enforce` 必须抛业务错并计数；
④ 守卫自身解析异常**绝不能阻断数据库执行**（护栏故障不该拖垮业务）。计数与监听还要幂等，
否则重复装配会把同一语句算两次、或卸载后仍在拦。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy import Engine, event

from bms_core.boundary.assess import OwnershipViolation
from bms_core.boundary.base import OwnershipStats
from bms_core.boundary.table import TableOwnershipGuard
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, DataOwnershipError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2730)

_CROSS = "select * from txn_global"
_OWN = "select * from sys_user"


class _MetricsSpy:
    """记录上报调用次数的指标器（只实现守卫用到的 `counter`）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def counter(self, name: str, *, labels: ConcurrentStableDict[str, str] | None = None) -> None:
        """记录一次计数上报。

        Args:
            name: 指标名。
            labels: 标签。
        """
        del labels
        self.calls.add(name)


class TestConstruction(UnitCase):
    """构造：模式校验与默认值。"""

    async def test_rejects_illegal_mode(self) -> None:
        """非法模式即拒（配置错不能静默退化成不检测）。"""
        with pytest.raises(ConfigError, match="运行模式非法"):
            TableOwnershipGuard("platform", mode="ghost")

    async def test_modes_are_accepted(self) -> None:
        """三种模式均可构造，缺省 `warn`。"""
        for mode in ("off", "warn", "enforce"):
            assert TableOwnershipGuard("platform", mode=mode).snapshot() == OwnershipStats()

    async def test_snapshot_starts_at_zero(self) -> None:
        """初始计数全零。"""
        stats = TableOwnershipGuard("platform").snapshot()

        assert (stats.statements, stats.violations, stats.blocked) == (0, 0, 0)


class TestAssess(UnitCase):
    """判定委托：服务维与域维。"""

    async def test_service_dimension(self) -> None:
        """默认按服务判定（跨服务表越界）。"""
        guard = TableOwnershipGuard("platform")

        assert len(guard.assess(_OWN, service="platform")) == 0
        assert len(guard.assess(_CROSS, service="platform")) == 1

    async def test_domain_dimension(self) -> None:
        """装配域标识后按归属域判定（合并部署仍拦）。"""
        guard = TableOwnershipGuard("platform", domain="user")

        assert len(guard.assess("select * from sys_role", service="platform")) == 1
        assert len(guard.assess(_OWN, service="platform")) == 0


class TestDispatch(UnitCase):
    """执行前处置：跳过、计数、阻断与降级。"""

    async def test_off_mode_skips_everything(self) -> None:
        """`off` 不计数也不判定。"""
        guard = TableOwnershipGuard("platform", mode="off")

        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        assert guard.snapshot().statements == 0

    async def test_empty_service_skips(self) -> None:
        """未配置服务标识即不检测（测试 / 脚本场景）。"""
        guard = TableOwnershipGuard("")

        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        assert guard.snapshot().statements == 0

    async def test_clean_statement_only_counts(self) -> None:
        """无越界只累加检测数。"""
        guard = TableOwnershipGuard("platform")

        guard._dispatch(None, None, _OWN, None, None, False)  # pyright: ignore[reportPrivateUsage]

        stats = guard.snapshot()
        assert (stats.statements, stats.violations, stats.blocked) == (1, 0, 0)

    async def test_warn_mode_counts_without_blocking(self) -> None:
        """`warn` 计数但不抛错（业务继续执行）。"""
        guard = TableOwnershipGuard("platform", mode="warn")

        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        stats = guard.snapshot()
        assert (stats.statements, stats.violations, stats.blocked) == (1, 1, 0)

    async def test_enforce_mode_blocks_with_service_message(self) -> None:
        """`enforce` 抛业务错并计阻断数（文案带访问方与归属方）。"""
        guard = TableOwnershipGuard("platform", mode="enforce")

        with pytest.raises(DataOwnershipError, match="跨服务库访问被拒：platform 访问 txn_global"):
            guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        stats = guard.snapshot()
        assert (stats.violations, stats.blocked) == (1, 1)

    async def test_enforce_mode_blocks_with_domain_message(self) -> None:
        """域维判定的阻断文案带域标识（D5 归因）。"""
        guard = TableOwnershipGuard("platform", mode="enforce", domain="user")

        with pytest.raises(DataOwnershipError, match="跨域库访问被拒：域 user 访问 sys_role"):
            guard._dispatch(None, None, "select * from sys_role", None, None, False)  # pyright: ignore[reportPrivateUsage]

    async def test_assess_failure_never_blocks_execution(self) -> None:
        """守卫自身解析异常时静默降级（护栏不可拖垮业务）。"""
        guard = TableOwnershipGuard("platform", mode="enforce")

        def _boom(statement: str, *, service: str) -> ConcurrentStableList[OwnershipViolation]:
            del statement, service
            raise RuntimeError("解析炸了")

        guard.assess = _boom  # type: ignore[method-assign]
        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        stats = guard.snapshot()
        assert (stats.statements, stats.violations, stats.blocked) == (1, 0, 0)


class TestMetrics(UnitCase):
    """指标上报：无指标器 / 无事件循环 / 正常上报。"""

    async def test_without_metrics_is_noop(self) -> None:
        """未配置指标器不上报。"""
        guard = TableOwnershipGuard("platform")

        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        assert guard.snapshot().violations == 1

    async def test_without_running_loop_is_noop(self, monkeypatch: Any) -> None:
        """没有事件循环时上报直接跳过（同步 ops 脚本场景）。"""
        spy = _MetricsSpy()
        guard = TableOwnershipGuard("platform", metrics=spy)  # type: ignore[arg-type]

        def _no_loop() -> Any:
            raise RuntimeError("no running loop")

        monkeypatch.setattr("asyncio.get_running_loop", _no_loop)
        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]

        assert len(spy.calls) == 0

    async def test_with_running_loop_reports(self) -> None:
        """有事件循环时按命名上报一次（标签随带域 / 服务归因位）。"""
        spy = _MetricsSpy()
        guard = TableOwnershipGuard("platform", metrics=spy)  # type: ignore[arg-type]

        guard._dispatch(None, None, _CROSS, None, None, False)  # pyright: ignore[reportPrivateUsage]
        await asyncio.gather(*tuple(guard._pending_tasks))  # pyright: ignore[reportPrivateUsage]

        assert list(spy.calls) == ["bms_boundary_cross_access_total"]


class TestLifecycle(UnitCase):
    """监听安装 / 卸载幂等。"""

    async def test_install_and_uninstall_are_idempotent(self) -> None:
        """重复安装 / 卸载不重复挂载（进程级单例口径）。"""
        guard = TableOwnershipGuard("platform")

        try:
            guard.install()
            guard.install()
            assert event.contains(Engine, "before_cursor_execute", guard._dispatch) is True  # pyright: ignore[reportPrivateUsage]
        finally:
            guard.uninstall()
            guard.uninstall()

        assert event.contains(Engine, "before_cursor_execute", guard._dispatch) is False  # pyright: ignore[reportPrivateUsage]

    async def test_setup_and_aclose_delegate(self) -> None:
        """装配钩子与释放钩子分别等价于安装 / 卸载。"""
        guard = TableOwnershipGuard("platform")

        await guard.setup()
        assert event.contains(Engine, "before_cursor_execute", guard._dispatch) is True  # pyright: ignore[reportPrivateUsage]

        await guard.aclose()
        assert event.contains(Engine, "before_cursor_execute", guard._dispatch) is False  # pyright: ignore[reportPrivateUsage]
