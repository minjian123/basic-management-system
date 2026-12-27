"""慢 SQL 观测基座：SQL 耗时测量、脱敏截断 WARNING 日志与低基数指标。

- **挂载点**：`EngineFactory.create` / `create_sync` 按引擎调用 `SlowSqlObserver.install`，异步引擎挂
  `engine.sync_engine`、同步引擎直接挂自身；监听 `before_cursor_execute` / `after_cursor_execute`，
  异步路径与同步方言（达梦经 `SyncSession`）同口径。
- **阈值口径**：`duration_ms >= [log].slow_sql_ms` 命中；`[log].slow_sql_enabled=false` 不安装监听（零开销）。
- **日志**：命中输出 WARNING `slow_sql`；字段 `duration_ms` / `threshold_ms` / `dialect` / `db_kind` /
  `operation` / `statement` / `truncated` / `executemany`；`statement` 为归一脱敏截断形态（默认 200 字符），
  **不读取、不打印**绑定参数 `parameters`、连接串、凭据、异常原文或完整业务数据。
- **指标**：经可选 `BaseMetrics` 记录 `bms_slow_sql_total`（counter）与 `bms_slow_sql_duration_seconds`
  （histogram，仅慢 SQL 样本），标签 `db_kind` / `dialect` / `operation`；同步路径经捕获的事件循环线程安全投递。
- **异常不阻断**：观察者自身、日志与指标的任何异常均吞掉（尝试记录仅含 `metric` / `error_type` 或
  `error_type` 的内部事件，不递归记指标），绝不改变原 SQL 执行结果与异常语义。
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

from sqlalchemy import Engine, event
from sqlalchemy.ext.asyncio import AsyncEngine

from bms_core.boundary.sql import operation_of
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.logging import BaseLogger, get_logger
from bms_core.core.objects import BaseFrameworkObject
from bms_core.metrics.base import BaseMetrics

__all__ = [
    "SLOW_SQL_DIALECTS",
    "SLOW_SQL_EVENT",
    "SLOW_SQL_MAX_STATEMENT_CHARS",
    "SLOW_SQL_METRIC_DURATION",
    "SLOW_SQL_METRIC_ERROR_EVENT",
    "SLOW_SQL_METRIC_TOTAL",
    "SLOW_SQL_OBSERVER_ERROR_EVENT",
    "SLOW_SQL_TRUNCATE_SUFFIX",
    "SlowSqlObserver",
    "normalize_dialect",
    "sanitize_statement",
]

SLOW_SQL_EVENT = "slow_sql"
"""慢 SQL 命中日志事件名。"""

SLOW_SQL_METRIC_TOTAL = "bms_slow_sql_total"
"""慢 SQL 命中计数指标名（counter）。"""

SLOW_SQL_METRIC_DURATION = "bms_slow_sql_duration_seconds"
"""慢 SQL 耗时直方图指标名（histogram，仅命中慢阈值的语句）。"""

SLOW_SQL_MAX_STATEMENT_CHARS = 200
"""脱敏截断后语句形态最大字符数（含截断省略号）。"""

SLOW_SQL_TRUNCATE_SUFFIX = "…"
"""超长语句截断省略号。"""

SLOW_SQL_METRIC_ERROR_EVENT = "slow_sql_metric_error"
"""慢 SQL 指标写入异常内部事件名（不递归记指标）。"""

SLOW_SQL_OBSERVER_ERROR_EVENT = "slow_sql_observer_error"
"""慢 SQL 观察者内部异常事件名。"""

SLOW_SQL_DIALECTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("sqlite", "postgresql", "mysql", "dm", "other")
)
"""标注化后的方言标签取值（四库 + 防御兜底 `other`）。"""

_START_ATTR = "_bms_slow_sql_started"
"""内部计时标记属性名（挂在 SQLAlchemy 执行上下文对象上，随语句执行隔离）。"""

_DOLLAR_TAG_RE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IDENTIFIER_CHAR_RE = re.compile(r"[A-Za-z0-9_]")
_HEX_LITERAL_RE = re.compile(r"0[xX][0-9A-Fa-f]+")
_NUMBER_LITERAL_RE = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_dialect(value: str) -> str:
    """把方言名归一为有界标签取值。

    Args:
        value: 原始方言名（如 `dmxa` / `postgresql` / `sqlite`）。

    Returns:
        str: 归一后的方言标签（`sqlite` / `postgresql` / `mysql` / `dm` / `other`）。
    """
    lowered = value.strip().lower()
    if lowered in ("dm", "dmxa"):
        return "dm"
    if lowered in ("sqlite", "postgresql", "mysql"):
        return lowered
    return "other"


def _find_closing_quote(text: str, start: int, quote: str) -> int:
    """从 `start` 处引号向后找同种引号的闭合位置。

    支持重复引号（`''` / `""`）与反斜杠转义（`\\'` / `\\"`）；未闭合返回 `-1`
    （调用方掩码至结尾，不泄漏字符串前缀）。

    Args:
        text: 原始 SQL 语句。
        start: 起始引号下标。
        quote: 引号字符（`'` 或 `"`）。

    Returns:
        int: 闭合引号下标；未闭合为 `-1`。
    """
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            if index + 1 < length and text[index + 1] == quote:
                index += 2
                continue
            return index
        index += 1
    return -1


def sanitize_statement(
    statement: str,
    *,
    dialect: str = "",
    max_chars: int = SLOW_SQL_MAX_STATEMENT_CHARS,
) -> tuple[str, bool]:
    """生成脱敏截断的 SQL 语句形态（不读取绑定参数，不输出业务字面量）。

    单遍字符级扫描：字符串（单引号 / 美元引号 / 双引号）优先于注释识别——引号内含 `--` 或 `/*`
    不会被当作注释截断，未闭合字符串掩码至结尾；字符串外的块 / 行注释剥离为空格；单引号与
    MySQL 双引号整体替换为 `?`，其余方言双引号仅当内容为合法标识符时保留；字符串外的十六进制
    与数字（含科学计数法）字面量替换为 `?`；折叠空白后按 `max_chars` 截断（截断尾部为 `…`）。

    Args:
        statement: 原始 SQL 语句（不含绑定参数值）。
        dialect: 方言名（用于决定双引号按标识符还是按字符串处理）。
        max_chars: 最大字符数（含截断省略号）。

    Returns:
        tuple[str, bool]: `(脱敏截断后的语句形态, 是否被截断)`。
    """
    normalized_dialect = normalize_dialect(dialect)
    parts: ConcurrentStableList[str] = ConcurrentStableList()
    index = 0
    length = len(statement)
    while index < length:
        char = statement[index]
        next_char = statement[index + 1] if index + 1 < length else ""
        if char == "/" and next_char == "*":
            end = statement.find("*/", index + 2)
            parts.add(" ")
            index = length if end < 0 else end + 2
            continue
        if char == "-" and next_char == "-":
            end = statement.find("\n", index + 2)
            parts.add(" ")
            index = length if end < 0 else end
            continue
        if char == "'":
            end = _find_closing_quote(statement, index, "'")
            parts.add("?")
            index = length if end < 0 else end + 1
            continue
        if char == "$":
            tag_match = _DOLLAR_TAG_RE.match(statement, index)
            if tag_match is not None:
                tag = tag_match.group(0)
                end = statement.find(tag, tag_match.end())
                parts.add("?")
                index = length if end < 0 else end + len(tag)
                continue
        if char == '"':
            end = _find_closing_quote(statement, index, '"')
            if end >= 0 and normalized_dialect != "mysql" and _IDENTIFIER_RE.match(statement[index + 1 : end]):
                parts.add(statement[index : end + 1])
            else:
                parts.add("?")
            index = length if end < 0 else end + 1
            continue
        if not (index > 0 and _IDENTIFIER_CHAR_RE.match(statement[index - 1])):
            literal = _HEX_LITERAL_RE.match(statement, index) or _NUMBER_LITERAL_RE.match(statement, index)
            if literal is not None and (
                literal.end() >= length or not _IDENTIFIER_CHAR_RE.match(statement[literal.end()])
            ):
                parts.add("?")
                index = literal.end()
                continue
        parts.add(char)
        index += 1
    text = _WHITESPACE_RE.sub(" ", "".join(parts)).strip()
    if len(text) <= max_chars:
        return text, False
    keep = max(0, max_chars - len(SLOW_SQL_TRUNCATE_SUFFIX))
    return f"{text[:keep]}{SLOW_SQL_TRUNCATE_SUFFIX}", True


class SlowSqlObserver(BaseFrameworkObject):
    """慢 SQL 观察者：按引擎安装游标监听、阈值判定、脱敏日志与指标投递。"""

    def __init__(
        self,
        *,
        enabled: bool = True,
        threshold_ms: int = 1000,
        metrics: BaseMetrics | None = None,
        clock: Callable[[], float] = time.perf_counter,
        logger: BaseLogger | None = None,
    ) -> None:
        """初始化观察者。

        Args:
            enabled: 是否启用（False 时 `install` 空操作，无监听 / 日志 / 指标）。
            threshold_ms: 慢 SQL 阈值（毫秒；配置层已做 `ge=1` 校验）。
            metrics: 指标器（None 时跳过指标，不影响日志与业务）。
            clock: 单调时钟（缺省 `time.perf_counter`；测试可注入假时钟）。
            logger: 日志门面（缺省 `bms_core.db` 结构化日志器）。
        """
        self._enabled = enabled
        self._threshold_ms = threshold_ms
        self._metrics = metrics
        self._clock = clock
        self._logger = logger if logger is not None else get_logger("bms_core.db")
        self._handlers: ConcurrentStableDict[object, tuple[Callable[..., None], Callable[..., None]]] = (
            ConcurrentStableDict()
        )
        self._pending_tasks: ConcurrentStableSet[asyncio.Task[None]] = ConcurrentStableSet()
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def enabled(self) -> bool:
        """是否启用。

        Returns:
            bool: 启用为 True。
        """
        return self._enabled

    @property
    def threshold_ms(self) -> int:
        """慢 SQL 阈值（毫秒）。

        Returns:
            int: 阈值毫秒数。
        """
        return self._threshold_ms

    @property
    def metrics(self) -> BaseMetrics | None:
        """当前注入的指标器。

        Returns:
            BaseMetrics | None: 指标器或 None。
        """
        return self._metrics

    def set_metrics(self, metrics: BaseMetrics | None) -> None:
        """注入 / 替换指标器（应用装配在 metrics 解析后调用）。

        Args:
            metrics: 指标器；None 表示关闭指标上报。
        """
        self._metrics = metrics

    def install(self, engine: Engine | AsyncEngine, *, db_kind: str, dialect: str) -> None:
        """按引擎安装游标执行监听（幂等；异步引擎挂其 `sync_engine`）。

        Args:
            engine: SQLAlchemy 同步或异步引擎。
            db_kind: 库类别标签（`platform` / `tenant` / `archive`）。
            dialect: 方言名（安装时归一为有界标签）。
        """
        if not self._enabled:
            return
        sync_engine = self._sync_engine_of(engine)
        if sync_engine in self._handlers:
            return
        normalized = normalize_dialect(dialect)
        before: Callable[..., None] = partial(self._on_before_execute, db_kind=db_kind, dialect=normalized)
        after: Callable[..., None] = partial(self._on_after_execute, db_kind=db_kind, dialect=normalized)
        event.listen(sync_engine, "before_cursor_execute", before)
        event.listen(sync_engine, "after_cursor_execute", after)
        self._handlers.set(sync_engine, (before, after))

    def uninstall(self, engine: Engine | AsyncEngine) -> None:
        """按引擎卸载监听并清理登记（幂等）。

        Args:
            engine: SQLAlchemy 同步或异步引擎。
        """
        sync_engine = self._sync_engine_of(engine)
        handlers = self._handlers.get_and_remove(sync_engine)
        if handlers is None:
            return
        before, after = handlers
        event.remove(sync_engine, "before_cursor_execute", before)
        event.remove(sync_engine, "after_cursor_execute", after)

    async def drain(self) -> None:
        """等待在途指标任务收尾（供测试断言与关闭路径使用）。"""
        tasks = tuple(self._pending_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _sync_engine_of(engine: Engine | AsyncEngine) -> Engine:
        """取用于挂载游标监听的同步引擎（异步引擎取其 `sync_engine`）。

        Args:
            engine: SQLAlchemy 同步或异步引擎。

        Returns:
            Engine: 同步引擎对象。
        """
        if isinstance(engine, AsyncEngine):
            return engine.sync_engine
        return engine

    def _on_before_execute(
        self,
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
        *,
        db_kind: str,
        dialect: str,
    ) -> None:
        """SQL 执行前记录起点（不读取参数）。

        Args:
            conn: 数据库连接（未使用）。
            cursor: 游标（未使用）。
            statement: SQL 语句（未使用）。
            parameters: 绑定参数（**禁止读取 / 输出**）。
            context: 执行上下文（承载起点计时标记）。
            executemany: 是否批量执行（未使用）。
            db_kind: 库类别标签（未使用）。
            dialect: 方言标签（未使用）。
        """
        del conn, cursor, statement, parameters, executemany, db_kind, dialect
        try:
            setattr(context, _START_ATTR, self._clock())
        except Exception as exc:
            self._safe_warning(SLOW_SQL_OBSERVER_ERROR_EVENT, error_type=type(exc).__name__)

    def _on_after_execute(
        self,
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
        *,
        db_kind: str,
        dialect: str,
    ) -> None:
        """SQL 执行后计算耗时；命中阈值则输出脱敏日志与指标。

        Args:
            conn: 数据库连接（未使用）。
            cursor: 游标（未使用）。
            statement: SQL 语句（用于脱敏摘要，非参数值）。
            parameters: 绑定参数（**禁止读取 / 输出**）。
            context: 执行上下文（读取并清理起点计时标记）。
            executemany: 是否批量执行。
            db_kind: 库类别标签。
            dialect: 方言标签。
        """
        del conn, cursor, parameters
        try:
            started = getattr(context, _START_ATTR, None)
            if started is None:
                return
            setattr(context, _START_ATTR, None)
            duration_ms = max(0.0, (self._clock() - float(started)) * 1000.0)
            if duration_ms < self._threshold_ms:
                return
            self._emit_slow_sql(
                db_kind=db_kind,
                dialect=dialect,
                statement=statement,
                executemany=executemany,
                duration_ms=duration_ms,
            )
        except Exception as exc:
            self._safe_warning(SLOW_SQL_OBSERVER_ERROR_EVENT, error_type=type(exc).__name__)

    def _emit_slow_sql(
        self,
        *,
        db_kind: str,
        dialect: str,
        statement: str,
        executemany: bool,
        duration_ms: float,
    ) -> None:
        """输出慢 SQL WARNING 日志并投递指标。

        Args:
            db_kind: 库类别标签。
            dialect: 方言标签。
            statement: 原始 SQL 语句。
            executemany: 是否批量执行。
            duration_ms: 耗时（毫秒）。
        """
        shape, truncated = sanitize_statement(statement, dialect=dialect)
        operation = operation_of(statement)
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "duration_ms": round(duration_ms, 2),
                "threshold_ms": self._threshold_ms,
                "dialect": dialect,
                "db_kind": db_kind,
                "operation": operation,
                "statement": shape,
                "truncated": truncated,
                "executemany": executemany,
            }
        )
        self._logger.warning(SLOW_SQL_EVENT, **fields)
        self._record_metrics(
            db_kind=db_kind,
            dialect=dialect,
            operation=operation,
            duration_ms=duration_ms,
        )

    def _saved_loop(self) -> asyncio.AbstractEventLoop | None:
        """取已捕获且仍可用的非当前线程事件循环（同步线程池路径用）。

        Returns:
            asyncio.AbstractEventLoop | None: 可用事件循环；无则 None。
        """
        loop = self._loop
        if loop is None:
            return None
        if loop.is_closed() or not loop.is_running():
            return None
        return loop

    def _record_metrics(
        self,
        *,
        db_kind: str,
        dialect: str,
        operation: str,
        duration_ms: float,
    ) -> None:
        """投递慢 SQL 指标任务（同步回调安全；无可用循环跳过）。

        Args:
            db_kind: 库类别标签。
            dialect: 方言标签。
            operation: 操作类型标签。
            duration_ms: 耗时（毫秒）。
        """
        metrics = self._metrics
        if metrics is None:
            return
        labels: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {"db_kind": db_kind, "dialect": dialect, "operation": operation}
        )
        duration_seconds = duration_ms / 1000.0
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            saved = self._saved_loop()
            if saved is None:
                return
            coro = self._report_metrics(metrics, labels, duration_seconds)
            try:
                saved.call_soon_threadsafe(self._schedule_metric_task, saved, coro)
            except RuntimeError:
                coro.close()
            return
        self._loop = running
        self._schedule_metric_task(running, self._report_metrics(metrics, labels, duration_seconds))

    def _schedule_metric_task(
        self,
        loop: asyncio.AbstractEventLoop,
        coro: Coroutine[Any, Any, None],
    ) -> None:
        """在事件循环线程内创建指标任务并跟踪。

        Args:
            loop: 事件循环。
            coro: 指标上报协程。
        """
        task: asyncio.Task[None] = loop.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._on_metric_task_done)

    def _on_metric_task_done(self, task: asyncio.Task[None]) -> None:
        """指标任务完成回调：从在途集合移除。

        Args:
            task: 已完成任务。
        """
        self._pending_tasks.discard(task)

    async def _report_metrics(
        self,
        metrics: BaseMetrics,
        labels: ConcurrentStableDict[str, str],
        duration_seconds: float,
    ) -> None:
        """依次记录慢 SQL 计数与耗时直方图（逐项捕获异常，不递归记指标）。

        Args:
            metrics: 指标器。
            labels: 有界标签集。
            duration_seconds: 耗时（秒）。
        """
        try:
            await metrics.counter(SLOW_SQL_METRIC_TOTAL, labels=labels)
        except Exception as exc:
            self._safe_warning(
                SLOW_SQL_METRIC_ERROR_EVENT,
                metric=SLOW_SQL_METRIC_TOTAL,
                error_type=type(exc).__name__,
            )
        try:
            await metrics.histogram(SLOW_SQL_METRIC_DURATION, value=duration_seconds, labels=labels)
        except Exception as exc:
            self._safe_warning(
                SLOW_SQL_METRIC_ERROR_EVENT,
                metric=SLOW_SQL_METRIC_DURATION,
                error_type=type(exc).__name__,
            )

    def _safe_warning(self, event_name: str, **fields: object) -> None:
        """尽力输出内部 warning（自身异常静默吞掉）。

        Args:
            event_name: 事件名。
            **fields: 仅低敏感字段（`metric` / `error_type`）。
        """
        with contextlib.suppress(Exception):
            self._logger.warning(event_name, **fields)
