"""慢查询观测与校验脚本（Kiwi 3664）：慢 SQL 观测基座、脱敏日志、指标告警与配置校验。

真实 `promtool test rules` 与可观测栈加载归 CI / 部署阶段（阶段计划 §7 第 8 项）。
"""

# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import event

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import LogSettings, Settings
from bms_core.core.logging import configure_logging, get_logger
from bms_core.db.engine import EngineFactory
from bms_core.db.observability import (
    SLOW_SQL_EVENT,
    SLOW_SQL_MAX_STATEMENT_CHARS,
    SLOW_SQL_METRIC_DURATION,
    SLOW_SQL_METRIC_ERROR_EVENT,
    SLOW_SQL_METRIC_TOTAL,
    SlowSqlObserver,
    normalize_dialect,
    sanitize_statement,
)
from bms_core.metrics.base import BaseMetrics
from bms_core.testing.case import UnitCase
from tests_support.shared_access import shared_engine, shared_platform_url, shared_sync_engine

pytestmark = pytest.mark.kiwi_id(3664)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_BACKEND_ROOT = _REPO_ROOT / "backend"


class _FakeLogger:
    """捕获慢 SQL 日志事件（可注入失败）。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.events: ConcurrentStableList[tuple[str, str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()
        self.attempts = 0
        self._fail = fail

    def warning(self, event_name: str, **fields: object) -> None:
        """记录 warning 事件。"""
        self.attempts += 1
        if self._fail:
            raise RuntimeError("logger down")
        self.events.add((event_name, event_name, ConcurrentStableDict(fields)))


class _FakeMetrics:
    """记录指标调用（可分别注入计数器 / 直方图失败）。"""

    def __init__(self, *, fail_counter: bool = False, fail_histogram: bool = False) -> None:
        self.counters: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = (
            ConcurrentStableList()
        )
        self._fail_counter = fail_counter
        self._fail_histogram = fail_histogram

    async def counter(
        self, name: str, *, value: float = 1.0, labels: ConcurrentStableDict[str, str] | None = None
    ) -> None:
        """记录计数器调用。"""
        if self._fail_counter:
            raise RuntimeError("counter down")
        self.counters.add((name, value, ConcurrentStableDict(labels or {})))

    async def histogram(self, name: str, *, value: float, labels: ConcurrentStableDict[str, str] | None = None) -> None:
        """记录直方图调用。"""
        if self._fail_histogram:
            raise RuntimeError("histogram down")
        self.histograms.add((name, value, ConcurrentStableDict(labels or {})))


class _Clock:
    """按序返回预设时间值的假时钟。"""

    def __init__(self, *values: float) -> None:
        self.values: ConcurrentStableList[float] = ConcurrentStableList(values)
        self.index = 0

    def __call__(self) -> float:
        """返回下一个预设时间值。"""
        value = self.values[min(self.index, len(self.values) - 1)]
        self.index += 1
        return value


class _FakeLoop:
    """可配置运行状态与调度失败的事件循环替身。"""

    def __init__(self, *, closed: bool = False, running: bool = True, fail_schedule: bool = False) -> None:
        self._closed = closed
        self._running = running
        self._fail_schedule = fail_schedule

    def is_closed(self) -> bool:
        """是否已关闭。"""
        return self._closed

    def is_running(self) -> bool:
        """是否运行中。"""
        return self._running

    def call_soon_threadsafe(self, *args: object) -> None:
        """模拟线程安全调度（可注入失败）。"""
        del args
        if self._fail_schedule:
            raise RuntimeError("loop closed")


def _make_observer(
    *,
    enabled: bool = True,
    threshold_ms: int = 100,
    metrics: Any = None,
    clock: Any = None,
    logger: Any = None,
) -> tuple[SlowSqlObserver, Any]:
    """构造带默认假日志 / 假时钟的观察者。"""
    fake_logger: Any = logger if logger is not None else _FakeLogger()
    observer = SlowSqlObserver(
        enabled=enabled,
        threshold_ms=threshold_ms,
        metrics=metrics if metrics is not None else None,
        clock=clock if clock is not None else _Clock(1.0, 1.2),
        logger=fake_logger,
    )
    return observer, fake_logger


def _fire(
    observer: SlowSqlObserver,
    *,
    statement: str = "select * from sys_user where username = 'alice'",
    context: object | None = None,
    db_kind: str = "platform",
    dialect: str = "sqlite",
    executemany: bool = False,
    parameters: object | None = None,
) -> SimpleNamespace:
    """按 event 签名调用一次 before / after 回调。"""
    ctx = context if context is not None else SimpleNamespace()
    params = parameters if parameters is not None else {"password": "super-secret"}
    observer._on_before_execute(None, None, statement, params, ctx, executemany, db_kind=db_kind, dialect=dialect)
    observer._on_after_execute(None, None, statement, params, ctx, executemany, db_kind=db_kind, dialect=dialect)
    return cast("SimpleNamespace", ctx)


class TestSanitizeStatement(UnitCase):
    """语句形态脱敏与截断纯函数。"""

    async def test_sanitize_statement_normalizes_and_masks_literals(self) -> None:
        """注释 / 空白 / 单引号 / 美元引号 / 数字 / 十六进制均掩码，双引号标识符保留。"""
        raw = (
            'SELECT  /* secret comment */ "sys_user"."code", \'zhangsan@example.com\', 123, 1.5, 0x1F\n'
            'FROM "sys_user" -- tail\n'
            "WHERE name = 'O''Brien' AND body = $$private$$ AND x = $tag$hidden$tag$ AND phone = :phone"
        )
        shape, truncated = sanitize_statement(raw, dialect="postgresql")

        assert truncated is False
        assert "secret" not in shape
        assert "zhangsan" not in shape
        assert "123" not in shape
        assert "1.5" not in shape
        assert "0x1F" not in shape
        assert "O''Brien" not in shape
        assert "private" not in shape
        assert "hidden" not in shape
        assert '"sys_user"."code"' in shape
        assert "phone = :phone" in shape
        assert shape.count("?") >= 5

    async def test_sanitize_statement_dialect_double_quotes_and_truncate(self) -> None:
        """MySQL 双引号整体掩码；其他方言仅保留合法标识符形态；超限截断带省略号。"""
        assert sanitize_statement('SELECT "secret value"', dialect="mysql") == ("SELECT ?", False)
        assert sanitize_statement('SELECT "has space", "ok_ident"', dialect="sqlite") == (
            'SELECT ?, "ok_ident"',
            False,
        )
        assert sanitize_statement("SELECT '中文', 42", dialect="") == ("SELECT ?, ?", False)
        assert normalize_dialect("dmxa") == "dm"
        assert normalize_dialect("dm") == "dm"
        assert normalize_dialect("SQLite") == "sqlite"
        assert normalize_dialect("postgresql") == "postgresql"
        assert normalize_dialect("mysql") == "mysql"
        assert normalize_dialect("oracle") == "other"

        long_shape, truncated = sanitize_statement("SELECT " + "x" * 300, dialect="sqlite")
        assert truncated is True
        assert len(long_shape) == SLOW_SQL_MAX_STATEMENT_CHARS
        assert long_shape.endswith("…")
        assert sanitize_statement("abcdefgh", max_chars=5) == ("abcd…", True)
        assert sanitize_statement("abcdefgh", max_chars=1) == ("…", True)
        assert sanitize_statement("") == ("", False)

    async def test_sanitize_statement_masks_quoted_comment_markers_and_escapes(self) -> None:
        """引号内注释符 / 反斜杠转义 / 未闭合不泄漏；字符串外注释剥离；科学计数法与标识符数字口径。"""
        dashed = sanitize_statement("SELECT * FROM sys_user WHERE token = 'abcdef--ghij'", dialect="postgresql")
        assert dashed == ("SELECT * FROM sys_user WHERE token = ?", False)
        assert "abcdef" not in dashed[0]

        dollar_dashed = sanitize_statement(
            "SELECT * FROM sys_user WHERE body = $tag$secret--value$tag$", dialect="postgresql"
        )
        assert dollar_dashed == ("SELECT * FROM sys_user WHERE body = ?", False)
        assert "secret" not in dollar_dashed[0]

        block_inside = sanitize_statement("SELECT * FROM sys_user WHERE token = 'abc/*def*/ghi'", dialect="sqlite")
        assert block_inside == ("SELECT * FROM sys_user WHERE token = ?", False)

        escaped = sanitize_statement(r"SELECT * FROM sys_user WHERE pwd = 'abc\'def'", dialect="mysql")
        assert escaped == ("SELECT * FROM sys_user WHERE pwd = ?", False)
        assert "def" not in escaped[0]

        assert sanitize_statement("SELECT 'abcdef", dialect="postgresql") == ("SELECT ?", False)
        assert sanitize_statement("SELECT $$secret", dialect="postgresql") == ("SELECT ?", False)
        assert sanitize_statement("SELECT 'x' -- tail", dialect="sqlite") == ("SELECT ?", False)
        assert sanitize_statement("SELECT 1 -- c\nFROM t", dialect="sqlite") == ("SELECT ? FROM t", False)
        assert sanitize_statement("SELECT /* c */ 1 -- tail", dialect="sqlite") == ("SELECT ?", False)
        assert sanitize_statement("SELECT a / b", dialect="sqlite") == ("SELECT a / b", False)
        assert sanitize_statement("SELECT $ 1", dialect="postgresql") == ("SELECT $ ?", False)

        assert sanitize_statement('SELECT "col1", "ok_ident", "open', dialect="sqlite") == (
            'SELECT "col1", "ok_ident", ?',
            False,
        )
        assert sanitize_statement('SELECT "sys""user"', dialect="sqlite") == ("SELECT ?", False)
        assert sanitize_statement('SELECT "x\\"y"', dialect="sqlite") == ("SELECT ?", False)

        assert sanitize_statement("SELECT 1e5, 1.5E-3, 9.9e+2, 0x1F, 123abc, col1", dialect="sqlite") == (
            "SELECT ?, ?, ?, ?, 123abc, col1",
            False,
        )


class TestSlowSqlObserverBehavior(UnitCase):
    """观察者阈值判定、日志字段、指标投递、同步 / 异步路径与异常不阻断。"""

    async def test_threshold_hit_emits_warning_fields_and_metrics(self) -> None:
        """命中阈值输出 slow_sql 全字段与两项指标，且不含绑定参数 / 敏感字面量。"""
        metrics = _FakeMetrics()
        observer, logger = _make_observer(metrics=metrics, clock=_Clock(10.0, 10.15))
        parameters = {"password": "super-secret", "phone": "13800001234"}

        _fire(
            observer,
            statement="SELECT * FROM sys_user WHERE username = 'alice' AND password = 'p@ss'",
            parameters=parameters,
            executemany=True,
        )
        await observer.drain()

        assert len(logger.events) == 1
        event_name, action, fields = logger.events[0]
        assert (event_name, action) == (SLOW_SQL_EVENT, SLOW_SQL_EVENT)
        assert fields["duration_ms"] == 150.0
        assert fields["threshold_ms"] == 100
        assert fields["dialect"] == "sqlite"
        assert fields["db_kind"] == "platform"
        assert fields["operation"] == "read"
        assert fields["truncated"] is False
        assert fields["executemany"] is True
        statement = str(fields["statement"])
        assert "alice" not in statement
        assert "p@ss" not in statement
        assert "super-secret" not in statement
        assert "13800001234" not in statement
        assert "?" in statement

        assert list(metrics.counters) == [
            (
                SLOW_SQL_METRIC_TOTAL,
                1.0,
                ConcurrentStableDict(
                    {
                        "db_kind": "platform",
                        "dialect": "sqlite",
                        "operation": "read",
                    }
                ),
            )
        ]
        assert len(metrics.histograms) == 1
        hist_name, hist_value, hist_labels = metrics.histograms[0]
        assert hist_name == SLOW_SQL_METRIC_DURATION
        assert hist_value == pytest.approx(0.15)
        assert hist_labels == ConcurrentStableDict({"db_kind": "platform", "dialect": "sqlite", "operation": "read"})

    async def test_below_threshold_emits_nothing_and_equal_threshold_hits(self) -> None:
        """低于阈值不写日志 / 指标并清理计时标记；等于阈值按 >= 命中。"""
        metrics = _FakeMetrics()
        fast, fast_logger = _make_observer(metrics=metrics, threshold_ms=100, clock=_Clock(1.0, 1.05))
        context = _fire(fast)
        await fast.drain()
        assert not len(fast_logger.events)
        assert not len(metrics.counters)
        assert context._bms_slow_sql_started is None

        equal_metrics = _FakeMetrics()
        equal, equal_logger = _make_observer(metrics=equal_metrics, threshold_ms=100, clock=_Clock(1.0, 1.1))
        _fire(equal)
        await equal.drain()
        assert len(equal_logger.events) == 1
        assert equal_logger.events[0][2]["duration_ms"] == 100.0
        assert len(equal_metrics.counters) == 1

    async def test_missing_start_is_ignored(self) -> None:
        """无起点（未经过 before 或 before 失败）时 after 直接返回。"""
        observer, logger = _make_observer()
        observer._on_after_execute(
            None, None, "SELECT 1", None, SimpleNamespace(), False, db_kind="platform", dialect="sqlite"
        )
        assert not len(logger.events)

    async def test_disabled_install_is_noop(self) -> None:
        """关闭开关后 install 不挂任何监听，指标器未注入也不报错。"""
        observer, logger = _make_observer(enabled=False)
        observer.install(None, db_kind="platform", dialect="sqlite")
        assert not len(observer._handlers)
        observer.uninstall(None)
        assert not len(logger.events)
        assert observer.enabled is False
        assert observer.threshold_ms == 100
        assert observer.metrics is None

    async def test_install_uninstall_engines_idempotent(self) -> None:
        """异步引擎挂 sync_engine、同步引擎直接挂；重复安装 / 卸载幂等并真实移除监听。"""
        observer, _logger = _make_observer()
        async_engine = shared_engine(shared_platform_url())
        sync_engine = shared_sync_engine(shared_platform_url())
        try:
            observer.install(async_engine, db_kind="platform", dialect="sqlite")
            observer.install(async_engine, db_kind="platform", dialect="sqlite")
            assert len(observer._handlers) == 1
            handlers = observer._handlers.get(async_engine.sync_engine)
            assert handlers is not None
            assert event.contains(async_engine.sync_engine, "before_cursor_execute", handlers[0])
            assert event.contains(async_engine.sync_engine, "after_cursor_execute", handlers[1])

            observer.install(sync_engine, db_kind="tenant", dialect="dmxa")
            assert len(observer._handlers) == 2
            sync_handlers = observer._handlers.get(sync_engine)
            assert sync_handlers is not None
            assert event.contains(sync_engine, "before_cursor_execute", sync_handlers[0])

            observer.uninstall(async_engine)
            assert not event.contains(async_engine.sync_engine, "before_cursor_execute", handlers[0])
            assert not event.contains(async_engine.sync_engine, "after_cursor_execute", handlers[1])
            observer.uninstall(async_engine)
            assert len(observer._handlers) == 1
            observer.uninstall(sync_engine)
            assert len(observer._handlers) == 0
        finally:
            observer.uninstall(async_engine)
            observer.uninstall(sync_engine)

    async def test_metrics_none_skips_metric_delivery(self) -> None:
        """未注入指标器时仍输出日志但不投递指标，drain 空任务直接返回。"""
        observer, logger = _make_observer(metrics=None)
        _fire(observer)
        await observer.drain()
        assert len(logger.events) == 1
        assert observer.metrics is None

    async def test_metric_errors_are_swallowed_and_logged(self) -> None:
        """计数器 / 直方图任一抛错都被吞掉并记录 slow_sql_metric_error（仅 metric / error_type）。"""
        metrics = _FakeMetrics(fail_counter=True, fail_histogram=True)
        observer, logger = _make_observer(metrics=metrics)
        _fire(observer)
        await observer.drain()

        events = [(action, fields) for action, _event, fields in logger.events]
        names = [action for action, _fields in events]
        assert SLOW_SQL_EVENT in names
        assert names.count(SLOW_SQL_METRIC_ERROR_EVENT) == 2
        metric_errors = [fields for action, fields in events if action == SLOW_SQL_METRIC_ERROR_EVENT]
        assert {fields["metric"] for fields in metric_errors} == {
            SLOW_SQL_METRIC_TOTAL,
            SLOW_SQL_METRIC_DURATION,
        }
        assert all(fields["error_type"] == "RuntimeError" for fields in metric_errors)
        assert all("statement" not in fields and "labels" not in fields for fields in metric_errors)

    async def test_logger_failure_is_swallowed(self) -> None:
        """日志器抛错不阻断且不向外抛，安全告警再次失败也静默吞掉。"""
        logger = _FakeLogger(fail=True)
        observer, _ = _make_observer(logger=logger)
        _fire(observer)
        assert logger.attempts >= 2

    async def test_observer_internal_errors_are_swallowed(self) -> None:
        """before 写上下文失败 / after 时钟抛错均吞掉并记录 slow_sql_observer_error。"""
        before_logger = _FakeLogger()
        before_observer, _ = _make_observer(logger=before_logger, clock=_Clock(1.0, 1.5))
        before_observer._on_before_execute(
            None, None, "SELECT 1", None, None, False, db_kind="platform", dialect="sqlite"
        )
        assert [fields["error_type"] for _event, _action, fields in before_logger.events] == ["AttributeError"]

        after_logger = _FakeLogger()
        calls = {"count": 0}

        def _clock_fails_on_after() -> float:
            calls["count"] += 1
            if calls["count"] == 1:
                return 1.0
            raise RuntimeError("clock down")

        after_observer, _ = _make_observer(logger=after_logger, clock=_clock_fails_on_after)
        after_ctx = SimpleNamespace()
        after_observer._on_before_execute(
            None, None, "SELECT 1", None, after_ctx, False, db_kind="platform", dialect="sqlite"
        )
        after_observer._on_after_execute(
            None, None, "SELECT 1", None, after_ctx, False, db_kind="platform", dialect="sqlite"
        )
        assert [fields["error_type"] for _event, _action, fields in after_logger.events] == ["RuntimeError"]

    async def test_resolve_loop_and_thread_safe_metric_delivery(self) -> None:
        """同步线程复用已捕获事件循环投递指标；关闭 / 未运行 / 调度失败 / 无循环均安全跳过。"""
        metrics = _FakeMetrics()
        observer, logger = _make_observer(
            metrics=metrics,
            clock=_Clock(10.0, 10.2, 20.0, 20.1),
            threshold_ms=50,
        )
        first_ctx = SimpleNamespace()
        observer._on_before_execute(
            None, None, "SELECT 1", None, first_ctx, False, db_kind="platform", dialect="sqlite"
        )
        observer._on_after_execute(None, None, "SELECT 1", None, first_ctx, False, db_kind="platform", dialect="sqlite")
        await observer.drain()
        assert len(metrics.counters) == 1

        thread_ctx = SimpleNamespace()
        await asyncio.to_thread(
            observer._on_before_execute,
            None,
            None,
            "SELECT 2",
            None,
            thread_ctx,
            False,
            db_kind="tenant",
            dialect="postgresql",
        )
        await asyncio.to_thread(
            observer._on_after_execute,
            None,
            None,
            "SELECT 2",
            None,
            thread_ctx,
            False,
            db_kind="tenant",
            dialect="postgresql",
        )
        await observer.drain()
        assert len(metrics.counters) == 2
        assert metrics.counters[1][2]["db_kind"] == "tenant"

        plain_metrics = _FakeMetrics()
        plain_observer, plain_logger = _make_observer(metrics=plain_metrics, clock=_Clock(1.0, 1.2), threshold_ms=50)
        thread_only_ctx = SimpleNamespace()
        await asyncio.to_thread(
            plain_observer._on_before_execute,
            None,
            None,
            "SELECT 3",
            None,
            thread_only_ctx,
            False,
            db_kind="platform",
            dialect="sqlite",
        )
        await asyncio.to_thread(
            plain_observer._on_after_execute,
            None,
            None,
            "SELECT 3",
            None,
            thread_only_ctx,
            False,
            db_kind="platform",
            dialect="sqlite",
        )
        await plain_observer.drain()
        assert len(plain_logger.events) == 1
        assert not len(plain_metrics.counters)
        assert not len(plain_observer._pending_tasks)

        def _no_loop() -> Any:
            raise RuntimeError("no running loop")

        self.monkeypatch.setattr("asyncio.get_running_loop", _no_loop)
        closed_observer, _ = _make_observer(metrics=metrics)
        closed_observer._loop = cast("Any", _FakeLoop(closed=True))
        closed_observer._record_metrics(db_kind="platform", dialect="sqlite", operation="read", duration_ms=120.0)
        stopped_observer, _ = _make_observer(metrics=metrics)
        stopped_observer._loop = cast("Any", _FakeLoop(running=False))
        stopped_observer._record_metrics(db_kind="platform", dialect="sqlite", operation="read", duration_ms=120.0)
        failing_loop_observer, _ = _make_observer(metrics=metrics)
        failing_loop_observer._loop = cast("Any", _FakeLoop(fail_schedule=True))
        failing_loop_observer._record_metrics(db_kind="platform", dialect="sqlite", operation="read", duration_ms=120.0)
        assert len(logger.events) == 2


class TestSlowSqlConfig(UnitCase):
    """配置键默认值、范围校验与三环境覆盖。"""

    async def test_log_settings_defaults_and_validation(self) -> None:
        """默认开关开 / 阈值 1000；0 与负值校验失败；可显式关闭。"""
        defaults = LogSettings(level="INFO")
        assert defaults.slow_sql_enabled is True
        assert defaults.slow_sql_ms == 1000
        assert LogSettings(level="INFO", slow_sql_enabled=False).slow_sql_enabled is False
        assert LogSettings(level="INFO", slow_sql_ms=1).slow_sql_ms == 1
        with pytest.raises(ValueError):
            LogSettings(level="INFO", slow_sql_ms=0)
        with pytest.raises(ValueError):
            LogSettings(level="INFO", slow_sql_ms=-1)

    async def test_config_files_defaults_and_env_overrides(self) -> None:
        """基线配置开关开 / 阈值 1000；三环境覆盖 500 / 1000 / 2000。"""
        base = cast("Any", tomllib.loads((_BACKEND_ROOT / "config.toml").read_text(encoding="utf-8")))
        assert base["log"]["slow_sql_enabled"] is True
        assert base["log"]["slow_sql_ms"] == 1000
        for name, expected in (
            ("config.dev.toml", 500),
            ("config.test.toml", 1000),
            ("config.prod.toml", 2000),
        ):
            env_config = cast("Any", tomllib.loads((_BACKEND_ROOT / name).read_text(encoding="utf-8")))
            assert env_config["log"]["slow_sql_ms"] == expected, name


class TestEngineFactorySlowSql(UnitCase):
    """引擎工厂装配：观察者构造、指标器注入与引擎监听安装 / 卸载。"""

    async def test_factory_attaches_and_injects_metrics(self) -> None:
        """引擎工厂按 [log] 构造观察者，注入指标器，创建异步 / 同步引擎时挂载并可卸载。"""
        cfg = Settings()
        cfg.database.platform.url = shared_platform_url()
        cfg.database.platform.url_template = ""
        cfg.log.slow_sql_enabled = True
        cfg.log.slow_sql_ms = 100
        factory = EngineFactory(cfg)
        metrics = _FakeMetrics()
        try:
            assert factory.slow_sql_observer.enabled is True
            assert factory.slow_sql_observer.threshold_ms == 100
            factory.set_slow_sql_metrics(cast("BaseMetrics", metrics))
            assert factory.slow_sql_observer.metrics is metrics

            async_engine = factory.create("platform")
            assert async_engine.sync_engine in factory.slow_sql_observer._handlers
            sync_engine = factory.create_sync("platform")
            assert sync_engine in factory.slow_sql_observer._handlers
            await factory.drop("platform")
            assert not len(factory.slow_sql_observer._handlers)
            assert factory.create_sync("platform") in factory.slow_sql_observer._handlers
            await factory.aclose()
            assert not len(factory.slow_sql_observer._handlers)
        finally:
            await factory.aclose()

    async def test_factory_disabled_leaves_engines_uninstrumented(self) -> None:
        """开关关闭时工厂创建的引擎不安装慢 SQL 监听。"""
        cfg = Settings()
        cfg.database.platform.url = shared_platform_url()
        cfg.database.platform.url_template = ""
        cfg.log.slow_sql_enabled = False
        factory = EngineFactory(cfg)
        try:
            assert factory.slow_sql_observer.enabled is False
            engine = factory.create("platform")
            assert engine is not None
            assert not len(factory.slow_sql_observer._handlers)
        finally:
            await factory.aclose()


class TestSlowSqlStructuredLog(UnitCase):
    """真实结构化日志输出冒烟：JSON 行含 event=slow_sql 且不泄露敏感值。"""

    async def test_structured_warning_line_contains_no_bound_values(self) -> None:
        """经 structlog JSON 渲染后慢 SQL WARNING 行可被事件解析，且不出现绑定参数值。"""
        cfg = Settings()
        configure_logging(cfg)
        observer = SlowSqlObserver(
            threshold_ms=10,
            metrics=None,
            clock=_Clock(1.0, 1.2),
            logger=get_logger("test.slow_sql"),
        )
        _fire(
            observer,
            statement="SELECT * FROM sys_user WHERE phone = '13800001234' AND password = 'p@ss'",
            parameters={"password": "p@ss", "phone": "13800001234"},
        )
        captured = self.capsys.readouterr()
        assert "slow_sql" in captured.out
        assert "13800001234" not in captured.out
        assert "p@ss" not in captured.out
